#!/usr/bin/env python3
"""Install Agentic Loop for the T3 Code desktop app on macOS."""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from t3_providers import check_gateway, codex_home, context_policy, preflight, smoke
from t3_routing import catalog, profile, require, runtime_home, t3_home
from t3_setup import LABEL, configure, dependencies, provision
from t3_skills import ENTRIES, build, digest, entry_name


def checksum(data):
    return hashlib.sha256(data).hexdigest()


def atomic(path, data, mode=0o600):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
        os.fchmod(f.fileno(), mode)
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def link(path, target):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as folder:
        temp = Path(folder) / "link"
        temp.symlink_to(target)
        os.replace(temp, path)


def read_manifest():
    file = runtime_home() / "manifest.json"
    if not file.exists():
        return {"schema": 1, "profiles": {}, "releases": []}
    data = json.loads(file.read_text())
    require(data["schema"] == 1 and data["t3Home"] == str(t3_home()), "T3 home or manifest changed")
    return data


class Transaction:
    """Store ownership hashes only. Roll back edits to individual settings on failure."""

    def __init__(self, owned):
        self.owned = owned
        self.undo = []
        self.path = t3_home() / "userdata/settings.json"
        require(not self.path.is_symlink(), "refusing to replace linked T3 settings")
        self.initial = self.path.read_bytes()
        self.doc = json.loads(self.initial)
        self.changed = False

    def file(self, path, data, mode=0o600):
        require(not path.is_symlink(), "file collision: " + str(path))
        if path.exists():
            require(self.owned["files"].get(str(path)) == checksum(path.read_bytes()) == checksum(data),
                    "preserving different file: " + str(path))
            return
        atomic(path, data, mode)
        self.undo.append(lambda: path.unlink(missing_ok=True))
        self.owned["files"][str(path)] = checksum(data)

    def patch(self, section, name, value):
        if self.doc.get(section) is None:
            self.doc[section] = {}
        require(name not in self.doc[section], "settings collision: " + name)
        self.doc[section][name] = value
        self.owned["settings"].append([section, name, value])
        self.changed = True

    def flush(self):
        if not self.changed:
            return
        require(self.path.read_bytes() == self.initial, "concurrent settings change, retry")
        data = (json.dumps(self.doc, indent=2, ensure_ascii=False) + "\n").encode()
        atomic(self.path, data)
        self.undo.append(lambda: atomic(self.path, self.initial) if self.path.read_bytes() == data else None)

    def rollback(self):
        for operation in reversed(self.undo):
            operation()


def check_links(skills, current, installed):
    require(not skills.is_symlink(), "check the linked skills directory")
    for name in ENTRIES:
        slug = entry_name(name)
        dest = skills / slug
        if dest.is_symlink() or dest.exists():
            require(installed and dest.is_symlink() and os.readlink(dest) == str(current / "entries" / slug),
                    "preserving unrelated skill: " + slug)


def publish(data, spec):
    base = runtime_home()
    company = spec["company"]
    current = base / "current"
    skills = codex_home() / "skills"
    require(str(skills) == data.get("skills", str(skills)), "Codex home changed")
    check_links(skills, current, bool(data["profiles"]))
    releases = base / "releases"
    releases.mkdir(exist_ok=True)
    require(not releases.is_symlink(), "unsafe releases directory")
    previous = os.readlink(current) if current.is_symlink() else None
    require(not current.exists() or previous is not None, "unmanaged current directory")
    if previous:
        require(previous == str(releases / data["active"]), "modified runtime link")
    owned = data["profiles"].setdefault(company, {"files": {}, "settings": []})
    tx = Transaction(owned)
    try:
        with tempfile.TemporaryDirectory(dir=base) as folder:
            stage = Path(folder) / "stage"
            stage.mkdir()
            version = build(stage)
            target = releases / version
            if target.exists():
                require(not target.is_symlink() and digest(target) == version, "modified runtime, preserving it")
            else:
                stage.rename(target)
                tx.undo.append(lambda: shutil.rmtree(target))
        configure(spec, tx)
        if previous != str(target):
            link(current, target)
            tx.undo.append(lambda: link(current, previous) if previous else current.unlink())
        for name in ENTRIES:
            slug = entry_name(name)
            dest = skills / slug
            if not dest.is_symlink():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.symlink_to(current / "entries" / slug)
                tx.undo.append(lambda d=dest: d.unlink())
        tx.flush()
        if version not in data["releases"]:
            data["releases"].append(version)
        data.update(skills=str(skills), active=version, t3Home=str(t3_home()))
        atomic(base / "manifest.json", json.dumps(data, indent=2).encode())
    except BaseException:
        tx.rollback()
        raise


