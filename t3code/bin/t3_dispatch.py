"""T3 child reservations. Only loop-state.py persists these transitions."""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from pathlib import Path

from _common import append_ledger_event
from t3_providers import preflight
from t3_routing import ROOT, profile, require, resolve, runtime_home


def installed(company):
    record = runtime_home() / "current/.t3-release"
    require(record.is_file() and company in json.loads(record.read_text())["profiles"],
            "install the requested T3 profile before running it")


def plan(company, instance, model, snapshot=None):
    spec = profile(company)
    installed(company)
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
    require(not args.company or args.company == saved["company"], "resume profile conflict")
    actual = plan(saved["company"], args.provider, args.model, args.snapshot)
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
            ("mismatch", "failed", "partial", "cancelled"), "expected an unresolved terminal job")
    require(args.reason.strip(), "record the parent's decision and evidence")
    if args.replacement:
        other = jobs.get(args.replacement)
        require(other and other["status"] == "done" and other["agent"] == job["agent"]
                and other["step"] == job["step"] and other["started"] > job["started"],
                "expected a successful later attempt for the same role and step")
    if job["status"] == "mismatch":
        require(args.discard and state["status"] == "blocked", "discard mismatched output and revalidate")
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
    installed(saved["company"])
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
    review = role in ("reviewer", "external-reviewer", "plan-reviewer")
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
    if "effective" in spec["targets"][key]:
        item["proxyEffort"] = spec["targets"][key]["effective"]
    saved["jobs"][args.job] = item
    return {"target": target, "brief": str(brief), "access": "read-only" if review else "scoped-write",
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
    item.update(status="mismatch" if mismatch else args.status, observedProvider=args.provider,
                observedModel=args.model, observedEffort=args.effort,
                durationMs=max(0, int((time.time() - item["started"]) * 1000)),
                inputTokens=args.input_tokens, outputTokens=args.output_tokens,
                compacts=args.compacts, toolErrors=args.tool_errors, tools=args.tools,
                firstEdit=args.first_edit, repeats=args.repeats)
    if mismatch:
        state.update(status="blocked", blocked_reason="observed T3 route differs from approved route")
    append_ledger_event(root, dict(item, type="t3_child", job=args.job, run_id=state["run_id"]))
    return item


def commands(sub, handler):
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
                p.add_argument("--provider")
                p.add_argument("--model")
                p.add_argument("--effort", choices=["low", "medium", "high", "server_default"])
                for key in ("input-tokens", "output-tokens", "compacts", "tool-errors", "tools", "first-edit", "repeats"):
                    p.add_argument("--" + key, type=int)


def parent_arguments(p):
    p.add_argument("--company", choices=["wb"])
    p.add_argument("--provider")
    p.add_argument("--model")
    p.add_argument("--snapshot", help="sanitized T3 capabilities JSON")
