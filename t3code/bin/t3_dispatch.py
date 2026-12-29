"""T3 child reservations. Only loop-state.py persists these transitions."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from _common import DEFAULT_FINGERPRINT_EXCLUDE, append_ledger_event, tree_fingerprint
from t3_providers import preflight
from t3_routing import ROOT, profile, require, resolve, selected_profile

REVIEW_ROLES = ("reviewer", "external-reviewer", "plan-reviewer")


def launch_policy(role):
    """Explicit least-privilege T3 launch fields; prompt text is only advisory.

    T3 has no literal read-only runtime mode: reviews use role review with plan
    interaction mode. Pin the runtime to avoid inheriting parent access. Full access is never
    requested automatically and needs a deliberate user choice.
    """
    if role in REVIEW_ROLES:
        return {"role": "review", "interactionMode": "plan",
                "runtimeMode": "approval-required", "mode": "async", "isolation": "shared"}
    return {"role": "implementation", "interactionMode": "default",
            "runtimeMode": "auto-accept-edits", "mode": "async", "isolation": "shared"}


def _content_digest(path):
    if not path.exists():
        return "missing"
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    return "not-file"


def _file_digest(root, plan):
    raw = Path(plan)
    candidate = raw if raw.is_absolute() else root / raw
    try:
        resolved = candidate.resolve(strict=candidate.is_symlink())
    except (OSError, RuntimeError) as exc:
        raise ValueError("cannot resolve review input: " + str(plan)) from exc
    if resolved != root and root not in resolved.parents:
        raise ValueError("review input resolves outside project root: " + str(plan))
    if candidate.is_symlink():
        link = hashlib.sha256(os.readlink(candidate).encode()).hexdigest()[:16]
        return "symlink:" + link + ":" + _content_digest(resolved)
    return _content_digest(resolved)


def input_snapshot(root, plan=None):
    """Fingerprint code, configuration, plan and review evidence.

    Hash non-code inputs explicitly because the tree fingerprint excludes their
    usual directories. Outside Git, fall back to a content walk.
    """
    root = Path(root).resolve()
    data = {"tree": tree_fingerprint(root, list(DEFAULT_FINGERPRINT_EXCLUDE)),
            "config": _file_digest(root, ".llm/verify.json"),
            "manifest": _file_digest(root, ".llm/manifest.json"),
            "index": _file_digest(root, ".llm/verify/change-index.json"),
            "patch": _file_digest(root, ".llm/verify/comparison.patch"),
            "plan": _file_digest(root, plan) if plan else None, "planPath": plan}
    return data


def review_inputs_changed(root, item, plan=None):
    before = item.get("inputs")
    if not isinstance(before, dict) or not before:
        return True
    try:
        after = input_snapshot(root, plan if plan is not None else before.get("planPath"))
    except (ValueError, OSError):
        return True
    return after != before


def plan(instance, model, snapshot=None, expected=None):
    company = selected_profile()
    require(expected is None or expected == company, "reinstall the saved T3 profile before resuming")
    spec = profile(company)
    parent = spec["targets"]["parent"]
    require(instance == parent["instance"] and model == parent["model"], "wrong T3 parent")
    bound = preflight(spec)
    if snapshot:
        live = json.loads(Path(snapshot).read_text())
        require(live.get("inheritedModel") == model and live.get("inheritedProviderInstanceId") == instance,
                "capabilities report a different parent")
        opts = {item["id"]: item["value"] for item in live.get("inheritedOptions") or []}
        require(opts.get("reasoningEffort") == parent["options"]["reasoningEffort"] and
                opts.get("serviceTier", "default") == parent["options"]["serviceTier"], "wrong T3 parent options")
        for key in spec["targets"]:
            require(resolve(spec, key, live, bound[key]["options"]) == bound[key], "T3 catalog drift")
    return {"company": company, "revision": spec["revision"], "targets": bound, "jobs": {}}


def resume(state, args):
    saved = state["t3"]
    actual = plan(args.provider, args.model, args.snapshot, expected=saved["company"])
    require(all(actual[k] == saved[k] for k in ("revision", "targets")), "saved route changed")
    return {"company": saved["company"], "jobs": saved["jobs"], "step": state["current_step"]}


def require_green(root):
    gate = subprocess.run([sys.executable, str(ROOT / "bin/verify-gate.py"), "--root", str(root), "check"],
                          capture_output=True)
    require(gate.returncode == 0, "blocked by red, absent or stale verify gate")


def ensure_resolved(state, retry_step=None):
    for key, job in state["t3"]["jobs"].items():
        if job["status"] == "done" or job.get("resolution"):
            continue
        if retry_step == job["step"] and job["status"] in ("failed", "partial", "cancelled"):
            continue
        raise ValueError("reconcile T3 job " + key + " (" + job["status"] + ") before advancing")


def reconcile(state, args):
    jobs = state["t3"]["jobs"]
    job = jobs.get(args.job)
    require(job and not job.get("resolution") and job["status"] in
            ("mismatch", "changed-inputs", "failed", "partial", "cancelled"), "expected an unresolved terminal job")
    require(args.reason.strip(), "record the parent's decision and evidence")
    if args.replacement:
        other = jobs.get(args.replacement)
        require(other and other["status"] == "done" and other["agent"] == job["agent"]
                and other["step"] == job["step"] and other["started"] > job["started"],
                "expected a successful later attempt for the same role and step")
    if job["status"] in ("mismatch", "changed-inputs"):
        require(args.discard and state["status"] == "blocked", "discard blocked output and revalidate")
        resume(state, args)
    job["resolution"] = {"replacement": args.replacement, "discarded": args.discard,
                         "reason": args.reason}
    return {"reconciled": args.job}


def reserve(root, state, args):
    saved = state["t3"]
    require(re.fullmatch(r"[a-zA-Z0-9_.-]{1,64}", args.job), "invalid job ID")
    require(args.job not in saved["jobs"], "job already reserved or completed: reconcile before retry")
    require(state["status"] == "in_progress" and
            state["steps"].get(state["current_step"], {}).get("status") == "in_progress",
            "resume the active step first")
    require(selected_profile() == saved["company"], "reinstall the saved T3 profile before dispatch")
    spec = profile(saved["company"])
    require(saved["revision"] == spec["revision"], "routing revision changed")
    role = spec["agents"].get("agentic-loop-" + args.agent)
    require(role, "unknown agent")
    step = state.get("current_step")
    require(step in {"bootstrap": ("-1",), "plan-review": ("3",), "implementer": ("4",),
                     "docs": ("9",), "external-review": ("7",), "smells": ("6",),
                     "fixer": ("4", "4.5", "5", "6", "7", "8", "9"),
                     "implementation": ("5", "8"), "quality": ("5", "8")}.get(args.agent, ("5",)),
            "agent not allowed at this step")
    review = role in REVIEW_ROLES
    if role in ("reviewer", "external-reviewer") or args.agent == "docs":
        require_green(root)
    key = spec["roles"][role]
    bound = preflight(spec)
    require(bound == saved["targets"], "provider drift")
    target = bound[key]
    brief = ROOT / "briefs" / (args.agent + ".md")
    require(brief.is_file(), "missing installed brief")
    item = {"agent": args.agent, "role": role, "step": step, "status": "reserved",
            "started": time.time(), "target": target}
    if review:
        item["inputs"] = input_snapshot(root, state.get("plan"))
    if "effective" in spec["targets"][key]:
        item["proxyEffort"] = spec["targets"][key]["effective"]
    saved["jobs"][args.job] = item
    return {"target": target, "brief": str(brief), "access": "read-only" if review else "scoped-write",
            "launch": launch_policy(role),
            "budget": spec["targets"][key]["budget"]}


def record(root, state, args):
    item = state["t3"]["jobs"].get(args.job)
    require(item and item["status"] in ("reserved", "running"), "no unfinished reservation")
    if args.task_id:
        require(re.fullmatch(r"[A-Za-z0-9_./:%=@+-]{1,1024}", args.task_id), "invalid task ID")
        require(item.get("taskId", args.task_id) == args.task_id, "different task already recorded")
        require(not any(k != args.job and j.get("taskId") == args.task_id
                        for k, j in state["t3"]["jobs"].items()), "T3 task already assigned to another job")
        item["taskId"] = args.task_id
    if args.child_thread_id:
        require(re.fullmatch(r"[A-Za-z0-9_./:%=@+-]{1,1024}", args.child_thread_id), "invalid child thread")
        require(item.get("childThreadId", args.child_thread_id) == args.child_thread_id,
                "different child thread already recorded")
        require(not any(k != args.job and j.get("childThreadId") == args.child_thread_id
                        for k, j in state["t3"]["jobs"].items()), "child thread already assigned")
        item["childThreadId"] = args.child_thread_id
    if args.status in ("running", "done"):
        require(item.get("taskId"), "record the T3 task ID")
    if args.status == "running":
        item["status"] = "running"
        return {"status": "running"}
    for metric in (args.input_tokens, args.output_tokens, args.compacts, args.tool_errors,
                   args.tools, args.first_edit, args.repeats):
        require(metric is None or metric >= 0, "negative usage")
    if args.tools is not None:
        require((args.first_edit or 0) <= args.tools and (args.repeats or 0) <= args.tools,
                "inconsistent tool counts")
        require(args.status != "done" or args.tools < 200, "tool budget reached, record partial and reassess")
    require(all(not v or re.fullmatch(r"[\w./:-]{1,100}", v) for v in (args.provider, args.model)),
            "invalid observed route")
    mismatch = ((args.provider and args.provider != item["target"]["providerInstanceId"]) or
                (args.model and args.model != item["target"]["model"]))
    if args.effort:
        expected = item["target"]["options"]
        requested = next((v for k, v in expected.items() if k != "serviceTier"), None)
        if requested and args.effort != requested:
            mismatch = mismatch or not (state["t3"]["company"] == "wb" and
                                        item["target"]["providerInstanceId"] == "wb" and
                                        args.effort == "server_default" and requested == "high")
    changed = (args.status == "done" and item["role"] in REVIEW_ROLES
               and review_inputs_changed(root, item, state.get("plan")))
    item.update(status="mismatch" if mismatch else "changed-inputs" if changed else args.status,
                observedProvider=args.provider,
                observedModel=args.model, observedEffort=args.effort,
                durationMs=max(0, int((time.time() - item["started"]) * 1000)),
                inputTokens=args.input_tokens, outputTokens=args.output_tokens,
                compacts=args.compacts, toolErrors=args.tool_errors, tools=args.tools,
                firstEdit=args.first_edit, repeats=args.repeats)
    if item.get("childThreadId") or item.get("taskId", "").startswith("node:delegated-task:"):
        import t3_usage
        item.update(t3_usage.child(item))
    if changed:
        item["changedInputs"] = True
    if mismatch:
        state.update(status="blocked", blocked_reason="observed T3 route differs from approved route")
    elif changed:
        state.update(status="blocked", blocked_reason="review inputs changed before job completion")
    append_ledger_event(root, dict(item, type="t3_child", job=args.job, run_id=state["run_id"]))
    return item


def commands(sub, handler):
    p = sub.add_parser("t3-batch", help="allocate the next independent plan tasks")
    p.add_argument("--preview", action="store_true", help="only inspect the proposed batch")
    p.set_defaults(fn=handler)
    p = sub.add_parser("t3-reconcile")
    p.set_defaults(fn=handler)
    p.add_argument("job")
    p.add_argument("--reason", required=True)
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--replacement")
    group.add_argument("--discard", action="store_true")
    parent_arguments(p)
    for command in ("t3-resume", "t3-dispatch", "t3-record"):
        p = sub.add_parser(command)
        p.set_defaults(fn=handler)
        if command == "t3-resume":
            parent_arguments(p)
        else:
            p.add_argument("job")
            if command == "t3-dispatch":
                p.add_argument("agent", help="brief name without agentic-loop-")
            else:
                p.add_argument("status", choices=["running", "done", "failed", "cancelled", "partial"])
                p.add_argument("--task-id")
                p.add_argument("--child-thread-id")
                p.add_argument("--provider")
                p.add_argument("--model")
                p.add_argument("--effort", choices=["low", "medium", "high", "server_default"])
                for key in ("input-tokens", "output-tokens", "compacts", "tool-errors", "tools", "first-edit", "repeats"):
                    p.add_argument("--" + key, type=int)


def parent_arguments(p):
    p.add_argument("--provider")
    p.add_argument("--model")
    p.add_argument("--snapshot", help="sanitized T3 capabilities JSON")


def batch(root, state, preview):
    """Prepare a whole batch under the existing state lock. Only the caller saves."""
    from types import SimpleNamespace
    from t3_batch import select
    require(state["entry"] != "quick" and state["current_step"] == "4",
            "batch allocation requires plan execution at step 4")
    require(state.get("plan"), "set the plan before allocation")
    plan_path = (root / state["plan"]).resolve()
    require(root in plan_path.parents and plan_path.is_file(), "expected a local plan file")
    tasks = select(root, plan_path.read_text())
    if preview or not tasks:
        return {"jobs": tasks, "preview": preview}
    ensure_resolved(state)
    iteration = state["counters"].get("task_loop_iterations", {}).get("4", 0)
    require(0 < iteration <= state["limits"]["task_loop_iterations"], "bump task_loop_iterations first")
    jobs = state["t3"]["jobs"]
    require(not any(j.get("batch") == iteration for j in jobs.values()), "batch already reserved")
    if any(j.get("batch") for j in jobs.values()):
        require_green(root)
    for task in tasks:
        number = task["number"]
        require(not any(j.get("task") == number and j.get("status") == "done" for j in jobs.values()),
                "verify prior work and update plan checkboxes before reserving again")
        job = f"4-task{number}-b{iteration}"
        launch = reserve(root, state, SimpleNamespace(job=job, agent="implementer"))
        jobs[job].update(batch=iteration, task=number, files=task["files"])
        task.update(job=job, **launch)
    return {"jobs": tasks, "preview": False}
