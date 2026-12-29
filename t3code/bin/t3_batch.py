"""Select a contiguous, conflict-free prefix of the remaining T3 plan."""
from pathlib import Path
import re
import unicodedata

HEADER = re.compile(r"^### (?:Task|Iteration) (\d+)\b.*$", re.M)
FILE = re.compile(r"-\s+(?:Create|Modify|Delete|Test|Create / Modify):\s*(`[^`]+`(?:\s*,\s*`[^`]+`)*)", re.I)
BARRIER = re.compile(r"fails until|needs? task|requires? task|after task|depends on|shared (?:state|artifact|database|file)|"
                     r"\bserial(?:ly)?\b|^\s*[-*]\s+(?:Create|Modify|Delete|Test):", re.I | re.M)


def _paths(root, lines):
    """Only exact project files can run concurrently. Reject aliases conservatively."""
    files = []
    for line in lines:
        match = FILE.fullmatch(line)
        if not match:
            return []
        for name in re.findall(r"`([^`]+)`", match[1]):
            path = root / name
            if (not re.fullmatch(r"[\w./+@-]+", name) or Path(name).is_absolute()
                    or any(p in ("", ".", "..") for p in name.split("/"))):
                return []
            try:
                if path.resolve() != path or path.is_dir() or (path.exists() and path.stat().st_nlink > 1):
                    return []
            except (OSError, RuntimeError):
                return []
            files.append(name)
    return files


def _scope(root, body):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if not lines or lines[0] not in ("**Files:**", "Files:", "**Files**:"):
        return [], None
    i = 1
    while i < len(lines) and FILE.fullmatch(lines[i]):
        i += 1
    files = _paths(root, lines[1:i])
    group = None
    while i < len(lines) and not re.match(r"- \[[ xX]\]", lines[i]):
        line = lines[i]
        if re.fullmatch(r"Parallel group: [\w.-]+", line) and group is None:
            group = line.split()[-1]
            if group.lower() in ("none", "-"):
                return [], None
        elif not line.startswith("Depends on:") and (
                not line.startswith("Constraints:") or BARRIER.search(line)):
            return [], None
        i += 1
    rest = "\n".join(lines[i:])
    if BARRIER.search(rest) or re.search(r"(?im)^(?:Depends on|Parallel group|\**Files):", rest):
        return [], None
    return files, group


def _conflict(files, previous):
    for name in files:
        key = unicodedata.normalize("NFC", name.casefold())
        if any(key == p or key.startswith(p + "/") or p.startswith(key + "/") for p in previous):
            return True
        previous.add(key)
    return False


def select(root, text):
    parts = HEADER.split(text)[1:]
    numbers = [int(n) for n in parts[::2]]
    if not numbers or len(set(numbers)) != len(numbers) or min(numbers) < 1:
        raise ValueError("expected unique numbered task sections")
    completed, used, batch = set(), set(), []
    for number, body in zip(numbers, parts[1::2]):
        checks = re.findall(r"(?m)^\s*[-*] \[([ xX])\]", body)
        if checks and " " not in checks:
            if batch:
                break
            completed.add(number)
            continue
        deps = re.findall(r"(?im)^\s*Depends on:[ \t]*(.*)$", body)
        if deps:
            value = deps[0].strip().lower()
            valid = len(deps) == 1 and (value == "none" or (
                re.fullmatch(r"\d+(?:\s*,\s*\d+)*", value)
                and {int(v) for v in value.split(",")} <= completed))
            if not valid:
                if batch:
                    break
                raise ValueError(f"Task {number} has unresolved or invalid dependencies")
        files, group = _scope(root, body)
        safe = bool(files and checks and (deps or group)) and not _conflict(files, used)
        if batch and (not safe or batch[0]["group"] != group):
            break
        batch.append(dict(number=number, files=files, group=group))
        if not safe or len(batch) == 3:
            break
    return batch
