"""Cursor hook accounting and stage reports, independent of Claude transcripts."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path

TOKEN_HOOKS = ("stop", "afterAgentResponse")


def parse_ts(value: str | None) -> datetime | None:
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_int(value: int | None) -> str:
    return "n/a" if value is None else f"{value:,}".replace(",", " ")


def fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "n/a"
    seconds = int(round(seconds))
    if seconds < 60:
        return f"{seconds}s"
    minutes, sec = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {sec:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes:02d}m {sec:02d}s"


def model_label(event: dict) -> str:
    model = event.get("model_id") or event.get("model") or "unknown"
    params = event.get("model_params") or []
    if isinstance(params, list) and params:
        rendered = ", ".join(
            f"{p.get('id')}={p.get('value')}" for p in params if isinstance(p, dict) and p.get("id")
        )
        if rendered:
            return f"{model} ({rendered})"
    return str(model)


def split_stages(events: list[dict]) -> list[tuple[str, list[dict]]]:
    """Split the ledger into (stage name, events) windows on stage_mark rows."""
    stages: list[tuple[str, list[dict]]] = []
    current_name = "(before first mark)"
    current: list[dict] = []
    for event in events:
        if event.get("type") == "mark" or event.get("hook") == "stage_mark":
            if current:
                stages.append((current_name, current))
            current_name = event.get("label") or event.get("stage") or "(unnamed stage)"
            current = [event]
        else:
            current.append(event)
    if current or not stages:
        stages.append((current_name, current))
    return stages


def aggregate(events: list[dict]) -> dict:
    turns: dict[str, dict] = {}
    tools: dict[str, int] = {}
    tool_ms = 0
    tool_failures = 0
    files: set[str] = set()
    subagents: list[dict] = []
    subagent_models: dict[str, str] = {}
    compactions: list[dict] = []
    parent_models: dict[str, str] = {}

    for event in events:
        hook = event.get("hook")

        if hook in TOKEN_HOOKS and event.get("generation_id"):
            has_tokens = any(
                key in event
                for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens")
            )
            if has_tokens:
                gid = event["generation_id"]
                # `stop` is the source of truth; afterAgentResponse repeats the same numbers.
                if gid not in turns or hook == "stop":
                    turns[gid] = event

        if hook in ("postToolUse", "postToolUseFailure"):
            name = event.get("tool_name") or "unknown"
            tools[name] = tools.get(name, 0) + 1
            duration = event.get("duration")
            if isinstance(duration, (int, float)):
                tool_ms += duration
            if hook == "postToolUseFailure":
                tool_failures += 1

        if hook == "afterFileEdit" and event.get("file_path"):
            files.add(event["file_path"])

        if hook == "subagentStart":
            sid = event.get("subagent_id")
            if sid and event.get("subagent_model"):
                subagent_models[sid] = event["subagent_model"]

        if hook == "subagentStop":
            subagents.append(event)
            for path in (event.get("modified_files") or []):
                files.add(path)

        if hook == "preCompact":
            compactions.append(event)

        # The turn model is authoritative on stop; other hooks report the
        # composer model, which can differ mid-session.
        if hook == "stop" and (event.get("model") or event.get("model_id")):
            parent_models[model_label(event)] = model_label(event)

    totals = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "uncached_input": 0}
    for turn in turns.values():
        inp = int(turn.get("input_tokens") or 0)
        out = int(turn.get("output_tokens") or 0)
        cr = int(turn.get("cache_read_tokens") or 0)
        cw = int(turn.get("cache_write_tokens") or 0)
        totals["input"] += inp
        totals["output"] += out
        totals["cache_read"] += cr
        totals["cache_write"] += cw
        # input_tokens already includes both cache figures; clamp at zero.
        totals["uncached_input"] += max(0, inp - cr - cw)

    stamps = [ts for ts in (parse_ts(e.get("ts")) for e in events) if ts]
    wall_seconds = (max(stamps) - min(stamps)).total_seconds() if len(stamps) > 1 else None

    return {
        "turns": len(turns),
        "has_tokens": bool(turns),
        "totals": totals,
        "tools": tools,
        "tool_ms": tool_ms,
        "tool_failures": tool_failures,
        "files": sorted(files),
        "subagents": subagents,
        "subagent_models": subagent_models,
        "compactions": compactions,
        "parent_models": sorted(parent_models),
        "started": min(stamps) if stamps else None,
        "ended": max(stamps) if stamps else None,
        "wall_seconds": wall_seconds,
        "events": len(events),
    }


def tokens_line(agg: dict) -> str:
    if not agg["has_tokens"]:
        return "n/a (no stop-hook events in this window)"
    t = agg["totals"]
    total = t["input"] + t["output"]
    return (
        f"in {fmt_int(t['input'])} / out {fmt_int(t['output'])} / total {fmt_int(total)} "
        f"(uncached in {fmt_int(t['uncached_input'])}; cache read {fmt_int(t['cache_read'])}, "
        f"write {fmt_int(t['cache_write'])}) over {agg['turns']} turn(s)"
    )


def context_line(agg: dict) -> str:
    if not agg["compactions"]:
        return "no compaction in this window"
    last = agg["compactions"][-1]
    used = last.get("context_tokens")
    window = last.get("context_window_size")
    pct = last.get("context_usage_percent")
    parts = []
    if used is not None and window is not None:
        parts.append(f"{fmt_int(used)}/{fmt_int(window)}")
    if pct is not None:
        parts.append(f"{pct}%")
    if len(parts) == 2:
        head = f"{parts[0]} ({parts[1]})"
    else:
        head = parts[0] if parts else "unknown"
    return f"{head} at last compaction; compactions: {len(agg['compactions'])}"


def tools_line(agg: dict) -> str:
    if not agg["tools"]:
        return "n/a"
    ordered = sorted(agg["tools"].items(), key=lambda kv: (-kv[1], kv[0]))
    rendered = "/".join(f"{name}×{count}" for name, count in ordered)
    suffix = f"; {fmt_duration(agg['tool_ms'] / 1000)} in tools" if agg["tool_ms"] else ""
    if agg["tool_failures"]:
        suffix += f"; {agg['tool_failures']} failed"
    return rendered + suffix


def shorten_path(path: str) -> str:
    if not os.path.isabs(path):
        return path
    relative = os.path.relpath(os.path.realpath(path), os.path.realpath(Path.cwd()))
    # Keep absolute form when the file lives outside the workspace.
    return path if relative.startswith("..") else relative


def files_line(agg: dict) -> str:
    files = agg["files"]
    if not files:
        return "0"
    shown = [shorten_path(p) for p in files[:10]]
    more = f", +{len(files) - 10} more" if len(files) > 10 else ""
    return f"{len(files)} ({', '.join(shown)}{more})"


def subagent_lines(agg: dict) -> tuple[str, str]:
    if not agg["subagents"]:
        return "[]", "[]"
    types, models = [], []
    for sub in agg["subagents"]:
        stype = sub.get("subagent_type") or "unknown"
        status = sub.get("status") or "unknown"
        wall = fmt_duration((sub.get("duration_ms") or 0) / 1000)
        calls = sub.get("tool_call_count")
        detail = f"{stype} ({status}, {wall}"
        detail += f", {calls} tool calls)" if calls is not None else ")"
        types.append(detail)
        model = agg["subagent_models"].get(sub.get("subagent_id"))
        if model:
            models.append(model)
    unique_models = sorted(set(models))
    return f"[{', '.join(types)}]", f"[{', '.join(unique_models) if unique_models else ''}]"


def render_report(stage_name: str, agg: dict, step: str | None, name: str | None) -> str:
    title = stage_name
    if step or name:
        title = f"Step {step or '?'} · {name or stage_name}"
    agents, sub_models = subagent_lines(agg)
    window = ""
    if agg["started"] and agg["ended"]:
        window = f" ({agg['started'].strftime('%H:%M:%S')}→{agg['ended'].strftime('%H:%M:%S')} UTC)"
    parent = ", ".join(agg["parent_models"]) if agg["parent_models"] else "unknown"

    return "\n".join(
        [
            f"### Stage report — {title}",
            "- status: <fill: done | in progress | skipped | blocked>",
            f"- model_parent: {parent}",
            f"- models_subagents: {sub_models}",
            f"- agents_used: {agents}",
            f"- tools: {tools_line(agg)}",
            f"- files_touched: {files_line(agg)}",
            f"- tokens: {tokens_line(agg)}",
            f"- context: {context_line(agg)}",
            f"- wall_time: {fmt_duration(agg['wall_seconds'])}{window}",
            f"- cost_notes: {agg['turns']} turn(s), {len(agg['subagents'])} subagent(s), "
            f"{agg['events']} hook events",
            "- artifacts: <fill: paths written this step>",
            "- next: <fill: Step N+1 · Name>",
        ]
    )

def summary(events, as_json, steps):
    stages = split_stages(events)
    for step, (_, window) in zip(steps, (s for s in stages if s[1] and s[1][0].get("type") == "mark")):
        agg = aggregate(window)
        step.update(parent_in=agg["totals"]["input"] if agg["has_tokens"] else None,
                    parent_out=agg["totals"]["output"] if agg["has_tokens"] else None,
                    sub_agents=len(agg["subagents"]), tool_errors=agg["tool_failures"],
                    compacts=len(agg["compactions"]), wall_s=agg["wall_seconds"])
    total = aggregate(events)
    if as_json:
        print(json.dumps({"steps": steps, "tokens": total["totals"] if total["has_tokens"] else None,
                          "sub_agents": len(total["subagents"]), "tool_errors": total["tool_failures"],
                          "compacts": len(total["compactions"])}))
    else:
        print("| Stage | Wall | Agents | Input | Output | Tool errors | Compacts |")
        print("|---|---|---|---|---|---|---|")
        for row in steps:
            print("| {} | {} | {} | {} | {} | {} | {} |".format(
                row["label"], fmt_duration(row["wall_s"]), row["sub_agents"], fmt_int(row["parent_in"]),
                fmt_int(row["parent_out"]), row["tool_errors"], row["compacts"]))
        print(tokens_line(total))
    return 0
