#!/usr/bin/env python3
"""Calibrate a private Go regression case against two local Git revisions."""
import argparse
import datetime
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path


class CheckUnavailable(ValueError):
    """The checker could not observe a behavioral result."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=90,
                                   env=dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"))


def export(repo, revision, root):
    # Extract only ordinary files. Do not follow repository links or use checkout hooks.
    with tempfile.TemporaryFile() as stream:
        stream.write(git(repo, "archive", "--format=tar", revision))
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:") as archive:
            for item in archive:
                if not item.isfile():
                    continue
                path = Path(item.name)
                require(not path.is_absolute() and ".." not in path.parts, "unsafe archive path")
                dest = root / path
                dest.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(item) as source, dest.open("xb") as output:
                    shutil.copyfileobj(source, output)
                if item.mode & 0o111:
                    dest.chmod(0o700)


def build_overlay(root, case, spec):
    """Overlay protected files, retaining other package helpers."""
    package = root / spec["package"]
    require(package.resolve() == package, "package path contains a symlink")
    protected = set(spec["files"])
    overlay = {}
    for rel in protected:
        target = root / rel
        require(target.resolve() == target, "test path contains a symlink")
        source = case / "held-out" / rel
        require(source.resolve() == (case / "held-out").resolve() / rel and source.is_file(),
                "held-out test file is missing or unsafe")
        overlay[str(target)] = str(source.resolve())
    return overlay


# Go chooses active files and validates signatures. Only inspect function ownership here.
GO_ANALYZER = r"""package main

import (
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"os"
	"strings"
)

