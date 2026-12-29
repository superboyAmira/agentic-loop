"""Report T3 jobs using only provider-reported usage."""
import json

import t3_usage

from _common import STEP_ORDER, step_name


def stage_line(state, step, events, gate, metrics):
    entry = state["steps"][step]
    if "started" not in entry:
        return f"Step {step} · {step_name(state, step)} · {entry['status']} · verify {gate} · timing and usage unavailable"
    jobs = [t3_usage.child(job) for job in state["t3"]["jobs"].values()
            if job["step"] == step and job["started"] >= entry["started"]]
    pending = sum(job["status"] in ("reserved", "running") for job in jobs)
    usage = [e.get(k) for e in jobs for k in ("inputTokens", "outputTokens")]
    total = sum(usage) if usage and None not in usage else None
    failures = sum(e["status"] != "done" for e in jobs) - pending
    retries = sum(e.get("type") == "retry" for e in events)
    metrics.update(children=len(jobs), pending=pending, failures=failures, child_tokens=total,
                   retries=retries, gate=gate)
    status = entry["status"]
    if state["status"] in ("awaiting_user", "blocked") and status == "in_progress":
        status = state["status"]
    parts = [f"Step {step} · {step_name(state, step)} · {status}", f"{metrics['seconds']}s",
             f"verify {gate}"]
    if metrics["verify_runs"]:
        parts.append(f"runs {metrics['verify_runs']} ({metrics['red']} red)")
    parts.append(f"agents {len(jobs)}")
    if pending:
        parts.append(f"{pending} pending")
    if jobs:
        parts.append("child tokens " + (f"{total:,}" if total is not None else "n/a"))
    observed = metrics.get("parent_observed")
    if observed is not None:
        parts.append(f"parent observed {observed:,} tokens")
    if failures:
        parts.append(f"{failures} unsuccessful")
    if retries:
        parts.append(f"retries {retries}")
    if metrics["reviews"]:
        parts.append(f"{metrics['accepted']} accepted / {metrics['rejected']} rejected")
    return " · ".join(parts)


def recap(state):
    lines = [state["steps"][step]["summary"] for step in STEP_ORDER
             if state["steps"].get(step, {}).get("summary")]
    if lines:
        print("Stage recap for the final chat message")
        print("\n".join(lines))


def summary(events, as_json, steps):
    jobs = [t3_usage.child(e) for e in events if e.get("type") == "t3_child"]
    turns = t3_usage.parent_turns(events)
    known = sum(j.get("inputTokens") is not None and j.get("outputTokens") is not None for j in jobs)
    coverage = dict(children_known=known, children_total=len(jobs),
                    parent_attributed=sum(r["step"] is not None and r["inputTokens"] is not None for r in turns),
                    parent_observed=len(turns))
    if as_json:
        print(json.dumps({"steps": steps, "children": jobs, "parent_turns": turns, "coverage": coverage,
                          "limit_hits": [e for e in events if e.get("type") == "limit_hit"],
                          "tokens_source": "reported T3 usage only"}))
    else:
        print("| Job | Provider | Model | Status | Seconds | Input | Output |")
        print("|---|---|---|---|---|---|---|")
        for job in jobs:
            route = job["target"]
            values = [job["job"], route["providerInstanceId"], route["model"], job["status"],
                      round(job["durationMs"] / 1000, 1), job["inputTokens"], job["outputTokens"]]
            print("| " + " | ".join("unknown" if v is None else str(v) for v in values) + " |")
        print(f"Child coverage {known}/{len(jobs)}. Parent turns attributed "
              f"{coverage['parent_attributed']}/{len(turns)}. Use --json for individual turns.")
        print("Requested targets and reported T3 usage only. Child transcripts are excluded.")
    return 0
