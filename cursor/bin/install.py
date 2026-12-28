#!/usr/bin/env python3
"""Install the current Agentic Loop skills, Task agents and optional Cursor hooks."""
from __future__ import annotations

import argparse
import filecmp
import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "bin"), str(ROOT / "cursor/hooks")]
from merge_hooks import merge
from skill_pack import brief, render

SLUG = "cursor-agentic-loop"


def build(stage, runtime):
    source = (ROOT / "skills/agentic-loop/references/model-routing.md").read_text()
    roles = json.loads(source.split("## Cursor routing\n", 1)[1].split("```json\n", 1)[1].split("```", 1)[0])
    agents = dict(re.findall(r"^(agentic-loop-[\w-]+)\s+->\s+([\w-]+)", source, re.M))
    if len(agents) != 12 or set(roles) != set(agents.values()) | {"planner"}:
        raise ValueError("invalid Cursor routing or incomplete agent map")
    package = stage / "runtime"
    refs = package / "skills/agentic-loop/references"
    refs.mkdir(parents=True)
    shutil.copyfile(ROOT / "VERSION", package / "VERSION")
    (package / ".cursor-runtime").write_text(json.dumps(roles, sort_keys=True))
    for group, files in (("bin", ("_common.py", "_workflow.py", "loop-state.py", "verify-gate.py")),
                         ("hooks", ("_ledger.py", "_watch.py", "_analytics.py", "telemetry-report.py"))):
        (package / group).mkdir()
        for name in files:
            shutil.copyfile(ROOT / group / name, package / group / name)
    for name in ("telemetry-collect.sh", "telemetry-collect.py", "cursor_report.py"):
        shutil.copy(ROOT / "cursor/hooks" / name, package / "hooks" / name)
    render(stage / "skills", "cursor", SLUG, shlex.quote(str(runtime / "bin/loop-state.py")),
           "/" + SLUG + " resume", "Use the standard Cursor profile only. Reject company flags.")
    shutil.copyfile(stage / "skills" / SLUG / "references/limits.md", refs / "limits.md")
    mapping = ["# Cursor routing", "", "Parent picker — `" + roles["planner"] + "`", "",
               "| Task agent | Role | Picker ID |", "|---|---|---|"]
    (stage / "agents").mkdir()
    for name, role in agents.items():
        src = (ROOT / "agents" / (name + ".md")).read_text()
        slug = "cursor-" + name
        model = roles[role]
        readonly = role in ("plan-reviewer", "reviewer", "external-reviewer")
        description = src.split("description:", 1)[1].split("\ntools:", 1)[0].strip()
        body = brief(src, shlex.quote(str(runtime / "bin/verify-gate.py")))
        header = (f"---\nname: {slug}\ndescription: {description}\nmodel: {model}\n"
                  f"readonly: {str(readonly).lower()}\n---\n")
        (stage / "agents" / (slug + ".md")).write_text(header + body)
        mapping.append(f"| `{slug}` | {role} | `{model}` |")
    for skill in (stage / "skills").iterdir():
        ref = skill / "references"
        contract = ref / "dispatch.md"
        contract.write_text(contract.read_text().replace("{{runtime}}", shlex.quote(str(runtime))))
        (ref / "model-routing.md").write_text("\n".join(mapping) + "\n")


def same(src, dest):
    if src.is_file():
        return dest.is_file() and filecmp.cmp(src, dest, shallow=False)
    if not dest.is_dir():
        return False
    def files(root):
        return {p.relative_to(root) for p in root.rglob("*") if "__pycache__" not in p.parts and p.is_file()}
    return files(src) == files(dest) and all(not (dest / f).is_symlink() and same(src / f, dest / f)
                                             for f in files(src))


def fingerprint(path):
    h = hashlib.sha256()
    files = [path] if path.is_file() else sorted(path.rglob("*"))
    for f in files:
        if f.is_symlink():
            raise ValueError("preserving linked file " + str(f))
        if f.is_file() and "__pycache__" not in f.parts:
            h.update(str(f.relative_to(path)).encode() + b"\0")
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def install(args, stage):
    home = Path(os.getenv("CURSOR_HOME") or "~/.cursor").expanduser().resolve()
    skills = Path(os.getenv("CURSOR_SKILLS_DIR") or home / "skills").expanduser().resolve()
    agents = Path(os.getenv("CURSOR_AGENTS_DIR") or home / "agents").expanduser().resolve()
    runtime = home / "agentic-loop/runtime"
    build(stage, runtime)
    targets = [(stage / "runtime", runtime)]
    for group, dest in (("skills", skills), ("agents", agents)):
        targets.extend((item, dest / item.name) for item in sorted((stage / group).iterdir()))
    manifest = runtime.parent / "cursor-files.json"
    if manifest.is_symlink():
        raise ValueError("preserving linked manifest")
    previous = json.loads(manifest.read_text()) if manifest.exists() else {}
    current = {str(dest): fingerprint(src) for src, dest in targets}
    changes = []
    for src, dest in targets:
        if dest.is_symlink():
            raise ValueError("preserving linked path " + str(dest))
        if dest.exists():
            if same(src, dest):
                if not args.uninstall:
                    continue
            elif previous.get(str(dest)) != fingerprint(dest) and (not args.force or args.uninstall):
                raise ValueError(f"preserving local changes at {dest}. Back up edits and use --force to upgrade.")
        elif args.uninstall:
            continue
        changes.append((None if args.uninstall else src, dest))
    if args.uninstall:
        if manifest.exists():
            changes.append((None, manifest))
    elif previous != current:
        record = stage / "manifest"
        record.write_text(json.dumps(current, sort_keys=True))
        changes.append((record, manifest))
    config = home / "hooks.json"
    if not args.no_hooks and (config.exists() or not args.uninstall):
        if config.is_symlink():
            raise ValueError("preserving linked hooks.json")
        original = config.read_text() if config.exists() else ""
        template = json.loads((ROOT / "cursor/hooks/hooks.template.json").read_text())
        merged = merge(json.loads(original or "{}"), template, args.uninstall)
        if merged != json.loads(original or "{}"):
            staged = stage / "hooks.json"
            staged.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n")
            staged.chmod(0o600)
            changes.append((staged, config))
    with ExitStack() as temp, ExitStack() as undo:
        for src, dest in changes:
            dest.parent.mkdir(parents=True, exist_ok=True)
            work = Path(temp.enter_context(tempfile.TemporaryDirectory(dir=dest.parent)))
            if dest == config and (dest.read_text() if dest.exists() else "") != original:
                raise ValueError("Cursor hooks changed during installation, retry")
            if dest.exists():
                dest.rename(work / "previous")
                undo.callback((work / "previous").rename, dest)
            if src:
                if src.is_dir():
                    shutil.copytree(src, work / "new")
                else:
                    shutil.copy(src, work / "new")
                (work / "new").rename(dest)
                undo.callback(dest.rename, work / "new")
        undo.pop_all()
    print("Cursor Agentic Loop removed" if args.uninstall else
          "Cursor ready. Reload the window and use /cursor-agentic-loop full (6 skills, 12 agents).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--no-hooks", action="store_true", help="leave hooks.json untouched")
    mode.add_argument("--force", action="store_true", help="replace changed Agentic Loop files")
    mode.add_argument("--uninstall", action="store_true", help="remove unchanged files and hook registrations")
    try:
        with tempfile.TemporaryDirectory() as directory:
            install(parser.parse_args(), Path(directory))
    except (ValueError, OSError, KeyError, TypeError, IndexError) as exc:
        sys.exit("Cursor setup failed. " + str(exc))
