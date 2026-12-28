"""Network-free macOS setup, dispatch and gate tests with isolated homes."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BIN = Path(__file__).resolve().parents[1] / "bin"
sys.path.insert(0, str(BIN))
import t3_providers as providers
import t3_routing as routes
import t3_setup as setup

module = importlib.util.spec_from_file_location("installer", BIN / "t3-install.py")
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
            installer.publish(installer.read_manifest(), self.spec)
            return installer.diagnose(installer.read_manifest(), self.spec, False)

    def command(self, tool, *args, success=True):
        runtime = self.base / "current"
        path = runtime / ("hooks" if tool == "telemetry-report" else "bin") / (tool + ".py")
        p = subprocess.run([sys.executable, str(path), *args], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(p.returncode == 0, success, (p.stdout, p.stderr))
        return p.stdout

    def state(self, *args, **kwargs):
        return self.command("loop-state", *args, **kwargs)

    def init(self):
        self.install()
        parent = self.spec["targets"]["parent"]
        self.parent = ["--provider", parent["instance"], "--model", parent["model"]]
        self.state("init", "--session", "fixture", "--t3", *self.parent)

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
            for rel in re.findall(r"\]\((.*?)\)", f.read_text()):
                self.assertTrue((f.parent / rel).is_file(), rel)
            for md in f.parent.rglob("*.md"):
                self.assertNotIn("~/.claude", md.read_text())
        installer.uninstall(installer.read_manifest(), "default")
        self.assertEqual(json.loads(self.config.read_text()), self.initial)
        self.assertFalse(list(self.skills.iterdir()))
        self.assertFalse((self.home / ".claude").exists())

    def test_profile_coexistence_preserves_adopted_wb(self):
        current = json.loads(self.config.read_text())
        current["providerInstances"]["wb"] = setup.wb_instance(routes.profile("wb"), "existing", "file")
        write(self.config, current)
        with patch.object(setup, "ensure_token"), patch.object(setup, "proxy_agent"):
            installer.publish(installer.read_manifest(), routes.profile("wb"))
        self.install()
        installer.uninstall(installer.read_manifest(), "default")
        self.assertTrue((self.skills / "agentic-loop-t3/SKILL.md").exists())
        installer.uninstall(installer.read_manifest(), "wb")
        self.assertEqual(json.loads(self.config.read_text()), current)

    def test_edited_provider_preserved(self):
        self.install()
        d = json.loads(self.config.read_text())
        d["providerInstances"]["opencode"]["displayName"] = "custom"
        write(self.config, d)
        with self.assertRaises(ValueError):
            installer.uninstall(installer.read_manifest(), "default")
        self.assertEqual(json.loads(self.config.read_text()), d)

    def test_collision_and_rollback(self):
        conflict = self.skills / "agentic-loop-t3"
        conflict.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.install()
        conflict.rmdir()
        real = installer.atomic

        def fail(path, *args):
            if path.name == "manifest.json":
                raise OSError("test interruption")
            real(path, *args)

        with patch.object(installer, "atomic", fail), self.assertRaises(OSError):
            self.install()
        self.assertEqual(json.loads(self.config.read_text()), self.initial)
        self.assertFalse((self.base / "current").is_symlink())
        self.assertFalse(list(self.skills.iterdir()))

    def test_missing_catalog_leaves_skills_installed(self):
        (routes.t3_home() / "caches/opencode.json").unlink()
        with self.assertRaisesRegex(ValueError, "refresh provider"):
            self.install()
        self.assertTrue((self.skills / "agentic-loop-t3/SKILL.md").exists())

    def test_catalog_validation(self):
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
        (root / "bin").mkdir(parents=True)
        (root / "bin/t3_routing.py").touch()
        src = BIN.parent / "sync-from-local.sh"
        shutil.copy(src, root)
        old = self.home / ".claude/skills/agentic-loop/references"
        old.mkdir(parents=True)
        (old / "model-routing.md").write_text("## Role map\n")
        cmd = subprocess.run(["bash", str(root / src.name)], cwd=root, text=True, capture_output=True)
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
        self.state("step", "7", "in_progress")
        self.state("t3-dispatch", "review", "external-review", success=False)
        (self.project / "ok").touch()
        self.command("verify-gate", "run")
        review = json.loads(self.state("t3-dispatch", "review", "external-review"))
        self.assertEqual(review["access"], "read-only")
        (self.project / "ok").write_text("changed")
        self.state("t3-dispatch", "stale", "external-review", success=False)
        self.state("t3-record", "review", "done", "--task-id", "review-id", "--provider", "other", success=False)
        self.assertEqual(json.loads(self.state("show", "--json"))["status"], "blocked")

    def test_cancelled_job_and_drift(self):
        self.init()
        self.state("step", "4", "in_progress")
        self.state("t3-dispatch", "first", "implementer")
        self.state("t3-record", "first", "cancelled")
        self.state("t3-dispatch", "first", "implementer", success=False)
        (routes.t3_home() / "caches/opencode.json").unlink()
        self.state("t3-resume", *self.parent, success=False)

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
                installer.diagnose(installer.read_manifest(), self.spec, True)
            missing = catalogs(self.spec)["antigravity"]
            missing["auth"]["status"] = "unauthenticated"
            write(routes.t3_home() / "caches/antigravity.json", missing)
            with self.assertRaisesRegex(ValueError, "plan-reviewer, reviewer: authenticate"):
                installer.diagnose(installer.read_manifest(), self.spec, False)

    def test_eval_timeout_retains_project_and_honors_wb(self):
        spec = importlib.util.spec_from_file_location("eval_runner", BIN / "eval.py")
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        (self.project / "plan.md").write_text("Fixture")
        case = dict(id="fixture", repo=str(self.project), base_ref="HEAD", _dir=str(self.project),
                    plan_name="fixture.md")
        target = routes.profile("wb")["targets"]["parent"]
        bound = routes.bind(target, catalogs(routes.profile("wb"))["codex"])
        with patch.object(runner, "home", return_value=self.home / "eval"), \
                patch("t3_dispatch.installed") as installed, \
                patch.object(providers, "preflight", return_value={"parent": bound}), \
                patch.object(runner, "_sh", side_effect=[(0, "", "", 0), (0, "", "", 0),
                                                         (None, "", "", 1)]) as shell:
            row = runner.run_case(case, "label", {"_t3_profile": "wb", "timeout_s": 1}, False)
            installed.assert_called_once_with("wb")
            self.assertIn("retained", row["error"])
            command = shell.call_args[0][0]
            self.assertEqual(command[:3], ["t3", "thread", "start"])
            self.assertIn(target["model"], command)
            self.assertIn("eval --company wb", command[-1])
            self.assertTrue((Path(row["run_dir"]) / "worktree").is_dir())

    def test_clean_wb_install_and_adopt(self):
        spec = routes.profile("wb")
        with patch.object(setup, "ensure_token"), patch.object(setup, "proxy_agent"), \
                patch.object(setup, "binary", return_value="/path with spaces/claude"):
            installer.publish(installer.read_manifest(), spec)
            first = self.config.read_bytes()
            installer.publish(installer.read_manifest(), spec)
        self.assertEqual(first, self.config.read_bytes())
        doc = json.loads(first)
        wb = doc["providerInstances"]["wb"]
        self.assertEqual(wb["driver"], "claudeAgent")
        self.assertNotIn("ANTHROPIC_AUTH_TOKEN", first.decode())
        self.assertEqual(len(wb["config"]["customModels"]), 7)
        self.assertEqual(len(doc["providerModelPreferences"]["wb"]["modelOrder"]), 7)
        launcher = Path(wb["config"]["binaryPath"])
        subprocess.run(["/bin/sh", "-n", str(launcher)], check=True)
        self.assertEqual(launcher.stat().st_mode & 0o777, 0o700)
        prefs = json.loads((self.base / "wb/settings.json").read_text())["modelSettings"]
        for key in ("core", "support"):
            t = spec["targets"][key]
            self.assertEqual(prefs[t["model"]]["autoCompactWindow"] - 33000, t["budget"])
        installer.uninstall(installer.read_manifest(), "wb")
        self.assertFalse(launcher.exists())
        self.assertEqual(json.loads(self.config.read_text())["providerInstances"], self.initial["providerInstances"])

    def test_proxy_provision_hash_and_launch_agent(self):
        path = self.home / "local proxy.mjs"
        path.write_bytes(b"fixture")
        tx = installer.Transaction({"settings": [], "files": {}})
        with patch.dict(os.environ, {"WB_PROXY_SOURCE": str(path)}), \
                patch.object(setup, "proxy_source", return_value=None), \
                patch("subprocess.run", side_effect=AssertionError), self.assertRaisesRegex(ValueError, "build"):
            setup.proxy_agent(tx)
        with patch.dict(os.environ, {"WB_PROXY_SOURCE": str(path)}), \
                patch.object(setup, "PROXY_SHA", hashlib.sha256(path.read_bytes()).hexdigest()), \
                patch.object(setup, "binary", return_value="/fixture/node"), \
                patch.object(setup, "proxy_source", side_effect=[None, path]), \
                patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1)) as run:
            setup.proxy_agent(tx)
            agent = self.home / "Library/LaunchAgents" / (setup.LABEL + ".plist")
            plist = plistlib.loads(agent.read_bytes())
            self.assertEqual(plist["EnvironmentVariables"]["PROXY_HOST"], "127.0.0.1")
            self.assertEqual(plist["EnvironmentVariables"]["UPSTREAM_BASE_URL"], providers.UPSTREAM)
            self.assertEqual(run.call_args[0][0][1], "bootstrap")
            tx.rollback()
            self.assertEqual(run.call_args[0][0][1], "bootout")
            self.assertFalse(agent.exists())

    def test_upgrade_retains_previous_release_and_preserves_concurrent_changes(self):
        first = self.install()
        original = installer.build

        def upgrade(path):
            original(path)
            (path / "VERSION").write_text("fixture")
            return installer.digest(path)

        with patch.object(installer, "build", side_effect=upgrade):
            second = self.install()
        self.assertNotEqual(first["active"], second["active"])
        self.assertEqual(installer.read_manifest()["releases"], [first["active"], second["active"]])
        tx = installer.Transaction({"settings": [], "files": {}})
        tx.patch("providerInstances", "extra", {})
        write(self.config, {"userEdit": True})
        with self.assertRaisesRegex(ValueError, "concurrent"):
            tx.flush()
        self.assertEqual(json.loads(self.config.read_text()), {"userEdit": True})

    def test_wb_readiness_and_selector(self):
        spec = routes.profile("wb")
        fixtures = catalogs(spec)
        fixtures["codex"]["auth"]["endpoint"] = "https://aigateway.wb.ru"
        fixtures["wb"]["auth"]["endpoint"] = providers.WB_URL
        for key, data in fixtures.items():
            write(routes.t3_home() / "caches" / (key + ".json"), data)
        with patch.object(setup, "ensure_token"), patch.object(setup, "proxy_agent"), \
                patch.object(setup, "binary", return_value="/usr/bin/false"):
            installer.publish(installer.read_manifest(), spec)
        with patch.object(providers, "check_gateway"), patch.object(providers, "keychain_present", return_value=True), \
                patch.object(providers, "proxy_source", return_value=True):
            self.assertEqual(len(providers.preflight(spec)), 3)
        self.state("init", "--session", "fresh", "--t3", "--provider", "codex", "--model",
                   spec["targets"]["parent"]["model"], success=False)
        self.assertFalse((self.project / ".llm/loop-state.json").exists())

    def test_dry_run_and_invalid_profile(self):
        with patch.object(installer.platform, "system", return_value="Darwin"), \
                patch.object(installer, "dependencies", return_value=["opencode"]), \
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
