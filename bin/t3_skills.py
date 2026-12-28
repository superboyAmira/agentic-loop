"""Package T3 entry points and portable child briefs from the Claude skill pack."""
from __future__ import annotations

import hashlib
import re
import shutil
from pathlib import Path

from t3_routing import ROOT, profile, require

ENTRIES = {
    "agentic-loop": "Run or resume a multi-provider coding loop in T3 Code with verified delegation and human handoff.",
    "agentic-loop-brainstorm": "Explore requirements and design a change in the T3 parent.",
    "agentic-loop-plan-make": "Write an implementation plan and delegate two independent plan reviews in T3.",
    "agentic-loop-plan-exec": "Implement a plan in T3 with isolated tasks, scoped fixes and deterministic gates.",
    "agentic-loop-review": "Run a multi-phase T3 review of the current changes behind a fresh verification gate.",
    "agentic-loop-docs-pr": "Delegate documentation, verify the result and prepare a local PR draft in T3.",
}


def entry_name(name):
    return name.replace("agentic-loop", "agentic-loop-t3", 1)


def brief(source):
    body = source.split("\n---\n", 1)[1]
    body = re.sub(r"(?m)^(- )?Tool discipline:.*$", "Use native inspection and execution tools within scope.", body)
    body = body.replace("`Read`/`Grep`", "native inspection tools")
    body = body.replace("via `Bash`", "in the shell")
    body = body.replace("`Bash`", "The shell").replace("~/.claude/agentic-loop/bin/verify-gate.py",
        '"$HOME/Library/Application Support/agentic-loop/t3/current/bin/verify-gate.py"')
    body = body.replace("`.llm/loop-state.*.json`", "`.llm/loop-state.*.json`, `.llm/t3.lock`")
    if "git diff" in body:
        body = ("For an unborn branch inspect the index and untracked files directly. "
                "Exclude runtime state, telemetry and scratch files.\n" + body)
    return "Use only the shared project. No further delegation, commits or publishing.\n" + body


def digest(root):
    h = hashlib.sha256()
    for file in sorted(root.rglob("*")):
        if "__pycache__" in file.parts or file.suffix == ".pyc":
            continue
        require(not file.is_symlink(), "unexpected symlink in package")
        if file.is_file():
            h.update(str(file.relative_to(root)).encode() + b"\0")
            # The installation record contains this digest. Hash the empty
            # marker here, as in the original versioned packages.
            content = b"" if file == root / ".t3-release" else file.read_bytes()
            h.update(hashlib.sha256(content).digest())
    return h.hexdigest()


def build(dest):
    templates = ROOT / "templates/t3"
    sections = re.split(r"^## (agentic-loop[\w-]*)\n", (templates / "phases.md").read_text(), flags=re.M)
    phases = dict(zip(sections[1::2], sections[2::2]))
    require(phases.keys() == ENTRIES.keys(), "missing T3 phase")
    reference = ROOT / "skills/agentic-loop/references"
    (dest / ".t3-release").touch()
    shutil.copyfile(ROOT / "VERSION", dest / "VERSION")
    for group in ("bin", "hooks"):
        (dest / group).mkdir()
        for src in (ROOT / group).glob("*.py"):
            shutil.copyfile(src, dest / group / src.name)
    for name in ("limits.md", "model-routing.md", "model-routing.wb.md"):
        target = dest / "skills/agentic-loop/references" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(reference / name, target)
    (dest / "briefs").mkdir()
    agents = profile("default")["agents"]
    require(agents == profile("wb")["agents"], "T3 agent maps differ")
    for name in agents:
        src = ROOT / "agents" / (name + ".md")
        (dest / "briefs" / (name[13:] + ".md")).write_text(brief(src.read_text()))
    for name, description in ENTRIES.items():
        slug = entry_name(name)
        original = ROOT / "skills" / name
        require((original / "SKILL.md").read_text().startswith("---\nname: " + name + "\n"),
                "source skill mismatch: " + name)
        out = dest / "entries" / slug
        refs = out / "references"
        refs.mkdir(parents=True)
        shutil.copyfile(templates / "dispatch.md", refs / "dispatch.md")
        for file in ("limits.md", "session-docs.md"):
            content = (reference / file).read_text().replace(
                "~/.claude/agentic-loop/bin/loop-state.py", '"$HOME/Library/Application Support/agentic-loop/t3/current/bin/loop-state.py"')
            content = content.replace("/agentic-loop resume", "$agentic-loop-t3 resume")
            content = content.replace("recommend `/compact` or fresh session", "recommend a fresh session")
            content = content.replace("and PR created, or user stops", "and local draft ready, or user stops")
            (refs / file).write_text(content)
        if name == "agentic-loop-plan-make":
            shutil.copyfile(original / "references/plan-template.md", refs / "plan-template.md")
        header = ("---\nname: " + slug + "\ndescription: " + description + "\n---\n\n"
                  "Read [the T3 execution contract](references/dispatch.md) before proceeding. "
                  "Follow [loop limits](references/limits.md). Inherit an active run's profile. "
                  "For standalone use, initialize once with the user's entry and profile.\n")
        (out / "SKILL.md").write_text(header + phases[name])
    return digest(dest)