func main() {
	var files map[string]string
	if err := json.NewDecoder(os.Stdin).Decode(&files); err != nil {
		panic(err)
	}
	owner := map[string]string{}
	for name, src := range files {
		file, err := parser.ParseFile(token.NewFileSet(), src, nil, parser.SkipObjectResolution)
		if err != nil {
			panic(err)
		}
		for _, decl := range file.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Recv != nil || !strings.HasPrefix(fn.Name.Name, "Test") {
				continue
			}
			test := fn.Name.Name
			if _, dup := owner[test]; dup {
				owner[test] = ""
			} else {
				owner[test] = name
			}
		}
	}
	if err := json.NewEncoder(os.Stdout).Encode(owner); err != nil {
		panic(err)
	}
}
"""


def analyze_tests(package, overlay, env):
    """Use the same overlay and Go build constraints as the test command."""
    with tempfile.TemporaryDirectory() as temp:
        tool = Path(temp) / "main.go"
        tool.write_text(GO_ANALYZER)
        file = Path(temp) / "overlay.json"
        file.write_text(json.dumps({"Replace": overlay}))
        info = subprocess.run(["go", "list", "-json", "-overlay=" + str(file), "."],
                              cwd=package, env=env, capture_output=True, text=True, timeout=90)
        if info.returncode:
            raise CheckUnavailable("Go package analysis failed")
        meta = json.loads(info.stdout)
        files = {}
        for name in meta.get("TestGoFiles", []) + meta.get("XTestGoFiles", []):
            path = package / name
            require(path.resolve() == path, "test path contains a symlink")
            files[name] = overlay.get(str(path), str(path))
        result = subprocess.run(["go", "run", str(tool)], cwd=temp, env=env, input=json.dumps(files),
                                capture_output=True, text=True, timeout=90)
        if result.returncode:
            raise CheckUnavailable("Go test analysis failed")
        return json.loads(result.stdout)


def check(root, case, expected):
    spec = json.loads((case / "checks.json").read_text())
    names = set(spec["tests"])
    require(bool(names), "no tests selected")
    require(all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) for part in spec["package"].split("/")),
            "invalid package path")
    require(all(str(Path(f).parent) == spec["package"] and Path(f).as_posix() == f
                and f.endswith("_test.go") for f in spec["files"]), "only package test files are allowed")
    require(all(re.fullmatch(r"Test[A-Za-z0-9_]+", name) for name in names), "invalid Go test name")
    overlay = build_overlay(root, case, spec)
    env = dict(os.environ, GOPROXY="off", GOTOOLCHAIN="local", GOWORK="off",
               GOENV="off", GOFLAGS="-mod=readonly", GOVCS="*:off")
    owners = analyze_tests(root / spec["package"], overlay, env)
    protected = {Path(rel).name for rel in spec["files"]}
    missing = sorted(name for name in names if owners.get(name) not in protected)
    require(not missing, "no unique protected definition observed, missing: " + ", ".join(missing))
    cmd = ["go", "test", "-json", "-count=1", "-timeout=60s", "-run", "^(" + "|".join(sorted(names)) + ")$",
           "./" + spec["package"]]
    if sys.platform == "darwin":
        cmd = ["sandbox-exec", "-p", "(version 1)(allow default)(deny network*)"] + cmd
    with tempfile.TemporaryDirectory() as temp:
        file = Path(temp) / "overlay.json"
        file.write_text(json.dumps({"Replace": overlay}))
        cmd.insert(-1, "-overlay=" + str(file))
        result = subprocess.run(cmd, cwd=root, env=env, capture_output=True, text=True, timeout=120)
    verdicts, subtests = {}, {}
    package = None
    for line in result.stdout.splitlines():
        event = json.loads(line)
        action, name = event.get("Action"), event.get("Test")
        if action == "build-fail" or event.get("FailedBuild"):
            raise CheckUnavailable("Go build failed")
        if "panic: test timed out" in event.get("Output", ""):
            raise CheckUnavailable("Go test timed out")
        if name and "/" in name and name.partition("/")[0] in names:
            if action in ("run", "pass", "fail", "skip"):
                subtests[name] = action
        if action in ("pass", "fail", "skip"):
            if name in names:
                verdicts[name] = action
            if not name:
                package = action
    if not all(action in ("pass", "fail") for action in subtests.values()):
        raise CheckUnavailable("skipped or incomplete subtest")
    if "subtests" in spec:
        require(sorted(subtests) == spec["subtests"], "subtest coverage differs from calibration")
    require(result.returncode == (0 if expected == "pass" else 1) and package == expected
            and verdicts == dict.fromkeys(names, expected),
            "expected every selected test to " + expected + ", observed " + str(verdicts)
            + ("; missing: " + ", ".join(sorted(names - set(verdicts))) if names - set(verdicts) else ""))
    return sorted(subtests)


def calibrate(args):
    repo, home = args.repo.resolve(), args.home.resolve()
    require(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", args.id), "invalid case id")
    require(repo == Path(git(repo, "rev-parse", "--show-toplevel").decode().strip()).resolve(),
            "use a repository root")
    require(repo not in (home, *home.parents) and Path(__file__).resolve().parents[1] not in (home, *home.parents),
            "store private cases outside the source repository")
    require(all(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", part) for part in args.package.split("/")),
            "invalid package path")
    require(all(str(Path(f).parent) == args.package and Path(f).as_posix() == f
                and f.endswith("_test.go") for f in args.file), "only package test files are allowed")
    require(all(re.fullmatch(r"Test[A-Za-z0-9_]+", name) for name in args.test), "invalid Go test name")
    fixed = git(repo, "rev-parse", "--verify", "--end-of-options", args.revision + "^{commit}").decode().strip()
    base = git(repo, "rev-parse", "--verify", fixed + "^1").decode().strip()
    cases = home / "cases"
    require(not cases.is_symlink(), "cases directory cannot be a symlink")
    dest = cases / args.id
    require(not dest.exists() and not dest.is_symlink(), "case already exists")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home) as tmp:
        stage = Path(tmp) / "case"
        stage.mkdir(mode=0o700)
        shutil.copyfile(args.plan, stage / "plan.md")
        require((stage / "plan.md").read_text().strip(), "empty plan")
        spec = {"package": args.package, "files": args.file, "tests": args.test}
        (stage / "checks.json").write_text(json.dumps(spec, indent=2))
        shutil.copyfile(__file__, stage / "check.py")
        for revision, expected in ((fixed, "pass"), (base, "fail")):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder).resolve()
                export(repo, revision, root)
                if revision == fixed:
                    for rel in args.file:
                        target = stage / "held-out" / rel
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copyfile(root / rel, target)
                observed = check(root, stage, expected)
                if revision == fixed:
                    spec["subtests"] = observed
                    (stage / "checks.json").write_text(json.dumps(spec, indent=2))
        record = {"id": args.id, "repo": str(repo), "origin": None, "base_ref": base,
                  "plan_name": args.id + ".md", "acceptance": [
                      shlex.join(["python3", "-I", str(dest / "check.py"), "--check"])],
                  "notes": "Calibrated against " + fixed,
                  "recorded": datetime.datetime.now(datetime.timezone.utc).isoformat()}
        (stage / "case.json").write_text(json.dumps(record, indent=2) + "\n")
        cases.mkdir(mode=0o700, exist_ok=True)
        stage.rename(dest)
    print(args.id, "calibrated", len(args.test), "test(s)")


def main():
    if sys.argv[1:] == ["--check"]:
        check(Path.cwd().resolve(), Path(__file__).resolve().parent, "pass")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("repo", "home", "plan"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("id", "revision", "package"):
        parser.add_argument("--" + name, required=True)
    for name in ("file", "test"):
        parser.add_argument("--" + name, required=True, action="append")
    calibrate(parser.parse_args())


if __name__ == "__main__":
    try:
        main()
    except (CheckUnavailable, json.JSONDecodeError, OSError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    except ValueError as error:
        sys.exit(str(error))
