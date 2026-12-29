"""Offline regression tests for the held-out calibration CLI (evals/calibrate.py).

Synthetic local Git repositories only: no real project data, no network, no model calls.
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
CALIBRATE = ROOT / "evals" / "calibrate.py"
EVAL = ROOT / "bin" / "eval.py"

_spec = importlib.util.spec_from_file_location("agentic_calibrate", CALIBRATE)
cal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cal)

GO = shutil.which("go")
GO_MOD = "module example.com/calib\n\ngo 1.21\n"
SENTINEL_CRED = "s3cr3t-eval-origin-token"

A_FIXED = '''package foo

func Add(a, b int) int { return a + b }
'''
A_BROKEN = '''package foo

func Add(a, b int) int { return a - b }
'''
A_TEST = '''package foo

import "testing"

func TestAdd(t *testing.T) {
	if got := Add(2, 3); got != 5 {
		t.Fatalf("Add(2, 3) = %d, want 5", got)
	}
}
'''
B_FIXED = '''package foo

func Mul(a, b int) int { return a * b }
'''
B_BROKEN = '''package foo

func Mul(a, b int) int { return a + b }
'''
B_TEST = '''package foo

import "testing"

func TestMul(t *testing.T) {
	if got := Mul(2, 3); got != 6 {
		t.Fatalf("Mul(2, 3) = %d, want 6", got)
	}
}
'''


def git(cwd, *args):
    env = dict(os.environ, GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="t@example.com",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    p = subprocess.run(["git", *args], cwd=str(cwd), env=env, capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), p.stderr))
    return p.stdout.strip()


def run_acceptance(commands, cwd):
    for cmd in commands:
        for_here = dict(os.environ, GIT_CEILING_DIRECTORIES=str(Path(cwd).parent))
        p = subprocess.run(cmd, cwd=str(cwd), shell=True, executable=shutil.which("bash"),
                           capture_output=True, text=True, env=for_here, timeout=180)
        if p.returncode != 0:
            return p.returncode, p.stdout + p.stderr
    return 0, ""


class CalibrationModule(unittest.TestCase):
    def test_module_importable(self):
        self.assertIsNotNone(cal)

    def test_cli_requires_explicit_arguments(self):
        proc = subprocess.run([sys.executable, str(CALIBRATE)], capture_output=True, text=True, timeout=60)
        self.assertNotEqual(proc.returncode, 0)


class CalibrationBase(unittest.TestCase):
    """Fixture shared by Go-independent and Go-dependent calibration cases."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.repo = self.tmp / "repo"
        self.home = self.tmp / "home"
        self.plan = self.tmp / "plan.md"
        self.plan.write_text("# Plan\n\nFix Add.\n")
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.write("go.mod", GO_MOD)
        self.write("internal/foo/a.go", A_BROKEN)
        self.write("internal/foo/a_test.go", A_TEST)
        self.parent = self.commit("parent bug")
        self.write("internal/foo/a.go", A_FIXED)
        self.fixed = self.commit("fix Add")

    def write(self, rel, content):
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def commit(self, message):
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", message)
        return git(self.repo, "rev-parse", "HEAD")

    def cli(self, *extra, defaults=True, cwd=None, env=None):
        args = [sys.executable, str(CALIBRATE), "--repo", str(self.repo), "--home", str(self.home),
                "--plan", str(self.plan)]
        if defaults:
            args += ["--id", "case-one", "--revision", self.fixed, "--package", "internal/foo",
                     "--file", "internal/foo/a_test.go", "--test", "TestAdd"]
        args += list(extra)
        return subprocess.run(args, cwd=str(cwd or self.tmp), env=env, capture_output=True, text=True,
                              timeout=300)

    def case_dir(self, cid="case-one"):
        return self.home / "cases" / cid

    def assert_no_case(self, cid="case-one"):
        self.assertFalse(self.case_dir(cid).exists())
        cases = self.home / "cases"
        if cases.exists():
            self.assertEqual(list(cases.iterdir()), [])

    def export_tree(self, revision):
        dest = self.tmp / ("tree-" + revision[:10] + "-" + str(len(list(self.tmp.glob("tree-*")))))
        dest.mkdir()
        proc = subprocess.run(["git", "-C", str(self.repo), "archive", "--format=tar", revision],
                              capture_output=True, check=True)
        subprocess.run(["tar", "-xf", "-", "-C", str(dest)], input=proc.stdout, check=True)
        return dest


