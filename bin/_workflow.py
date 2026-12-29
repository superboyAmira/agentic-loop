"""Run-local review evidence and compact parent handoffs. No automatic approvals."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

from _common import append_ledger_event, git, read_json, step_name, verification_key, write_json
from _ledger import resolve_dir

REVIEWERS = ("testing", "implementation", "quality", "documentation", "simplification")
IMPACTS = ("behavior", "logic", "contract", "docs", "refactor", "broad")


def paths(root, *args):
    value = git(root, *args, binary=True)
    if value is None:
        raise ValueError("could not enumerate changes, check the base ref")
    return [p.decode() for p in value.split(b"\0") if p]


def suggestions(first, changed, impacts):
    if first or "broad" in impacts or not changed:
        return list(REVIEWERS)
    docs = all(Path(p).suffix.lower() in (".md", ".rst", ".txt", ".adoc") for p in changed)
    if docs and not impacts - {"docs"}:
        return ["documentation"]
    # Without explicit impact assessment assume broad risk for executable changes.
    if not impacts - {"docs"}:
        return list(REVIEWERS)
    roles = {"testing"}
    if "behavior" in impacts:
        roles.update(("implementation", "quality"))
    if "logic" in impacts:
        roles.add("quality")
    if "contract" in impacts:
        roles.update(("implementation", "documentation", "quality"))
    if "refactor" in impacts:
        roles.update(("quality", "simplification"))
    if "docs" in impacts:
        roles.add("documentation")
    return [name for name in REVIEWERS if name in roles]


def comparison_patch(root, dest, sha, specs):
    # Full context preserves the text before edits and deletions for Read-only reviewers.
    # Untracked files have no base version and are listed separately in the index.
    path = dest / "comparison.patch"
    with tempfile.NamedTemporaryFile(dir=dest, delete=False) as temp:
        try:
            for spec in specs if sha else ():
                data = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--no-renames",
                           "--unified=2147483647", sha, *spec, binary=True)
                if data is None:
                    raise ValueError("cannot prepare review patch")
                temp.write(data)
            temp.close()
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
    return str(path.relative_to(root))


def index(root, state, args):
    base = args.base
    sha = git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")
    if not sha and (base != "HEAD" or git(root, "rev-parse", "--is-inside-work-tree") != "true"):
        raise ValueError("unknown review base")
    # Git applies exclusions last. Include only the two public configuration files in a separate pass.
    specs = (("--", ".", ":(exclude).llm", ":(exclude)docs/agentic", ":(exclude)docs/plans"),
             ("--", ".llm/verify.json", ".llm/manifest.json"))
    listed, status = [], {}
    for spec in specs:
        files = paths(root, "ls-files", "-z", "--cached", "--others", "--exclude-standard", *spec)
        listed.extend(files)
        if sha:
            parts = paths(root, "diff", "--no-renames", "--name-status", "-z", sha, *spec)
            status.update(zip(parts[1::2], parts[::2]))
            files = paths(root, "ls-files", "--others", "--exclude-standard", "-z", *spec)
        status.update({p: "A" for p in files})
    fingerprints = {}
    for name, kind in status.items():
        p = root / name
        if kind == "D":
            fingerprints[name] = "deleted"
        else:
            snapshot = git(root, "diff", sha, "--binary", "--", ":(literal)" + name, binary=True) if p.is_dir() else None
            if p.is_symlink():
                snapshot = os.readlink(p).encode()
            elif p.is_file():
                snapshot = p.read_bytes()
            if snapshot is None:
                raise ValueError("cannot index " + name)
            fingerprints[name] = hashlib.sha256(str(p.lstat().st_mode).encode() + snapshot).hexdigest()
    dest = root / ".llm/verify"
    prior = read_json(dest / "review-snapshot.json", {})
    first = (prior.get("run_id") != state["run_id"] or prior.get("base") != sha
             or prior.get("step") != state["current_step"])
    previous = {} if first else prior["files"]
    delta = sorted(p for p in set(previous) | set(status) if previous.get(p) != fingerprints.get(p))
    tests = [p for p in listed if re.search(r"(^|[/_.-])(tests?|spec)([/_.-]|$)", p, re.I)]
    related = set()
    modules = {str(Path(p).parent) for p in status}
    stems = {Path(p).stem for p in status}
    for t in tests:
        stem = re.sub(r"^test_|(_test|[.]test|[.]spec)$", "", Path(t).stem)
        if str(Path(t).parent) in modules or stem in stems:
            related.add(t)
    plan_tasks = {}
    if state.get("plan"):
        plan = (root / state["plan"]).resolve()
        if plan.is_file() and root in plan.parents:
            for section in re.split(r"(?m)(?=^### (?:Task|Iteration) \d+)", plan.read_text()):
                match = re.match(r"### (?:Task|Iteration) (\d+)", section)
                if match:
                    linked = [p for p in status if p in section]
                    if linked:
                        plan_tasks[match[1]] = linked
    interfaces = [p for p in status if re.search(r"(?i)(^|/)(api|public|contracts?|schemas?)/|[.](proto|graphql|d[.]ts)$|openapi", p)]
    impacts = set(args.impact)
    if set(interfaces) & set(delta) or args.interface:
        impacts.add("contract")
    if any(Path(p).suffix.lower() in (".md", ".rst", ".txt", ".adoc") for p in delta):
        impacts.add("docs")
    last = read_json(dest / "last.json", {})
    key = verification_key(root, read_json(root / ".llm/verify.json", {}))
    if last.get("status") != "pass" or any(last.get(k) != v for k, v in key.items()):
        raise ValueError("verify again before indexing changes")
    report = dict(base=base, commit=sha, files=status, modules=sorted(modules),
                  comparison={"patch": comparison_patch(root, dest, sha, specs)},
                  related_test_candidates=sorted(related), interface_candidates=interfaces,
                  confirmed_interfaces=args.interface, plan_tasks=plan_tasks, since_previous=delta,
                  verify={k: last[k] for k in ("status", "at", "fingerprint")})
    write_json(dest / "change-index.json", report)
    write_json(dest / "review-snapshot.json", dict(run_id=state["run_id"], step=state["current_step"],
                                                 base=sha, files=fingerprints))
    print(json.dumps(dict(index=".llm/verify/change-index.json", changed=len(delta),
                          suggested_step_5=suggestions(first, delta, impacts), decision="parent")))


def checkpoint(root, state, next_step):
    plan = state.get("plan")
    completed, pending = [], []
    if plan:
        p = (root / plan).resolve()
        if p.is_file() and root in p.parents:
            for part in re.split(r"(?m)(?=^### (?:Task|Iteration) \d+)", p.read_text()):
                if re.match(r"### (Task|Iteration) \d+", part):
                    done = "[ ]" not in part and "[x]" in part.lower()
                    (completed if done else pending).append(part.splitlines()[0][:140])
    doc = dict(run_id=state["run_id"], client=state["client"], session=state["session"],
               entry=state.get("entry"), goal=state.get("goal"), plan=plan,
               completed_tasks=completed, pending_tasks=pending,
               decisions={k: v["note"] for k, v in state["steps"].items() if v.get("note")},
               open_findings=[f for f in state["open_findings"] if f["status"] == "open"],
               verify=state.get("verify"), next_step=next_step,
               outstanding_jobs=[k for k, v in state.get("t3", {}).get("jobs", {}).items()
                                 if v["status"] != "done" and not v.get("resolution")])
    write_json(root / ".llm/verify/checkpoint.json", doc)


def stage_summary(root, state, step, persist_usage=False):
    from _analytics import _load_reporter
    rep = _load_reporter()
    folder = resolve_dir(root)
    events = rep.read_events(folder / "events.jsonl")
    if "t3" in state:
        import t3_usage
        events = t3_usage.for_run(events, state["run_id"])
    since = state["steps"][step].get("started", time.time())
    window = [e for e in events if e.get("ts", 0) >= since]
    findings = [e for e in window if e.get("type") == "findings"
                and ("t3" not in state or e.get("step") == step)]
    gates = [e for e in window if e.get("type") == "verify"]
    metrics = {"seconds": round(time.time() - since, 1), "verify_runs": len(gates),
               "red": sum(e["status"] != "pass" for e in gates),
               "reviews": len(findings), "accepted": sum(e["accepted"] for e in findings),
               "rejected": sum(e["rejected"] for e in findings),
               "alerts": sum(bool(e.get("alerts")) for e in window)}
    last = read_json(root / ".llm/verify/last.json", {})
    gate = last.get("status", "unknown")
    if gate == "pass" and any(last.get(k) != value for k, value in verification_key(
            root, read_json(root / ".llm/verify.json", {})).items()):
        gate = "stale"
    if "t3" in state:
        import t3_report
        turns = t3_usage.parent_turns(events)
        if persist_usage:
            t3_usage.persist(root, events, turns)
        known = [r for r in turns if r["step"] == step and r["started"] >= since and r["inputTokens"] is not None]
        metrics["parent_observed"] = sum(r["inputTokens"] + r["outputTokens"] for r in known) if known else None
        return t3_report.stage_line(state, step, window, gate, metrics), metrics
    if "cursor" in state:
        import cursor_report
        agg = cursor_report.aggregate(window)
        metrics.update(children=len(agg["subagents"]), tools=sum(agg["tools"].values()),
                       tokens=agg["totals"] if agg["has_tokens"] else None)
    else:
        tps = rep.all_transcripts(window, folder / "session.json")
        if tps:
            parent, sub = rep.scan_all(tps, since)
            metrics.update(children=sub["agents"], tools=sum(parent["tools"].values()),
                           context=parent["context_last"] or None,
                           parent_tokens=rep.total_in(parent) + parent["out"] if rep.total_in(parent) else None,
                           child_tokens=sub["in"] + sub["out"] if sub["in"] else None)
    line = (f"Step {step} · {step_name(state, step)} · {metrics['seconds']}s · verify {gate} · "
            f"{metrics['accepted']} accepted / {metrics['rejected']} rejected")
    if metrics.get("children") is not None:
        line += f" · {metrics['children']} agents"
    if metrics.get("context"):
        line += f" · context {metrics['context']:,}"
    if metrics.get("context", 0) and metrics["context"] >= state["limits"]["context_warn_tokens"]:
        line += " · checkpoint and resume in fresh context"
    return line, metrics


def report(root, state, step, note):
    line, metrics = stage_summary(root, state, step, persist_usage=True)
    session = root / "docs/agentic" / state["session"]
    if (session.resolve() != session or root not in session.parents
            or session.parent != root / "docs/agentic" or session.name in (".", "..")):
        raise ValueError("expected a single safe session slug")
    session.mkdir(parents=True, exist_ok=True)
    for filename, text in (("progress.md", "- " + line + " — " + note),
                           ("telemetry.md", "### " + line + "\n\n" + json.dumps(metrics, sort_keys=True))):
        dest = session / filename
        if dest.is_symlink():
            raise ValueError("refusing linked session file")
        with dest.open("a") as f:
            f.write("\n" + text + "\n")
    append_ledger_event(root, dict(type="finished", step=step, metrics=metrics))
    return line
