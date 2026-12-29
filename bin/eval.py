#!/usr/bin/env python3
"""agentic-loop eval loop: replay recorded tasks, measure, compare skill versions.

  eval.py record --id ID --plan PATH [--base REF] [--acceptance CMD]... [--notes TEXT]
                         (run inside the project after a real loop; stores the case user-locally)
  eval.py list
  eval.py run (--case ID ... | --all) [--label L] [--runner TEMPLATE] [--budget-usd N] [--keep]
  eval.py report [--label L ...]
  eval.py compare LABEL_A LABEL_B

Private cases, runs and results live under ~/.claude/agentic-loop/evals/ for Claude or
~/Library/Application Support/agentic-loop/t3/data/evals/ for T3. Each attempt replays a
plan in a detached worktree at the original base. Reports show end-to-end and first-pass
success, verification, hidden checks, review yield, time and cost per success, partial
token observations and missing evidence.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    DEFAULT_FINGERPRINT_EXCLUDE, T3_BIN, claude_home, git, now_iso, project_root, read_json, write_json,
)

BIN = Path(__file__).resolve().parent
HOOKS = BIN.parent / "hooks"
DEFAULT_RUNNER = ('claude -p "/agentic-loop eval {plan}" --output-format json '
                  '--permission-mode {permission_mode} --permission-prompts none --max-budget-usd {budget_usd}')
DEFAULT_CONFIG = {"runner": DEFAULT_RUNNER, "permission_mode": "auto", "budget_usd": 20, "timeout_s": 7200}
REAP_TIMEOUT_S = 5


def home() -> Path:
    if (BIN.parent / ".t3-release").exists():
        return Path.home() / "Library/Application Support/agentic-loop/t3/data/evals"
    return claude_home() / "agentic-loop" / "evals"


def config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(read_json(home() / "config.json", {}) or {})
    return cfg


def skill_version() -> str:
    for cand in (BIN.parent / "VERSION", claude_home() / "agentic-loop" / "VERSION"):
        if cand.exists():
            return cand.read_text().strip()
    return "unknown"


def default_branch(root: Path) -> str:
    ref = git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if ref:
        return ref
    for name in ("main", "master", "trunk"):
        if git(root, "rev-parse", "--verify", "-q", name):
            return name
    return "HEAD"


def safe_origin(url):
    """Strip credentials and query tokens from a remote URL before storing it locally."""
    if not url:
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if not parts.netloc:
        # Keep local paths and ordinary git@host:path remotes, omit ambiguous userinfo.
        if re.match(r"^[^/@:]+:[^/@]*@", url):
            return None
        return url.split("?", 1)[0].split("#", 1)[0]
    host = parts.hostname or ""
    if ":" in host:
        host = "[" + host + "]"
    if port is not None:
        host += ":" + str(port)
    # Allow only the conventional Git service account. Other userinfo may contain a token.
    if parts.scheme == "ssh" and parts.username == "git" and parts.password is None:
        host = parts.username + "@" + host
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def cmd_record(args) -> int:
    root = project_root()
    plan = (root / args.plan).resolve()
    if not plan.exists():
        sys.exit(f"plan not found: {plan}")
    base = args.base or git(root, "merge-base", "HEAD", default_branch(root))
    base = git(root, "rev-parse", base) if base else None
    if not base:
        sys.exit("could not resolve the base commit; pass --base <sha>")
    case_dir = home() / "cases" / args.id
    if case_dir.exists() and not args.force:
        sys.exit(f"case {args.id} exists; pass --force to overwrite")
    case_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(plan, case_dir / "plan.md")
    case = {
        "id": args.id, "repo": str(root), "origin": safe_origin(git(root, "remote", "get-url", "origin")),
        "base_ref": base, "plan_name": plan.name, "acceptance": args.acceptance or [],
        "notes": args.notes, "recorded": now_iso(),
    }
    write_json(case_dir / "case.json", case)
    print(f"recorded case {args.id}: base {base[:12]}, plan {plan.name}, "
          f"{len(case['acceptance'])} acceptance command(s) -> {case_dir}")
    return 0


def load_cases(ids=None) -> list:
    cases = []
    for f in sorted((home() / "cases").glob("*/case.json")):
        c = read_json(f)
        if c and (not ids or c["id"] in ids):
            c["_dir"] = str(f.parent)
            cases.append(c)
    return cases


def cmd_list(args) -> int:
    cases = load_cases()
    if not cases:
        print(f"no cases yet - record one with `eval.py record` ({home() / 'cases'})")
        return 0
    for c in cases:
        print(f"{c['id']:<32} base {c['base_ref'][:10]}  plan {c['plan_name']}  "
              f"acceptance {len(c['acceptance'])}  repo {c['repo']}")
    return 0


def _sh(cmd, cwd: Path, env=None, timeout=None):
    t0 = time.monotonic()
    shell = isinstance(cmd, str)
    # Own session/process group so a timeout can kill every descendant, not just the leader.
    p = subprocess.Popen(cmd, cwd=cwd, env=env, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         start_new_session=True,
                         executable=shutil.which("bash") if shell else None)
    try:
        out, err = p.communicate(timeout=timeout)
        return p.returncode, out.decode(errors="replace"), err.decode(errors="replace"), time.monotonic() - t0
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        # The group is gone, but a detached descendant may still hold the inherited pipes open.
        # Close them instead of draining them, then reap only the direct child with a bound.
        for stream in (p.stdout, p.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        try:
            p.wait(timeout=REAP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            pass
        return None, "", f"timeout after {timeout}s", time.monotonic() - t0


def _json_out(cmd, cwd: Path, env) -> dict:
    code, out, _, _ = _sh(cmd, cwd, env)
    try:
        return json.loads(out)
    except ValueError:
        return {}


def _events(path: Path) -> list:
    out = []
    if not path.exists():
        return out
    for line in path.read_text(errors="replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _usage(entries, *keys):
    values = [entry.get(key) for entry in entries for key in keys]
    return sum(values) if values and None not in values else None


def _observations(row, wt, t3, summary):
    steps = summary.get("steps", [])
    if t3:
        entries = summary.get("children", [])
        parent_keys, child_keys = (), ("inputTokens", "outputTokens")
    else:
        entries = steps
        parent_keys, child_keys = ("parent_in", "parent_out"), ("sub_in", "sub_out")
    parent = _usage(entries, *parent_keys) if parent_keys else None
    child = _usage(entries, *child_keys)
    observed = any(entry.get(k) is not None for entry in entries for k in parent_keys + child_keys)
    row.update(tokens_parent=parent, tokens_subagents=child,
               tokens_partial=observed and (parent is None or child is None))
    directory = wt / ".llm" / "telemetry"
    events = _events((directory / "t3" if t3 else directory) / "events.jsonl")
    start = next((i for i in reversed(range(len(events))) if events[i].get("type") == "loop_init"), None)
    events = events[start:]
    waiting = any(e.get("type") == "status" and e.get("status") == "awaiting_user" for e in events)
    row["human_intervention"] = waiting if waiting or start is not None else None
    repairs = [e["regression"] for e in events if e.get("type") == "verify"
               and e.get("repair") and isinstance(e.get("regression"), bool)]
    row["regressions"] = sum(repairs) if repairs else None


def run_case(case: dict, label: str, cfg: dict, keep: bool) -> dict:
    repo = Path(case["repo"])
    stamp = time.strftime("%Y%m%d-%H%M%S")
    run_dir = home() / "runs" / f"{case['id']}-{label}-{stamp}"
    wt = run_dir / "worktree"
    run_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    row = {"case": case["id"], "label": label, "skill_version": skill_version(), "ts": now_iso(),
           "run_dir": str(run_dir), "wall_s": None}

    def elapsed():
        row["wall_s"] = round(time.monotonic() - started, 1)

    if not repo.exists():
        if not case.get("origin"):
            row["error"] = f"repo {repo} missing and no origin recorded"
            elapsed()
            return row
        repo = run_dir / "clone"
        code, _, err, _ = _sh(["git", "clone", "--quiet", case["origin"], str(repo)], run_dir)
        if code != 0:
            row["error"] = f"clone failed: {err.strip()[:200]}"
            elapsed()
            return row
    code, _, err, _ = _sh(["git", "worktree", "add", "--detach", str(wt), case["base_ref"]], repo)
    if code != 0:
        row["error"] = f"worktree failed: {err.strip()[:200]}"
        elapsed()
        return row

    t3 = cfg.get("_t3")
    registered = False
    try:
        plan_rel = Path("docs") / "plans" / case["plan_name"]
        rules = wt / ".llm" / "verify.json"
        if (Path(case["plan_name"]).name != case["plan_name"] or
                (wt / plan_rel).resolve() != wt.resolve() / plan_rel or
                rules.resolve() != wt.resolve() / ".llm/verify.json"):
            raise ValueError("unsafe evaluation input path")
        (wt / plan_rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(Path(case["_dir"]) / "plan.md", wt / plan_rel)
        env = dict(os.environ, AGENTIC_LOOP_EVAL="1", CLAUDE_LOOP_TELEMETRY_DIR=str(wt / ".llm" / "telemetry"))
        vg = [sys.executable, str(BIN / "verify-gate.py"), "--root", str(wt)]
        private = Path(case["_dir"]) / "verify.json"
        if private.is_file():
            rules.parent.mkdir(exist_ok=True)
            rules.write_bytes(private.read_bytes())
        if not rules.exists():
            _sh(vg + ["init"], wt, env, timeout=30)
        if _sh(vg + ["show"], wt, env, timeout=30)[0] != 0:
            row["error"] = "invalid or missing verification rules before replay"
            elapsed()
            return row
        original_rules = rules.read_bytes()
        if t3:
            env["T3_LOOP_TELEMETRY_DIR"] = str(wt / ".llm/telemetry/t3")
            from t3_providers import preflight
            from t3_routing import profile, selected_profile
            try:
                target = preflight(profile(selected_profile()))["parent"]
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                row["error"] = "T3 preflight failed, run the installer doctor for this profile"
                elapsed()
                return row
            if _sh(["t3", "project", "add", str(wt)], wt, env, timeout=30)[0] != 0:
                row["error"] = "could not register isolated T3 evaluation project"
                elapsed()
                return row
            registered = True
            flags = ["t3", "thread", "start", "--provider", target["providerInstanceId"],
                     "--model", target["model"], "--wait", "--json"]
            for k, v in target["options"].items():
                flags.extend(["--option", k + "=" + v])
            prompt = "$agentic-loop-t3 eval " + str(plan_rel)
            code, out, err, wall = _sh(flags + [str(wt), prompt], wt, env, timeout=int(cfg["timeout_s"]))
            if code in (None, 2):
                keep = True
                row.update(runner_exit=code, wall_s=round(wall, 1))
                row["error"] = "T3 run timed out or needs input, retained isolated project"
                return row
        else:
            runner = cfg["runner"].format(plan=shlex.quote(str(plan_rel)), permission_mode=cfg["permission_mode"],
                                          budget_usd=cfg["budget_usd"])
            print(f"  $ {runner}")
            code, out, err, wall = _sh(runner, wt, env, timeout=int(cfg["timeout_s"]))
            (run_dir / "runner.out").write_text(out)
            (run_dir / "runner.err").write_text(err)
        row.update(runner_exit=code, wall_s=round(wall, 1))
        try:
            row["cost_usd"] = json.loads(out).get("total_cost_usd")
        except (ValueError, AttributeError):
            row["cost_usd"] = None

        # Objective checks, independent of what the loop claimed.
        if (rules.resolve() != wt.resolve() / ".llm/verify.json" or not rules.is_file()
                or rules.read_bytes() != original_rules):
            row["error"] = "verification rules changed during replay"
            return row
        vcode, vout, _, _ = _sh(vg + ["run", "--label", "eval"], wt, env)
        (run_dir / "verify.json").write_text(vout)
        row["verify_pass"] = {0: True, 1: False}.get(vcode)
        acc = []
        for cmd in case.get("acceptance", []):
            acode, aout, aerr, _ = _sh(cmd, wt, env, timeout=int(cfg["timeout_s"]))
            # None = unknown (timeout or infrastructure error), False = check failed, True = passed.
            acc.append({0: True, 1: False}.get(acode))
            (run_dir / f"acceptance-{len(acc)}.log").write_text(aout + aerr)
        if not acc:
            row["acceptance_pass"] = None
        elif all(v is True for v in acc):
            row["acceptance_pass"] = True
        elif any(v is False for v in acc):
            row["acceptance_pass"] = False
        else:
            row["acceptance_pass"] = None

        state_path = wt / ".llm" / "loop-state.json"
        state = read_json(state_path, None)
        state = state if isinstance(state, dict) else {}
        row["loop_status"] = state.get("status")
        findings = state.get("open_findings")
        row["open_findings"] = (sum(1 for f in findings if f.get("status") == "open")
                                if isinstance(findings, list) and all(
                                    isinstance(f, dict) and f.get("status") in ("open", "closed") for f in findings)
                                else None)
        counters = state.get("counters")
        row["counters"] = counters if isinstance(counters, dict) else None
        summ = _json_out([sys.executable, str(HOOKS / "telemetry-report.py"), "summary", "--json"], wt, env)
        steps = summ.get("steps") if isinstance(summ.get("steps"), list) else None
        _observations(row, wt, t3, summ)
        row["findings_total"] = sum(s.get("findings_total", 0) for s in steps) if steps is not None else None
        row["findings_accepted"] = sum(s.get("findings_accepted", 0) for s in steps) if steps is not None else None
        row["verify_red_runs"] = _usage(steps, "verify_red") if steps else None
        hits = summ.get("limit_hits")
        row["limit_hits"] = len(hits) if isinstance(hits, list) else None
        status = git(wt, "status", "--porcelain", "--", ".",
                     *[f":(exclude){p}" for p in DEFAULT_FINGERPRINT_EXCLUDE])
        row["files_changed"] = len(status.splitlines()) if status else 0
        write_json(run_dir / "summary.json", summ)
    finally:
        if registered and not keep:
            if _sh(["t3", "project", "remove", str(wt), "--force"], wt, timeout=30)[0] != 0:
                keep = True
                row["error"] = "T3 project cleanup failed, retained evaluation checkout"
        if not keep:
            _sh(["git", "worktree", "remove", "--force", str(wt)], repo)
            if repo == run_dir / "clone":
                shutil.rmtree(repo, ignore_errors=True)
    return row


def cmd_run(args) -> int:
    cfg = config()
    if args.t3:
        if args.runner:
            sys.exit("choose a custom runner or --t3")
        if not (T3_BIN / "t3_dispatch.py").exists():
            sys.exit("use the T3 installation for --t3")
        sys.path.insert(0, str(T3_BIN))
        cfg["_t3"] = True
    elif (BIN.parent / ".t3-release").exists() and not args.runner:
        sys.exit("use --t3 for the installed T3 runner")
    elif args.runner:
        cfg["runner"] = args.runner
    if args.budget_usd is not None:
        cfg["budget_usd"] = args.budget_usd
    cases = load_cases(None if args.all else set(args.case or []))
    if not cases:
        sys.exit("no matching cases (see `eval.py list`)")
    label = args.label or skill_version()
    results = home() / "results.jsonl"
    for case in cases:
        print(f"→ {case['id']} [{label}]")
        started = time.monotonic()
        try:
            row = run_case(case, label, cfg, args.keep)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            # Count the attempt and continue without copying private command lines into results.
            row = {"case": case["id"], "label": label, "ts": now_iso(), "skill_version": skill_version(),
                   "wall_s": round(time.monotonic() - started, 1), "error": type(exc).__name__}
        with results.open("a") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        print("  " + json.dumps({k: row.get(k) for k in ("error", "verify_pass", "acceptance_pass", "loop_status",
                                                          "cost_usd", "wall_s")}))
    print(f"results -> {results}")
    return 0


RETRY_COUNTERS = ("task_retries", "verify_repairs", "replan_cycles")


def _success(r: dict) -> bool:
    """End-to-end success: clean exit, green gate and acceptance, done, no open issues."""
    return (not r.get("error") and r.get("runner_exit") == 0 and r.get("verify_pass") is True
            and r.get("acceptance_pass") is True and r.get("loop_status") == "done"
            and type(r.get("open_findings")) is int and r["open_findings"] == 0)


def _intervention(r: dict):
    value = r.get("human_intervention")
    return value if isinstance(value, bool) else None


def _retry(r: dict):
    """True/False when observable, None when retry/limit evidence is missing (legacy or error rows)."""
    counters, hits = r.get("counters"), r.get("limit_hits")
    if not isinstance(counters, dict) or not isinstance(hits, (int, float)):
        return None
    for key in RETRY_COUNTERS:
        scopes = counters.get(key)
        if isinstance(scopes, dict) and any(isinstance(n, (int, float)) and n > 0 for n in scopes.values()):
            return True
    if hits > 0:
        return True
    return False


def _escaped(r: dict):
    """Hidden acceptance failure on a run the loop declared done; None when not observable."""
    if r.get("loop_status") != "done" or r.get("acceptance_pass") is None:
        return None
    return r.get("acceptance_pass") is False


def _agg(rows: list) -> dict:
    denoms = {}

    def rate(key, pred=None):
        def value(r):
            return pred(r) if pred else r.get(key)
        vals = [v for v in map(value, rows) if v is not None]
        count = sum(1 for v in vals if v)
        denoms[key] = (count, len(vals))
        return count / len(vals) if vals else None

    def mean(key):
        vals = [r[key] for r in rows if isinstance(r.get(key), (int, float))]
        return (sum(vals) / len(vals)) if vals else None

    def first_pass(r):
        if _success(r):
            return _retry(r) is False and _intervention(r) is False and r.get("verify_red_runs") == 0
        return False

    # Unconditional outcome ratios: every attempt, including errors, timeouts and missing evidence,
    # is in the denominator.
    success = rate("success", _success)
    first_pass_rate = rate("first_pass", first_pass)

    ft = sum(r.get("findings_total") or 0 for r in rows)
    fa = sum(r.get("findings_accepted") or 0 for r in rows)
    denoms["finding_acceptance"] = (fa, ft)
    successes = denoms["success"][0]
    wall = [r["wall_s"] for r in rows if isinstance(r.get("wall_s"), (int, float))]
    cost = [r["cost_usd"] for r in rows if isinstance(r.get("cost_usd"), (int, float))]
    # Totals per success include failed attempts' observed spend; unknown on any attempt -> unknown.
    time_per_success = (sum(wall) / successes) if successes and len(wall) == len(rows) else None
    cost_per_success = (sum(cost) / successes) if successes and len(cost) == len(rows) else None
    missing_by = {}
    missing = 0
    for row in rows:
        observations = dict(row, intervention=_intervention(row), escaped_defects=_escaped(row))
        incomplete = False
        for key in ("verify_pass", "acceptance_pass", "loop_status", "open_findings", "runner_exit",
                    "cost_usd", "wall_s", "tokens_total", "intervention", "regressions", "escaped_defects",
                    "counters", "limit_hits"):
            if observations.get(key) is None:
                missing_by[key] = missing_by.get(key, 0) + 1
                incomplete = True
        missing += int(incomplete)
    return {
        "runs": len(rows),
        # harness failure, or the runner exited non-zero / timed out (runner_exit None)
        "errors": sum(1 for r in rows if r.get("error") or ("runner_exit" in r and r["runner_exit"] != 0)),
        "success": success,
        "first_pass": first_pass_rate,
        "intervention": rate("intervention", _intervention),
        "retry": rate("retry", _retry),
        "regressions": rate("regressions", lambda r: None if r.get("regressions") is None
                            else r["regressions"] > 0),
        "verify_pass": rate("verify_pass"),
        "acceptance_pass": rate("acceptance_pass"),
        "finished": (sum(1 for r in rows if r.get("loop_status") == "done") / len(rows)) if rows else None,
        "escaped_defects": rate("escaped_defects", _escaped),
        "finding_acceptance": (fa / ft) if ft else None,
        "open_findings": mean("open_findings"),
        "cost_usd": mean("cost_usd"),
        "cost_per_success": cost_per_success,
        "tokens": mean("tokens_total"),
        "tokens_partial": sum(1 for r in rows if r.get("tokens_partial") is True),
        "wall_s": mean("wall_s"),
        "time_per_success": time_per_success,
        "missing": missing,
        "counts": denoms,
        "missing_by": missing_by,
    }


def _rows(labels=None) -> list:
    rows = []
    for line in (home() / "results.jsonl").read_text().splitlines() if (home() / "results.jsonl").exists() else []:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        p, s = r.get("tokens_parent"), r.get("tokens_subagents")
        has_tokens = p is not None or s is not None
        # Legacy records lack the partial marker; a one-sided count is still partial.
        r["tokens_partial"] = bool(r.get("tokens_partial")) or (has_tokens and (p is None or s is None))
        r["tokens_total"] = p + s if has_tokens and not r["tokens_partial"] else None
        if not labels or r.get("label") in labels:
            rows.append(r)
    return rows


def _fmt(key, v, counts=None):
    if v is None:
        return "n/a (unknown)"
    if key in ("verify_pass", "acceptance_pass", "finished", "finding_acceptance", "success", "first_pass",
               "intervention", "retry", "regressions", "escaped_defects"):
        text = f"{100 * v:.0f}%"
        if counts and key in counts:
            n, d = counts[key]
            text += f" ({n}/{d})"
        return text
    if key == "missing_by":
        return json.dumps(v, sort_keys=True)
    if key in ("cost_usd", "cost_per_success"):
        return f"${v:.2f}"
    if key == "tokens":
        return f"{v / 1e6:.1f}M"
    if key in ("wall_s", "time_per_success"):
        return f"{v / 60:.0f}m"
    return f"{v:.1f}" if isinstance(v, float) else str(v)


METRICS = ["runs", "errors", "success", "first_pass", "intervention", "retry", "regressions", "verify_pass",
           "acceptance_pass", "finished", "escaped_defects", "finding_acceptance", "open_findings",
           "cost_usd", "cost_per_success", "tokens", "tokens_partial", "wall_s", "time_per_success",
           "missing", "missing_by"]


def cmd_report(args) -> int:
    rows = _rows(set(args.label) if args.label else None)
    if not rows:
        print("no results yet")
        return 0
    labels = sorted({r["label"] for r in rows})
    print("| Label | " + " | ".join(METRICS) + " |")
    print("|---" * (len(METRICS) + 1) + "|")
    for label in labels:
        a = _agg([r for r in rows if r["label"] == label])
        print(f"| {label} | " + " | ".join(_fmt(k, a[k], a.get("counts")) for k in METRICS) + " |")
    return 0


def cmd_compare(args) -> int:
    rows = _rows({args.a, args.b})
    # Only compare cases both labels ran, so a bigger case set cannot fake an improvement.
    common = {r["case"] for r in rows if r["label"] == args.a} & {r["case"] for r in rows if r["label"] == args.b}
    if not common:
        sys.exit("no case was run under both labels")
    a = _agg([r for r in rows if r["label"] == args.a and r["case"] in common])
    b = _agg([r for r in rows if r["label"] == args.b and r["case"] in common])
    print(f"### {args.a} vs {args.b} on {len(common)} shared case(s)")
    print(f"| Metric | {args.a} | {args.b} |")
    print("|---|---|---|")
    for k in METRICS:
        print(f"| {k} | {_fmt(k, a[k], a.get('counts'))} | {_fmt(k, b[k], b.get('counts'))} |")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="eval.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("record")
    p.add_argument("--id", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--base", help="commit the loop started from (default: merge-base with the default branch)")
    p.add_argument("--acceptance", action="append", help="hidden check run after the loop; repeatable")
    p.add_argument("--notes")
    p.add_argument("--force", action="store_true")
    p.set_defaults(fn=cmd_record)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    p = sub.add_parser("run")
    p.add_argument("--case", action="append")
    p.add_argument("--all", action="store_true")
    p.add_argument("--label", help="what is being measured, e.g. v1.1.0 or 'reviewer-prompt-b' (default: VERSION)")
    p.add_argument("--t3", action="store_true")
    p.add_argument("--runner", help=f"command template (default from config.json): {DEFAULT_RUNNER}")
    p.add_argument("--budget-usd", type=float)
    p.add_argument("--keep", action="store_true", help="keep the worktree for inspection")
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("report")
    p.add_argument("--label", action="append")
    p.set_defaults(fn=cmd_report)
    p = sub.add_parser("compare")
    p.add_argument("a")
    p.add_argument("b")
    p.set_defaults(fn=cmd_compare)
    args = ap.parse_args()
    if args.cmd == "run" and not (args.all or args.case):
        ap.error("run needs --case ID or --all")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