@unittest.skipUnless(GO, "Go toolchain not available")
class Calibration(CalibrationBase):
    def test_red_green_calibration_and_acceptance(self):
        git(self.repo, "remote", "add", "origin",
            "https://user:" + SENTINEL_CRED + "@example.com/calib.git")
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        cdir = self.case_dir()
        case = json.loads((cdir / "case.json").read_text())
        self.assertEqual(case["id"], "case-one")
        self.assertEqual(Path(case["repo"]).resolve(), self.repo)
        self.assertIsNone(case["origin"])
        self.assertEqual(case["base_ref"], self.parent)
        self.assertTrue(isinstance(case["plan_name"], str) and case["plan_name"])
        self.assertIsInstance(case["notes"], str)
        self.assertTrue(case["recorded"])
        self.assertIsInstance(case["acceptance"], list)
        self.assertTrue(case["acceptance"])
        self.assertTrue(all(isinstance(c, str) and c.strip() for c in case["acceptance"]))
        self.assertTrue((cdir / "plan.md").is_file())
        self.assertEqual((cdir / "plan.md").read_text(), self.plan.read_text())
        self.assertEqual(sorted(p.name for p in (self.home / "cases").iterdir()), ["case-one"])
        for path in cdir.rglob("*"):
            if path.is_file():
                self.assertNotIn(SENTINEL_CRED, path.read_text(errors="replace"), str(path))
        self.assertNotIn(SENTINEL_CRED, (cdir / "case.json").read_text())

        fixed_tree = self.export_tree(self.fixed)
        code, out = run_acceptance(case["acceptance"], fixed_tree)
        self.assertEqual(code, 0, out)
        broken_tree = self.export_tree(self.parent)
        code, _ = run_acceptance(case["acceptance"], broken_tree)
        self.assertEqual(code, 1)
        empty_path = self.tmp / "empty-path"
        empty_path.mkdir()
        unavailable = subprocess.run([sys.executable, "-I", str(cdir / "check.py"), "--check"],
                                     cwd=fixed_tree, env=dict(os.environ, PATH=str(empty_path)),
                                     capture_output=True, timeout=30)
        self.assertEqual(unavailable.returncode, 2, unavailable.stderr)

        # The held-out check is independent of the candidate tree's own test file.
        for rel in ("internal/foo/a_test.go",):
            (fixed_tree / rel).write_text("package foo\n")
            (broken_tree / rel).write_text("package foo\n")
        code, out = run_acceptance(case["acceptance"], fixed_tree)
        self.assertEqual(code, 0, out)
        code, _ = run_acceptance(case["acceptance"], broken_tree)
        self.assertNotEqual(code, 0)

    def test_acceptance_checks_test_ownership_on_replay(self):
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        case = json.loads((self.case_dir() / "case.json").read_text())
        tree = self.export_tree(self.fixed)
        # A passing definition in an unprotected test file cannot satisfy the check: the
        # protected held-out file is overlaid and duplicate declarations are rejected.
        (tree / "internal/foo/a_test.go").write_text("package foo\n")
        (tree / "internal/foo/a.go").write_text(A_BROKEN)
        (tree / "internal/foo/extra_test.go").write_text(A_TEST)
        code, out = run_acceptance(case["acceptance"], tree)
        self.assertNotEqual(code, 0, out)
        # A duplicate definition also invalidates a working fix.
        (tree / "internal/foo/a.go").write_text(A_FIXED)
        (tree / "internal/foo/extra_test.go").write_text(
            "package foo\n\nimport \"testing\"\n\nfunc TestAdd(t *testing.T) { Undefined() }\n")
        code, out = run_acceptance(case["acceptance"], tree)
        self.assertNotEqual(code, 0, out)
        # Deleting the protected file from the candidate tree is still restored by the overlay.
        (tree / "internal/foo/extra_test.go").unlink()
        (tree / "internal/foo/a_test.go").unlink()
        code, out = run_acceptance(case["acceptance"], tree)
        self.assertEqual(code, 0, out)

    def test_protected_test_can_use_shared_helpers(self):
        self.write("internal/foo/helpers_test.go", "package foo\nfunc expected() int { return 5 }\n")
        self.write("internal/foo/a_test.go", A_TEST.replace("got != 5", "got != expected()"))
        self.write("internal/foo/a.go", A_BROKEN)
        self.commit("shared helper")
        self.write("internal/foo/a.go", A_FIXED)
        self.fixed = self.commit("fix Add using shared fixture")
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_case_discoverable_by_eval_list(self):
        eval_home = self.tmp / "claude" / "agentic-loop" / "evals"
        proc = self.cli("--id", "listed-case", "--home", str(eval_home))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        env = dict(os.environ, CLAUDE_HOME=str(self.tmp / "claude"))
        listed = subprocess.run([sys.executable, str(EVAL), "list"], cwd=str(self.tmp), env=env,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn("listed-case", listed.stdout)
        self.assertIn(self.parent[:10], listed.stdout)

    def test_multiple_files_and_tests(self):
        self.write("internal/foo/b.go", B_BROKEN)
        self.write("internal/foo/b_test.go", B_TEST)
        self.write("internal/foo/c.go", A_BROKEN.replace("Add", "Sub"))
        self.write("internal/foo/c_test.go", A_TEST.replace("TestAdd", "TestSub").replace("Add(", "Sub(")
                         .replace("a + b", "a - b"))
        parent = self.commit("add Mul and Sub bugs")
        self.write("internal/foo/b.go", B_FIXED)
        self.write("internal/foo/c.go", A_FIXED.replace("Add", "Sub"))
        fixed = self.commit("fix Mul and Sub")
        proc = self.cli("--id", "multi", "--revision", fixed, "--package", "internal/foo",
                        "--file", "internal/foo/b_test.go", "--test", "TestMul",
                        "--file", "internal/foo/c_test.go", "--test", "TestSub", defaults=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        case = json.loads((self.case_dir("multi") / "case.json").read_text())
        self.assertEqual(case["base_ref"], parent)
        code, out = run_acceptance(case["acceptance"], self.export_tree(fixed))
        self.assertEqual(code, 0, out)
        code, _ = run_acceptance(case["acceptance"], self.export_tree(parent))
        self.assertNotEqual(code, 0)
        # Only fixing one of the two named regressions is not enough.
        half = self.export_tree(parent)
        (half / "internal/foo/b.go").write_text(B_FIXED)
        code, _ = run_acceptance(case["acceptance"], half)
        self.assertNotEqual(code, 0)

    def test_missing_test_name_rejected(self):
        proc = self.cli("--test", "TestDoesNotExist")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("observed", proc.stderr)
        self.assert_no_case()

    def test_test_defined_only_in_unprotected_file_rejected(self):
        self.write("internal/foo/a.go", A_BROKEN)
        self.write("internal/foo/b.go", B_BROKEN)
        self.write("internal/foo/b_test.go", B_TEST)
        self.commit("add Mul bug")
        self.write("internal/foo/a.go", A_FIXED)
        self.write("internal/foo/b.go", B_FIXED)
        fixed = self.commit("fix Mul")
        # TestMul passes on fixed and fails on parent, but lives in b_test.go which is not protected.
        proc = self.cli("--id", "unprotected", "--revision", fixed, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestAdd", "--test", "TestMul",
                        defaults=False)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("TestMul", proc.stderr)
        self.assert_no_case("unprotected")
        # An extra definition in the working checkout cannot grant ownership either.
        self.write("internal/foo/extra_test.go", B_TEST)
        proc = self.cli("--id", "unprotected-extra", "--revision", fixed, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestAdd", "--test", "TestMul",
                        defaults=False)
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("missing: TestMul", proc.stderr)
        self.assert_no_case("unprotected-extra")
        # Declaring b_test.go as protected alongside a_test.go accepts the same tests.
        proc = self.cli("--id", "protected", "--revision", fixed, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestAdd",
                        "--file", "internal/foo/b_test.go", "--test", "TestMul", defaults=False)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertTrue((self.case_dir("protected") / "held-out/internal/foo/b_test.go").is_file())

    def test_comments_strings_and_build_exclusions_do_not_define_tests(self):
        self.write("internal/foo/a_test.go", A_TEST + '''
// func TestCommented(t *testing.T) {}
const fake = "func TestQuoted(t *testing.T) {}"
func TestWrongSignature(x int) {}
''')
        self.write("internal/foo/a.go", A_FIXED)
        rev = self.commit("fake test definitions")
        for name, test in (("commented", "TestCommented"), ("quoted", "TestQuoted"),
                           ("signature", "TestWrongSignature")):
            proc = self.cli("--id", name, "--revision", rev, "--package", "internal/foo",
                            "--file", "internal/foo/a_test.go", "--test", test, defaults=False)
            self.assertNotEqual(proc.returncode, 0, test + ": " + proc.stdout)
            self.assert_no_case(name)
        # A test excluded by a build constraint in the protected file is not active.
        self.write("internal/foo/a_test.go", "//go:build ignore\n\n" + A_TEST.replace("TestAdd", "TestExcluded"))
        rev2 = self.commit("excluded test")
        proc = self.cli("--id", "excluded", "--revision", rev2, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestExcluded", defaults=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case("excluded")

    def test_subtest_coverage_is_preserved_on_replay(self):
        self.write("internal/foo/a_test.go", A_TEST.replace(
            "if got :=", 'if !Enabled() { return }; t.Run("sum", func(t *testing.T) { if got :='
        ).replace("\n}", "\n})\n}"))
        helper = "func Enabled() bool { return true }\n"
        self.write("internal/foo/a.go", A_BROKEN + helper)
        self.commit("exercise failing subtest")
        self.write("internal/foo/a.go", A_FIXED + helper)
        self.fixed = self.commit("fix subtest")
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stderr)
        tree = self.export_tree(self.fixed)
        (tree / "internal/foo/a.go").write_text(A_FIXED + helper.replace("true", "false"))
        case = json.loads((self.case_dir() / "case.json").read_text())
        code, out = run_acceptance(case["acceptance"], tree)
        self.assertNotEqual(code, 0, out)
        self.assertIn("subtest", out)

    def test_skipped_test_rejected(self):
        self.write("internal/foo/a_test.go", A_TEST + '''
func TestSkipped(t *testing.T) { t.Skip("not ready") }
''')
        self.write("internal/foo/a.go", A_FIXED)
        rev = self.commit("skip")
        proc = self.cli("--id", "skip", "--revision", rev, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestSkipped", defaults=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case("skip")
        # A skipped test mixed with a genuine regression is still rejected.
        proc = self.cli("--revision", rev, "--test", "TestSkipped")
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case()

    def test_build_failure_rejected(self):
        self.write("internal/foo/a.go", "package foo\n\nfunc Add(a, b int) int { return Undefined(a, b) }\n")
        rev = self.commit("broken build")
        proc = self.cli("--revision", rev)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case()

    def test_no_regression_when_test_passes_on_parent(self):
        self.write("README", "docs only\n")
        rev = self.commit("docs")
        self.write("internal/foo/a_test.go", A_TEST + '''
func TestAlways(t *testing.T) {}
''')
        self.write("README", "docs only, again\n")
        rev2 = self.commit("docs again")
        proc = self.cli("--id", "no-reg", "--revision", rev2, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestAlways", defaults=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case("no-reg")
        # Test that never passes on the fixed revision is also rejected.
        proc = self.cli("--id", "still-red", "--revision", rev, "--package", "internal/foo",
                        "--file", "internal/foo/a_test.go", "--test", "TestAdd", defaults=False)
        self.assertNotEqual(proc.returncode, 0)
        self.assert_no_case("still-red")

class CalibrationPolicy(CalibrationBase):
    """Go-independent rejection, path safety and failure-preservation cases."""

    def test_unsafe_paths_rejected(self):
        outside = self.tmp / "outside_test.go"
        outside.write_text(A_TEST)
        cases = [
            ("--file", "../outside_test.go"),
            ("--file", str(outside)),
            ("--file", "internal/foo/../../outside_test.go"),
            ("--file", "internal/other/a_test.go"),
            ("--file", "internal/foo/a.go"),
            ("--id", "../escape"),
            ("--id", "a/b"),
            ("--id", "bad id"),
            ("--id", ".hidden"),
            ("--package", "internal/../foo"),
            ("--package", "/internal/foo"),
            ("--test", "notATest"),
            ("--test", "Test bad"),
        ]
        for extra in cases:
            proc = self.cli(*extra)
            self.assertNotEqual(proc.returncode, 0, "expected rejection for %r" % (extra,))
        self.assertFalse((self.home / "escape").exists())
        self.assertFalse((self.home / "cases" / "escape").exists())
        cases_dir = self.home / "cases"
        if cases_dir.exists():
            self.assertEqual(list(cases_dir.iterdir()), [])
        self.assertFalse(self.home.is_symlink())

    def test_symlinked_cases_directory_is_rejected(self):
        outside = self.tmp / "elsewhere"
        outside.mkdir()
        self.home.mkdir()
        (self.home / "cases").symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.cli().returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])

    def test_home_inside_repo_rejected(self):
        for home in (self.repo, self.repo / "private-home", self.repo / "internal" / "home"):
            proc = self.cli("--id", "inside", "--home", str(home))
            self.assertNotEqual(proc.returncode, 0, "expected rejection for %s" % home)
            self.assertIn("outside the source repository", proc.stderr)
            self.assertFalse((home / "cases").exists(), str(home))
            self.assertFalse((home / "inside").exists(), str(home))
            self.assert_no_case("inside")
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")

    def test_symlinked_case_destination_rejected(self):
        outside = self.tmp / "kept"
        outside.mkdir()
        (outside / "sentinel.txt").write_text("keep\n")
        cases = self.home / "cases"
        cases.mkdir(parents=True)
        (cases / "case-one").symlink_to(outside, target_is_directory=True)
        proc = self.cli()
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["sentinel.txt"])
        self.assertEqual((outside / "sentinel.txt").read_text(), "keep\n")

    def test_preexisting_case_rejected_and_untouched(self):
        cdir = self.case_dir()
        cdir.mkdir(parents=True)
        (cdir / "plan.md").write_text("existing plan\n")
        (cdir / "case.json").write_text('{"id": "case-one", "keep": true}\n')
        before = sorted(p.name for p in cdir.iterdir())
        case_before = (cdir / "case.json").read_text()
        proc = self.cli()
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("already exists", proc.stderr)
        self.assertEqual(sorted(p.name for p in cdir.iterdir()), before)
        self.assertEqual((cdir / "case.json").read_text(), case_before)
        self.assertEqual((cdir / "plan.md").read_text(), "existing plan\n")
        # Even an empty pre-existing directory is not reused.
        empty = self.home / "cases" / "taken"
        empty.mkdir()
        proc = self.cli("--id", "taken")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("already exists", proc.stderr)
        self.assertEqual(list(empty.iterdir()), [])

    def test_plan_rejects_dangling_link_and_directory(self):
        dangling = self.tmp / "dangling.md"
        dangling.symlink_to(self.tmp / "missing-target.md")
        folder = self.tmp / "plan-dir"
        folder.mkdir()
        (folder / "plan.md").write_text("# Plan\n")
        for plan in (dangling, folder):
            proc = self.cli("--plan", str(plan))
            self.assertNotEqual(proc.returncode, 0, str(plan))
            self.assert_no_case()

    def test_symlinked_plan_is_copied_by_content_and_replacement_visible(self):
        link = self.tmp / "plan-link.md"
        link.symlink_to(self.plan)
        args = type("Args", (), {"repo": self.repo, "home": self.home, "plan": link,
                                 "id": "case-one", "revision": self.fixed, "package": "internal/foo",
                                 "file": ["internal/foo/a_test.go"], "test": ["TestAdd"]})()
        with patch.object(cal, "check", return_value=[]):
            cal.calibrate(args)
        stored = self.case_dir() / "plan.md"
        self.assertFalse(stored.is_symlink())
        self.assertTrue(stored.is_file())
        self.assertEqual(stored.read_text(), "# Plan\n\nFix Add.\n")
        self.plan.write_text("# Plan\n\nReplaced.\n")
        args.id = "case-two"
        with patch.object(cal, "check", return_value=[]):
            cal.calibrate(args)
        second = self.case_dir("case-two") / "plan.md"
        self.assertEqual(second.read_text(), "# Plan\n\nReplaced.\n")
        self.assertNotIn("Fix Add.", second.read_text())

    def test_working_tree_preserved_when_calibration_fails(self):
        self.write("internal/foo/a.go", A_FIXED + "// local edit\n")
        (self.repo / "scratch.txt").write_text("untracked\n")
        head_before = git(self.repo, "rev-parse", "HEAD")
        status_before = git(self.repo, "status", "--porcelain")

        def boom(root, stage, expected):
            raise ValueError("simulated check failure on " + expected)

        args = type("Args", (), {"repo": self.repo, "home": self.home, "plan": self.plan,
                                 "id": "case-one", "revision": self.fixed, "package": "internal/foo",
                                 "file": ["internal/foo/a_test.go"], "test": ["TestAdd"]})()
        with patch.object(cal, "check", side_effect=boom) as mocked:
            with self.assertRaisesRegex(ValueError, "simulated check failure"):
                cal.calibrate(args)
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head_before)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status_before)
        self.assertIn("// local edit", (self.repo / "internal/foo/a.go").read_text())
        self.assertEqual((self.repo / "scratch.txt").read_text(), "untracked\n")
        self.assert_no_case()
        # No staging residue left in the eval home.
        leftovers = [p.name for p in self.home.iterdir() if p.name not in ("cases",)]
        self.assertEqual(leftovers, [], leftovers)
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                   capture_output=True, text=True, check=True).stdout
        self.assertEqual(len([l for l in worktrees.splitlines() if l.startswith("worktree ")]), 1)

    def test_failed_calibration_empty_plan_leaves_worktree_and_no_case(self):
        head_before = git(self.repo, "rev-parse", "HEAD")
        status_before = git(self.repo, "status", "--porcelain")
        # Empty plan fails after staging starts but before any Go invocation.
        empty_plan = self.tmp / "empty-plan.md"
        empty_plan.write_text("  \n")
        proc = self.cli("--plan", str(empty_plan))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("empty plan", proc.stderr)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head_before)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status_before)
        self.assert_no_case()
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                   capture_output=True, text=True, check=True).stdout
        self.assertEqual(len([l for l in worktrees.splitlines() if l.startswith("worktree ")]), 1)

    def _check_fixture(self):
        # Isolate event parsing from the two preceding Go discovery subprocesses.
        ownership = patch.object(cal, "analyze_tests", return_value={"TestAdd": "a_test.go"})
        ownership.start()
        self.addCleanup(ownership.stop)
        root = self.tmp / "tree"
        (root / "internal" / "foo").mkdir(parents=True)
        (root / "internal" / "foo" / "a_test.go").write_text(A_TEST)
        case = self.tmp / "case"
        (case / "held-out" / "internal" / "foo").mkdir(parents=True)
        (case / "held-out" / "internal" / "foo" / "a_test.go").write_text(A_TEST)
        (case / "checks.json").write_text(json.dumps(
            {"package": "internal/foo", "files": ["internal/foo/a_test.go"], "tests": ["TestAdd"]}))
        return root, case

    def test_check_rejects_subprocess_timeout(self):
        root, case = self._check_fixture()
        with patch.object(cal.subprocess, "run", side_effect=subprocess.TimeoutExpired(["go", "test"], 120)):
            with self.assertRaises(subprocess.TimeoutExpired):
                cal.check(root, case, "fail")

    def test_check_rejects_panic_test_timed_out(self):
        root, case = self._check_fixture()
        stdout = "\n".join([
            json.dumps({"Action": "output", "Test": "TestAdd",
                        "Output": "panic: test timed out after 1m0s\n"}),
            json.dumps({"Action": "fail", "Test": "TestAdd"}),
            json.dumps({"Action": "fail"}),
        ]) + "\n"
        proc = subprocess.CompletedProcess(["go", "test"], 1, stdout, "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(ValueError, "timed out"):
                cal.check(root, case, "fail")

    def test_check_rejects_wrong_exit_code(self):
        root, case = self._check_fixture()
        # Events claim a passing test but the process exit code is nonzero.
        stdout = "\n".join([
            json.dumps({"Action": "pass", "Test": "TestAdd"}),
            json.dumps({"Action": "pass"}),
        ]) + "\n"
        proc = subprocess.CompletedProcess(["go", "test"], 2, stdout, "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(ValueError, "observed"):
                cal.check(root, case, "pass")
        # Exit code zero but the package did not report the expected failure.
        stdout = "\n".join([
            json.dumps({"Action": "fail", "Test": "TestAdd"}),
            json.dumps({"Action": "fail"}),
        ]) + "\n"
        proc = subprocess.CompletedProcess(["go", "test"], 0, stdout, "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(ValueError, "observed"):
                cal.check(root, case, "fail")

    def _mock_check(self, root, case, events, returncode, expected):
        stdout = "".join(json.dumps(e) + "\n" for e in events)
        proc = subprocess.CompletedProcess(["go", "test"], returncode, stdout, "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            cal.check(root, case, expected)

    def test_check_rejects_skipped_or_incomplete_subtests(self):
        root, case = self._check_fixture()
        for action in ("skip", "run"):
            events = [{"Action": action, "Test": "TestAdd/only"},
                      {"Action": "pass", "Test": "TestAdd"}, {"Action": "pass"}]
            with self.assertRaisesRegex(ValueError, "subtest"):
                self._mock_check(root, case, events, 0, "pass")

    def test_check_requires_explicit_named_verdicts(self):
        root, case = self._check_fixture()
        # Explicit green.
        self._mock_check(root, case, [{"Action": "pass", "Test": "TestAdd"}, {"Action": "pass"}], 0, "pass")
        # Explicit red.
        self._mock_check(root, case, [{"Action": "fail", "Test": "TestAdd"}, {"Action": "fail"}], 1, "fail")
        # Skipped named verdict is never accepted as green or red.
        with self.assertRaisesRegex(ValueError, "observed"):
            self._mock_check(root, case, [{"Action": "skip", "Test": "TestAdd"}, {"Action": "pass"}], 0, "pass")
        with self.assertRaisesRegex(ValueError, "observed"):
            self._mock_check(root, case, [{"Action": "skip", "Test": "TestAdd"}, {"Action": "fail"}], 1, "fail")
        # Missing named verdict is rejected even when the package matches.
        with self.assertRaisesRegex(ValueError, "observed"):
            self._mock_check(root, case, [{"Action": "pass"}], 0, "pass")
        with self.assertRaisesRegex(ValueError, "observed"):
            self._mock_check(root, case, [{"Action": "fail"}], 1, "fail")

    def test_check_rejects_invalid_json_output(self):
        root, case = self._check_fixture()
        proc = subprocess.CompletedProcess(["go", "test"], 1, "not json at all\n", "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            with self.assertRaises(ValueError):
                cal.check(root, case, "fail")
        # No events at all with the right-looking exit code is also rejected.
        proc = subprocess.CompletedProcess(["go", "test"], 1, "", "")
        with patch.object(cal.subprocess, "run", return_value=proc):
            with self.assertRaisesRegex(ValueError, "observed"):
                cal.check(root, case, "fail")


@unittest.skipUnless(GO, "Go toolchain not available")
class CalibrationGoAcceptance(CalibrationBase):
    def test_working_tree_and_head_preserved(self):
        self.write("internal/foo/a.go", A_FIXED + "// local edit\n")
        (self.repo / "scratch.txt").write_text("untracked\n")
        head_before = git(self.repo, "rev-parse", "HEAD")
        status_before = git(self.repo, "status", "--porcelain")
        proc = self.cli()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head_before)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status_before)
        self.assertIn("// local edit", (self.repo / "internal/foo/a.go").read_text())
        self.assertEqual((self.repo / "scratch.txt").read_text(), "untracked\n")
        self.assertEqual(list((self.repo / "internal/foo").glob("*_test.go")),
                         [self.repo / "internal/foo/a_test.go"])

    def test_failed_calibration_missing_test_leaves_worktree_and_no_case(self):
        head_before = git(self.repo, "rev-parse", "HEAD")
        status_before = git(self.repo, "status", "--porcelain")
        proc = self.cli("--test", "TestDoesNotExist")
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("observed", proc.stderr)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head_before)
        self.assertEqual(git(self.repo, "status", "--porcelain"), status_before)
        self.assert_no_case()
        worktrees = subprocess.run(["git", "-C", str(self.repo), "worktree", "list", "--porcelain"],
                                   capture_output=True, text=True, check=True).stdout
        self.assertEqual(len([l for l in worktrees.splitlines() if l.startswith("worktree ")]), 1)


if __name__ == "__main__":
    unittest.main()
