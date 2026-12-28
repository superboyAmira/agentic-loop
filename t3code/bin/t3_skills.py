"""Package T3 entry points and portable child briefs from the Claude skill pack."""
from __future__ import annotations

import hashlib
import shutil
import sys

from t3_routing import ROOT, profile, require

sys.path.insert(0, str(ROOT / "bin"))
from skill_pack import ENTRIES, brief, render


def entry_name(name):
    return name.replace("agentic-loop", "agentic-loop-t3", 1)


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
    reference = ROOT / "skills/agentic-loop/references"
    (dest / ".t3-release").touch()
    shutil.copyfile(ROOT / "VERSION", dest / "VERSION")
    for group in ("bin", "hooks"):
        (dest / group).mkdir()
        for source in (ROOT / group, ROOT / "t3code" / group):
            for src in source.glob("*.py"):
                if src.name not in ("t3-install.py", "t3_setup.py", "t3_skills.py", "skill_pack.py"):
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
        gate = '"$HOME/Library/Application Support/agentic-loop/t3/current/bin/verify-gate.py"'
        (dest / "briefs" / (name[13:] + ".md")).write_text(brief(src.read_text(), gate, t3=True))
    render(dest / "entries", "t3code", "agentic-loop-t3",
           '"$HOME/Library/Application Support/agentic-loop/t3/current/bin/loop-state.py"',
           "$agentic-loop-t3 resume", "Use the installed T3 profile for all entries. Reject runtime profile overrides.")
    return digest(dest)
