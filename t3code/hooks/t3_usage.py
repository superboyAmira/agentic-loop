"""Read only T3's per-turn usage projection. Context occupancy is not usage."""
from contextlib import closing
from datetime import datetime
import os
from pathlib import Path
import sqlite3
import time


def for_run(events, run_id):
    # Older ledgers only stamped loop_init and child records.
    current = None
    result = []
    for event in events:
        if event.get("type") == "loop_init":
            current = event.get("run_id")
        if event.get("run_id", current) in (None, run_id):
            result.append(event)
    return result


def _epoch(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def _turns(thread):
    home = Path(os.environ.get("T3CODE_HOME") or "~/.t3").expanduser()
    path = home / "userdata/statev2.sqlite"
    sql = """SELECT provider_turn_id, started_at, completed_at,
             json_extract(payload_json, '$.model'),
             json_extract(payload_json, '$.turnTokenUsage.usageScope'),
             json_extract(payload_json, '$.turnTokenUsage.usageStatus'),
             json_extract(payload_json, '$.turnTokenUsage.inputTokens'),
             json_extract(payload_json, '$.turnTokenUsage.outputTokens')
             FROM orchestration_v2_projection_provider_turns WHERE thread_id = ?
             ORDER BY started_at"""
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            result = []
            for key, begin, end, model, scope, status, inp, out in db.execute(sql, (thread,)):
                complete = (end and scope == "main_agent" and status == "complete"
                            and all(type(n) is int and n >= 0 for n in (inp, out)))
                result.append(dict(turn=key, started=_epoch(begin), ended=_epoch(end) if end else None,
                                   model=model, inputTokens=inp if complete else None,
                                   outputTokens=out if complete else None))
            return result
    except (sqlite3.Error, OSError, AttributeError, ValueError, OverflowError, TypeError):
        return []


def child(job):
    """A delegated thread belongs to exactly one job. Explicit counters win."""
    thread = job.get("childThreadId")
    task = job.get("taskId", "")
    if not thread and task.startswith("node:delegated-task:"):
        thread = "thread:" + task[5:]
    fields = ("inputTokens", "outputTokens")
    result = dict(job)
    if thread and any(result.get(k) is None for k in fields):
        rows = _turns(thread)
        if rows and all(r["inputTokens"] is not None for r in rows):
            for key in fields:
                if result.get(key) is None:
                    result[key] = sum(r[key] for r in rows)
            result["usageModels"] = sorted({r["model"] for r in rows if isinstance(r["model"], str)})
    return result


def _windows(events):
    active = None
    for event in events:
        kind = event.get("type")
        if kind == "resume" and active and active.get("thread") == event.get("thread"):
            continue
        if kind not in ("mark", "resume", "loop_init", "finished", "status"):
            continue
        if active:
            yield active, event["ts"]
        active = event if kind in ("mark", "resume") and event.get("thread") and event.get("step") else None
    if active:
        yield active, time.time()


def parent_turns(events):
    """Do not prorate a provider turn across stages, attempts or unrelated work."""
    rows = {r["turn"]: r for e in events if e.get("type") == "t3_usage" for r in e["turns"]}
    sources = {}
    for mark, until in _windows(events):
        thread = mark["thread"]
        if thread not in sources:
            sources[thread] = _turns(thread)
        for row in sources[thread]:
            end = row["ended"]
            if row["started"] >= until or (end is not None and end <= mark["ts"]):
                continue
            inside = end is not None and mark["ts"] <= row["started"] and end <= until
            item = dict(row, run_id=mark.get("run_id"), session=mark.get("session"),
                        step=mark["step"] if inside else None, attempt=mark.get("attempt") if inside else None)
            previous = rows.get(row["turn"])
            if previous and previous.get("run_id") != item["run_id"]:
                item.update(run_id=None, session=None, step=None, attempt=None)
            rows[row["turn"]] = item
    return sorted(rows.values(), key=lambda r: r["started"])


def persist(root, events, turns):
    """Append only newly completed measurements. Never rewrite previous attempts."""
    from _common import append_ledger_event
    saved = {r["turn"] for event in events if event.get("type") == "t3_usage" for r in event["turns"]}
    fresh = [r for r in turns if r["ended"] and r["inputTokens"] is not None
             and r["turn"] not in saved]
    if fresh:
        append_ledger_event(root, dict(type="t3_usage", turns=fresh))
