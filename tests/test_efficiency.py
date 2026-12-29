"""Offline acceptance of the parent workflow, telemetry and guardrails."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "hooks"))
import _watch


class Workflow(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "repository"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "CURSOR_", "GIT_"))}
        self.env.update(HOME=str(self.home), CLAUDE_LOOP_ANALYTICS_DIR=str(self.home / "metrics"))
        self.call("git", "init", "-q")
        self.llm = self.root / ".llm"
        self.state("init", "--session", "audit", "--goal", "Goal")
        self.cfg = self.llm / "verify.json"
        self.rules("true")

    def call(self, *args, good=True, payload=None):
        r = subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True,
                           input=json.dumps(payload) if payload else None)
        self.assertEqual(r.returncode == 0, good, (args, r.stdout, r.stderr))
        return r.stdout

    def state(self, *args, **kw):
        return self.call(sys.executable, ROOT / "bin/loop-state.py", *args, **kw)

    def gate(self, *args, **kw):
        return self.call(sys.executable, ROOT / "bin/verify-gate.py", *args, **kw)

    def rules(self, *commands):
        self.cfg.write_text(json.dumps({"steps": [{"name": "test" + str(i), "cmd": cmd}
                                                  for i, cmd in enumerate(commands)]}))

    def test_local_checks_select_changes_without_authorizing_acceptance(self):
        cfg = {"steps": [{"name": "all", "cmd": "echo full"}],
               "local_checks": [{"name": "py", "paths": ["src/*.py"], "cmd": "echo py"},
                                {"name": "js", "paths": ["*.js"], "cmd": "echo js"}]}
        self.cfg.write_text(json.dumps(cfg))
        (self.root / "src").mkdir()
        (self.root / "src/app.py").touch()
        self.call("git", "add", "src/app.py")
        def selected(*args):
            result = json.loads(self.gate("run", "--local", *args))
            self.assertTrue(result["partial"])
            return [s["name"] for s in result["steps"]]
        self.assertEqual(selected(), ["py"])
        self.gate("check", good=False)
        self.gate("run", "--local", "--tasks", "1", good=False)
        self.gate("run", "--local", "--only", "all", good=False)
        self.gate("run")
        last = self.llm / "verify/last.json"
        original = last.read_bytes()
        (self.root / "extra.js").touch()
        self.assertEqual(selected("--repair"), ["py", "js"])
        self.assertEqual(last.read_bytes(), original)
        self.gate("check", good=False)
        (self.root / "unknown").touch()
        self.assertEqual(selected(), ["all"])
        self.assertEqual(last.read_bytes(), original)
        self.assertEqual((self.llm / "verify/all.log").read_text().strip(), "full")
        self.assertTrue((self.llm / "verify/partial/all.log").exists())

    def test_local_preflight_covers_unselected_commands(self):
        for bad in ({"name": "unused", "paths": ["*.go"], "cmd": "go generate ./..."},
                    {"name": "bad", "paths": "src", "cmd": "true"}):
            self.cfg.write_text(json.dumps({"steps": [{"name": "x", "cmd": "true"}], "local_checks": [bad]}))
            for args in (["run"], ["run", "--local"], ["run", "--only", "x"], ["show"]):
                self.assertEqual(json.loads(self.gate(*args, good=False))["status"], "invalid")
            self.assertFalse((self.llm / "verify/x.log").exists())

    def test_quick_requires_tests_and_parent_approval_of_current_change(self):
        self.assertEqual(json.loads(self.state("show", "--json"))["entry"], "full")
        self.state("init", "--force", "--session", "fix", "--entry", "quick", "--goal", "Fix title")
        self.assertIn("Step 4 · Quick fix", self.state("show"))
        for step in ("0", "3", "4.5", "5", "9"):
            self.state("start", step, good=False)
        self.state("step", "4", "skipped", good=False)
        self.state("start", "4")
        self.rules("test -f title", "true")
        self.gate("run", good=False)
        self.state("finish", "4", "--note", "red", good=False)
        (self.root / "title").write_text("fixed")
        self.gate("run", "--only", "test0")
        self.state("step", "4", "done", "--note", "partial", good=False)
        self.gate("run", "--label", "4", "--tasks", "1")
        self.state("done", good=False)
        self.state("finish", "4", "--note", "correct title tested")
        path = self.llm / "verify/checkpoint.json"
        point = json.loads(path.read_text())
        self.assertEqual((point["entry"], point["plan"], point["next_step"]), ("quick", None, "4.5"))
        self.state("start", "4.5")
        self.state("await", "confirm scope")
        self.state("start", "4.5")
        self.state("step", "4.5", "done", good=False)
        self.state("done", good=False)
        self.gate("check", "--label", "4.5")
        self.state("finish", "4.5", "--note", "checked the title")
        self.assertIsNone(json.loads(path.read_text())["next_step"])
        self.assertIn("done (verified handoff)", self.state("show"))
        (self.root / "title").write_text("edited again")
        self.assertIn("Step 4.5", self.state("show"))
        self.state("done", good=False)
        self.gate("run")
        self.state("done", good=False)
        self.assertIn("Step 4.5", self.state("show"))
        self.state("start", "4.5")
        self.state("finish", "4.5", "--note", "rechecked the change")
        self.state("done")
        rec = json.loads((self.home / "metrics/loops.jsonl").read_text())
        self.assertEqual(rec["entry"], "quick")
        self.assertEqual(rec["efficiency"]["verified_tasks"], 1)

    def test_rule_changes_new_runs_and_in_flight_edits_invalidate_success(self):
        self.gate("run")
        self.rules("false")
        self.gate("check", good=False)
        self.cfg.unlink()
        self.gate("check", good=False)
        # Direct redirection in the gate is rejected by preflight before any step runs.
        self.rules("true", "echo changed > code")
        rejected = self.gate("run", good=False)
        self.assertIn("redirects output into a file", rejected)
        self.assertNotIn("changed during verification", rejected)
        # An opaque script that changes code during the run is caught by the fingerprint.
        mutate = self.root / "mutate.sh"
        mutate.write_text("#!/bin/sh\necho changed > code\n")
        mutate.chmod(0o755)
        self.rules("true", "./mutate.sh")
        self.assertIn("changed during verification", self.gate("run", good=False))
        self.gate("check", good=False)
        self.rules("true")
        self.gate("run")
        self.state("done")
        self.state("init", "--session", "next")
        self.gate("check", good=False)
        self.state("done", good=False)

    def test_read_only_review_has_base_lines_and_deletions(self):
        changed = self.root / "changed.txt"
        removed = self.root / "removed.txt"
        changed.write_text("old text\n")
        removed.write_text("deleted text\n")
        self.call("git", "add", "changed.txt", "removed.txt", ".llm/verify.json")
        self.call("git", "-c", "user.name=Test", "-c", "user.email=test@example.org",
                  "-c", "commit.gpgsign=false", "commit", "-qm", "base")
        self.rules("echo changed")
        (self.llm / "manifest.json").write_text("{}")
        (self.llm / "unrelated.log").write_text("private")
        changed.write_text("new text\n")
        removed.unlink()
        (self.root / "untracked.txt").write_text("read directly")
        self.gate("run")
        result = json.loads(self.state("index", "--base", "HEAD"))
        report = json.loads((self.root / result["index"]).read_text())
        patch = self.root / report["comparison"]["patch"]
        self.assertEqual(patch.parent, self.llm / "verify")
        self.assertEqual(patch.stat().st_mode & 0o077, 0)
        diff = patch.read_text()
        self.assertIn(".llm/verify.json", diff)
        self.assertEqual(report["files"][".llm/manifest.json"], "A")
        self.assertEqual({p for p in report["files"] if p.startswith(".llm/")},
                         {".llm/verify.json", ".llm/manifest.json"})
        self.assertIn("-old text", diff)
        self.assertIn("+new text", diff)
        self.assertIn("-deleted text", diff)
        self.assertNotIn("read directly", diff)
        self.assertEqual(report["files"]["untracked.txt"], "A")

    def test_decision_checkpoint_index_and_repair_metrics(self):
        plan = self.root / "docs/plans/tasks.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("### Task 1: change\nFiles: app.py\n- [x] done\n### Task 2: next\n- [ ] test\n")
        self.state("set", "--plan", "docs/plans/tasks.md")
        self.state("start", "3")
        self.state("finish", "3", "--note", "not approved", good=False)
        self.state("gate", "plan-review", "pass")
        self.state("finish", "3", "--note", "reviewed tradeoffs")
        self.state("start", "4")
        (self.root / "app.py").write_text("a = 1")
        (self.root / "test_app.py").touch()
        self.gate("run", "--tasks", "1")
        self.state("finish", "4", "--note", "first batch complete")
        self.state("start", "4.5")
        self.state("finish", "4.5", "--note", "accepted")
        point = json.loads((self.llm / "verify/checkpoint.json").read_text())
        self.assertEqual(point["goal"], "Goal")
        self.assertEqual(point["next_step"], "5")
        self.assertEqual(point["decisions"]["3"], "reviewed tradeoffs")
        self.assertEqual(len(point["pending_tasks"]), 1)
        self.assertIn("accepted", (self.root / "docs/agentic/audit/progress.md").read_text())
        self.state("start", "5")
        self.state("start", "5")
        first = json.loads(self.state("index", "--base", "HEAD"))
        self.assertEqual(len(first["suggested_step_5"]), 5)
        index = json.loads((self.root / first["index"]).read_text())
        self.assertEqual(index["plan_tasks"]["1"], ["app.py"])
        self.assertIn("test_app.py", index["related_test_candidates"])
        (self.root / "app.py").write_text("a = 2")
        self.state("index", "--base", "HEAD", good=False)
        self.gate("run", "--repair")
        again = json.loads(self.state("index", "--base", "HEAD", "--impact", "logic"))
        self.assertEqual(again["suggested_step_5"], ["testing", "quality"])
        self.assertEqual(json.loads((self.root / first["index"]).read_text())["since_previous"], ["app.py"])
        self.state("finish", "5", "--note", " ", good=False)
        self.state("finish", "5", "--note", "logic and tests inspected")
        self.state("done")
        rec = json.loads((self.home / "metrics/loops.jsonl").read_text())
        self.assertEqual(rec["efficiency"]["verified_tasks"], 1)
        self.assertEqual(rec["efficiency"]["comparable_repairs"], 1)
        self.assertIsNone(rec["efficiency"]["tokens_per_verified_task"])
        self.assertNotIn("app.py", str(rec))

    def test_confirmed_findings_are_deduplicated(self):
        t = [sys.executable, ROOT / "hooks/telemetry-report.py", "findings",
             "--step", "5", "--reviewer", "testing", "--total", "2", "--accepted", "1"]
        self.call(*t, "--rejected", "0", good=False)
        self.call(*t, "--severe-accepted", "2", good=False)
        self.call(*t, "--ids", "F1,F2", good=False)
        for i in ("1", "2"):
            self.call(*t, "--iteration", i, "--ids", "F1")
        self.state("block", "need input")
        self.state("done", good=False)
        rec = json.loads((self.home / "metrics/loops.jsonl").read_text())
        self.assertEqual(rec["review_yield"]["testing"]["unique_accepted"], 1)

    def test_no_session_escape(self):
        self.state("set", "--session", "../../other", good=False)
        self.state("start", "1")
        (self.root / "docs").symlink_to(self.home)
        self.state("finish", "1", "--note", "summary", good=False)
        self.assertFalse((self.home / "agentic/audit").exists())

    def test_progress_sequences_and_limits(self):
        for period in range(1, 6):
            state = {}
            for i in range(5 * period):
                alerts = _watch.observe(state, str(i % period), "result")
                if i + 1 == 3 * period:
                    self.assertIn("repeat", alerts)
            self.assertIn("stop", alerts)
            self.assertEqual(state["deny"], "0")
            _watch.observe(state, "edit", "done", True)
            self.assertNotIn("deny", state)
        state = {}
        for i in range(1, 201):
            alerts = _watch.observe(state, "check", str(i))
            self.assertNotIn("repeat", alerts)
            if i in (30, 100, 200):
                self.assertIn({30: "checkpoint", 100: "reassess", 200: "budget"}[i], alerts)

    def test_claude_hook_scoped_denial_and_no_raw_content(self):
        self.call("bash", ROOT / "claude/install.sh", "--company", "wb")
        skill = self.home / ".claude/skills/agentic-loop"
        self.assertIn("references/quick.md", (skill / "SKILL.md").read_text())
        self.assertIn("MODE: quick", (skill / "references/quick.md").read_text())
        script = self.home / ".claude/agentic-loop/hooks/telemetry-collect.sh"
        self.state("start", "4")
        body = dict(cwd=str(self.root), session_id="session", agent_id="worker",
                    tool_name="Bash", tool_input={"command": "secret-value"}, tool_response="private-data",
                    hook_event_name="PostToolUse")
        for i in range(5):
            result = self.call(script, payload=body)
            if i == 2:
                self.assertIn("Change approach", result)
        body["hook_event_name"] = "PreToolUse"
        self.assertIn("deny", self.call(script, payload=body))
        self.assertEqual(self.call(script, payload=dict(body, agent_id="other")), "")
        self.assertEqual(self.call(script, payload=dict(body, tool_input={"command": "new"})), "")
        for path in (self.llm / "telemetry").glob("*.json*"):
            self.assertNotIn("private-data", path.read_text())
            self.assertNotIn("secret-value", path.read_text())
        for role, model, effort in (("quality", "coder-medium", "high"), ("fixer", "coder-mini", "medium"),
                                    ("implementer", "coder-mini", "medium")):
            text = (self.home / (".claude/agents/agentic-loop-" + role + ".md")).read_text()
            self.assertIn("model: " + model, text)
            self.assertIn("effort: " + effort, text)

    def test_preserve_sibling_hooks_on_uninstall(self):
        config = self.home / ".claude/settings.json"
        config.parent.mkdir()
        other = {"type": "command", "command": "bash other/telemetry-collect.sh"}
        config.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [other]}]}}))
        self.call("bash", ROOT / "claude/install.sh")
        data = json.loads(config.read_text())
        data["hooks"]["Stop"][-1]["hooks"].append(dict(other, command="unrelated"))
        config.write_text(json.dumps(data))
        self.call("bash", ROOT / "claude/install.sh", "--uninstall")
        self.assertEqual(json.loads(config.read_text())["hooks"]["Stop"],
                         [{"hooks": [other]}, {"hooks": [dict(other, command="unrelated")]}])
