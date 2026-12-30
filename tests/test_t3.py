"""Network-free macOS setup, dispatch and gate tests with isolated homes."""
from __future__ import annotations

import base64
import io
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
T3_BIN = BIN.parent / "t3code/bin"
sys.path[:0] = [str(T3_BIN), str(BIN)]
import t3_providers as providers
import t3_routing as routes
import t3_setup as setup
import t3_dispatch as dispatch

module = importlib.util.spec_from_file_location("installer", T3_BIN / "t3-install.py")
installer = importlib.util.module_from_spec(module)
module.loader.exec_module(installer)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def catalogs(spec):
    fixtures = {}
    for t in spec["targets"].values():
        name = t["instance"]
        data = fixtures.setdefault(name, dict(driver=t["driver"], instanceId=name, enabled=True,
                                               status="ready", auth={"status": "authenticated"}, models=[]))
        descriptors = []
        for k, v in t["options"].items():
            desc = {"id": k, "options": [{"id": v}]}
            if k == "reasoning":
                desc.update(id="thinkingLevel", role="reasoning")
            descriptors.append(desc)
        data["models"].append(dict(slug=t["model"], capabilities={"optionDescriptors": descriptors}))
    return fixtures


class Home(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="t3 test ")
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve()
        env = patch.dict(os.environ, {"HOME": str(self.home), "T3CODE_HOME": str(self.home / "desktop"),
                                      "CODEX_HOME": str(self.home / "custom home")})
        env.start()
        self.addCleanup(env.stop)
        for k in ("CLAUDE_HOME", "CLAUDE_LOOP_TELEMETRY_DIR", "CLAUDE_LOOP_ANALYTICS_DIR"):
            os.environ.pop(k, None)
        self.config = routes.t3_home() / "userdata/settings.json"
        self.initial = {"providerInstances": {"existing": {"driver": "other"}}, "other": 12}
        write(self.config, self.initial)
        self.skills = self.home / "custom home/skills"
        self.base = routes.runtime_home()
        self.base.mkdir(parents=True)
        self.project = self.home / "project"
        self.project.mkdir()
        self.spec = routes.profile("default")
        for name, data in catalogs(self.spec).items():
            write(routes.t3_home() / "caches" / (name + ".json"), data)

    def install(self):
        with patch.object(providers, "check_gateway", side_effect=AssertionError), \
                patch.object(setup, "ensure_token", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError):
            return installer.install(installer.read_install(), self.spec)

    def command(self, tool, *args, success=True):
        runtime = self.base / "current"
        path = runtime / ("hooks" if tool == "telemetry-report" else "bin") / (tool + ".py")
        p = subprocess.run([sys.executable, str(path), *args], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, success, (p.stdout, p.stderr))
        return p.stdout

    def state(self, *args, **kwargs):
        return self.command("loop-state", *args, **kwargs)

    def init(self, *args):
        self.install()
        parent = self.spec["targets"]["parent"]
        self.parent = ["--provider", parent["instance"], "--model", parent["model"]]
        self.state("init", "--session", "fixture", "--t3", *self.parent, *args)

    def test_quick_installed_entry_resumes_without_plan_or_review_rounds(self):
        self.init("--entry", "quick", "--goal", "Local fix")
        skill = self.skills / "agentic-loop-t3"
        self.assertIn("references/quick.md", (skill / "SKILL.md").read_text())
        self.assertIn("MODE: quick", (skill / "references/quick.md").read_text())
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "test -f ok"}]})
        self.state("start", "4")
        job = json.loads(self.state("t3-dispatch", "fix", "implementer"))
        self.assertIn("MODE: quick", Path(job["brief"]).read_text())
        (self.project / "ok").touch()
        self.state("t3-record", "fix", "done", "--task-id", "test-task")
        self.command("verify-gate", "run", "--label", "4", "--tasks", "1")
        self.state("step", "4", "done", success=False)
        self.assertIn("agents 1", self.state("step", "4", "done", "--note", "fix tested"))
        self.state("t3-resume", *self.parent)
        self.state("start", "4.5")
        self.state("start", "5", success=False)
        self.command("verify-gate", "check", "--label", "4.5")
        self.state("finish", "4.5", "--note", "scope and tests checked")
        recap = self.state("done")
        self.assertIn("Step 4 · Quick fix & tests", recap)
        self.assertIn("Step 4.5 · Parent verification", recap)
        self.assertNotIn("Step 5", recap)

    def test_standard_offline_idempotent_and_owned_removal(self):
        report = self.install()
        first = self.config.read_bytes()
        self.assertEqual(report, self.install())
        self.assertEqual(first, self.config.read_bytes())
        self.assertEqual(len(report["installed"]), 6)
        self.assertEqual(len(list((self.base / "current/briefs").glob("*.md"))), 12)
        for name in report["installed"]:
            f = self.skills / name / "SKILL.md"
            self.assertIn("name: " + name, f.read_text())
            self.assertIn("visible assistant message", f.read_text())
            contract = (f.parent / "references/dispatch.md").read_text()
            self.assertIn("report --step N", contract)
            self.assertIn("recap", contract)
            self.assertIn("installer selects the profile", contract)
            self.assertNotIn("--company", f.read_text() + contract)
            for rel in re.findall(r"\]\((.*?)\)", f.read_text()):
                self.assertTrue((f.parent / rel).is_file(), rel)
            for md in f.parent.rglob("*.md"):
                self.assertNotIn("~/.claude", md.read_text())
        installer.uninstall(installer.read_install(), "default")
        self.assertEqual(json.loads(self.config.read_text()), self.initial)
        self.assertFalse(list(self.skills.iterdir()))
        self.assertFalse((self.home / ".claude").exists())

    def test_profile_coexistence_preserves_adopted_wb(self):
        current = json.loads(self.config.read_text())
        current["providerInstances"]["wb"] = setup.wb_instance(routes.profile("wb"), "existing", "file")
        write(self.config, current)
        with patch.object(setup, "ensure_token"):
            installer.publish(installer.read_install(), routes.profile("wb"))
        self.install()
        self.assertEqual(routes.selected_profile(), "default")
        installer.uninstall(installer.read_install(), "default")
        with self.assertRaisesRegex(ValueError, "no active"):
            routes.selected_profile()
        self.assertTrue((self.skills / "agentic-loop-t3/SKILL.md").exists())
        installer.uninstall(installer.read_install(), "wb")
        self.assertEqual(json.loads(self.config.read_text()), current)

    def test_edited_provider_preserved(self):
        self.install()
        d = json.loads(self.config.read_text())
        d["providerInstances"]["opencode"]["displayName"] = "custom"
        write(self.config, d)
        with self.assertRaises(ValueError):
            installer.uninstall(installer.read_install(), "default")
        self.assertEqual(json.loads(self.config.read_text()), d)

    def test_collision_and_rollback(self):
        conflict = self.skills / "agentic-loop-t3"
        conflict.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.install()
        conflict.rmdir()
        real = installer.atomic

        def fail(path, *args):
            if path == self.config:
                raise OSError("test interruption")
            real(path, *args)

        with patch.object(installer, "atomic", fail), self.assertRaises(OSError):
            self.install()
        self.assertEqual(json.loads(self.config.read_text()), self.initial)
        self.assertFalse((self.base / "current").exists())
        self.assertFalse(list(self.skills.iterdir()))

    def test_missing_catalog_leaves_skills_installed(self):
        (routes.t3_home() / "caches/opencode.json").unlink()
        with self.assertRaisesRegex(ValueError, "refresh provider"):
            self.install()
        self.assertTrue((self.skills / "agentic-loop-t3/SKILL.md").exists())

    def test_catalog_validation(self):
        self.assertEqual(self.spec["targets"]["support"]["model"], "openrouter/meta/muse-ember-1.1")
        wb = routes.profile("wb")
        self.assertEqual(wb["agents"], self.spec["agents"])
        self.assertEqual(wb["targets"]["parent"], self.spec["targets"]["parent"])
        self.assertEqual(len(wb["roles"]), 6)
        self.assertEqual(len(wb["agents"]), 12)
        self.assertEqual(providers.preflight(self.spec)["review"]["options"], {"thinkingLevel": "high"})
        target = wb["targets"]["core"]
        data = catalogs(wb)["wb"]
        self.assertEqual(routes.bind(target, data)["options"]["effort"], "high")
        with self.assertRaises(ValueError):
            routes.bind(dict(target, options={"effort": "medium"}), data)
        data["models"].append(data["models"][0])
        with self.assertRaises(ValueError):
            routes.bind(target, data)
        bad = {"providerInstanceId": "wb", "driverKind": target["driver"],
               "canRunChildTask": True, "canRunCrossProviderChildTask": False}
        with self.assertRaises(ValueError):
            routes.bind(target, bad)

    def test_capability_snapshot_and_parent_effort(self):
        self.install()
        t = self.spec["targets"]["parent"]
        snapshot = dict(inheritedModel=t["model"], inheritedProviderInstanceId=t["instance"],
                        inheritedOptions=[{"id": k, "value": v} for k, v in t["options"].items()],
                        providers=[])
        for name, entry in catalogs(self.spec).items():
            models = []
            for m in entry["models"]:
                options = [dict(id=d["id"], values=[v["id"] for v in d["options"]])
                           for d in m["capabilities"]["optionDescriptors"]]
                models.append(dict(id=m["slug"], options=options))
            snapshot["providers"].append(dict(providerInstanceId=name, driverKind=entry["driver"],
                                               canRunChildTask=True, canRunCrossProviderChildTask=True,
                                               models=models))
        file = self.home / "capabilities.json"
        args = ["--provider", t["instance"], "--model", t["model"], "--snapshot", str(file)]
        write(file, snapshot)
        self.state("init", "--session", "live", "--t3", *args)
        snapshot["providers"][-1]["canRunCrossProviderChildTask"] = False
        write(file, snapshot)
        self.state("t3-resume", *args, success=False)
        snapshot["providers"][-1]["canRunCrossProviderChildTask"] = True
        snapshot["inheritedOptions"] = []
        write(file, snapshot)
        self.state("t3-resume", *args, success=False)

    def test_sync_prevents_destructive_import_from_older_client(self):
        root = self.home / "source"
        (root / "t3code/bin").mkdir(parents=True)
        (root / "t3code/bin/t3_routing.py").touch()
        (root / "claude").mkdir()
        src = BIN.parent / "claude/sync-from-local.sh"
        shutil.copy(src, root / "claude")
        old = self.home / ".claude/skills/agentic-loop/references"
        old.mkdir(parents=True)
        (old / "model-routing.md").write_text("## Role map\n")
        cmd = subprocess.run(["bash", str(root / "claude" / src.name)], cwd=root, text=True, capture_output=True)
        self.assertNotEqual(cmd.returncode, 0)
        self.assertIn("would overwrite T3 routing", cmd.stderr)
        self.assertFalse((root / "skills").exists())

    def test_gateway_expired_or_wrong_endpoint(self):
        if sys.version_info < (3, 11):
            with self.assertRaisesRegex(ValueError, "3.11"):
                providers.check_gateway()
            return
        cfg = providers.codex_home() / "config.toml"
        cfg.parent.mkdir(parents=True)
        for exp, url, msg in [(0, providers.GATEWAY, "renew"), (4102444800, "https://invalid.test", "route")]:
            payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode()
            cfg.write_text('model_provider="agc_guardrail"\n[model_providers.agc_guardrail]\n'
                           'wire_api="responses"\nbase_url="' + url + '/chatgpt/backend-api/codex"\n'
                           'http_headers={x-guardrails-zone="kz",x-keycloak-token="a.' + payload + '.b"}\n')
            with patch("subprocess.run", side_effect=AssertionError), self.assertRaisesRegex(ValueError, msg):
                providers.check_gateway()

    def test_wb_no_fallback(self):
        with patch.object(providers, "check_gateway", side_effect=ValueError("blocked")), \
                patch.object(providers, "proxy_source", side_effect=AssertionError), \
                patch.object(providers, "output", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "blocked"):
            providers.smoke(routes.profile("wb"))

    def test_batch_reserves_each_implementer_once(self):
        self.init()
        plan = self.project / "tasks.md"
        plan.write_text("".join(f"### Task {i}: edit\n**Files:**\n- Modify: `{i}.py`\n"
                                "Depends on: none\n- [ ] test\n" for i in (1, 2, 3, 4)))
        self.state("set", "--plan", "tasks.md")
        self.state("start", "4")
        preview = json.loads(self.state("t3-batch", "--preview"))
        self.assertEqual([t["number"] for t in preview["jobs"]], [1, 2, 3])
        self.assertFalse(json.loads(self.state("show", "--json"))["t3"]["jobs"])
        self.state("t3-batch", success=False)
        self.state("bump", "task_loop_iterations", "--scope", "4")
        batch = json.loads(self.state("t3-batch"))["jobs"]
        self.assertEqual([job["number"] for job in batch], [1, 2, 3])
        self.assertEqual(len({job["job"] for job in batch}), 3)
        for job in batch:
            self.assertEqual(job["launch"]["role"], "implementation")
            self.assertEqual(job["launch"]["runtimeMode"], "auto")
            self.assertEqual(job["access"], "scoped-write")
        self.state("t3-batch", success=False)
        saved = json.loads(self.state("show", "--json"))["t3"]["jobs"]
        self.assertEqual(set(saved), {j["job"] for j in batch})
        for job in batch:
            self.state("t3-record", job["job"], "done", "--task-id", job["job"])
        self.state("t3-batch", success=False)
        self.state("bump", "task_loop_iterations", "--scope", "4")
        self.state("t3-batch", success=False)
        plan.write_text(plan.read_text().replace("[ ]", "[x]", 3))
        self.state("t3-batch", success=False)
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        self.command("verify-gate", "run", "--label", "4", "--tasks", "1,2,3")
        self.assertEqual([j["number"] for j in json.loads(self.state("t3-batch"))["jobs"]], [4])
        guide = self.skills / "agentic-loop-t3-plan-exec/SKILL.md"
        self.assertIn("t3-batch", guide.read_text())
        template = self.skills / "agentic-loop-t3-plan-make/references/plan-template.md"
        self.assertIn("Depends on:", template.read_text())
        self.assertNotIn("Ungrouped tasks always run alone", template.read_text())

    def test_usage_metadata_on_resume_and_findings(self):
        self.init()
        with patch.dict(os.environ, T3CODE_THREAD_ID="fixture-parent"):
            self.state("start", "4")
            self.state("t3-dispatch", "local", "implementer")
            self.state("t3-record", "local", "running", "--task-id", "id", "--child-thread-id", "child")
            self.state("t3-record", "local", "done", "--child-thread-id", "different", success=False)
            self.state("t3-record", "local", "done", "--input-tokens", "0", "--output-tokens", "9")
            self.state("t3-resume", *self.parent)
            self.command("telemetry-report", "findings", "--step", "4", "--reviewer", "quality",
                         "--total", "0", "--accepted", "0", "--rejected", "0")
        events = [json.loads(line) for line in
                  (self.project / ".llm/telemetry/t3/events.jsonl").read_text().splitlines()]
        self.assertTrue(all(e["run_id"] == events[0]["run_id"] and e["session"] == "fixture"
                            for e in events))
        self.assertTrue(all(e["attempt"] == 1 and e["step"] == "4" for e in events[1:]))
        self.assertEqual([e["thread"] for e in events if e["type"] == "resume"], ["fixture-parent"])
        report = json.loads(self.command("telemetry-report", "summary", "--json"))
        self.assertEqual(report["coverage"]["children_known"], 1)
        self.assertEqual(report["children"][0]["childThreadId"], "child")

    def test_real_checkpoint_gate_and_resume(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.command("telemetry-report", "mark", "Step 4 implementation")
        job = json.loads(self.state("t3-dispatch", "4-task1", "implementer"))
        self.assertEqual(job["target"]["providerInstanceId"], "opencode")
        self.state("t3-record", "4-task1", "running", "--task-id", "mcp:launch:job%3A1-" + "a"*160)
        self.state("t3-dispatch", "4-task1", "implementer", success=False)
        self.state("t3-record", "4-task1", "done", "--provider", "opencode")
        self.state("t3-record", "4-task1", "done", success=False)
        self.state("t3-resume", *self.parent, "--company", "wb", success=False)
        result = json.loads(self.state("t3-resume", *self.parent))
        self.assertEqual(result["jobs"]["4-task1"]["status"], "done")
        events = json.loads(self.command("telemetry-report", "summary", "--json"))
        self.assertEqual(len(events["children"]), 1)
        self.assertIsNone(events["children"][0]["inputTokens"])
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "test -f ok"}]})
        self.command("verify-gate", "run", success=False)
        self.state("step", "7", "in_progress", success=False)
        self.state("t3-dispatch", "review", "external-review", success=False)
        (self.project / "ok").touch()
        self.command("verify-gate", "run")
        self.state("step", "7", "in_progress")
        review = json.loads(self.state("t3-dispatch", "review", "external-review"))
        self.assertEqual(review["access"], "read-only")
        (self.project / "ok").write_text("changed")
        self.state("t3-dispatch", "stale", "external-review", success=False)
        self.state("t3-record", "review", "done", "--task-id", "review-id", "--provider", "other", success=False)
        self.assertEqual(json.loads(self.state("show", "--json"))["status"], "blocked")

        self.state("start", "7", success=False)
        self.state("done", success=False)
        self.state("t3-reconcile", "review", "--discard", "--reason", "discarded", success=False)
        self.state("t3-reconcile", "review", "--discard", "--reason", "discarded", *self.parent)
        self.state("start", "7", success=False)  # reconciliation does not refresh a stale gate
        self.command("verify-gate", "run")
        self.state("start", "7")

    def test_parent_resolves_failed_job_and_budget(self):
        self.init()
        self.state("start", "4")
        self.state("t3-dispatch", "first", "implementer")
        self.state("t3-record", "first", "done", "--task-id", "1", "--tools", "200", success=False)
        self.state("t3-record", "first", "partial", "--task-id", "1", "--tools", "200")
        self.state("t3-dispatch", "second", "implementer")
        self.state("t3-record", "second", "failed")
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        self.command("verify-gate", "run")
        self.state("done", success=False)
        self.state("finish", "4", "--note", "unchecked", success=False)
        self.state("t3-reconcile", "first", "--replacement", "second", "--reason", "fails", success=False)
        self.state("t3-dispatch", "third", "implementer")
        self.state("t3-record", "third", "done", "--task-id", "3", "--tools", "12", "--first-edit", "5")
        self.state("t3-reconcile", "first", "--replacement", "third", "--reason", "validated")
        self.state("done", success=False)
        self.state("t3-reconcile", "second", "--discard", "--reason", "duplicate attempt")
        self.state("finish", "4", "--note", "validated replacement")
        self.state("done")
        self.assertTrue((self.project / ".llm/telemetry/t3/events.jsonl").is_file())
        self.assertFalse((self.project / ".llm/telemetry/events.jsonl").exists())

    def test_claude_cannot_overwrite_t3_run(self):
        self.init()
        for script, args in (("loop-state", ["step", "4", "in_progress"]),
                             ("loop-state", ["init", "--session", "new", "--force"]),
                             ("verify-gate", ["init"])):
            proc = subprocess.run([sys.executable, str(BIN / (script + ".py")), *args],
                                  cwd=self.project, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertIn(b"original client", proc.stderr)

    def test_cancelled_job_and_drift(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.state("t3-dispatch", "first", "implementer")
        self.state("t3-record", "first", "cancelled")
        self.state("t3-dispatch", "first", "implementer", success=False)
        (routes.t3_home() / "caches/opencode.json").unlink()
        self.state("t3-resume", *self.parent, success=False)

    def test_chat_telemetry_across_pause_legacy_finish_and_handoff(self):
        self.init()
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        self.state("start", "4")
        self.state("t3-dispatch", "job", "implementer")
        self.assertIn("1 pending", self.command("telemetry-report", "report"))
        self.state("t3-record", "job", "done", "--task-id", "abc",
                   "--input-tokens", "120", "--output-tokens", "30")
        self.state("step", "4", "done", success=False)
        self.command("verify-gate", "run", "--label", "4")
        self.state("done", success=False)
        before = self.state("show", "--json")
        active = self.command("telemetry-report", "report", "--step", "4")
        self.assertIn("in_progress", active)
        self.assertIn("child tokens 150", active)
        self.assertEqual(self.state("show", "--json"), before)
        self.state("await", "continue?")
        self.assertIn("awaiting_user", self.command("telemetry-report", "report"))
        self.state("start", "4")
        output = self.state("step", "4", "done", "--note", "accepted batch")
        self.assertIn("in chat now", output)
        line = output.splitlines()[-1]
        self.assertIn("child tokens 150", line)
        self.assertIn("verify pass", line)
        session = self.project / "docs/agentic/fixture"
        for name in ("telemetry.md", "progress.md"):
            self.assertIn(line, (session / name).read_text())
        checkpoint = json.loads((self.project / ".llm/verify/checkpoint.json").read_text())
        self.assertEqual(checkpoint["decisions"]["4"], "accepted batch")
        self.state("start", "4.5")
        self.assertEqual(self.command("telemetry-report", "report", "--step", "4").strip(), line)
        self.command("telemetry-report", "report", "--step", "7", success=False)
        gate = self.state("finish", "4.5", "--note", "verified").splitlines()[-1]
        self.assertIn("Step 4.5", gate)
        self.assertNotIn("child tokens", gate)
        self.assertIn(line + "\n" + gate, self.state("done"))

    def test_review_telemetry_counts_and_unknown_usage(self):
        self.init()
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        self.command("verify-gate", "run")
        self.state("start", "8")
        self.state("t3-dispatch", "review", "quality")
        self.state("t3-record", "review", "done", "--task-id", "abc", "--input-tokens", "120")
        self.command("telemetry-report", "findings", "--step", "8", "--reviewer", "quality",
                     "--total", "3", "--accepted", "1", "--rejected", "2")
        (self.project / "changed").touch()
        self.state("step", "8", "done", success=False)
        self.assertIn("verify stale", self.command("telemetry-report", "report"))
        self.command("verify-gate", "run")
        line = self.state("finish", "8", "--note", "verified fix")
        self.assertIn("child tokens n/a", line)
        self.assertIn("1 accepted / 2 rejected", line)

    def test_handoff_checks_pending_and_stale(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.state("t3-dispatch", "job", "implementer")
        write(self.project / ".llm/verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        self.command("verify-gate", "run")
        self.state("done", success=False)
        self.state("t3-record", "job", "done", "--task-id", "fixture")
        self.state("step", "4", "done")
        self.state("t3-dispatch", "second", "implementer", success=False)
        (self.project / "changed").touch()
        self.state("done", success=False)
        self.command("verify-gate", "run")
        self.state("done")

    def test_standard_missing_sign_in_and_smoke_are_offline(self):
        self.install()
        with patch("subprocess.run", side_effect=AssertionError), \
                patch("socket.socket.connect", side_effect=AssertionError):
            with self.assertRaisesRegex(ValueError, "T3 session"):
                installer.diagnose(installer.read_install(), self.spec, True)
            missing = catalogs(self.spec)["antigravity"]
            missing["auth"]["status"] = "unauthenticated"
            write(routes.t3_home() / "caches/antigravity.json", missing)
            with self.assertRaisesRegex(ValueError, "plan-reviewer, reviewer: authenticate"):
                installer.diagnose(installer.read_install(), self.spec, False)

    def test_eval_timeout_retains_project_and_honors_wb(self):
        spec = importlib.util.spec_from_file_location("eval_runner", BIN / "eval.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        (self.project / "plan.md").write_text("Fixture")
        write(self.project / "verify.json", {"steps": [{"name": "test", "cmd": "true"}]})
        case = dict(id="fixture", repo=str(self.project), base_ref="HEAD", _dir=str(self.project),
                    plan_name="fixture.md")
        target = routes.profile("wb")["targets"]["parent"]
        bound = routes.bind(target, catalogs(routes.profile("wb"))["codex"])
        checked = []

        def fake_sh(cmd, cwd, env=None, timeout=None):
            if cmd[:3] in (["git", "worktree", "add"], ["t3", "project", "add"]):
                return 0, "", "", 0
            if isinstance(cmd, list) and cmd[1].endswith("verify-gate.py") and cmd[-1] == "show":
                checked.append(cmd)
                return 0, "", "", 0
            if cmd[:3] == ["t3", "thread", "start"]:
                return None, "", "", 1
            raise AssertionError(f"unexpected command: {cmd}")

        with patch.object(runner, "home", return_value=self.home / "eval"), \
                patch.object(routes, "selected_profile", return_value="wb"), \
                patch.object(providers, "preflight", return_value={"parent": bound}) as preflight, \
                patch.object(runner, "_sh", side_effect=fake_sh) as shell:
            row = runner.run_case(case, "label", {"_t3": True, "timeout_s": 1}, False)
            preflight.assert_called_once_with(routes.profile("wb"))
            self.assertIn("retained", row["error"])
            self.assertIsNone(row["runner_exit"])
            self.assertIsInstance(row["wall_s"], (int, float))
            self.assertEqual(row["wall_s"], 1.0)
            self.assertEqual(len(checked), 1)
            self.assertEqual(checked[0][2:4], ["--root", str(Path(row["run_dir"]) / "worktree")])
            command = shell.call_args[0][0]
            self.assertEqual(command[:3], ["t3", "thread", "start"])
            self.assertIn(target["model"], command)
            self.assertEqual(command[-1], "$agentic-loop-t3 eval docs/plans/fixture.md")
            self.assertTrue((Path(row["run_dir"]) / "worktree").is_dir())
            calls = [call.args[0] for call in shell.call_args_list]
            self.assertLess(calls.index(checked[0]), calls.index(command))

    def test_clean_wb_install_and_adopt(self):
        spec = routes.profile("wb")
        with patch.object(setup, "ensure_token"), \
                patch.object(setup, "binary", return_value="/path with spaces/claude"):
            installer.publish(installer.read_install(), spec)
            first = self.config.read_bytes()
            installer.publish(installer.read_install(), spec)
        self.assertEqual(first, self.config.read_bytes())
        doc = json.loads(first)
        wb = doc["providerInstances"]["wb"]
        self.assertEqual(wb["driver"], "claudeAgent")
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", first.decode())
        self.assertEqual(len(wb["config"]["customModels"]), 7)
        self.assertNotIn("providerModelPreferences", doc)
        # A previous package may have registered a UI preference as an owned setting.
        legacy = {"modelOrder": ["local"]}
        doc["providerModelPreferences"] = {"wb": legacy}
        write(self.config, doc)
        record = installer.read_install()
        record["profiles"]["wb"]["settings"].append(["providerModelPreferences", "wb", legacy])
        launcher = Path(wb["config"]["binaryPath"])
        subprocess.run(["/bin/sh", "-n", str(launcher)], check=True)
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o700)
        prefs = json.loads((self.base / "wb/settings.json").read_text())["modelSettings"]
        for key in ("core", "support"):
            t = spec["targets"][key]
            self.assertEqual(prefs[t["model"]]["autoCompactWindow"] - 33000, t["budget"])
        installer.uninstall(record, "wb")
        self.assertEqual(json.loads(self.config.read_text())["providerModelPreferences"], {"wb": legacy})
        self.assertFalse(launcher.exists())
        self.assertEqual(json.loads(self.config.read_text())["providerInstances"], self.initial["providerInstances"])

    def test_missing_prerequisites_print_profile_commands_without_install(self):
        for flag, wanted, excluded in [([], "brew install opencode", "agc"),
                                       (["--company", "wb"], "agc guardrail setup", "opencode")]:
            with self.subTest(flag=flag), patch.object(installer.platform, "system", return_value="Darwin"), \
                    patch.object(setup, "desktop_app", return_value=None), \
                    patch.object(setup, "binary", side_effect=ValueError), \
                    patch("subprocess.run", side_effect=AssertionError), \
                    patch.object(sys, "argv", ["install", *flag]), \
                    patch.object(sys, "stderr", new_callable=io.StringIO) as err, self.assertRaises(SystemExit) as stop:
                installer.main()
            self.assertEqual(stop.exception.code, 2)
            self.assertIn("brew install --cask t3-code", err.getvalue())
            self.assertIn("brew install --cask codex", err.getvalue())
            self.assertIn(wanted, err.getvalue())
            self.assertNotIn(excluded, err.getvalue())
            self.assertFalse(list(self.base.iterdir()))
            self.assertEqual(json.loads(self.config.read_text()), self.initial)

    def test_missing_proxy_stops_before_publish(self):
        with patch.object(installer.platform, "system", return_value="Darwin"), \
                patch.object(installer, "dependencies", return_value={}), \
                patch.object(providers, "check_gateway"), patch.object(providers, "proxy_source", return_value=None), \
                patch("subprocess.run", side_effect=AssertionError), \
                patch.object(sys, "argv", ["install", "--company=wb"]), self.assertRaisesRegex(ValueError, "node .*proxy.mjs"):
            installer.main()
        self.assertFalse(list(self.base.iterdir()))
        self.assertEqual(json.loads(self.config.read_text()), self.initial)

    def test_main_installs_and_checks_without_extra_commands(self):
        with patch.object(installer.platform, "system", return_value="Darwin"), \
                patch.object(installer, "dependencies", return_value={}), \
                patch.object(installer, "check_transport", side_effect=AssertionError), \
                patch.object(installer, "smoke", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError), patch.object(sys, "argv", ["install"]):
            self.assertEqual(installer.main()["skills"], 6)
            (routes.t3_home() / "caches/opencode.json").unlink()
            with self.assertRaisesRegex(ValueError, "refresh provider"):
                installer.main()

    def test_main_wb_smoke_is_automatic_and_blocking(self):
        with patch.object(installer.platform, "system", return_value="Darwin"), \
                patch.object(installer, "dependencies", return_value={}), \
                patch.object(installer, "check_transport") as check, \
                patch.object(setup, "ensure_token"), patch.object(setup, "binary", return_value="/fixture"), \
                patch.object(installer, "preflight", return_value={}), \
                patch.object(installer, "catalog", return_value={}), \
                patch.object(installer, "smoke", side_effect=ValueError("tool failed")) as smoke, \
                patch("subprocess.run", side_effect=AssertionError), patch.object(sys, "argv", ["install", "--company", "wb"]):
            with self.assertRaisesRegex(ValueError, "tool failed"):
                installer.main()
            with self.assertRaisesRegex(ValueError, "no active"):
                routes.selected_profile()
            check.assert_called_once()
            smoke.assert_called_once_with(routes.profile("wb"))
            smoke.side_effect = None
            smoke.return_value = {"core": "passed", "support": "passed"}
            result = installer.main()
            self.assertTrue(result["ready"])
            self.assertEqual(result["next"], "$agentic-loop-t3 full")
            self.assertEqual(routes.selected_profile(), "wb")
            with patch.object(sys, "argv", ["install", "--doctor"]):
                self.assertEqual(installer.main()["profile"], "wb")

    def test_legacy_upgrade_preserves_links_and_restores_on_failure(self):
        initial = self.install()
        current = self.base / "current"
        prior = self.base / "releases" / initial["active"]
        prior.parent.mkdir()
        data = installer.read_install()
        data.update(schema=1, releases=[initial["active"]])
        write(self.base / "manifest.json", data)
        current.rename(prior)
        (prior / ".t3-release").write_text("")
        current.symlink_to(prior)
        link = self.skills / "agentic-loop-t3"
        before = os.readlink(link)
        with patch.object(installer.Transaction, "flush", side_effect=OSError), self.assertRaises(OSError):
            self.install()
        self.assertTrue(current.is_symlink())
        self.assertTrue((link / "SKILL.md").is_file())
        self.assertEqual(self.install(), initial)
        self.assertFalse(current.is_symlink())
        self.assertEqual(os.readlink(link), before)
        self.assertTrue(prior.is_dir())
        self.assertFalse((self.base / "manifest.json").exists())
        self.assertEqual(set(installer.read_install()["profiles"]), {"default"})

    def test_upgrade_uses_fixed_directory_and_preserves_concurrent_changes(self):
        first = self.install()
        original = installer.build

        def upgrade(path):
            original(path)
            (path / "VERSION").write_text("fixture")
            return installer.digest(path)

        with patch.object(installer, "build", side_effect=upgrade):
            second = self.install()
        self.assertNotEqual(first["active"], second["active"])
        self.assertFalse((self.base / "releases").exists())
        self.assertFalse((self.base / "current").is_symlink())
        self.assertEqual((self.base / "current/VERSION").read_text(), "fixture")
        self.assertFalse((self.base / "manifest.json").exists())
        (self.base / "current/VERSION").write_text("user edit")
        with self.assertRaisesRegex(ValueError, "preserving modified runtime"):
            self.install()
        tx = installer.Transaction({"settings": [], "files": {}})
        tx.patch("providerInstances", "extra", {})
        write(self.config, {"userEdit": True})
        with self.assertRaisesRegex(ValueError, "concurrent"):
            tx.flush()
        self.assertEqual(json.loads(self.config.read_text()), {"userEdit": True})

    def test_wb_readiness_and_selector(self):
        self.init()
        self.state("start", "4")
        spec = routes.profile("wb")
        fixtures = catalogs(spec)
        fixtures["codex"]["auth"]["endpoint"] = "https://aigateway.wb.ru"
        fixtures["wb"]["auth"]["endpoint"] = providers.WB_URL
        for key, data in fixtures.items():
            write(routes.t3_home() / "caches" / (key + ".json"), data)
        parent = spec["targets"]["parent"]
        with patch.object(setup, "ensure_token"), patch.object(setup, "binary", return_value="/usr/bin/false"), \
                patch.object(providers, "check_gateway") as gateway, patch.object(installer, "smoke"), \
                patch.object(providers, "keychain_present", return_value=True), \
                patch.object(providers, "proxy_source", return_value=True):
            installer.install(installer.read_install(), spec)
            self.assertEqual(set(installer.read_install()["profiles"]), {"default", "wb"})
            gateway.reset_mock()
            route = dispatch.plan(parent["instance"], parent["model"])
            self.assertEqual(route["company"], "wb")
            self.assertEqual(route["targets"]["core"]["providerInstanceId"], "wb")
            gateway.assert_called_once()
            gateway.side_effect = ValueError("gateway unavailable")
            with self.assertRaisesRegex(ValueError, "gateway unavailable"):
                dispatch.plan(parent["instance"], parent["model"])
        self.state("t3-resume", *self.parent, success=False)
        self.state("t3-dispatch", "wrong-profile", "implementer", success=False)
        self.install()
        self.assertEqual(json.loads(self.state("t3-resume", *self.parent))["company"], "default")

    def test_missing_selection_cannot_fall_back_or_use_a_runtime_flag(self):
        self.install()
        marker = self.base / "current/.t3-release"
        data = installer.read_install()
        del data["selectedProfile"]
        write(marker, data)
        t = self.spec["targets"]["parent"]
        args = ["init", "--session", "fresh", "--t3", "--provider", t["instance"], "--model", t["model"]]
        self.state(*args, success=False)
        self.assertFalse((self.project / ".llm/loop-state.json").exists())
        self.install()
        self.state(*args, "--company", "wb", success=False)
        self.assertIn("T3 profile: default", self.state(*args))

    def test_dry_run_and_invalid_profile(self):
        with patch.object(installer.platform, "system", return_value="Darwin"), \
                patch.object(installer, "dependencies", return_value={"opencode": "brew install opencode"}), \
                patch("subprocess.run", side_effect=AssertionError), \
                patch.object(sys, "argv", ["install", "--dry-run"]):
            self.assertEqual(installer.main()["profile"], "default")
        self.assertFalse(list(self.base.iterdir()))
        with self.assertRaises(ValueError):
            routes.profile("unrecognized")

    def test_reject_wrong_step_and_effort(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.state("t3-dispatch", "wrong", "plan-review", success=False)
        self.state("t3-dispatch", "impl", "implementer")
        self.state("t3-record", "impl", "done", "--task-id", "impl-id", "--effort", "low", success=False)
        self.assertEqual(json.loads(self.state("show", "--json"))["status"], "blocked")

    def test_retry_records_distinct_id_after_failed_work(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.state("t3-dispatch", "a", "implementer")
        self.state("t3-record", "a", "done", success=False)
        self.state("t3-record", "a", "failed", "--task-id", "rate-limited", "--tool-errors", "1")
        self.state("bump", "task_retries", "--scope", "task-1")
        self.state("t3-dispatch", "b", "implementer")
        self.state("t3-record", "b", "running", "--task-id", "rate-limited", success=False)
        self.state("t3-record", "b", "done", "--task-id", "retry", "--compacts", "1")
        jobs = json.loads(self.state("t3-resume", *self.parent))["jobs"]
        self.assertEqual(jobs["a"]["toolErrors"], 1)
        self.assertEqual(jobs["b"]["compacts"], 1)

    def test_no_credential_or_route_probe_on_failed_agc(self):
        with patch.object(providers, "check_gateway", side_effect=ValueError("401")), \
                patch.object(providers, "output", side_effect=AssertionError), \
                patch.object(providers, "catalog", side_effect=AssertionError), \
                self.assertRaisesRegex(ValueError, "401"):
            providers.preflight(routes.profile("wb"))

    def test_no_interference_with_legacy_checkpoint(self):
        self.install()
        self.state("init", "--session", "legacy")
        self.state("t3-resume", "--provider", "codex", "--model", "unknown", success=False)
        self.assertNotIn("t3", json.loads(self.state("show", "--json")))
