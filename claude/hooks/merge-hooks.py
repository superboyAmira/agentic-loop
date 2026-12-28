#!/usr/bin/env python3
"""Merge (or remove) the agentic-loop telemetry hook into ~/.claude/settings.json.

  merge-hooks.py                     # install into ~/.claude/settings.json
  merge-hooks.py --target PATH       # different settings file
  merge-hooks.py --uninstall

Idempotent. Existing hooks are preserved. Match only this installation’s command, preserving siblings.
"""
import argparse
import json
import shlex
import shutil
import sys
import time
from pathlib import Path

EVENTS = ["SessionStart", "Stop", "SubagentStop", "PreCompact", "SessionEnd", "PreToolUse", "PostToolUse", "PostToolUseFailure"]
DEFAULT_CMD = "bash ~/.claude/agentic-loop/hooks/telemetry-collect.sh"


def load(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except ValueError:
        print(f"! {path} is not valid JSON — refusing to touch it", file=sys.stderr)
        sys.exit(1)


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_suffix(path.suffix + f".bak-{int(time.time())}"))
    path.write_text(json.dumps(data, indent=2) + "\n")


def uninstall(data: dict, cmd: str = DEFAULT_CMD) -> dict:
    hooks = data.get("hooks", {})
    commands = {cmd, "bash " + shlex.split(cmd)[-1]}
    if Path(shlex.split(cmd)[-1]).expanduser() == Path.home() / ".claude/agentic-loop/hooks/telemetry-collect.sh":
        commands.add(DEFAULT_CMD)
    for ev in EVENTS:
        groups = []
        for group in hooks.get(ev, []):
            entries = group.get("hooks") if isinstance(group, dict) else None
            if not isinstance(entries, list):
                groups.append(group)
                continue
            kept = [e for e in entries if not (isinstance(e, dict) and e.get("type") == "command"
                                               and e.get("command") in commands)]
            if kept or not entries:
                groups.append(dict(group, hooks=kept))
        if groups:
            hooks[ev] = groups
        else:
            hooks.pop(ev, None)
    if not hooks:
        data.pop("hooks", None)
    return data


def install(data: dict, cmd: str) -> dict:
    hooks = uninstall(data, cmd).setdefault("hooks", {})
    for ev in EVENTS:
        hooks.setdefault(ev, []).append({"hooks": [{"type": "command", "command": cmd}]})
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", default=str(Path.home() / ".claude" / "settings.json"))
    ap.add_argument("--command", default=DEFAULT_CMD)
    ap.add_argument("--uninstall", action="store_true")
    args = ap.parse_args()

    path = Path(args.target).expanduser()
    data = load(path)

    cmd = (args.command if args.command != DEFAULT_CMD else
           "bash " + shlex.quote(str(path.parent / "agentic-loop/hooks/telemetry-collect.sh")))
    if args.uninstall:
        data = uninstall(data, cmd)
        save(path, data)
        print(f"removed agentic-loop telemetry hooks from {path}")
        return 0

    data = install(data, cmd)
    save(path, data)
    print(f"wired agentic-loop telemetry hooks into {path}")
    print(f"  events: {', '.join(EVENTS)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
