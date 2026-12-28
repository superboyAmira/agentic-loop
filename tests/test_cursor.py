"""Exercise the Cursor installer and real runtime in an isolated home, without inference."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Cursor(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="loop cursor ")
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.cursor = self.home / "custom cursor"
        self.runtime = self.cursor / "agentic-loop/runtime"
        self.config = self.cursor / "hooks.json"
        self.project = self.home / "workspace"
        self.project.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CURSOR_", "CLAUDE_", "GIT_"))}
        self.env.update(HOME=str(self.home), CURSOR_HOME=str(self.cursor))

    def command(self, *args, success=True, payload=None):
        proc = subprocess.run(args, env=self.env, cwd=self.project, input=payload,
                              text=True, capture_output=True)
        self.assertEqual(proc.returncode == 0, success, (args, proc.stdout, proc.stderr))
        return proc.stdout

    def install(self, *args, **kwargs):
        return self.command("bash", ROOT / "cursor/install.sh", *args, **kwargs)

    def script(self, name, *args, **kwargs):
        folder = "hooks" if name == "telemetry-report" else "bin"
        return self.command(sys.executable, self.runtime / folder / (name + ".py"), *args, **kwargs)

    def test_upgrade_preserves_other_hooks_and_agents(self):
        self.cursor.mkdir()
        other = {"command": "other/telemetry-collect.sh stop"}
        old = {"command": "./hooks/telemetry-collect.sh stop"}
        self.config.write_text(json.dumps({"custom": True, "hooks": {"stop": [old, other]}}))
        unrelated = self.cursor / "agents/agentic-other.md"
        unrelated.parent.mkdir()
        unrelated.write_text("private")
        self.install()
        first = self.config.read_bytes()
        self.install()
        self.assertEqual(first, self.config.read_bytes())
        hooks = json.loads(first)["hooks"]
        self.assertEqual(len(hooks), 10)
        self.assertEqual(len(hooks["stop"]), 2)
        self.assertIn(other, hooks["stop"])
        self.assertNotIn(old, hooks["stop"])
        self.assertTrue((self.cursor / hooks["stop"][1]["command"].split()[0]).is_file())
        self.install("--uninstall")
        self.assertEqual(json.loads(self.config.read_text())["hooks"], {"stop": [other]})
        self.assertTrue(json.loads(self.config.read_text())["custom"])
        self.assertEqual(unrelated.read_text(), "private")
        self.assertFalse(self.runtime.exists())

    def test_rendered_skills_and_agents(self):
        self.install("--no-hooks")
        self.assertFalse(self.config.exists())
        skills = list((self.cursor / "skills").glob("*/SKILL.md"))
        agents = list((self.cursor / "agents").glob("cursor-agentic-loop-*.md"))
        self.assertEqual(len(skills), 6)
        self.assertEqual(len(agents), 12)
        main = self.cursor / "skills/cursor-agentic-loop"
        self.assertIn("references/quick.md", (main / "SKILL.md").read_text())
        self.assertIn("MODE: quick", (main / "references/quick.md").read_text())
        self.assertIn("MODE: quick", (self.cursor / "agents/cursor-agentic-loop-implementer.md").read_text())
        for skill in skills:
            self.assertIn("name: " + skill.parent.name, skill.read_text())
            for doc in skill.parent.rglob("*.md"):
                text = doc.read_text()
                for bad in ("T3 Code", "agentic-loop-t3", "~/.claude", "{{", "delegate_task"):
                    self.assertNotIn(bad, text)
                for rel in re.findall(r"\\]\\(([^ )]+)\\)", text):
                    if not rel.startswith(("http", "#")):
                        self.assertTrue((doc.parent / rel).is_file(), rel)
        for agent in agents:
            self.assertIn("name: " + agent.stem, agent.read_text())
            write = agent.stem.split("cursor-agentic-loop-")[1] in ("implementer", "fixer", "docs", "bootstrap")
            self.assertIn("readonly: " + str(not write).lower(), agent.read_text())
            self.assertNotIn("~/.claude", agent.read_text())
        self.assertFalse((self.home / ".claude").exists())
        self.assertFalse((self.home / ".t3").exists())

    def test_conflicts_and_invalid_config_do_not_overwrite(self):
        self.install()
        skill = self.cursor / "skills/cursor-agentic-loop/SKILL.md"
        skill.write_text("local changes")
        self.install(success=False)
        self.assertEqual(skill.read_text(), "local changes")
        self.config.write_text("{")
        self.install("--force", success=False)
        self.assertEqual(skill.read_text(), "local changes")
        self.assertEqual(self.config.read_text(), "{")

    def test_gate_resume_and_hook_accounting(self):
        self.install()
        def state(*args, **kwargs):
            return self.script("loop-state", *args, **kwargs)

        def report(*args):
            return self.script("telemetry-report", *args)

        state("init", "--session", "test")
        state("step", "4", "in_progress")
        state("bump", "task_retries", "--scope", "task-1")
        state("bump", "task_retries", "--scope", "task-1", success=False)
        report("mark", "Step 4 · implementation")
        script = self.runtime / "hooks/telemetry-collect.sh"
        for event in ("beforeSubmitPrompt", "subagentStart", "subagentStop", "postToolUseFailure", "stop", "stop"):
            body = {"workspace_roots": [str(self.project)], "generation_id": "g1", "input_tokens": 42,
                    "output_tokens": 8, "tool_name": "run", "subagent_id": "a", "subagent_type": "test",
                    "prompt": "sensitive", "model_params": [{"value": "sensitive"}], "output": "sensitive"}
            self.assertEqual(self.command(script, event, payload=json.dumps(body)).strip(), "{}")
        self.assertEqual(self.command(script, "stop", payload="{").strip(), "{}")
        llm = self.project / ".llm"
        self.assertNotIn("sensitive", (llm / "telemetry/cursor/events.jsonl").read_text())
        (llm / "verify.json").write_text(json.dumps({"steps": [{"name": "test", "cmd": "test -f ok"}]}))
        self.script("verify-gate", "run", success=False)
        state("step", "5", "in_progress", success=False)
        (self.project / "ok").touch()
        self.script("verify-gate", "run")
        state("step", "5", "in_progress")
        self.assertEqual(json.loads(state("show", "--json"))["current_step"], "5")
        report("findings", "--step", "5", "--reviewer", "testing", "--total", "1", "--accepted", "1")
        self.assertIn("accepted 1", report("report", "--step", "5"))
        summary = json.loads(report("summary", "--json"))
        self.assertEqual(summary["tokens"]["input"], 42)
        self.assertEqual(summary["sub_agents"], 1)
        self.assertEqual(summary["tool_errors"], 1)
        self.assertEqual(summary["steps"][0]["verify_red"], 1)
        (self.project / "ok").write_text("changed")
        state("done", success=False)
        self.script("verify-gate", "run")
        state("done")
        self.assertTrue((self.cursor / "agentic-loop/analytics/loops.jsonl").is_file())
        self.assertFalse((self.home / ".claude").exists())

    def test_owned_upgrade_and_hook_denial(self):
        self.install()
        skill = self.cursor / "skills/cursor-agentic-loop/SKILL.md"
        original = skill.read_text()
        skill.write_text("previous managed copy")
        manifest = self.cursor / "agentic-loop/cursor-files.json"
        import importlib.util
        spec = importlib.util.spec_from_file_location("cursor_install", ROOT / "cursor/bin/install.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        owned = json.loads(manifest.read_text())
        owned[str(skill.parent)] = installer.fingerprint(skill.parent)
        manifest.write_text(json.dumps(owned))
        self.install()
        self.assertEqual(skill.read_text(), original)
        self.script("loop-state", "init", "--session", "demo")
        self.script("loop-state", "start", "4")
        body = json.dumps(dict(workspace_roots=[str(self.project)], conversation_id="c",
                               tool_name="Shell", tool_input={"command": "inspect"}, tool_output="unchanged"))
        hook = self.runtime / "hooks/telemetry-collect.sh"
        for _ in range(5):
            self.command(hook, "postToolUse", payload=body)
        self.assertEqual(json.loads(self.command(hook, "preToolUse", payload=body))["permission"], "deny")
        (self.project / ".llm/verify.json").write_text(json.dumps({"steps": [{"name": "test", "cmd": "true"}]}))
        self.script("verify-gate", "run")
        self.script("loop-state", "finish", "4", "--note", "inspected")
        self.script("loop-state", "block", "needs input")
        self.script("loop-state", "done", success=False)
