"""Shared helpers for the agentic-loop bin/ scripts (verify gate, loop state, evals)."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
T3_BIN = HERE.parent / "t3code/bin" if (HERE.parent / "t3code/bin").is_dir() else HERE

# hooks/ is a sibling of bin/ both in the repo and in ~/.claude/agentic-loop/
sys.path.insert(0, str(HERE.parent / "hooks"))

STEP_ORDER = ["-1", "0", "1", "2", "3", "4", "4.5", "5", "6", "7", "8", "9", "10"]
STEP_NAMES = {
    "-1": "Markup bootstrap", "0": "Index", "1": "Brainstorm", "2": "Plan Make",
    "3": "Plan Review", "4": "Plan Exec", "4.5": "Verify gate", "5": "Agent Review",
    "6": "Code Smells", "7": "External Review", "8": "Critical Review", "9": "Docs & PR",
    "10": "Human Review",
}
DEFAULT_FINGERPRINT_EXCLUDE = [".llm", "docs/agentic", "docs/plans"]


def step_name(state, step):
    if state.get("entry") == "quick":
        if step == "4":
            return "Quick fix & tests"
        if step == "4.5":
            return "Parent verification"
    return STEP_NAMES.get(step, "Other")


def claude_home() -> Path:
    env = os.environ.get("CLAUDE_HOME")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def git(root: Path, *args: str, binary: bool = False):
    """Run git in root; return stdout (str or bytes) or None on failure."""
    try:
        p = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    except OSError:
        return None
    if p.returncode != 0:
        return None
    return p.stdout if binary else p.stdout.decode(errors="replace").strip()


def project_root(start: Path | None = None) -> Path:
    base = (start or Path.cwd()).resolve()
    top = git(base, "rev-parse", "--show-toplevel")
    return Path(top) if top else base


def llm_dir(root: Path) -> Path:
    return root / ".llm"


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    """Atomic write: never leaves a half-written state file behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


_WALK_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "target"}


def _walk_fingerprint(root: Path, exclude) -> str:
    """Outside git: hash path + size + mtime of every file, skipping agent scratch and caches."""
    excluded = {(root / p).resolve() for p in exclude}
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames
                             if d not in _WALK_SKIP and (here / d).resolve() not in excluded)
        for name in sorted(filenames):
            f = here / name
            if f.resolve() in excluded:
                continue
            try:
                st = f.stat()
            except OSError:
                continue
            h.update(f"{f.relative_to(root)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return "fs-" + h.hexdigest()[:13]


def tree_fingerprint(root: Path, exclude=None) -> str:
    """Hash of HEAD + working-tree changes + untracked files, ignoring agent scratch paths.

    Used to tell whether a green verify run still describes the current code. Outside a git
    repo it falls back to a path/size/mtime walk of the tree.
    """
    exclude = DEFAULT_FINGERPRINT_EXCLUDE if exclude is None else exclude
    if git(root, "rev-parse", "--is-inside-work-tree") != "true":
        return _walk_fingerprint(root, exclude)
    spec = ["--", "."] + [f":(exclude){p}" for p in exclude]
    h = hashlib.sha256()
    head = git(root, "rev-parse", "HEAD")
    h.update((head or "no-head").encode())
    if head:
        diff = git(root, "diff", "HEAD", "--binary", *spec, binary=True)
        h.update(diff or b"")
    else:
        h.update(git(root, "diff", "--cached", "--binary", *spec, binary=True) or b"")
        h.update(b"\0--unstaged--\0")
        h.update(git(root, "diff", "--binary", *spec, binary=True) or b"")
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "-z", *spec, binary=True) or b""
    for rel in sorted(p for p in untracked.split(b"\0") if p):
        h.update(rel)
        try:
            h.update(hashlib.sha256((root / rel.decode(errors="replace")).read_bytes()).digest())
        except OSError:
            h.update(b"unreadable")
    return h.hexdigest()[:16]


def limits_file() -> Path | None:
    """limits.md is the single source of truth for loop caps (repo layout first, then installed)."""
    rel = Path("skills") / "agentic-loop" / "references" / "limits.md"
    for cand in (HERE.parent / rel, claude_home() / rel):
        if cand.exists():
            return cand
    return None


_LIMIT_ROW = re.compile(r"^\|\s*`([a-z_]+)`\s*\|\s*(\d+)\s*\|")


def load_limits() -> dict:
    """Parse the limits table in limits.md: rows like | `key` | 3 | ... |."""
    path = limits_file()
    if path is None:
        sys.exit("limits.md not found (expected under skills/agentic-loop/references/) - reinstall")
    limits = {}
    for line in path.read_text().splitlines():
        m = _LIMIT_ROW.match(line.strip())
        if m:
            limits[m.group(1)] = int(m.group(2))
    if not limits:
        sys.exit(f"no limits parsed from {path}")
    return limits


@contextmanager
def writer(root):
    """Serialize state and gate writers across all installed clients."""
    folder = llm_dir(root) / "verify"
    folder.mkdir(parents=True, exist_ok=True)
    if not (folder / ".gitignore").exists():
        (folder / ".gitignore").write_text("*\n")
    with (folder / ".workflow.lock").open("a") as lock:
        if os.name == "posix":
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                sys.exit("another loop writer is active, retry after it finishes")
        yield


def client():
    if (HERE.parent / ".cursor-runtime").is_file():
        return "cursor"
    if (HERE.parent / ".t3-release").is_file():
        return "t3"
    return "claude"


def check_owner(state):
    owner = state.get("client") or ("t3" if "t3" in state else "cursor" if "cursor" in state else "claude")
    if owner != client():
        sys.exit("checkpoint belongs to " + owner + ", use its original client")


def verification_key(root, cfg):
    # .llm is excluded from the project fingerprint. Bind the actual rules and run separately.
    state = read_json(llm_dir(root) / "loop-state.json", {})
    check_owner(state)
    return {"run_id": state.get("run_id"),
            "client": client(),
            "config": hashlib.sha256(json.dumps(cfg, sort_keys=True).encode()).hexdigest(),
            "fingerprint": tree_fingerprint(root, cfg.get("fingerprint_exclude"))}


def append_ledger_event(root: Path, event: dict) -> None:
    """Best-effort: record an event in the project's telemetry ledger."""
    try:
        from _ledger import ensure_dir, resolve_dir, rotate  # noqa: WPS433
        d = ensure_dir(resolve_dir(root))
        ledger = d / "events.jsonl"
        if client() == "t3":
            state = read_json(llm_dir(root) / "loop-state.json", {})
            for key in ("run_id", "session", "attempt"):
                event.setdefault(key, state.get(key))
            event.setdefault("step", state.get("current_step"))
            if event.get("type") in ("mark", "resume"):
                event["thread"] = os.environ.get("T3CODE_THREAD_ID")
        rotate(ledger)
        event.setdefault("ts", time.time())
        with ledger.open("a") as fh:
            fh.write(json.dumps(event, separators=(",", ":")) + "\n")
    except Exception:  # telemetry must never break the gate
        pass
