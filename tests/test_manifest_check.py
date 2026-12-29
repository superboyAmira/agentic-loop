"""Read-only validation of .llm/manifest.json through `verify-gate.py manifest`."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GATE = ROOT / "bin/verify-gate.py"


class ManifestCheck(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "repository"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "CURSOR_", "GIT_"))}
        self.env.update(HOME=str(self.home), CLAUDE_LOOP_ANALYTICS_DIR=str(self.home / "metrics"),
                        GIT_CONFIG_NOSYSTEM="1")
        self.llm = self.root / ".llm"
        self.manifest = self.llm / "manifest.json"
        (self.root / "README.md").write_text("# Demo\n")
        (self.root / "src").mkdir()
        (self.root / "src/main.py").write_text("print('hi')\n")

    def gate(self, *args):
        return subprocess.run([sys.executable, str(GATE), "--root", str(self.root), "manifest", *args],
                              cwd=str(self.root), env=self.env, text=True, capture_output=True)

    def write(self, payload):
        self.llm.mkdir(parents=True, exist_ok=True)
        text = payload if isinstance(payload, str) else json.dumps(payload)
        self.manifest.write_text(text)

    def result(self, expect=0):
        proc = self.gate()
        self.assertEqual(proc.returncode, expect, proc.stdout + proc.stderr)
        return json.loads(proc.stdout)

    def rules(self, payload):
        self.write(payload)
        return [e["rule"] for e in self.result(1)["errors"]]

    def snapshot(self):
        entries = []
        for dirpath, dirnames, filenames in os.walk(str(self.root)):
            dirnames.sort()
            for name in sorted(dirnames) + sorted(filenames):
                path = os.path.join(dirpath, name)
                st = os.lstat(path)
                entries.append((os.path.relpath(path, str(self.root)), st.st_size, st.st_mtime_ns))
        return entries

    def test_valid_documents_schema(self):
        self.write({"version": 1, "generated": "2026-01-01", "module": "demo",
                    "documents": [{"id": "readme", "path": "README.md", "title": "Overview",
                                   "summary": "Demo", "tags": ["overview"], "related": ["main"]}]})
        res = self.result(0)
        self.assertTrue(res["ok"])
        self.assertEqual((res["documents"], res["entrypoints"], res["errors"]), (1, 0, []))

    def test_valid_entrypoints_schema(self):
        self.write({"version": 1, "module": "demo", "entrypoints": [
            {"id": "main", "path": "src/main.py", "title": "CLI entry"},
            {"id": "src", "path": "src", "title": "Source root"}]})
        res = self.result(0)
        self.assertTrue(res["ok"])
        self.assertEqual((res["documents"], res["entrypoints"]), (0, 2))

    def test_valid_combined_schema(self):
        self.write({"version": 1, "documents": [{"id": "readme", "path": "README.md", "title": "Overview"}],
                    "entrypoints": [{"id": "main", "path": "src/main.py", "title": "CLI"}]})
        res = self.result(0)
        self.assertEqual((res["documents"], res["entrypoints"]), (1, 1))

    def test_missing_manifest(self):
        self.assertFalse(self.llm.exists())
        res = self.result(1)
        self.assertFalse(res["ok"])
        self.assertEqual([e["rule"] for e in res["errors"]], ["missing-manifest"])
        self.assertFalse(self.llm.exists(), "the check must not create .llm")

    def test_missing_root_and_missing_manifest_file(self):
        proc = subprocess.run([sys.executable, str(GATE), "--root", str(self.home / "absent"), "manifest"],
                              cwd=str(self.home), env=self.env, text=True, capture_output=True)
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual([e["rule"] for e in json.loads(proc.stdout)["errors"]], ["missing-manifest"])
        self.assertFalse((self.home / "absent").exists())
        self.llm.mkdir()
        self.assertEqual([e["rule"] for e in self.result(1)["errors"]], ["missing-manifest"])

    def test_missing_path(self):
        self.write({"documents": [{"id": "gone", "path": "docs/gone.md", "title": "Gone"}]})
        res = self.result(1)
        self.assertEqual([e["rule"] for e in res["errors"]], ["missing-path"])
        self.assertEqual(res["errors"][0]["path"], "docs/gone.md")
        self.assertEqual(res["errors"][0]["id"], "gone")

    def test_missing_entrypoint_path(self):
        self.write({"entrypoints": [{"id": "cli", "path": "bin/cli", "title": "CLI"}]})
        self.assertEqual([e["rule"] for e in self.result(1)["errors"]], ["missing-path"])

    def test_document_must_be_a_file(self):
        self.write({"documents": [{"id": "src", "path": "src", "title": "Source"}]})
        self.assertEqual([e["rule"] for e in self.result(1)["errors"]], ["invalid-path"])

    def test_explicit_directory_references(self):
        self.write({"documents": [{"id": "src", "path": "src/", "title": "Source tree"}]})
        self.assertTrue(self.result()["ok"])
        for value, rule in (("src//", "invalid-path"), ("README.md/", "invalid-path"),
                            ("missing/", "missing-path"), ("src/../", "invalid-path")):
            with self.subTest(path=value):
                self.assertEqual(self.rules({"documents": [{"id": "x", "path": value, "title": "X"}]}), [rule])

    def test_git_metadata_via_symlink(self):
        (self.root / ".git").mkdir()
        (self.root / ".git" / "config").touch()
        (self.root / "indirect").symlink_to(".git")
        self.assertEqual(self.rules({"documents": [{"id": "x", "path": "indirect/config", "title": "X"}]}),
                         ["invalid-path"])

    def test_invalid_paths(self):
        bad = ["/etc/passwd", "../outside.md", "src/../README.md", "./README.md", "src//main.py",
               ".git/config", "", "  ", "a\x00b"]
        for value in bad:
            with self.subTest(path=value):
                self.assertEqual(self.rules({"documents": [{"id": "x", "path": value, "title": "X"}]}),
                                 ["schema"] if not value.strip() else ["invalid-path"])

    def test_symlink_escape_rejected(self):
        outside = self.home / "secret.md"
        outside.write_text("secret\n")
        os.symlink(str(outside), str(self.root / "leak.md"))
        self.write({"documents": [{"id": "leak", "path": "leak.md", "title": "Leak"}]})
        res = self.result(1)
        self.assertEqual([(e["rule"], e["path"]) for e in res["errors"]], [("escape", "leak.md")])

    def test_symlinked_directory_escape_rejected(self):
        outside = self.home / "outside-dir"
        outside.mkdir()
        (outside / "main.py").write_text("x\n")
        os.symlink(str(outside), str(self.root / "linked"))
        self.write({"entrypoints": [{"id": "ext", "path": "linked/main.py", "title": "External"}]})
        self.assertEqual([e["rule"] for e in self.result(1)["errors"]], ["escape"])

    def test_schema_errors_reported_per_entry(self):
        self.write({"version": "1", "documents": "nope", "entrypoints": ["src/main.py"]})
        errors = self.result(1)["errors"]
        rules = [e["rule"] for e in errors]
        self.assertEqual(rules.count("schema"), 3)
        self.assertEqual([(e.get("field"), e.get("section"), e.get("index")) for e in errors],
                         [("version", None, None), (None, "documents", None), (None, "entrypoints", 0)])

    def test_entry_field_types_and_duplicate_ids(self):
        self.write({"documents": [
            {"id": "a", "path": "README.md", "title": "A", "tags": "overview", "related": [1]},
            {"id": "a", "path": "src/main.py", "title": "B", "summary": 3}]})
        errors = self.result(1)["errors"]
        rules = [e["rule"] for e in errors]
        self.assertEqual(rules.count("schema"), 3)
        self.assertEqual(rules.count("duplicate-id"), 1)
        self.assertEqual([(e["rule"], e.get("field"), e.get("section"), e.get("index"), e.get("id")) for e in errors],
                         [("schema", "tags", "documents", 0, "a"), ("schema", "related", "documents", 0, "a"),
                          ("duplicate-id", None, "documents", 1, "a"), ("schema", "summary", "documents", 1, "a")])

    def test_manifest_symlink_escape(self):
        outside = self.home / "outside.json"
        outside.write_text(json.dumps({"documents": [{"id": "r", "path": "README.md", "title": "R"}]}))
        self.llm.mkdir()
        os.symlink(str(outside), str(self.manifest))
        self.assertEqual([e["rule"] for e in self.result(1)["errors"]], ["escape"])

    def test_manifest_symlink_cycle_read_only_nonzero(self):
        self.llm.mkdir()
        os.symlink("loop.json", str(self.manifest))
        os.symlink("manifest.json", str(self.llm / "loop.json"))
        before = self.snapshot()
        proc = self.gate()
        self.assertNotEqual(proc.returncode, 0)
        res = json.loads(proc.stdout)
        self.assertFalse(res["ok"])
        self.assertTrue(res["errors"])
        self.assertIn(res["errors"][0]["rule"], ("invalid-path", "unreadable"))
        self.assertEqual(before, self.snapshot())

    def test_root_must_declare_section(self):
        for payload in ([], {"version": 1, "module": "demo"}):
            with self.subTest(payload=payload):
                self.assertEqual(self.rules(payload), ["schema"])

    def test_non_json_manifest(self):
        self.write("{not json")
        self.assertEqual(self.rules("{not json"), ["invalid-json"])

    def test_directory_and_invalid_utf8_are_unreadable(self):
        self.manifest.mkdir(parents=True)
        for kind in ("directory", "bytes"):
            if kind == "bytes":
                self.manifest.rmdir()
                self.manifest.write_bytes(b"\xff")
            with self.subTest(kind=kind):
                before = self.snapshot()
                self.assertEqual(self.result(1)["errors"][0]["rule"], "unreadable")
                self.assertEqual(before, self.snapshot())

    def test_manifest_checks_do_not_require_loop_ownership(self):
        entry = {"id": "doc", "path": "README.md", "title": "Overview"}
        self.write({"documents": [entry], "entrypoints": [entry]})
        state = self.llm / "loop-state.json"
        state.write_text(json.dumps({"session": "unrelated", "client": "t3", "run_id": "other"}))
        before = self.snapshot()
        self.assertTrue(self.result()["ok"])
        self.assertEqual(before, self.snapshot())
        self.assertFalse((self.llm / "t3.lock").exists())

    def test_schema_rejects_invalid_metadata(self):
        for key, value in (("version", True), ("module", 5)):
            with self.subTest(key=key):
                self.assertEqual(self.rules({key: value, "documents": []}), ["schema"])
        entry = {"id": "doc", "path": "README.md", "title": 3}
        self.assertIn("schema", self.rules({"entrypoints": [entry]}))

    def test_command_writes_nothing(self):
        self.write({"documents": [{"id": "readme", "path": "README.md", "title": "Overview"}]})
        before = self.snapshot()
        self.assertEqual(self.result(0)["ok"], True)
        self.assertEqual(self.snapshot(), before)
        self.write({"documents": [{"id": "gone", "path": "gone.md", "title": "Gone"}]})
        broken = self.snapshot()
        self.assertEqual(self.result(1)["ok"], False)
        self.assertEqual(self.snapshot(), broken)
        self.assertEqual(sorted(os.listdir(str(self.llm))), ["manifest.json"])
        self.assertFalse((self.llm / "verify").exists())
        self.assertFalse((self.llm / "loop-state.json").exists())

    def test_live_manifest_index_is_valid(self):
        proc = subprocess.run([sys.executable, str(GATE), "--root", str(ROOT), "manifest"],
                              cwd=str(ROOT), text=True, capture_output=True)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        res = json.loads(proc.stdout)
        self.assertTrue(res["ok"], res["errors"])
        self.assertGreater(res["documents"], 0)
        docs = json.loads((ROOT / ".llm/manifest.json").read_text())["documents"]
        index = {entry["id"]: entry for entry in docs}
        for doc in docs:
            self.assertFalse(set(doc.get("related", [])) - index.keys(), doc["id"])
        self.assertIn("manifest", index["verify-gate-bin"]["summary"])
        self.assertIn("human", index["skill-docs-pr"]["summary"])

    def test_docs_document_the_command(self):
        gate_doc = (ROOT / "claude/skills/agentic-loop/references/verify-gate.md").read_text()
        self.assertIn("python3 $G manifest", gate_doc)
        self.assertIn("## Manifest check", gate_doc)
        for rel in ("agents/agentic-loop-bootstrap.md",
                    "claude/skills/agentic-loop/references/step-minus-one.md"):
            text = (ROOT / rel).read_text()
            with self.subTest(doc=rel):
                self.assertIn("verify-gate.py manifest", text)
                self.assertIn("AGENTS.md", text)
                self.assertIn("never auto-publish", text)


if __name__ == "__main__":
    unittest.main()