def uninstall(data, company):
    if company not in data["profiles"]:
        return
    base = runtime_home()
    current = base / "current"
    skills = Path(data["skills"])
    require(skills == codex_home() / "skills", "Codex home changed")
    check_links(skills, current, True)
    owned = data["profiles"].pop(company)
    tx = Transaction(owned)
    for section, name, expected in owned["settings"]:
        actual = (tx.doc.get(section) or {}).get(name)
        require(actual is None or actual == expected, "preserving edited T3 setting: " + name)
        if actual is not None:
            del tx.doc[section][name]
            tx.changed = True
    agent = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    for filename, fingerprint in owned["files"].items():
        path = Path(filename)
        require((path == agent or path.parent == base / "wb") and not path.is_symlink()
                and (not path.exists() or checksum(path.read_bytes()) == fingerprint),
                "preserving modified file: " + filename)
    if not data["profiles"]:
        require(current.is_symlink() and os.readlink(current) == str(base / "releases" / data["active"]),
                "modified runtime link")
        for version in data["releases"]:
            folder = base / "releases" / version
            require(len(version) == 64 and not folder.is_symlink() and digest(folder) == version,
                    "preserving modified release")
    tx.flush()
    if str(agent) in owned["files"] and agent.exists():
        subprocess.run(["launchctl", "bootout", "gui/" + str(os.getuid()), str(agent)], capture_output=True)
    for filename in owned["files"]:
        Path(filename).unlink(missing_ok=True)
    if data["profiles"]:
        atomic(base / "manifest.json", json.dumps(data, indent=2).encode())
        return
    for name in ENTRIES:
        (skills / entry_name(name)).unlink(missing_ok=True)
    current.unlink()
    for version in data["releases"]:
        shutil.rmtree(base / "releases" / version)
    (base / "manifest.json").unlink()


def diagnose(data, spec, live):
    require(spec["company"] in data["profiles"], "install this profile first")
    current = runtime_home() / "current"
    skills = Path(data["skills"])
    check_links(skills, current, True)
    require(skills == codex_home() / "skills" and digest(current) == data["active"], "runtime drift")
    require(profile(spec["company"], current)["revision"] == spec["revision"], "reinstall updated maps")
    names = [entry_name(n) for n in ENTRIES]
    require(all((skills / name / "SKILL.md").is_file() for name in names), "missing skill links")
    routes = preflight(spec)
    report = {"ready": True, "profile": spec["company"], "installed": names, "routes": routes,
              "context": context_policy(spec),
              "versions": {t["instance"]: catalog(t["instance"]).get("version")
                           for t in spec["targets"].values()},
              "active": data["active"], "skillDiscovery": "check the picker in a fresh T3 session"}
    if spec["company"] == "wb":
        report.update(external="AGC kz", internal="WB loopback")

    if live:
        report["smoke"] = smoke(spec)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--company", choices=["wb"], default="default")
    modes = parser.add_mutually_exclusive_group()
    for flag in ("dry-run", "doctor", "uninstall"):
        modes.add_argument("--" + flag, action="store_true")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.smoke and not args.doctor:
        parser.error("--smoke requires --doctor")
    spec = profile(args.company)
    base = runtime_home()
    require(platform.system() == "Darwin", "T3 installer supports macOS only")
    if args.dry_run:
        data = read_manifest()
        initialized = (t3_home() / "userdata/settings.json").is_file()
        home = codex_home() if initialized else Path(os.getenv("CODEX_HOME") or "~/.codex").expanduser()
        skills = home / "skills"
        check_links(skills, base / "current", bool(data["profiles"]))
        return {"dryRun": True, "missing": dependencies(args.company), "runtime": str(base),
                "firstLaunchRequired": not initialized, "architecture": platform.machine(),
                "pythonRequired": "3.11+" if args.company == "wb" else "3.8+",
                "skills": str(skills), "entries": [entry_name(n) for n in ENTRIES],
                "profile": args.company, "roles": spec["roles"], "targets": spec["targets"]}
    if args.doctor:
        return diagnose(read_manifest(), spec, args.smoke)
    require(not base.is_symlink(), "refuse symlinked runtime home")
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (base / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = read_manifest()
        if args.uninstall:
            uninstall(data, args.company)
            return {"removed": args.company}
        provision(args.company, dependencies(args.company))
        if args.company == "wb":
            check_gateway()
        publish(data, spec)
        return diagnose(data, spec, False)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        problem = str(exc) if type(exc) is ValueError else type(exc).__name__
        deployed = runtime_home() / "current/entries"
        print(json.dumps({"ready": False, "problem": problem,
                          "stagedSkills": [entry_name(n) for n in ENTRIES
                                           if (deployed / entry_name(n) / "SKILL.md").is_file()],
                          "recovery": "Check provider sign-in and refresh T3, then repeat with the same profile."}))
        sys.exit(2)
