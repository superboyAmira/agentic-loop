"""Append only the fields used by Cursor stage reports, never prompts or tool payloads."""
import json
import sys
import time
from pathlib import Path

from _ledger import ensure_dir, resolve_dir, rotate


def collect(event, payload):
    roots = payload.get("workspace_roots") or []
    if not roots or not isinstance(roots[0], str) or not Path(roots[0]).is_dir():
        return
    root = Path(roots[0]).resolve()
    if event in ("preToolUse", "postToolUse", "postToolUseFailure"):
        from _watch import hook
        response = hook(payload, root, event, cursor=True)
        if event == "preToolUse":
            return response
    else:
        response = {}
    row = {"hook": event, "ts": time.time()}
    for key in ("generation_id", "model", "model_id", "tool_name", "file_path", "subagent_id",
                "subagent_type", "subagent_model", "status", "trigger"):
        value = payload.get(key)
        if isinstance(value, str):
            row[key] = value
    for key in ("input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens",
                "duration", "duration_ms", "tool_call_count", "context_usage_percent", "context_tokens",
                "context_window_size", "messages_to_compact", "is_parallel_worker"):
        value = payload.get(key)
        if isinstance(value, (int, float)):
            row[key] = value
    files = payload.get("modified_files")
    if isinstance(files, list):
        row["modified_files"] = [p for p in files if isinstance(p, str)]
    if isinstance(payload.get("prompt"), str):
        row["prompt_chars"] = len(payload["prompt"])
    path = ensure_dir(resolve_dir(root)) / "events.jsonl"
    rotate(path)
    with path.open("a") as out:
        out.write(json.dumps(row, separators=(",", ":")) + "\n")


    return response


if __name__ == "__main__":
    print(json.dumps(collect(sys.argv[1], json.load(sys.stdin)) or {}))
