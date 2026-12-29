"""Offline allocation cases for T3 plan execution."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "t3code/bin"))
from t3_batch import select


def task(n, path, deps="none", extra="", done=False):
    dependency = "" if deps is None else f"Depends on: {deps}\n"
    return (f"### Task {n}: change\n**Files:**\n- Modify: `{path}`\n{dependency}{extra}\n"
            f"- [{'x' if done else ' '}] implement\n")


class Allocation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def numbers(self, text):
        return [t["number"] for t in select(self.root, text)]

    def test_order_limit_and_resume(self):
        text = "".join(task(i, f"{i}.py") for i in range(1, 6))
        self.assertEqual(self.numbers(text), [1, 2, 3])
        self.assertEqual(self.numbers(text.replace("[ ]", "[x]", 3)), [4, 5])
        self.assertEqual(self.numbers(text.replace("[ ]", "[x]")), [])
        self.assertEqual(self.numbers(task(1, "a") + task(2, "b", done=True) + task(3, "c")), [1])

    def test_conflicts_and_ambiguous_scope(self):
        (self.root / "real").mkdir()
        (self.root / "alias").symlink_to("real")
        for path in ("real/a", "REAL/A", "alias/a", "real", "../x", "/tmp/x", "x*", "./real/a"):
            with self.subTest(path=path):
                self.assertEqual(self.numbers(task(1, "real/a") + task(2, path) + task(3, "b")), [1])
        for extra in ("(fails until Task 3)", "Shared state: db", "needs task 1 first",
                      "- Modify: unquoted", "Depends on: 1"):
            self.assertEqual(self.numbers(task(1, "a") + task(2, "b", extra=extra)), [1])
        self.assertEqual(self.numbers(task(1, "a") + task(2, "b`, `a")), [1])

    def test_dependencies_and_legacy_groups(self):
        self.assertEqual(self.numbers(task(1, "a") + task(2, "b", "1")), [1])
        self.assertEqual(self.numbers(task(1, "a", done=True) + task(2, "b", "1") +
                                      task(3, "c", "1")), [2, 3])
        self.assertEqual(self.numbers(task(1, "a", None) + task(2, "b", None)), [1])
        group = "Parallel group: alpha"
        self.assertEqual(self.numbers(task(1, "a", None, group) + task(2, "b", None, group) +
                                      task(3, "c", None, "Parallel group: beta")), [1, 2])
        constraints = group + "\nConstraints: use stdlib only."
        self.assertEqual(self.numbers(task(1, "a", None, constraints) + task(2, "b", None, group)), [1, 2])
        shared = group + "\nConstraints: shared state in database."
        self.assertEqual(self.numbers(task(1, "a", None, shared) + task(2, "b", None, group)), [1])
        for plan in (task(1, "a", "2") + task(2, "b"), task(1, "a") + task(1, "b"),
                     task(1, "a", "unknown"), "## No tasks"):
            with self.assertRaises(ValueError):
                select(self.root, plan)
