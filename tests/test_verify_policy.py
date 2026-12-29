"""Preflight policy for verify-gate.py: reject commands that can rewrite tracked files."""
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
GATE = ROOT / "bin/verify-gate.py"


class VerifyPolicy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.root = self.home / "repository"
        self.root.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE_", "CURSOR_", "GIT_"))}
        self.env.update(HOME=str(self.home), CLAUDE_LOOP_ANALYTICS_DIR=str(self.home / "metrics"),
                        GIT_CONFIG_NOSYSTEM="1")
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.llm = self.root / ".llm"
        self.cfg = self.llm / "verify.json"
        self.call(sys.executable, ROOT / "bin/loop-state.py", "init", "--session", "policy", "--goal", "Policy")
        (self.root / "tracked.txt").write_text("original\n")
        (self.root / "sample.py").write_text("x = 1\n")
        (self.root / ".gitignore").write_text("__pycache__/\n*.pyc\n")
        self.git("add", "tracked.txt", "sample.py", ".gitignore")
        self.git("commit", "-q", "-m", "base")
        # An opaque script the preflight cannot classify by name; it marks that it ran.
        self.probe = self.home / "probe.sh"
        self.probe.write_text("#!/bin/sh\n: > ran\n")
        self.probe.chmod(0o755)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, capture_output=True, check=True)

    def call(self, *args):
        return subprocess.run(args, cwd=self.root, env=self.env, text=True, capture_output=True)

    def gate(self, *args):
        return self.call(sys.executable, GATE, *args)

    def write_cfg(self, *cmds):
        steps = []
        for i, cmd in enumerate(cmds):
            if isinstance(cmd, dict):
                steps.append(cmd)
            else:
                steps.append({"name": f"step{i}", "cmd": cmd})
        self.cfg.write_text(json.dumps({"schema": 1, "steps": steps}))

    def summary(self):
        path = self.llm / "verify/last.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_mutating_commands_rejected_before_any_step_runs(self):
        cases = [
            "gofmt -w .",
            "gofmt -w tracked.go",
            "sed -i 's/a/b/' tracked.txt",
            "perl -pi -e 's/a/b/' tracked.txt",
            "ruff check --fix .",
            "python3 bin/check-models.py --fix",
            "go mod tidy",
            "(go mod tidy)",
            "true && (go mod tidy)",
            "cd sub && (go mod tidy)",
            "for m in *.mod; do d=$(dirname \"$m\"); (cd \"$d\" && go mod tidy); done",
            "go generate ./...",
            "make lint-fix",
            "make generate",
            "make -C sub generate",
            "make fmt",
            "go fmt ./...",
            "cargo fmt",
            "cargo fix --allow-dirty",
            "prettier --write .",
            "black .",
            "isort .",
            "eslint --fix .",
            "shfmt -w scripts",
            "tsc",
            "npm install",
            "make lint && ruff check --fix .",
            "true; cargo clippy --fix",
            "env FOO=1 ruff check --fix .",
            "bash -c 'go mod tidy'",
            "sh -c \"sed -i s/a/b/ tracked.txt\"",
            "echo $(gofmt -w tracked.go)",
            "echo `gofmt -w tracked.go`",
            "sudo ruff check --fix .",
            "find . -name '*.py' -exec black {} \\;",
            "gofmt -l . | xargs gofmt -w",
            "echo changed > tracked.txt",
            "python3 bin/skill_pack.py",
            "uv pip install black",
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                marker = self.root / "ran"
                if marker.exists():
                    marker.unlink()
                # The benign first step must not run: the whole configuration is validated first.
                self.write_cfg("sh ../probe.sh", cmd)
                r = self.gate("run")
                self.assertEqual(r.returncode, 2, (cmd, r.stdout, r.stderr))
                self.assertFalse(marker.exists(), f"benign step executed despite rejected config: {cmd}")
                out = json.loads(r.stdout)
                self.assertEqual(out["status"], "invalid")
                self.assertTrue(any(e["step"] == "step1" and cmd in e.get("cmd", "") for e in out["errors"]),
                                out)
                self.assertTrue(any(e.get("repair") for e in out["errors"]), out)
                self.assertIsNone(self.summary(), cmd)

    def test_external_regressions_rejected_without_executing(self):
        deep = "echo $(echo $(echo $(echo $(echo $(echo $(echo $(echo $(gofmt -l .))))))))"
        cases = [
            "bash ../probe.sh --fix",
            "find . -name '*.go' -exec true {} \\; -exec gofmt -w {} \\;",
            "go generate -tags -n ./...",
            "npm exec -- gofmt -w main.go",
            deep,
        ]
        for cmd in cases:
            with self.subTest(cmd=cmd):
                marker = self.root / "ran"
                if marker.exists():
                    marker.unlink()
                self.write_cfg("sh ../probe.sh", cmd)
                r = self.gate("run")
                self.assertEqual(r.returncode, 2, (cmd, r.stdout, r.stderr))
                self.assertFalse(marker.exists(), f"benign step executed despite rejected config: {cmd}")
                out = json.loads(r.stdout)
                self.assertEqual(out["status"], "invalid")
                self.assertTrue(any(e["step"] == "step1" for e in out["errors"]), out)
                self.assertIsNone(self.summary(), cmd)

    def test_deep_nesting_reason_is_reported(self):
        spec = importlib.util.spec_from_file_location("verify_gate_depth", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        deep = "echo $(echo $(echo $(echo $(echo $(echo $(echo $(gofmt -l .)))))))"
        self.assertIn("depth limit", mod.check_command(deep))

    def test_partial_run_rejects_whole_config_when_other_step_mutates(self):
        self.write_cfg("sh ../probe.sh", "ruff check --fix .")
        r = self.gate("run", "--only", "step0")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertFalse((self.root / "ran").exists())
        self.assertFalse((self.llm / "verify/partial.json").exists())

    def test_accepted_read_only_commands_run_and_check_stays_green(self):
        self.write_cfg("true", "test -f tracked.txt", "git diff --check", "echo hi >/dev/null 2>&1",
                       "python3 -m py_compile sample.py",
                       "for f in *.txt; do cat \"$f\" >/dev/null || exit 1; done",
                       "for f in *.txt; do d=$(dirname \"$f\"); (cd \"$d\" && test -f \"$f\"); done",
                       "(cd \"$PWD\" && test -f tracked.txt)",
                       "sed -n '1p' tracked.txt", "gofmt -l . | head -1 || true",
                       "black --check . 2>/dev/null || true",
                       "prettier --check . 2>/dev/null || true",
                       "ruff check --help 2>/dev/null || true",
                       "cargo fmt --check --help 2>/dev/null || true")
        r = self.gate("run")
        self.assertEqual(r.returncode, 0, (r.stdout, r.stderr))
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "pass")
        self.assertEqual(len(out["steps"]), 14)
        self.assertTrue(all(s["status"] == "pass" for s in out["steps"]), out["steps"])
        self.assertEqual((self.root / "tracked.txt").read_text(), "original\n")
        chk = self.gate("check")
        self.assertEqual(chk.returncode, 0, chk.stdout)
        self.assertTrue(json.loads(chk.stdout)["ok"])

    def test_explicit_failure_is_preserved_not_reclassified(self):
        self.write_cfg({"name": "fails", "cmd": "echo '--- FAIL: TestX'; exit 3", "blocking": True})
        r = self.gate("run")
        self.assertEqual(r.returncode, 1, r.stdout)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "fail")
        self.assertEqual(out["failed"], ["fails"])
        last = self.summary()
        self.assertEqual(last["steps"][0]["reason"], "exit 3")
        self.assertTrue(any("TestX" in h for h in last["steps"][0]["failed_hints"]))

    def test_changed_config_to_mutating_invalidates_stale_success(self):
        self.write_cfg("true")
        self.assertEqual(self.gate("run").returncode, 0)
        good = self.summary()
        self.assertEqual(good["status"], "pass")
        # Same tree, but the rules now contain a mutating step: the old green run is stale.
        self.write_cfg("true", "go mod tidy")
        chk = self.gate("check")
        self.assertEqual(chk.returncode, 1, chk.stdout)
        verdict = json.loads(chk.stdout)
        self.assertFalse(verdict["ok"])
        self.assertIn("invalid", verdict["reason"])
        self.assertEqual(verdict["errors"][0]["step"], "step1")
        # A rejected run neither overwrites last.json nor produces partial.json.
        r = self.gate("run", "--only", "step0")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertEqual(self.summary(), good)
        self.assertFalse((self.llm / "verify/partial.json").exists())
        # Restoring a read-only config keeps the previous fingerprint semantics intact.
        self.write_cfg("true")
        chk = self.gate("check")
        self.assertEqual(chk.returncode, 0, chk.stdout)
        self.assertEqual(self.summary()["fingerprint"], good["fingerprint"])

    def test_show_and_init_report_invalid_config(self):
        self.write_cfg("ruff check --fix .")
        r = self.gate("show")
        self.assertEqual(r.returncode, 2, r.stdout)
        out = json.loads(r.stdout)
        self.assertEqual(out["status"], "invalid")
        self.assertEqual(out["errors"][0]["step"], "step0")
        # `init --force` regenerates from detection; the invalid config is replaced by a valid one.
        (self.root / "pyproject.toml").write_text("[project]\nname = 'sample'\n")
        self.git("add", "pyproject.toml")
        self.git("commit", "-q", "-m", "python project")
        r = self.gate("init", "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["created"] and out["steps"])
        self.assertEqual(self.gate("show").returncode, 0)
        self.assertEqual(self.gate("run").returncode != 2, True)

    def test_init_writes_valid_detected_commands(self):
        # A fresh repo whose detector would suggest cargo fmt --check is fine; a detected mutating one is rejected.
        other = self.home / "detected"
        other.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=other, env=self.env, check=True)
        subprocess.run([sys.executable, str(ROOT / "bin/loop-state.py"), "init", "--session", "s", "--goal", "g"],
                       cwd=other, env=self.env, capture_output=True, check=True)
        (other / "Cargo.toml").write_text("[package]\nname='x'\n")
        r = subprocess.run([sys.executable, str(GATE), "init"], cwd=other, env=self.env, text=True,
                           capture_output=True)
        # Detected cargo commands are read-only (`cargo build --all-targets`, `cargo test`, clippy), so init succeeds.
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cfg = json.loads((other / ".llm/verify.json").read_text())
        self.assertTrue(all(e["cmd"] for e in cfg["steps"]))

    def test_init_refuses_detected_mutating_npm_format_without_writing(self):
        spec = importlib.util.spec_from_file_location("verify_gate", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        detected = [{"name": "format", "cmd": "npm run format"}]
        with patch.object(mod, "detect", return_value=detected), contextlib.redirect_stdout(io.StringIO()) as buf:
            self.assertEqual(mod.cmd_init(SimpleNamespace(force=True), self.root), 2)
        out = json.loads(buf.getvalue())
        self.assertEqual(out["status"], "invalid")
        self.assertFalse(out["created"])
        self.assertEqual(out["errors"][0]["cmd"], "npm run format")
        self.assertFalse(self.cfg.exists())

    def test_init_ignores_unrelated_format_script(self):
        pkg = self.root / "package.json"
        original = json.dumps({"scripts": {"test": "node --test", "format": "prettier --write ."}})
        pkg.write_text(original)
        result = self.gate("init")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.cfg.read_text())["steps"], [{"name": "test", "cmd": "npm run test"}])
        self.assertEqual(pkg.read_text(), original)

    def test_wrapper_and_flag_preflight_unit(self):
        spec = importlib.util.spec_from_file_location("verify_gate", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        rejected = [
            "bash -eo pipefail -c 'go mod tidy'", "go " + chr(92) + "\n generate ./...",
            "git -C app reset --hard", "go -C app mod tidy", "go -C app generate ./...", "find . -delete",
            "clang-format -i a.cc", "git branch -D topic", "make -j generate", "git -c a.b=c push",
            "go generate ./... -n", "go mod tidy -diff=false", "gofmt -w=true x.go",
            "gofmt -w main.go", "gofumpt -w .", "goimports -w .", "sed -i.bak s/a/b/ f", "sed --in-place s/a/b/ f",
            "ruff check --fix-only .", "ruff format .", "black --diff-not .", "python3 -m black .", "python3 -m isort .",
            "python3 -m ruff check --fix .", "cargo clippy --fix", "go build -o bin/app ./...", "npm ci", "yarn add x",
            "pnpm install", "npx --no-install prettier --write .", "git add tracked.txt", "git commit -am x",
            "cat x | tee out", "dd if=a of=b", "cmd >> tracked.txt", "cmd 2> err.log", "echo x &> out",
            "eval 'gofmt -w .'", "time gofmt -w .", "nohup gofmt -w . &", "timeout 5 ruff check --fix .",
            "xargs -I{} sed -i s/a/b/ {}", "bash -lc 'prettier --write .'", "command ruff check --fix .", "uv run black .",
            "npm run format", "npm run fix:all", "make test; gofmt -w .", "if true; then gofmt -w .; fi",
            "python3 bin/check-models.py --sync", "gh pr create", "cp a b", "rm -rf x", "truncate -s0 tracked.txt",
            "bash -o pipefail -c 'go mod tidy'", "bash +e -c 'go generate ./...'",
            "bash -o pipefail +e -c 'go mod tidy'", "sh -o errexit -euc 'go mod tidy'",
            "go generate ./... -n", "go generate -n=false ./...", "go generate -- -n",
            "git branch topic", "git branch -a topic", "npm run codegen",
            "terraform fmt -list", "dprint fmt", "python3 -m venv .venv", "go work init", "go work sync",
            "python3 bin/eval.py run", "cargo add serde", "cargo update", "golangci-lint fmt",
            "pre-commit install",
            "npm --prefix d install", "npm run --silent format", "ruff --config f format .",
            "cargo --config f fmt", "dprint --config x.json fmt", "cat < <(gofmt -w .)",
            ": <> newfile", "env -S 'gofmt -w .'", "env --split-string='gofmt -w .'",
            "time -o out.txt make test", "time --output out.txt gofmt -l .",
            "npx --no-install -c 'go mod tidy'", "npx --offline --call='go generate ./...'",
            "uv run --with x ruff format .", "npx --no-install -p pkg ruff format .",
            "foo () { gofmt -w .; }", "function foo() { gofmt -w .; }",
            "sudo -u root gofmt -w .", "env -C sub gofmt -w .",
            "go generate -skip -n ./...", "golangci-lint run --fix=false --fix",
            "/usr/bin/env go mod tidy", "/usr/bin/env go generate ./...", "/usr/bin/time gofmt -w .",
            "/usr/bin/time -o out.txt gofmt -l .", "/usr/bin/env -- go mod tidy",
            "gofmt --w x.go", "gofmt -w=1 x.go", "gofmt --w=true x.go", "gofmt -lw .",
            "go build -o=main.go .", "go build --o=main.go .", "go build -o=false .",
            "go generate -skip --help ./...", "go generate --skip -n ./...", "go -C dir generate ./... --help",
            "go build -tags prod -o=main.go .", "gofmt -w x.go --help", "gofmt " + "-s " * 21 + "-w x.go",
            "go generate ./... # --help", "go generate ./... # comment", "go generate -- --help",
            "grep --fix README.md",
            "grep -e x --fix README.md",
            "bash scripts/lint.sh --fix", "sh scripts/lint.sh --write", "bash -e scripts/lint.sh --fix",
            "find . -name '*.go' -exec true {} \\; -exec gofmt -w {} \\;",
            "find . -name '*.go' -execdir true {} + -execdir gofmt -w {} +",
            "find . -name '*.go' -ok true {} \\; -ok sed -i s/a/b/ {} \\;",
            "find . -name '*.go' -okdir true {} \\; -okdir goimports -w {} \\;",
            "go generate -tags -n ./...", "go generate -unknown -n ./...", "go generate -unknown val ./...",
            "npm exec -- gofmt -w main.go", "pnpm exec -- gofmt -w main.go", "yarn exec -- gofmt -w main.go",
            "npm exec -c 'gofmt -w .'", "npm exec --workspace a -- gofmt -w main.go",
            "echo $(echo $(echo $(echo $(echo $(echo $(echo $(echo $(gofmt -l .))))))))",
            "bash -c 'bash -c \"echo $(echo $(echo $(echo $(echo $(echo $(echo $(gofmt -l .)))))))\"'",
            "echo \"it's $(gofmt -w .)\"",
            "printf \"it's $(go mod tidy)\"",
            "printf \"%s\" \"$(go mod tidy)\"",
            "printf \"%s\" \"`go mod tidy`\"",
            "echo \"it's `gofmt -w .`\"",
            "echo \"it's $(go mod tidy) `gofmt -w .`\"",
        ]
        accepted = [
            "go mod tidy -diff", "go generate -n ./...", "go mod edit -json", "golangci-lint run --fix=false",
            "eslint --fix-dry-run .", "make fmt-check", "make check-format", "prettier src.js",
            "gofmt -l .", "gofmt -d .", "goimports -l .", "ruff check .", "ruff check . --no-fix", "ruff format --check .",
            "black --check .", "black --diff .", "isort --check-only .", "prettier --check .", "eslint .",
            "tsc --noEmit", "cargo fmt --check", "cargo test", "cargo clippy --all-targets -- -D warnings",
            "go vet ./...", "go test ./...", "go build ./...", "go mod verify", "go mod graph", "python3 -m unittest",
            "python3 -m pytest -q", "pytest --collect-only", "python3 -m py_compile a.py", "python3 bin/check-models.py",
            "python3 bin/check-models.py --help", "node --check a.mjs", "npm test", "npm run build", "npm run lint",
            "npm ci --dry-run", "yarn test", "pnpm lint", "make test", "git diff --check", "git diff --cached --check",
            "git status --short", "git log --oneline -5", "git config --get user.name", "git branch --list",
            "sed -n '1,5p' f", "awk '{print $1}' f", "grep -rn x . | head -5", "echo done >/dev/null 2>&1",
            "cmd 2>&1 | tail -20", "test -f x || (echo missing; exit 1)", "for f in *.sh; do bash -n \"$f\"; done",
            "ruff check --help", "black --help", "tsc --help", "go fmt --help", "gofmt -w --help",
            "bash -c 'ruff check .'", "env FOO=1 go test ./...", "timeout 60 cargo test", "uv run pytest -q",
            "pip list", "python3 -m pip freeze", "docker build .", "echo $(git rev-parse HEAD)",
            "for m in *.mod; do d=$(dirname \"$m\"); (cd \"$d\" && go test ./...); done",
            "for m in *.mod; do d=$(dirname $m); (cd $d && go test ./...); done",
            "(cd sub && go test ./...)", "echo go mod tidy", "echo \"gofmt -w .\"", "grep -rn 'go mod tidy' .",
            "grep -rn \"sed -i\" src", "make test", "make lint", "make test lint", "make generate --help",
            "make -C sub test", "d=$(dirname x); echo \"$d\"", "sh -c 'echo \"go mod tidy\"'",
            "echo '1>2'", "python3 -c '1>0'", "printf '%s' 'a>b'", "bash -o pipefail -c 'go test ./...'",
            "bash +e -c 'go vet ./...'", "go generate -run=x -n ./...", "go generate -run x -n ./...",
            "go generate -n -run=x ./...", "git branch --list", "git branch", "git branch -a", "git branch -l",
            "git branch --show-current", "git branch --merged main", "git branch --list topic",
            "terraform fmt -check", "cargo test --no-run",
            "dprint check", "npm run lint:check", "time gofmt -l .",
            "npm --prefix d run lint", "dprint --config x.json check", "ruff --config f format --check .",
            "cargo --config f fmt --check", "diff <(gofmt -l .) <(gofmt -l .)", "echo '<(gofmt -w .)'",
            "echo \"<(gofmt -w .)\"", "cat <(gofmt -l .)", ": > /dev/null", "time -o /dev/null gofmt -l .",
            "npx --no-install -c 'go test ./...'", "npx --offline --call='go vet ./...'",
            "time -f %e cargo test", "uv run --with x ruff check .", "npx --no-install -p pkg ruff check .",
            "foo() { gofmt -l .; }", "foo () { gofmt -l .; }", "sudo -u root gofmt -l .",
            "env -C sub gofmt -l .", "env -u X gofmt -l .", "go generate -skip Test -n ./...",
            "golangci-lint run --fix=false",
            "/usr/bin/env go test ./...", "/usr/bin/time -f %e gofmt -l .", "/usr/bin/env -u X go vet ./...",
            "gofmt -w=false x.go", "gofmt -l . # --w", "gofmt -l . # comment",
            "go generate --help", "go generate -h", "go generate -n ./...", "go generate -n ./... # --help",
            "grep -F -- --fix README.md", "grep -e --fix README.md", "grep -r -- --fix .",
            "grep -rn '# --fix' .", "grep -rn 'x # y' file # --help", "echo 'a # b'", "echo a#b",
            "bash scripts/lint.sh --check", "sh scripts/test.sh", "bash ../probe.sh --dry-run",
            "bash -e scripts/test.sh", "find . -name '*.go' -exec gofmt -l {} \\;",
            "find . -name '*.go' -exec true {} +", "go generate -tags prod -n ./...",
            "go generate -run x -tags prod -n ./...", "go generate -n -tags prod ./...",
            "npm exec -- gofmt -l main.go", "pnpm exec -- go test ./...", "yarn exec -- go vet ./...",
            "npm exec -c 'go test ./...'",
            "echo $(echo $(echo $(echo $(gofmt -l .))))",
            "printf \"it's\"",
            "echo \"it's fine\"",
            "echo '$(gofmt -w .)'",
            "printf '%s' '$(go mod tidy)'",
            "echo \"it's a `backtick literal check`\"",
            "echo 'it'\"'\"'s $(gofmt -w .)'",
            "echo 'a \"b\" $(gofmt -w .)'",
        ]
        for cmd in rejected:
            with self.subTest(rejected=cmd):
                self.assertTrue(mod.check_command(cmd), f"expected rejection: {cmd}")
                self.assertNotEqual(mod.preflight({"steps": [{"name": "s", "cmd": cmd}]}), [])
        for cmd in accepted:
            with self.subTest(accepted=cmd):
                self.assertEqual(mod.check_command(cmd), "", f"expected acceptance: {cmd}")
        # Schema errors are reported per step with a repair hint.
        errs = mod.preflight({"steps": [{"name": "", "cmd": "true"}, {"name": "s", "cmd": 5}]})
        self.assertEqual(len(errs), 2)

    def test_generic_write_flags_rejected_for_all_tools(self):
        spec = importlib.util.spec_from_file_location("verify_gate_flags", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cases = ["ruff check --unsafe-fixes .", "clang-tidy --fix-errors a.cc", "clang-tidy --fix-notes a.cc",
                 "golangci-lint run --auto-fix", "tool --write-back", "tool --apply"]
        for flag in ("--fix", "--fix-only", "--write", "--in-place", "--sync", "--sync-session"):
            cases.append("eslint %s ." % flag)
            cases.append("cargo clippy %s" % flag)
            cases.append("npm audit %s" % flag)
            cases.append("python3 bin/check-models.py %s" % flag)
        for cmd in cases:
            with self.subTest(rejected=cmd):
                self.assertTrue(mod.check_command(cmd), f"expected rejection: {cmd}")

    def test_repository_config_is_accepted(self):
        spec = importlib.util.spec_from_file_location("verify_gate_repo", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cfg = json.loads((ROOT / ".llm/verify.json").read_text())
        self.assertEqual(mod.preflight(cfg), [])


if __name__ == "__main__":
    unittest.main()
