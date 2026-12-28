"""Per-attempt tool progress. Only digests and counters survive a hook call."""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from _ledger import ensure_dir, resolve_dir, rotate


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:24]


def observe(state, action, result, edit=False):
    state["calls"] = state.get("calls", 0) + 1
    calls = state["calls"]
    if edit:
        state.setdefault("first_edit", calls)
        state["since_edit"] = 0
        state["history"] = []
        state.pop("deny", None)
    else:
        state["since_edit"] = state.get("since_edit", 0) + 1
    events = []
    if not edit and result is not None:
        history = (state.get("history", []) + [[action, result]])[-25:]
        state["history"] = history
        for size in range(1, 6):
            cycle = history[-size:]
            if len(history) >= 3 * size and history[-3 * size:] == cycle * 3:
                events.append("repeat")
                if history[-5 * size:] == cycle * 5:
                    state["deny"] = cycle[0][0]
                    events.append("stop")
                break
    else:
        state["history"] = []
    if state["since_edit"] and state["since_edit"] % 30 == 0:
        events.append("checkpoint")
    if calls == 100:
        events.append("reassess")
    if calls == 200:
        events.append("budget")
    return events


def hook(payload, root, event, cursor=False):
    """Return host-specific control only inside a matching active loop."""
    import fcntl
    root = Path(root).resolve()
    base = next((p for p in (root, *root.parents) if (p / ".llm/loop-state.json").is_file()), None)
    if base is None:
        return {}
    loop = json.loads((base / ".llm/loop-state.json").read_text())
    if (loop.get("status") != "in_progress" or "t3" in loop or ("cursor" in loop) != cursor
            or loop.get("current_step") is None):
        return {}
    sid = payload.get("conversation_id") if cursor else payload.get("session_id")
    sid = sid or payload.get("generation_id")
    if not sid:
        return {}
    agent = payload.get("agent_id") or payload.get("subagent_id")
    active = loop.get("steps", {}).get(loop["current_step"], {})
    if active.get("status") != "in_progress":
        return {}
    name = payload.get("tool_name")
    args = payload.get("tool_input")
    if not name or args is None:
        return {}
    if not agent and name in ("Bash", "Shell", "shell") and "loop-state.py" in str(args):
        return {}
    folder = ensure_dir(resolve_dir(base))
    actor = digest([loop["run_id"], loop["current_step"], loop.get("attempt"), sid, agent])
    if name.lower() in ("bash", "shell") and isinstance(args, dict) and "command" in args:
        args = args["command"].strip()
    action = digest([name, args])
    path = folder / ("watch-" + actor + ".json")
    with (folder / ".watch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_text()) if path.exists() else {}
        if event.lower() == "pretooluse":
            if state.get("deny") != action and not (agent and state.get("calls", 0) >= 200):
                return {}
            reason = "Repeated identical results or exhausted tool budget. Stop this attempt and return partial to the parent."
            if cursor:
                return {"permission": "deny", "user_message": reason, "agent_message": reason}
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                          "permissionDecision": "deny", "permissionDecisionReason": reason}}
        result = payload.get("tool_response", payload.get("tool_output", payload.get("result", payload.get("error"))))
        edit = name.lower() in ("edit", "write", "multiedit", "notebookedit", "delete", "apply_patch",
                               "write_file", "create_file", "str_replace") and "failure" not in event.lower()
        state.pop("deny", None)
        alerts = observe(state, action, digest(result) if result is not None else None, edit)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(state))
        os.replace(temp, path)
        row = dict(type="tool_progress", ts=time.time(), actor=actor, calls=state["calls"],
                   first_edit=state.get("first_edit"), alerts=alerts)
        ledger = folder / "events.jsonl"
        rotate(ledger)
        with ledger.open("a") as stream:
            stream.write(json.dumps(row, separators=(",", ":")) + "\n")
    if not alerts:
        return {}
    if "stop" in alerts or "budget" in alerts:
        reason = "Stop this attempt. Return partial, evidence and remaining work to the parent for reassessment."
    elif "repeat" in alerts:
        reason = "Unchanged tool results repeated three times. Change approach or return partial."
    else:
        reason = "Progress checkpoint. Identify new evidence or edits, remaining work and whether to continue."
    if cursor:
        return {"additional_context": reason}
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": reason}}
