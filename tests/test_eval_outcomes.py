"""Offline tests for eval replay outcome accounting (bin/eval.py)."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
_spec = importlib.util.spec_from_file_location("agentic_eval", ROOT / "bin" / "eval.py")
ev = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ev)

_CLEAN = {
    "runner_exit": 0, "verify_pass": True, "acceptance_pass": True, "loop_status": "done",
    "open_findings": 0, "counters": {}, "limit_hits": 0, "verify_red_runs": 0, "cost_usd": 1.0,
    "wall_s": 60.0, "tokens_parent": 100, "tokens_subagents": 50, "findings_total": 2,
    "findings_accepted": 1, "human_intervention": False,
}


def row(case, label, **kw):
    r = dict(_CLEAN, case=case, label=label)
    r.update(kw)
    return r


def error_row(case, label, **kw):
    r = row(case, label, runner_exit=None, error="runner failed", verify_pass=None, acceptance_pass=None,
            loop_status=None, open_findings=0, counters=None, limit_hits=None, verify_red_runs=None,
            human_intervention=None, cost_usd=None, wall_s=2.0, tokens_parent=None, tokens_subagents=None, findings_total=0,
            findings_accepted=0)
    r.update(kw)
    return r


class EvalOutcomes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.home = self.tmp / "evals"
        self.home.mkdir()
        orig = ev.home
        ev.home = lambda: self.home
        self.addCleanup(setattr, ev, "home", orig)

    def write_rows(self, rows):
        (self.home / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))

    def agg(self, rows, labels=None):
        self.write_rows(rows)
        return ev._agg(ev._rows(set(labels) if labels else None))

    def test_end_to_end_success_denominator_all_attempts(self):
        rows = [
            row("c1", "v1"),
            error_row("c2", "v1"),
            row("c3", "v1", loop_status="blocked"),
            row("c4", "v1", acceptance_pass=False),
        ]
        a = self.agg(rows)
        self.assertEqual(a["runs"], 4)
        self.assertEqual(a["errors"], 1)
        self.assertAlmostEqual(a["success"], 0.25)
        self.assertEqual(a["counts"]["success"], (1, 4))
        self.assertAlmostEqual(a["escaped_defects"], 0.5)
        self.assertEqual(a["counts"]["escaped_defects"], (1, 2))
        self.assertAlmostEqual(a["intervention"], 0.0)
        self.assertEqual(a["counts"]["intervention"], (0, 3))
        self.assertAlmostEqual(a["first_pass"], 0.25)

    def test_timeout_missing_checks_and_blocked_are_failures(self):
        rows = [
            row("c1", "v1"),
            error_row("c2", "v1", error=None, wall_s=60.0, runner_exit=None),
            row("c3", "v1", acceptance_pass=None, loop_status="done"),
            row("c4", "v1", loop_status="blocked", open_findings=1, human_intervention=True, counters={"task_retries": {"task-2": 1}}),
            row("c5", "v1", verify_pass=None),
        ]
        a = self.agg(rows)
        self.assertEqual(a["counts"]["success"], (1, 5))
        self.assertEqual(a["errors"], 1)
        self.assertEqual(a["counts"]["intervention"], (1, 4))
        self.assertEqual(a["counts"]["escaped_defects"], (0, 2))
        self.assertEqual(a["missing_by"]["acceptance_pass"], 2)
        self.assertEqual(a["missing_by"]["verify_pass"], 2)
        self.assertEqual(a["missing_by"]["intervention"], 1)
        self.assertGreaterEqual(a["missing"], 2)

    def test_partial_telemetry_and_legacy_records(self):
        legacy = {"case": "c1", "label": "old", "runner_exit": 0, "verify_pass": True,
                  "acceptance_pass": True, "loop_status": "done", "open_findings": 0, "cost_usd": 2.0}
        rows = [legacy, row("c2", "old", tokens_parent=100, tokens_subagents=None, tokens_partial=True,
                            counters={}, limit_hits=0)]
        self.write_rows(rows)
        loaded = ev._rows()
        self.assertFalse(loaded[0]["tokens_partial"])
        self.assertTrue(loaded[1]["tokens_partial"])
        a = ev._agg(loaded)
        self.assertEqual(a["counts"]["success"], (2, 2))
        self.assertEqual(a["tokens_partial"], 1)
        self.assertEqual(a["missing_by"]["tokens_total"], 2)
        self.assertEqual(a["counts"]["intervention"], (0, 1))
        self.assertEqual(a["missing_by"]["intervention"], 1)
        self.assertEqual(a["missing_by"]["wall_s"], 1)
        self.assertEqual(a["missing_by"]["regressions"], 2)
        self.assertIsNotNone(a["cost_per_success"])
        self.assertIsNone(a["time_per_success"])
        # Measured cost per success sums observed cost including failures over successes.
        b = self.agg([row("c1", "m", cost_usd=2.0), row("c2", "m", cost_usd=1.0, loop_status="blocked")])
        self.assertAlmostEqual(b["cost_per_success"], 3.0)
        self.assertAlmostEqual(b["time_per_success"], 120.0)

    def test_partial_usage_and_automatic_retries(self):
        rows = [row("a", "v", tokens_parent=200, tokens_subagents=100),
                row("b", "v", tokens_parent=None, tokens_subagents=75, counters={"task_retries": {"a": 1}}),
                error_row("c", "v")]
        totals = self.agg(rows)
        self.assertEqual(totals["tokens"], 300)
        self.assertEqual(totals["tokens_partial"], 1)
        self.assertEqual(totals["counts"]["intervention"], (0, 2))
        self.assertEqual(totals["counts"]["retry"], (1, 2))
        self.assertEqual(totals["counts"]["first_pass"], (1, 3))
        self.assertIsNone(totals["cost_per_success"])
        self.assertIsNone(ev._usage([{"parent_in": 4}], "parent_in", "parent_out"))
        self.assertEqual(ev._usage([{"parent_in": 4, "parent_out": 0}], "parent_in", "parent_out"), 4)

    def test_t3_observations(self):
        ledger = self.tmp / ".llm/telemetry/t3/events.jsonl"
        ledger.parent.mkdir(parents=True)
        events = [dict(type="loop_init"), dict(type="status", status="awaiting_user"),
                  dict(type="verify", repair=True, regression=True)]
        ledger.write_text("".join(json.dumps(e) + "\n" for e in events))
        result = {}
        ev._observations(result, self.tmp, True, {"children": [{"inputTokens": 9}]})
        self.assertTrue(result["human_intervention"])
        self.assertEqual(result["regressions"], 1)
        self.assertTrue(result["tokens_partial"])
        self.assertIsNone(result["tokens_subagents"])
        ev._observations(result, self.tmp, False, {})
        self.assertIsNone(result["human_intervention"])

    def run_cli(self, fn):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                fn()
                code = 0
            except SystemExit as exc:
                code = exc.code if isinstance(exc.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def test_report_shows_denominators_and_unknown_evidence(self):
        rows = [row("c1", "v1"), error_row("c2", "v1"),
                {"case": "c3", "label": "v1", "runner_exit": 0, "verify_pass": True, "acceptance_pass": True,
                 "loop_status": "done", "open_findings": 0}]
        self.write_rows(rows)
        ns = type("NS", (), {"label": None})
        code, out, _ = self.run_cli(lambda: ev.cmd_report(ns()))
        self.assertEqual(code, 0)
        header = out.splitlines()[0]
        self.assertIn("success", header)
        self.assertIn("cost_per_success", header)
        self.assertIn("missing_by", header)
        self.assertIn("67% (2/3)", out)
        self.assertIn("33% (1/3)", out)  # first-pass: one intervention unknown so not first-pass
        self.assertIn("n/a (unknown)", out)
        self.assertIn("0% (0/1)", out)  # intervention: legacy unknown excluded from denominator

    def test_report_missing_by_json_and_partial_tokens_with_mixed_rows(self):
        rows = [row("c1", "mix"),
                error_row("c2", "mix"),
                row("c3", "mix", tokens_parent=40, tokens_subagents=None, tokens_partial=True),
                row("c4", "mix", tokens_parent=None, tokens_subagents=10)]
        self.write_rows(rows)
        ns = type("NS", (), {"label": None})
        code, out, _ = self.run_cli(lambda: ev.cmd_report(ns()))
        self.assertEqual(code, 0)
        metrics = {}
        for line in out.splitlines():
            if line.startswith("| mix |"):
                metrics = dict(zip(ev.METRICS, (c.strip() for c in line.strip("|").split("|")[1:])))
        self.assertEqual(metrics["tokens_partial"], "2")
        self.assertEqual(json.loads(metrics["missing_by"]), {
            "acceptance_pass": 1, "cost_usd": 1, "counters": 1, "escaped_defects": 1, "intervention": 1,
            "limit_hits": 1, "loop_status": 1, "regressions": 4, "runner_exit": 1,
            "tokens_total": 3, "verify_pass": 1})

    def test_compare_keeps_only_shared_cases(self):
        rows = [row("c1", "a"), row("c2", "a"),
                row("c1", "b", acceptance_pass=False, cost_usd=3.0),
                row("c3", "b", loop_status="blocked")]
        self.write_rows(rows)
        ns = type("NS", (), {"a": "a", "b": "b"})
        code, out, _ = self.run_cli(lambda: ev.cmd_compare(ns()))
        self.assertEqual(code, 0)
        self.assertIn("on 1 shared case(s)", out)
        metrics = {}
        for line in out.splitlines():
            if line.startswith("| "):
                key, a, b = (c.strip() for c in line.strip("|").split("|"))
                metrics[key] = (a, b)
        self.assertEqual(metrics["success"], ("100% (1/1)", "0% (0/1)"))
        self.assertEqual(metrics["cost_usd"], ("$1.00", "$3.00"))
        self.assertEqual(metrics["cost_per_success"], ("$1.00", "n/a (unknown)"))
        self.assertEqual(json.loads(metrics["missing_by"][0])["regressions"], 1)

    def test_missing_or_invalid_open_findings_is_unknown_not_success(self):
        rows = [
            row("c1", "v"),
            row("c2", "v", loop_status="done", open_findings=None),
            row("c3", "v", loop_status="done", open_findings="bad"),
            row("c4", "v", loop_status="done", open_findings=[{"status": "open"}, "bad"]),
        ]
        del rows[1]["open_findings"]
        a = self.agg(rows)
        self.assertEqual(a["counts"]["success"], (1, 4))
        self.assertEqual(a["missing_by"]["open_findings"], 1)
        self.assertGreaterEqual(a["missing"], 1)
        self.assertEqual(a["counts"]["first_pass"], (1, 4))
        for r in rows[1:]:
            self.assertFalse(ev._success(r))
        self.assertIsNone(rows[1].get("open_findings"))

    def test_run_continues_after_failed_case(self):
        cases = [{"id": "broken"}, {"id": "ok"}]
        args = SimpleNamespace(t3=False, runner="true", budget_usd=None, all=True, label="test", keep=False)
        with patch.object(ev, "load_cases", return_value=cases), patch.object(
                ev, "run_case", side_effect=[FileNotFoundError("private path"), row("ok", "test")]):
            self.assertEqual(self.run_cli(lambda: ev.cmd_run(args))[0], 0)
        data = (self.home / "results.jsonl").read_text()
        self.assertNotIn("private path", data)
        self.assertNotIn("Traceback", data)
        failed, success = map(json.loads, data.splitlines())
        self.assertEqual(failed["error"], "FileNotFoundError")
        self.assertIsInstance(failed["wall_s"], (int, float))
        self.assertTrue(ev._success(success))


class Origins(unittest.TestCase):
    def test_credential_bearing_origins_are_not_stored(self):
        self.assertEqual(ev.safe_origin("https://user:tok@example.com/org/repo.git?token=x"),
                         "https://example.com/org/repo.git")
        self.assertEqual(ev.safe_origin("ssh://git@host:2222/org/repo.git"),
                         "ssh://git@host:2222/org/repo.git")
        self.assertEqual(ev.safe_origin("ssh://git@host/org/repo.git?token=x"), "ssh://git@host/org/repo.git")
        self.assertEqual(ev.safe_origin("ssh://deploy@host:22/org/repo.git"), "ssh://host:22/org/repo.git")
        # Passwords and non-ssh userinfo are never kept.
        self.assertEqual(ev.safe_origin("ssh://git:secret@host/org/repo.git"), "ssh://host/org/repo.git")
        self.assertEqual(ev.safe_origin("https://git@host/org/repo.git"), "https://host/org/repo.git")
        self.assertEqual(ev.safe_origin("git@github.com:org/repo.git"), "git@github.com:org/repo.git")
        self.assertIsNone(ev.safe_origin(""))
        self.assertIsNone(ev.safe_origin("https://host:bad/repo"))
        self.assertIsNone(ev.safe_origin("user:" + "abc" + "@host:org/repo.git"))


class RunCaseOutcomes(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.home = self.tmp / "evals"
        self.home.mkdir()
        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.case_dir = self.tmp / "case"
        self.case_dir.mkdir()
        (self.case_dir / "plan.md").write_text("# Plan\n")
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@e", GIT_COMMITTER_NAME="t",
                   GIT_COMMITTER_EMAIL="t@e")
        self.env = env
        self.git("init", "-q")
        (self.repo / ".llm").mkdir()
        (self.repo / ".llm" / "verify.json").write_text(json.dumps({"steps": [{"name": "ok", "cmd": "true"}]}))
        self.git("add", ".llm/verify.json")
        self.git("commit", "-q", "-m", "base")
        self.base = subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, env=env, check=True,
                                   capture_output=True, text=True).stdout.strip()
        orig = ev.home
        ev.home = lambda: self.home
        self.addCleanup(setattr, ev, "home", orig)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def runner(self, body):
        script = self.tmp / "runner.sh"
        script.write_text("#!/bin/bash\nset -e\n" + body)
        script.chmod(0o755)
        return str(script)

    def call(self, runner, acceptance, timeout=30):
        case = {"id": "c1", "repo": str(self.repo), "base_ref": self.base, "plan_name": "plan.md",
                "acceptance": acceptance, "_dir": str(self.case_dir)}
        cfg = dict(ev.DEFAULT_CONFIG, runner=runner, timeout_s=timeout)
        return ev.run_case(case, "v1", cfg, False)

    def test_end_to_end_success(self):
        ok = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":[],"counters":{}}\' '
                         '> .llm/loop-state.json\necho \'{"total_cost_usd":1.5}\'\n')
        r = self.call(ok, ["true"])
        self.assertIsNone(r.get("error"))
        self.assertEqual(r["runner_exit"], 0)
        self.assertIs(r["verify_pass"], True)
        self.assertIs(r["acceptance_pass"], True)
        self.assertEqual(r["loop_status"], "done")
        self.assertEqual(r["open_findings"], 0)
        self.assertEqual(r["regressions"], None)  # no telemetry ledger events: unknown, not zero
        self.assertFalse(r["tokens_partial"])
        self.assertTrue(ev._success(r))
        (self.home / "results.jsonl").write_text(json.dumps(r) + "\n")
        a = ev._agg(ev._rows())
        self.assertEqual(a["counts"]["success"], (1, 1))

    def test_private_gate_is_validated_before_runner_and_bound_to_result(self):
        config = self.case_dir / "verify.json"
        source = self.repo / ".llm/verify.json"
        original = source.read_bytes()
        sentinel = self.tmp / "ran"
        config.write_text(json.dumps({"steps": [{"name": "lint", "cmd": "go generate ./..."}]}))
        result = self.call(self.runner(f'touch "{sentinel}"'), ["true"])
        self.assertFalse(sentinel.exists())
        self.assertIn("verification", result["error"])
        config.write_text(json.dumps({"steps": [{"name": "private", "cmd": "true"}]}))
        result = self.call(self.runner("grep -q private .llm/verify.json"), ["true"])
        self.assertEqual(result["runner_exit"], 0)
        self.assertTrue(result["verify_pass"])
        result = self.call(self.runner("echo '{}' > .llm/verify.json"), ["true"])
        self.assertIn("changed", result["error"])
        self.assertFalse(ev._success(result))
        self.assertEqual(source.read_bytes(), original)

    def test_missing_rules_are_detected_in_the_disposable_checkout(self):
        self.git("rm", ".llm/verify.json")
        (self.repo / "Makefile").write_text("test:\n\t@true\n")
        self.git("add", "Makefile")
        self.git("commit", "-qm", "detect make test")
        self.base = "HEAD"
        result = self.call(self.runner("grep -q 'make test' .llm/verify.json"), ["true"])
        self.assertEqual(result["runner_exit"], 0, result)
        self.assertIs(result["verify_pass"], True)
        self.assertFalse((self.repo / ".llm/verify.json").exists())

    def test_timeout_counts_as_failure(self):
        result = self.call(self.runner("exec sleep 5"), ["true"], timeout=1)
        self.assertIsNone(result["runner_exit"])
        self.assertGreaterEqual(result["wall_s"], 0.9)
        self.assertFalse(ev._success(result))

    def test_done_state_without_open_findings_evidence_is_not_success(self):
        missing = self.runner('mkdir -p .llm\nprintf \'{"status":"done","counters":{}}\' '
                              '> .llm/loop-state.json\necho \'{}\'\n')
        r = self.call(missing, ["true"])
        self.assertEqual(r["loop_status"], "done")
        self.assertIsNone(r["open_findings"])
        self.assertFalse(ev._success(r))
        self.assertEqual(ev._escaped(r), False)  # acceptance observed and passed
        invalid = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":"bad","counters":{}}\' '
                              '> .llm/loop-state.json\necho \'{}\'\n')
        r2 = self.call(invalid, ["true"])
        self.assertIsNone(r2["open_findings"])
        self.assertFalse(ev._success(r2))
        non_dict = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":[1],"counters":{}}\' '
                               '> .llm/loop-state.json\necho \'{}\'\n')
        r3 = self.call(non_dict, ["true"])
        self.assertIsNone(r3["open_findings"])
        self.assertFalse(ev._success(r3))
        self.assertEqual(r3["counters"], {})
        for entry in ({}, {"status": "unknown"}):
            state = json.dumps({"status": "done", "open_findings": [entry]})
            result = self.call(self.runner("mkdir -p .llm\necho '" + state + "' > .llm/loop-state.json\n"), ["true"])
            self.assertIsNone(result["open_findings"])
            self.assertFalse(ev._success(result))

    def test_runner_failure_records_elapsed_and_missing_checks(self):
        bad = self.runner("exit 3\n")
        r = self.call(bad, ["true"])
        self.assertEqual(r["runner_exit"], 3)
        self.assertIsNotNone(r["wall_s"])
        self.assertFalse(ev._success(r))
        self.assertEqual(r["open_findings"], None)  # no loop-state written: unknown
        self.assertIsNone(r["cost_usd"])
        # Loop state claims done but acceptance fails: escaped defect.
        done = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":[]}\' '
                           '> .llm/loop-state.json\necho \'{}\'\n')
        r2 = self.call(done, ["false"])
        self.assertEqual(r2["loop_status"], "done")
        self.assertIs(r2["acceptance_pass"], False)
        self.assertIs(ev._escaped(r2), True)
        self.assertIsNone(r2["counters"])  # state without counters is unknown, not zero retries
        self.assertIsNone(ev._retry(r2))
        self.assertFalse(ev._agg([r2])["first_pass"])

    def test_acceptance_timeout_is_unknown_not_escaped_defect(self):
        done = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":[],"counters":{}}\' '
                           '> .llm/loop-state.json\necho \'{}\'\n')
        failed = self.call(done, ["exit 1"])
        self.assertIs(failed["acceptance_pass"], False)
        self.assertIs(ev._escaped(failed), True)
        timed_out = self.call(done, ["exec sleep 5"], timeout=1)
        self.assertIsNone(timed_out["acceptance_pass"])
        self.assertIsNone(timed_out.get("error"))
        self.assertIs(ev._escaped(timed_out), None)
        self.assertFalse(ev._success(timed_out))
        # A real check failure alongside an unknown check is still an escaped defect.
        mixed = self.call(done, ["exit 1", "exec sleep 5"], timeout=1)
        self.assertIs(mixed["acceptance_pass"], False)
        self.assertIs(ev._escaped(mixed), True)
        # All runs stay in the success denominator; unknown escaped defects are excluded from theirs.
        (self.home / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in
                                                         (failed, timed_out, self.call(done, ["true"]))))
        a = ev._agg(ev._rows())
        self.assertEqual(a["counts"]["success"], (1, 3))
        self.assertEqual(a["counts"]["escaped_defects"], (1, 2))
        self.assertEqual(a["missing_by"]["escaped_defects"], 1)

    def test_acceptance_timeout_kills_descendants(self):
        done = self.runner('mkdir -p .llm\nprintf \'{"status":"done","open_findings":[],"counters":{}}\' '
                           '> .llm/loop-state.json\necho \'{}\'\n')
        marker = self.tmp / "child-marker"
        pidfile = self.tmp / "child.pid"
        cmd = f"(sleep 2; touch '{marker}') & echo $! > '{pidfile}'; wait"
        r = self.call(done, [cmd], timeout=1)
        self.assertIsNone(r["acceptance_pass"])
        pid = int(pidfile.read_text().strip())
        import time as _time
        _time.sleep(2.5)
        self.assertFalse(marker.exists())
        try:
            os.kill(pid, 0)
            alive = True
        except OSError:
            alive = False
        self.assertFalse(alive)

    def test_timeout_returns_promptly_when_detached_child_holds_pipes(self):
        import signal
        import time as _time
        script = self.tmp / "detach.py"
        pidfile = self.tmp / "detached.pid"
        # A direct child whose detached grandchild (own session) inherits stdout/stderr and outlives the group kill.
        script.write_text(
            "import subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'],\n"
            "    start_new_session=True, stdin=subprocess.DEVNULL)\n"
            "open(sys.argv[1], 'w').write(str(child.pid))\n"
            "time.sleep(20)\n")
        try:
            t0 = _time.monotonic()
            code, out, err, wall = ev._sh([sys.executable, str(script), str(pidfile)], self.tmp, timeout=0.5)
            elapsed = _time.monotonic() - t0
            self.assertIsNone(code)
            self.assertIn("timeout after 0.5s", err)
            self.assertLess(elapsed, 5.0, f"timeout blocked for {elapsed:.2f}s on inherited pipes")
            self.assertLess(wall, 5.0)
        finally:
            detached = None
            if pidfile.exists():
                try:
                    detached = int(pidfile.read_text().strip())
                except ValueError:
                    detached = None
            if detached is None:
                for _ in range(50):
                    if pidfile.exists():
                        try:
                            detached = int(pidfile.read_text().strip())
                        except ValueError:
                            detached = None
                        break
                    _time.sleep(0.05)
            if detached is not None:
                try:
                    os.kill(detached, signal.SIGKILL)
                except OSError:
                    pass

    def test_missing_counters_and_limit_hits_are_unknown(self):
        states = [{"status": "done", "open_findings": []},
                  {"status": "done", "open_findings": [], "counters": "bad"}]
        for state in states:
            r = self.call(self.runner("mkdir -p .llm\necho '" + json.dumps(state) +
                                      "' > .llm/loop-state.json\necho '{}'\n"), ["true"])
            self.assertEqual(r["loop_status"], "done")
            self.assertIsNone(r["counters"])
            self.assertEqual(r["limit_hits"], 0)  # telemetry summary still reports observed limit hits
            self.assertTrue(ev._success(r))
            self.assertIsNone(ev._retry(r))
        # Partial evidence: complete success but unknown retry telemetry is not first-pass.
        complete = row("c1", "v")
        partial = row("c2", "v", counters=None)
        partial_hits = row("c3", "v", limit_hits=None)
        (self.home / "results.jsonl").write_text("".join(json.dumps(r) + "\n"
                                                         for r in (complete, partial, partial_hits)))
        a = ev._agg(ev._rows())
        self.assertEqual(a["counts"]["success"], (3, 3))
        self.assertEqual(a["counts"]["first_pass"], (1, 3))
        self.assertEqual(a["counts"]["retry"], (0, 1))
        self.assertEqual(a["missing_by"]["counters"], 1)
        self.assertEqual(a["missing_by"]["limit_hits"], 1)
        self.assertEqual(a["missing"], 3)  # two partial rows plus regressions unknown on all three


if __name__ == "__main__":
    unittest.main()
