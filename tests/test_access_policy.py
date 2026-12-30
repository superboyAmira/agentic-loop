"""Access policy, review-input detection and rendered skill text tests."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "bin"
T3_BIN = ROOT / "t3code/bin"
sys.path[:0] = [str(T3_BIN), str(BIN)]
import t3_providers as providers
import t3_routing as routes
import t3_setup as setup
import t3_dispatch as dispatch
import skill_pack

_inst = importlib.util.spec_from_file_location("t3_installer", T3_BIN / "t3-install.py")
installer = importlib.util.module_from_spec(_inst)
_inst.loader.exec_module(installer)

REVIEW_AGENTS = ("documentation", "external-review", "implementation", "plan-review",
                 "quality", "simplification", "smells", "testing")
WRITER_AGENTS = ("bootstrap", "docs", "fixer", "implementer")
AGENTS = REVIEW_AGENTS + WRITER_AGENTS


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def catalogs(spec):
    fixtures = {}
    for target in spec["targets"].values():
        name = target["instance"]
        data = fixtures.setdefault(name, dict(driver=target["driver"], instanceId=name, enabled=True,
                                               status="ready", auth={"status": "authenticated"}, models=[]))
        descriptors = []
        for key, value in target["options"].items():
            desc = {"id": key, "options": [{"id": value}]}
            if key == "reasoning":
                desc.update(id="thinkingLevel", role="reasoning")
            descriptors.append(desc)
        data["models"].append(dict(slug=target["model"], capabilities={"optionDescriptors": descriptors}))
    return fixtures


def frontmatter(text):
    block = text.split("\n---\n", 1)[0]
    return {key: value.strip() for key, value in
            (line.split(":", 1) for line in block.splitlines()[1:] if ":" in line)}


PUBLICATION_COMMAND = re.compile(
    r"(?<![\w-])(?:gh\s+pr\s+create|glab\s+mr\s+create|git\s+push)\b", re.I)
CLAUSE_SPLIT = re.compile(r"[.;:!?]\s+|\bthen\b|\bbut\b", re.I)
NEGATION = re.compile(
    r"\b(?:never|not|no|without|nor|neither|cannot|can't|won't|don't|doesn't|mustn't|shouldn't)\b", re.I)
PUBLICATION_CLAIM = re.compile(
    r"\b(?:push(?:es|ing)?|open(?:s|ing)?|creat(?:e|es|ing))\s+(?:a\s+|an\s+|the\s+)?"
    r"(?:new\s+)?(?:pr|mr|pull request|merge request)\b", re.I)


def executable_publication(text):
    return [line for line in text.splitlines() if PUBLICATION_COMMAND.search(line)]


def positive_publication_claims(text):
    claims = []
    for line in text.splitlines():
        for clause in CLAUSE_SPLIT.split(line):
            match = PUBLICATION_CLAIM.search(clause)
            if match and not NEGATION.search(clause[:match.start()]):
                claims.append(line.strip())
                break
    return claims


class HostPolicy(unittest.TestCase):
    def test_launch_policy_for_every_mapped_agent(self):
        agents = routes.profile("default")["agents"]
        self.assertEqual(agents, routes.profile("wb")["agents"])
        self.assertEqual(set(agents), {"agentic-loop-" + name for name in AGENTS})
        for name in AGENTS:
            role = agents["agentic-loop-" + name]
            writer = name in WRITER_AGENTS
            with self.subTest(agent=name, role=role):
                self.assertEqual(dispatch.launch_policy(role), {
                    "role": "implementation" if writer else "review",
                    "interactionMode": "default" if writer else "plan",
                    "runtimeMode": "auto" if writer else "auto-accept-edits",
                    "mode": "async", "isolation": "shared",
                })

    def test_parent_and_unknown_roles_cannot_launch_children(self):
        for role in ("planner", "unknown", None):
            with self.subTest(role=role), self.assertRaises(ValueError):
                dispatch.launch_policy(role)

    def test_misrouted_reviewer_cannot_reserve_a_writer_job(self):
        spec = routes.profile("wb")
        spec["agents"]["agentic-loop-implementation"] = "executor"
        saved = {"company": "wb", "revision": spec["revision"], "jobs": {}}
        state = {"t3": saved, "status": "in_progress", "current_step": "5",
                 "steps": {"5": {"status": "in_progress"}}}
        args = SimpleNamespace(agent="implementation", job="review")
        with patch.object(dispatch, "selected_profile", return_value="wb"), \
                patch.object(dispatch, "profile", return_value=spec), \
                self.assertRaisesRegex(ValueError, "write access"):
            dispatch.reserve(ROOT, state, args)
        self.assertEqual(saved["jobs"], {})

    def test_review_requires_a_valid_initial_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            for item in ({}, {"inputs": None}, {"inputs": []}, {"inputs": {}}):
                self.assertTrue(dispatch.review_inputs_changed(Path(folder), item))

    def test_review_covers_configuration_excluded_from_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / ".llm/verify").mkdir(parents=True)
            for name in ("verify.json", "manifest.json", "verify/change-index.json", "verify/comparison.patch"):
                path = root / ".llm" / name
                item = {"inputs": dispatch.input_snapshot(root)}
                path.write_text("{}")
                self.assertTrue(dispatch.review_inputs_changed(root, item))
                item = {"inputs": dispatch.input_snapshot(root)}
                self.assertFalse(dispatch.review_inputs_changed(root, item))
                path.write_text('{"modified": true}')
                self.assertTrue(dispatch.review_inputs_changed(root, item))
                item = {"inputs": dispatch.input_snapshot(root)}
                path.unlink()
                self.assertTrue(dispatch.review_inputs_changed(root, item))
                item = {"inputs": dispatch.input_snapshot(root)}
                self.assertFalse(dispatch.review_inputs_changed(root, item))

    def test_review_detects_directory_and_dangling_plan_replacements(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            plan = root / "docs/plans/plan.md"
            plan.mkdir(parents=True)
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            self.assertEqual(item["inputs"]["plan"], "not-file")
            plan.rmdir()
            plan.write_text("approved")
            self.assertTrue(dispatch.review_inputs_changed(root, item))
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            plan.unlink()
            plan.symlink_to("missing.md")
            with self.assertRaises(ValueError):
                dispatch.input_snapshot(root, "docs/plans/plan.md")
            self.assertTrue(dispatch.review_inputs_changed(root, item))

    def test_review_covers_plan_link_target_bytes_missing_and_escapes(self):
        with tempfile.TemporaryDirectory() as folder:
            outer = Path(folder)
            root = outer / "repo"
            (root / "docs/plans").mkdir(parents=True)
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            self.assertEqual(item["inputs"]["plan"], "missing")
            self.assertFalse(dispatch.review_inputs_changed(root, item, "docs/plans/plan.md"))
            (root / "docs/plans/plan.md").write_text("# Plan\n")
            self.assertTrue(dispatch.review_inputs_changed(root, item, "docs/plans/plan.md"))
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            (root / "docs/plans/plan.md").unlink()
            self.assertTrue(dispatch.review_inputs_changed(root, item))

            (root / "docs/plans/content.md").write_text("target one\n")
            (root / "docs/plans/plan.md").symlink_to("content.md")
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            self.assertFalse(dispatch.review_inputs_changed(root, item))
            (root / "docs/plans/content.md").write_text("target two\n")
            self.assertTrue(dispatch.review_inputs_changed(root, item))
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            (root / "docs/plans/plan.md").unlink()
            self.assertTrue(dispatch.review_inputs_changed(root, item))

            secret = outer / "secret.txt"
            secret.write_text("outside\n")
            (root / "docs/plans/plan.md").symlink_to("../../../secret.txt")
            with self.assertRaises(ValueError):
                dispatch.input_snapshot(root, "docs/plans/plan.md")

            (root / "docs/plans/plan.md").unlink()
            (root / "docs/plans/plan.md").symlink_to("content.md")
            item = {"inputs": dispatch.input_snapshot(root, "docs/plans/plan.md")}
            self.assertTrue(item["inputs"]["plan"].startswith("symlink:"))
            (root / "docs/plans/plan.md").unlink()
            (root / "docs/plans/plan.md").symlink_to("../../../secret.txt")
            self.assertTrue(dispatch.review_inputs_changed(root, item))

            plan = root / "docs/plans/plan.md"
            plan.unlink()
            plan.symlink_to("plan.md")
            with self.assertRaises(ValueError):
                dispatch.input_snapshot(root, "docs/plans/plan.md")
            self.assertTrue(dispatch.review_inputs_changed(root, item))

            (root / ".llm").mkdir()
            (root / ".llm/verify.json").symlink_to("../../secret.txt")
            with self.assertRaises(ValueError):
                dispatch.input_snapshot(root)

    def test_publication_helpers_detect_inline_commands_and_clause_negation(self):
        self.assertEqual(executable_publication("- run `gh pr create`"), ["- run `gh pr create`"])
        self.assertEqual(executable_publication("Then glab mr create --fill"),
                         ["Then glab mr create --fill"])
        self.assertEqual(executable_publication("finally git push origin main"),
                         ["finally git push origin main"])
        self.assertEqual(executable_publication("- read `gh pr view` and `git push --dry-run`"),
                         ["- read `gh pr view` and `git push --dry-run`"])
        self.assertEqual(executable_publication("Never push or open a PR/MR."), [])
        self.assertEqual(positive_publication_claims("Do not commit; then open a PR"),
                         ["Do not commit; then open a PR"])
        self.assertEqual(positive_publication_claims("Never commit. Then create a pull request"),
                         ["Never commit. Then create a pull request"])
        self.assertEqual(positive_publication_claims("Do not commit, push, or create a PR/MR"), [])
        self.assertEqual(positive_publication_claims("The loop never pushes or creates a PR/MR"), [])
        self.assertEqual(positive_publication_claims(
            "Never create a PR/MR or push from the loop: prepare the local draft"), [])
        self.assertEqual(positive_publication_claims("It pushes a PR and opens a merge request"),
                         ["It pushes a PR and opens a merge request"])

    def test_native_reviewers_use_inspection_tools_only(self):
        for name in REVIEW_AGENTS:
            path = ROOT / "agents" / ("agentic-loop-" + name + ".md")
            text = path.read_text()
            meta = frontmatter(text)
            body = text.split("\n---\n", 1)[1]
            with self.subTest(agent=name):
                self.assertEqual([tool.strip() for tool in meta["tools"].split(",")],
                                 ["Read", "Grep", "Glob"])
                self.assertIn("Inspection only", body)
                self.assertIn("Read", body)
                self.assertNotIn("git diff", body)
                self.assertNotIn("git ls-files", body)
                self.assertNotRegex(body, r"(?i)(?<!do not )run (?:`?git`?|shell|bash)")
                self.assertNotRegex(body, r"(?i)\b(?:commit|push|gh|glab|create a PR|create a MR)\b")
                self.assertEqual(executable_publication(body), [])
        for name in WRITER_AGENTS:
            text = (ROOT / "agents" / ("agentic-loop-" + name + ".md")).read_text()
            tools = [tool.strip() for tool in frontmatter(text)["tools"].split(",")]
            with self.subTest(agent=name):
                for needed in ("Write", "Edit", "Bash"):
                    self.assertIn(needed, tools)
                self.assertIn("scoped writer", text)
                self.assertNotIn("creates a PR", text)
                self.assertEqual(executable_publication(text.split("\n---\n", 1)[1]), [])
        docs = (ROOT / "agents/agentic-loop-docs.md").read_text()
        self.assertIn("local draft", docs)
        self.assertIn("a human publishes", docs)
        for name in WRITER_AGENTS:
            agent_text = (ROOT / "agents" / ("agentic-loop-" + name + ".md")).read_text()
            with self.subTest(writer=name):
                self.assertIn("Do not ask questions", agent_text)
                self.assertRegex(agent_text, r"(?i)do not ask questions[,;].*(?:not commit|never push|PR/MR)")
                self.assertEqual(positive_publication_claims(agent_text), [])
                self.assertIn("scoped writer", agent_text)

    def test_cursor_and_t3_installed_policy(self):
        with tempfile.TemporaryDirectory(prefix="access policy ") as td:
            home = Path(td).resolve()
            env = {k: v for k, v in os.environ.items()
                   if not k.startswith(("CURSOR_", "CLAUDE_", "T3CODE_", "CODEX_", "GIT_"))}
            env.update(HOME=str(home), CURSOR_HOME=str(home / "cursor"),
                       T3CODE_HOME=str(home / "t3"), CODEX_HOME=str(home / "codex"),
                       GIT_CONFIG_NOSYSTEM="1")
            proc = subprocess.run(["bash", str(ROOT / "cursor/install.sh"), "--no-hooks"],
                                  cwd=home, env=env, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, (proc.stdout, proc.stderr))
            cursor = home / "cursor"
            agents = sorted((cursor / "agents").glob("cursor-agentic-loop-*.md"))
            self.assertEqual(len(agents), 12)
            readonly_roles = {"plan-reviewer", "reviewer", "external-reviewer"}
            mapping = routes.profile("default")["agents"]
            for path in agents:
                name = path.stem[len("cursor-agentic-loop-"):]
                text = path.read_text()
                role = mapping["agentic-loop-" + name]
                meta = frontmatter(text)
                with self.subTest(cursor_agent=name):
                    self.assertEqual(meta["readonly"], "true" if role in readonly_roles else "false")
                    self.assertNotIn("~/.claude", text)
                    self.assertEqual(executable_publication(text), [])
                    if name in REVIEW_AGENTS:
                        self.assertIn("Inspection only", text)
                        self.assertNotIn("git diff", text)
            for skill in (cursor / "skills").glob("*/SKILL.md"):
                for doc in skill.parent.rglob("*.md"):
                    text = doc.read_text()
                    with self.subTest(cursor_doc=str(doc.relative_to(home))):
                        for bad in ("T3 Code", "agentic-loop-t3", "~/.claude", "{{", "delegate_task"):
                            self.assertNotIn(bad, text)
                        self.assertEqual(executable_publication(text), [])
                        for rel in re.findall(r"\]\(([^ )]+)\)", text):
                            if not rel.startswith(("http", "#")):
                                self.assertTrue((doc.parent / rel).is_file(), rel)
            main = cursor / "skills/cursor-agentic-loop"
            self.assertIn("local draft ready", (main / "references/limits.md").read_text())
            contract = (main / "references/dispatch.md").read_text()
            self.assertIn("readonly: true", contract)
            self.assertIn("post-run detection", contract)
            self.assertIn("local draft", contract)

            local = {k: env[k] for k in ("HOME", "T3CODE_HOME", "CODEX_HOME", "GIT_CONFIG_NOSYSTEM")}
            with patch.dict(os.environ, local):
                for key in ("CURSOR_HOME", "CURSOR_SKILLS_DIR", "CURSOR_AGENTS_DIR"):
                    os.environ.pop(key, None)
                routes.runtime_home().mkdir(parents=True, exist_ok=True)
                config = routes.t3_home() / "userdata/settings.json"
                write_json(config, {"providerInstances": {"existing": {"driver": "other"}}, "other": 12})
                spec = routes.profile("default")
                for name, data in catalogs(spec).items():
                    write_json(routes.t3_home() / "caches" / (name + ".json"), data)
                with patch.object(providers, "check_gateway", side_effect=AssertionError), \
                        patch.object(setup, "ensure_token", side_effect=AssertionError), \
                        patch("subprocess.run", side_effect=AssertionError):
                    installer.install(installer.read_install(), spec)
                runtime = routes.runtime_home() / "current"
                briefs = sorted((runtime / "briefs").glob("*.md"))
                self.assertEqual(len(briefs), 12)
                for path in briefs:
                    name = path.stem
                    text = path.read_text()
                    with self.subTest(t3_brief=name):
                        self.assertTrue(text.startswith("Use only the shared project. No further delegation, commits or publishing.\n"))
                        self.assertNotIn("~/.claude", text)
                        self.assertEqual(executable_publication(text), [])
                        self.assertEqual(positive_publication_claims(text), [])
                        if name in REVIEW_AGENTS:
                            self.assertIn("Inspection only", text)
                            self.assertIn("cat -- PATH", text)
                            self.assertIn("Return partial", text)
                            self.assertNotIn("Do not run shell commands", text)
                            self.assertNotIn("git diff", text)
                            self.assertNotIn("git ls-files", text)
                entries = runtime / "entries"
                self.assertEqual(len(list(entries.glob("agentic-loop-t3*/SKILL.md"))), 6)
                for doc in entries.rglob("*.md"):
                    text = doc.read_text()
                    with self.subTest(t3_doc=str(doc.relative_to(entries))):
                        self.assertNotIn("{{", text)
                        self.assertNotIn("~/.claude", text)
                        self.assertEqual(executable_publication(text), [])
                        self.assertEqual(positive_publication_claims(text), [])
                contracts = list(entries.glob("agentic-loop-t3*/references/dispatch.md"))
                self.assertEqual(len(contracts), 6)
                for path in contracts:
                    contract = path.read_text()
                    for expected in ("launch fields", 'role: "review"', 'interactionMode: "plan"',
                                     'runtimeMode: "auto-accept-edits"', 'runtimeMode: "auto"',
                                     "same checkout", "changed-inputs", "post-run"):
                        self.assertIn(expected, contract)
                limits = (entries / "agentic-loop-t3/references/limits.md").read_text()
                self.assertIn("local draft ready", limits)
                self.assertIn("Role boundaries and trust", limits)

    def test_rendered_skill_text_and_source_docs(self):
        with tempfile.TemporaryDirectory(prefix="access render ") as td:
            out = Path(td)
            for host, slug in (("t3code", "agentic-loop-t3"), ("cursor", "cursor-agentic-loop")):
                target = out / host
                skill_pack.render(target, host, slug, "S", slug + " resume", "profile note")
                main = target / slug
                limits = (main / "references/limits.md").read_text()
                with self.subTest(host=host):
                    self.assertIn("| 9 | `verify-gate.py check` green and local draft ready, or user stops |",
                                  limits)
                    self.assertNotIn("PR created", limits)
                    self.assertIn("Role boundaries and trust", limits)
                    self.assertIn("post-run detection", limits)
                    self.assertIn("Human publication is outside the loop", limits)
                    for skill in target.glob("*/SKILL.md"):
                        text = skill.read_text()
                        self.assertIn(slug, text)
                        self.assertEqual(executable_publication(text), [])
                        self.assertEqual(positive_publication_claims(text), [])
                    docs = (main.parent / (slug + "-docs-pr") / "SKILL.md").read_text()
                    self.assertIn("local draft", docs)
                    self.assertIn("human", docs.lower())
                    self.assertNotIn("{{", docs)
                    self.assertEqual(executable_publication(docs), [])
                    exec_text = (main.parent / (slug + "-plan-exec") / "SKILL.md").read_text()
                    self.assertIn("Never push and never create a PR/MR", exec_text)

        link = ROOT / "claude/skills/agentic-loop/references/limits.md"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../../../../skills/agentic-loop/references/limits.md")
        self.assertTrue(link.is_file())
        canonical = (ROOT / "skills/agentic-loop/references/limits.md").read_text()
        self.assertEqual(canonical.count("local draft ready"), 1)
        self.assertEqual(canonical.count("| 9 |"), 1)

        for path in sorted((ROOT / "claude/skills").glob("agentic-loop*/SKILL.md")) + [
                ROOT / "claude/skills/agentic-loop/references/context-discipline.md"]:
            text = path.read_text()
            with self.subTest(claude_doc=str(path.relative_to(ROOT))):
                self.assertEqual(executable_publication(text), [])
                body = text.split("\n---\n", 1)[1] if text.startswith("---\n") else text
                self.assertEqual(positive_publication_claims(body), [])
                self.assertNotRegex(body, r"(?i)push(?:es|ing)?(?: with user consent| and open)")
                self.assertNotIn("Push & PR", body)
                self.assertNotIn("opens a pull request", body)
        docs_skill = (ROOT / "claude/skills/agentic-loop-docs-pr/SKILL.md").read_text()
        self.assertIn("Never publish from the loop", docs_skill)
        self.assertIn("local draft", docs_skill)
        self.assertIn("human", docs_skill.lower())
        review = (ROOT / "claude/skills/agentic-loop-review/SKILL.md").read_text()
        self.assertIn("inspection tools only", review)
        self.assertIn("reviewers do not run git", review)
        self.assertIn("changed-inputs", review)
        self.assertNotIn("Run `git diff`", review)

        for path in [ROOT / "README.md", ROOT / "t3code/README.md", ROOT / "cursor/README.md"]:
            text = path.read_text()
            with self.subTest(readme=str(path.relative_to(ROOT))):
                self.assertIn("local draft", text)
                self.assertIn("human", text.lower())
                self.assertNotIn("creates a PR or pushes with", text)
                lowered = text.lower()
                self.assertTrue("preventive" in lowered and "post-run detection" in lowered)
                self.assertIn("advisory", lowered)
        readme = (ROOT / "README.md").read_text()
        self.assertIn("## Local draft and trust layers", readme)
        self.assertIn("Publishing a new version (maintainer workflow)", readme)
        self.assertIn("./sync-from-local.sh", readme)
        self.assertIn("./release.sh", readme)
        agents_guide = " ".join((ROOT / "AGENTS.md").read_text().split())
        self.assertIn("never create a PR/MR or push, even with consent", agents_guide)
        self.assertIn("preventive host controls", agents_guide)
        self.assertIn("post-run detection", agents_guide)
        self.assertIn("maintainer workflows keep their own release and sync commands", agents_guide)

    def test_review_agents_fail_closed_without_shell_fallback(self):
        review = (ROOT / "claude/skills/agentic-loop-review/SKILL.md").read_text()
        ref = (ROOT / "claude/skills/agentic-loop-review/references/reviewers.md").read_text()
        self.assertIn("fail closed", review.lower())
        self.assertIn("fail closed", ref.lower())
        self.assertNotRegex(review, r"(?i)fallback[^\n]*general-purpose")
        self.assertNotIn("fallback: `general-purpose`", review)
        self.assertNotRegex(ref, r"(?i)subagent_type|general-purpose\s*\+|`model:")
        self.assertIn("comparison.patch", review)
        self.assertIn("comparison.patch", ref)
        inputs = [line for line in review.splitlines() if "Reviewer inputs" in line][0]
        self.assertNotIn("git diff", inputs)
        self.assertNotIn("git ls-files", inputs)
        self.assertNotRegex(ref, r"(?i)run git diff|git ls-files|git diff|git status")
        self.assertNotIn("Run `git", ref)

    def test_implementer_never_writes_plan_or_progress(self):
        exec_text = (ROOT / "claude/skills/agentic-loop-plan-exec/SKILL.md").read_text()
        prompt = (ROOT / "claude/skills/agentic-loop-plan-exec/references/task-prompt.md").read_text()
        impl = (ROOT / "agents/agentic-loop-implementer.md").read_text()
        self.assertIn("Only after the batch gate is green, the parent marks `[x]`", exec_text)
        self.assertIn("Never mark or append before green", exec_text)
        self.assertNotIn("verify its `[x]` checkboxes", exec_text)
        self.assertNotIn("Unless `PARALLEL: true`", exec_text)
        self.assertNotIn("Unless `PARALLEL: true`", impl)
        self.assertNotIn("Unless parallel mode", prompt)
        for text in (prompt, impl):
            self.assertIn("Never write `PLAN_FILE_PATH` or `PROGRESS_FILE`", text)
            self.assertIn("owns both exclusively", text)
            self.assertNotIn("otherwise \"in progress.md\"", text)
            self.assertNotIn("immediately", text)


class Transitions(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory(prefix="access transitions ")
        self.addCleanup(td.cleanup)
        self.home = Path(td.name).resolve()
        env = patch.dict(os.environ, {"HOME": str(self.home), "T3CODE_HOME": str(self.home / "desktop"),
                                      "CODEX_HOME": str(self.home / "custom home"),
                                      "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        for key in ("CLAUDE_HOME", "CLAUDE_LOOP_TELEMETRY_DIR", "CLAUDE_LOOP_ANALYTICS_DIR"):
            os.environ.pop(key, None)
        self.config = routes.t3_home() / "userdata/settings.json"
        write_json(self.config, {"providerInstances": {"existing": {"driver": "other"}}, "other": 12})
        self.skills = self.home / "custom home/skills"
        self.base = routes.runtime_home()
        self.base.mkdir(parents=True)
        self.project = self.home / "project"
        self.project.mkdir()
        self.spec = routes.profile("default")
        for name, data in catalogs(self.spec).items():
            write_json(routes.t3_home() / "caches" / (name + ".json"), data)
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        (self.project / ".gitignore").write_text(".llm/\n__pycache__/\n*.pyc\n")
        (self.project / "ok").write_text("base\n")
        plan = self.project / "docs/plans/plan.md"
        plan.parent.mkdir(parents=True)
        plan.write_text("# Plan\n")
        self.git("add", ".gitignore", "ok", "docs/plans/plan.md")
        self.git("commit", "-q", "-m", "base")
        self.install()
        parent = self.spec["targets"]["parent"]
        self.parent = ["--provider", parent["instance"], "--model", parent["model"]]
        self.state("init", "--session", "fixture", "--t3", *self.parent, "--plan", "docs/plans/plan.md")
        self.write_cfg("test -f ok")
        self.command("verify-gate", "run")

    def git(self, *args):
        proc = subprocess.run(["git", *args], cwd=self.project, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, (args, proc.stdout, proc.stderr))

    def install(self):
        with patch.object(providers, "check_gateway", side_effect=AssertionError), \
                patch.object(setup, "ensure_token", side_effect=AssertionError), \
                patch("subprocess.run", side_effect=AssertionError):
            return installer.install(installer.read_install(), self.spec)

    def write_cfg(self, cmd):
        path = self.project / ".llm/verify.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"steps": [{"name": "test", "cmd": cmd}]}))

    def command(self, tool, *args, success=True):
        runtime = self.base / "current"
        folder = "hooks" if tool == "telemetry-report" else "bin"
        path = runtime / folder / (tool + ".py")
        proc = subprocess.run([sys.executable, str(path), *args], cwd=self.project,
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode == 0, success, (args, proc.stdout, proc.stderr))
        return proc.stdout

    def state(self, *args, **kwargs):
        return self.command("loop-state", *args, **kwargs)

    def shown(self):
        return json.loads(self.state("show", "--json"))

    def gate_run(self, label="5"):
        self.command("verify-gate", "run", "--label", label)

    def test_scoped_implementation_and_clean_review_are_accepted(self):
        self.state("start", "4")
        job = json.loads(self.state("t3-dispatch", "4-task1", "implementer"))
        self.assertEqual(job["access"], "scoped-write")
        self.assertEqual(job["launch"], {"role": "implementation", "interactionMode": "default",
                                         "runtimeMode": "auto",
                                         "mode": "async", "isolation": "shared"})
        self.assertNotIn("inputs", self.shown()["t3"]["jobs"]["4-task1"])
        self.state("t3-record", "4-task1", "running", "--task-id", "impl-1")
        (self.project / "ok").write_text("changed by implementer\n")
        self.state("t3-record", "4-task1", "done", "--task-id", "impl-1", "--tools", "4", "--first-edit", "2")
        self.assertEqual(self.shown()["status"], "in_progress")
        self.gate_run("4.5")
        self.state("finish", "4", "--note", "batch accepted")
        self.state("start", "4.5")
        self.gate_run("4.5")
        self.state("finish", "4.5", "--note", "gate green")

        self.state("start", "5")
        review = json.loads(self.state("t3-dispatch", "5-quality", "quality"))
        self.assertEqual(review["access"], "read-only")
        self.assertEqual(review["launch"], {"role": "review", "interactionMode": "plan",
                                            "runtimeMode": "auto-accept-edits",
                                            "mode": "async", "isolation": "shared"})
        reserved = self.shown()["t3"]["jobs"]["5-quality"]
        self.assertIn("inputs", reserved)
        self.assertEqual(reserved["inputs"]["plan"], dispatch.input_snapshot(
            self.project, "docs/plans/plan.md")["plan"])
        self.state("t3-record", "5-quality", "done", "--task-id", "quality-1", "--input-tokens", "9")
        state = self.shown()
        self.assertEqual(state["t3"]["jobs"]["5-quality"]["status"], "done")
        self.assertNotIn("changedInputs", state["t3"]["jobs"]["5-quality"])
        self.assertEqual(state["status"], "in_progress")
        self.state("finish", "5", "--note", "clean review accepted")

    def test_plan_edit_blocks_review_until_discard_reconcile_and_fresh_review(self):
        self.state("start", "5")
        json.loads(self.state("t3-dispatch", "plan-review", "quality"))
        (self.project / "docs/plans/plan.md").write_text("# Plan changed during review\n")
        result = json.loads(self.state("t3-record", "plan-review", "done", "--task-id", "r1"))
        self.assertEqual(result["status"], "changed-inputs")
        self.assertTrue(result["changedInputs"])
        state = self.shown()
        self.assertEqual(state["status"], "blocked")
        self.assertIn("review inputs changed", state["blocked_reason"])
        self.assertEqual(state["t3"]["jobs"]["plan-review"]["status"], "changed-inputs")
        self.state("start", "5", success=False)
        self.state("done", success=False)
        self.state("finish", "5", "--note", "stale", success=False)
        self.state("t3-reconcile", "plan-review", "--discard", "--reason", "plan changed", success=False)
        self.state("t3-reconcile", "plan-review", "--replacement", "plan-review",
                   "--reason", "cannot credit", success=False)
        self.state("t3-reconcile", "plan-review", "--discard", "--reason", "plan changed",
                   *self.parent)
        state = self.shown()
        self.assertTrue(state["t3"]["jobs"]["plan-review"]["resolution"]["discarded"])
        self.state("start", "5")
        self.gate_run("5")
        fresh = json.loads(self.state("t3-dispatch", "plan-review-2", "quality"))
        self.assertEqual(fresh["access"], "read-only")
        self.state("t3-record", "plan-review-2", "done", "--task-id", "r2")
        self.assertEqual(self.shown()["t3"]["jobs"]["plan-review-2"]["status"], "done")
        self.assertEqual(self.shown()["status"], "in_progress")
        self.state("done", success=False)
        self.state("finish", "5", "--note", "fresh review accepted")
        self.state("done")

    def test_untracked_and_tracked_code_changes_block_review(self):
        self.state("start", "5")
        self.state("t3-dispatch", "untracked", "quality")
        (self.project / "new_module.py").write_text("value = 1\n")
        result = json.loads(self.state("t3-record", "untracked", "done", "--task-id", "u1"))
        self.assertEqual(result["status"], "changed-inputs")
        self.assertEqual(self.shown()["status"], "blocked")
        self.state("t3-reconcile", "untracked", "--discard", "--reason", "untracked file appeared",
                   *self.parent)
        self.gate_run("5")
        self.state("start", "5")
        self.state("t3-dispatch", "tracked", "quality")
        (self.project / "ok").write_text("base changed during review\n")
        result = json.loads(self.state("t3-record", "tracked", "done", "--task-id", "t1"))
        self.assertEqual(result["status"], "changed-inputs")
        self.assertEqual(self.shown()["status"], "blocked")
        self.state("t3-reconcile", "tracked", "--discard", "--reason", "tracked edit during review",
                   *self.parent)
        self.gate_run("5")
        self.state("start", "5")
        self.state("t3-dispatch", "clean", "quality")
        self.state("t3-record", "clean", "done", "--task-id", "c1")
        self.assertEqual(self.shown()["status"], "in_progress")
        self.state("finish", "5", "--note", "clean review accepted")

    def test_mismatch_precedence_and_unchanged_excluded_scratch(self):
        self.state("start", "7")
        self.state("t3-dispatch", "review", "external-review")
        (self.project / "ok").write_text("edited during review\n")
        self.state("t3-record", "review", "done", "--task-id", "r1", "--provider", "other",
                   success=False)
        state = self.shown()
        job = state["t3"]["jobs"]["review"]
        self.assertEqual(job["status"], "mismatch")
        self.assertTrue(job["changedInputs"])
        self.assertEqual(state["status"], "blocked")
        self.assertIn("observed T3 route differs", state["blocked_reason"])
        self.state("t3-reconcile", "review", "--replacement", "review", "--reason", "wrong route",
                   *self.parent, success=False)
        self.state("t3-reconcile", "review", "--discard", "--reason", "wrong route and changed tree",
                   *self.parent)
        self.gate_run("7")
        self.state("start", "7")
        self.state("t3-dispatch", "clean", "external-review")
        (self.project / "docs/agentic/fixture").mkdir(parents=True, exist_ok=True)
        (self.project / "docs/agentic/fixture/progress.md").write_text("scratch\n")
        (self.project / ".llm/scratch.txt").write_text("scratch\n")
        self.state("t3-record", "clean", "done", "--task-id", "r2")
        self.assertEqual(self.shown()["t3"]["jobs"]["clean"]["status"], "done")
        self.assertEqual(self.shown()["status"], "in_progress")

    def test_failed_partial_cancelled_outcomes_are_preserved_and_reconciled(self):
        self.state("start", "4")
        self.state("t3-dispatch", "partial-job", "implementer")
        self.state("t3-record", "partial-job", "partial", "--task-id", "p1", "--tools", "200")
        self.state("t3-dispatch", "failed-job", "implementer")
        self.state("t3-record", "failed-job", "failed", "--task-id", "f1")
        self.state("t3-dispatch", "cancelled-job", "implementer")
        self.state("t3-record", "cancelled-job", "cancelled")
        self.state("t3-dispatch", "replacement-job", "implementer")
        self.state("t3-record", "replacement-job", "done", "--task-id", "d1")
        jobs = self.shown()["t3"]["jobs"]
        self.assertEqual([jobs[key]["status"] for key in
                          ("partial-job", "failed-job", "cancelled-job", "replacement-job")],
                         ["partial", "failed", "cancelled", "done"])
        self.state("done", success=False)
        self.state("finish", "4", "--note", "unresolved", success=False)
        self.state("t3-reconcile", "partial-job", "--replacement", "replacement-job",
                   "--reason", "budget reached, replacement validated")
        self.state("t3-reconcile", "failed-job", "--discard", "--reason", "failed attempt discarded")
        self.state("t3-reconcile", "cancelled-job", "--replacement", "replacement-job",
                   "--reason", "cancelled attempt superseded")
        jobs = self.shown()["t3"]["jobs"]
        self.assertEqual(jobs["partial-job"]["resolution"]["replacement"], "replacement-job")
        self.assertTrue(jobs["failed-job"]["resolution"]["discarded"])
        self.assertEqual(jobs["cancelled-job"]["resolution"]["replacement"], "replacement-job")
        self.assertEqual(jobs["cancelled-job"]["status"], "cancelled")
        self.gate_run("4.5")
        self.state("finish", "4", "--note", "reconciled outcomes accepted")
        self.state("done")


if __name__ == "__main__":
    unittest.main()
