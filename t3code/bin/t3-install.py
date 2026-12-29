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
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path

from t3_providers import check_transport, codex_home, context_policy, preflight, smoke
from t3_routing import catalog, profile, require, runtime_home, selected_profile, t3_home
from t3_setup import LABEL, configure, dependencies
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


def read_install():
    base = runtime_home()
    current = base / "current"
    if current.is_symlink():
        # Migrate the original installer without following arbitrary links.
        data = json.loads((base / "manifest.json").read_text())
        require(data["schema"] == 1 and data["active"] in data["releases"] and
                len(data["active"]) == 64 and all(c in "0123456789abcdef" for c in data["active"]) and
                os.readlink(current) == str(base / "releases" / data["active"]) and
                not (base / "releases").is_symlink() and not (base / "releases" / data["active"]).is_symlink(),
                "unknown runtime link")
    elif current.exists():
        marker = current / ".t3-release"
        require(marker.is_file() and not marker.is_symlink(), "unmanaged runtime directory")
        data = json.loads(marker.read_text())
    else:
        return {"profiles": {}}
    require(data["t3Home"] == str(t3_home()) and data["skills"] == str(codex_home() / "skills"),
            "T3 or Codex home changed")
    require(digest(current) == data["active"], "preserving modified runtime")
    return data


class Transaction:
    """Store ownership hashes only. Roll back edits to individual settings on failure."""

    def __init__(self, owned):
        self.owned = owned
        self.undo = ExitStack()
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
        self.undo.callback(path.unlink, missing_ok=True)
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
        self.undo.callback(lambda: atomic(self.path, self.initial) if self.path.read_bytes() == data else None)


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
    current = base / "current"
    skills = codex_home() / "skills"
    check_links(skills, current, bool(data["profiles"]))
    profiles = deepcopy(data["profiles"])
    tx = Transaction(profiles.setdefault(spec["company"], {"files": {}, "settings": []}))
    with tempfile.TemporaryDirectory(dir=base) as folder, tx.undo:
        stage = Path(folder) / "stage"
        stage.mkdir()
        version = build(stage)
        configure(spec, tx)
        # A profile switch stays inactive until the new provider checks pass.
        selected = spec["company"] if data.get("selectedProfile") == spec["company"] else None
        record = dict(profiles=profiles, skills=str(skills), t3Home=str(t3_home()), active=version,
                      selectedProfile=selected)
        if record != data:
            atomic(stage / ".t3-release", json.dumps(record).encode())
            if current.exists():
                old = Path(folder) / "previous"
                current.rename(old)
                tx.undo.callback(old.rename, current)
            stage.rename(current)
            tx.undo.callback(current.rename, stage)
        skills.mkdir(parents=True, exist_ok=True)
        for name in ENTRIES:
            slug = entry_name(name)
            dest = skills / slug
            if not dest.is_symlink():
                dest.symlink_to(current / "entries" / slug)
                tx.undo.callback(dest.unlink)
        tx.flush()
        if "releases" in data:
            # Leave pre-upgrade snapshots intact, outside the active install.
            backup = base / "releases/manifest.json"
            require(not backup.exists() and not backup.is_symlink(), "legacy backup already exists")
            (base / "manifest.json").rename(backup)
        tx.undo.pop_all()


def install(data, spec):
    publish(data, spec)
    record = read_install()
    report = diagnose(record, spec, spec["company"] == "wb")
    if record["selectedProfile"] != spec["company"]:
        record["selectedProfile"] = spec["company"]
        atomic(runtime_home() / "current/.t3-release", json.dumps(record).encode())
    return report


def uninstall(data, company):
    if company not in data["profiles"]:
        return
    base = runtime_home()
    current = base / "current"
    skills = codex_home() / "skills"
    require(not current.is_symlink(), "run the installer once to migrate the legacy layout")
    check_links(skills, current, True)
    owned = data["profiles"].pop(company)
    tx = Transaction(owned)
    for section, name, expected in owned["settings"]:
        # Older installations recorded model picker ordering as an owned setting.
        if section == "providerModelPreferences":
            continue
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
    tx.flush()
    if str(agent) in owned["files"] and agent.exists():
        subprocess.run(["launchctl", "bootout", "gui/" + str(os.getuid()), str(agent)], capture_output=True)
    for filename in owned["files"]:
        Path(filename).unlink(missing_ok=True)
    if data["profiles"]:
        if data.get("selectedProfile") == company:
            data["selectedProfile"] = None
        atomic(current / ".t3-release", json.dumps(data).encode())
        return
    for name in ENTRIES:
        (skills / entry_name(name)).unlink(missing_ok=True)
    shutil.rmtree(current)


def diagnose(data, spec, live):
    require(spec["company"] in data["profiles"], "install this profile first")
    current = runtime_home() / "current"
    skills = Path(data["skills"])
    check_links(skills, current, True)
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
    parser.add_argument("--company", choices=["wb", "default"],
                        help="check AGC and run synthetic WB worker tests during installation")
    modes = parser.add_mutually_exclusive_group()
    for flag in ("dry-run", "doctor", "uninstall"):
        modes.add_argument("--" + flag, action="store_true")
    parser.add_argument("--smoke", action="store_true")
    args = parser.parse_args()
    if args.smoke and not args.doctor:
        parser.error("--smoke requires --doctor")
    if not args.company:
        args.company = selected_profile() if args.doctor or args.uninstall else "default"
    spec = profile(args.company)
    base = runtime_home()
    require(platform.system() == "Darwin", "T3 installer supports macOS only")
    require(platform.machine() in ("arm64", "x86_64"), "unsupported Mac architecture")
    require(not base.is_symlink(), "refuse symlinked runtime home")
    if not args.uninstall:
        missing = dependencies(args.company)
        if args.dry_run:
            return {"dryRun": True, "missing": missing, "runtime": str(base / "current"),
                    "profile": args.company, "entries": [entry_name(n) for n in ENTRIES]}
        if missing:
            print("Missing prerequisites. Install them and repeat the same command:", file=sys.stderr)
            for name, command in missing.items():
                print("  " + name + "  " + command, file=sys.stderr)
            if "agc" in missing:
                print("  Connect Codex with agc guardrail setup --zone kz --host codex", file=sys.stderr)
            if any(cmd.startswith("brew ") for cmd in missing.values()):
                print("  Homebrew installation instructions at https://brew.sh", file=sys.stderr)
            sys.exit(2)
        require((t3_home() / "userdata/settings.json").is_file(),
                "open T3 Code once, finish provider sign-in and rerun the installer")
    if args.doctor:
        return diagnose(read_install(), spec, args.smoke)
    if args.company == "wb" and not args.uninstall:
        check_transport()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (base / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        data = read_install()
        if args.uninstall:
            uninstall(data, args.company)
            return {"removed": args.company}
        verified = install(data, spec)
        return {"ready": True, "profile": args.company, "skills": len(verified["installed"]),
                "routes": list(verified["routes"]), "checks": verified.get("smoke", "local catalogs"),
                "next": "$agentic-loop-t3 full"}


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        problem = str(exc) if type(exc) is ValueError else type(exc).__name__
        print("T3 setup failed. " + problem, file=sys.stderr)
        sys.exit(2)
