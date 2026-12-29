#!/usr/bin/env python3
"""agentic-loop deterministic verification gate (build / vet / lint / test).

  verify-gate.py init [--force]          detect commands -> .llm/verify.json (committed)
  verify-gate.py run [--label 4.5] [--only build,test | --local]
                                         run them; write .llm/verify/last.json (partial runs:
                                         partial.json) + per-step logs
  verify-gate.py check [--label 4.5]     green only if the last run passed AND the tree is unchanged
  verify-gate.py show                    print the config in effect
  verify-gate.py manifest                read-only check of .llm/manifest.json paths and schema

Exit 0 indicates success. Exit 1 indicates a failed run, invalid manifest or
unsatisfied check (including stale or invalid rules). Exit 2 indicates usage
errors, missing configuration or rejected commands in init, run or show.
stdout is one JSON object meant to be parsed; full logs are in .llm/verify/<step>.log.
"""
from __future__ import annotations

import argparse
from fnmatch import fnmatchcase
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (  # noqa: E402
    DEFAULT_FINGERPRINT_EXCLUDE, append_ledger_event, git, llm_dir, now_iso, project_root,
    read_json, verification_key, check_owner, writer, write_json,
)

DEFAULT_TIMEOUT_S = 900
TAIL_LINES = 60
HINT_LINES = 5
HINT_LINE_MAX = 160
_MAKE_RULE = re.compile(r"^([A-Za-z0-9_./-][A-Za-z0-9_./ -]*?)\s*::?(?![:=])")
_FAIL_HINT_RE = re.compile(
    r"(^---\s+FAIL:|^FAIL\b|^FAILED\b|\bAssertionError\b|\berror(?:\[E\d+\])?:|\bFAILURES\b|"
    r"\.[a-zA-Z0-9_]+:\d+:|^\s*E\s+\S|[✖✕✗])"
)


def _extract_failed_hints(text: str) -> list[str]:
    """Extract up to HINT_LINES compact failure markers (test/file/package names) without pasting logs."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    hints = []
    seen = set()
    for ln in lines:
        if _FAIL_HINT_RE.search(ln):
            clipped = ln[:HINT_LINE_MAX]
            if clipped not in seen:
                seen.add(clipped)
                hints.append(clipped)
                if len(hints) >= HINT_LINES:
                    return hints
    if not hints and lines:
        hints = [ln[:HINT_LINE_MAX] for ln in lines[-3:]]
    return hints


def config_path(root: Path) -> Path:
    return llm_dir(root) / "verify.json"


def results_dir(root: Path) -> Path:
    return llm_dir(root) / "verify"


def _node_steps(root: Path) -> list:
    pkg = read_json(root / "package.json", {}) or {}
    scripts = pkg.get("scripts") or {}
    if (root / "pnpm-lock.yaml").exists():
        pm = "pnpm"
    elif (root / "yarn.lock").exists():
        pm = "yarn"
    elif (root / "bun.lockb").exists() or (root / "bun.lock").exists():
        pm = "bun"
    else:
        pm = "npm"
    steps = []
    for name in ("build", "typecheck", "lint", "test"):
        body = scripts.get(name, "")
        if not body or "no test specified" in body:
            continue
        step = {"name": name, "cmd": f"{pm} run {name}"}
        if name == "build":
            step["blocking"] = True
        steps.append(step)
    return steps


def _make_targets(root: Path) -> set:
    mk = root / "Makefile"
    if not mk.exists():
        return set()
    targets = set()
    for line in mk.read_text(errors="replace").splitlines():
        # `name:` or `name::` rules; not `name := value` / `name ::= value` assignments.
        m = _MAKE_RULE.match(line)
        if m:
            targets.update(t for t in m.group(1).split() if not t.startswith("."))
    return targets


def detect(root: Path) -> list:
    """Best-effort command detection. The orchestrator confirms the result with the user."""
    if (root / "go.mod").exists():
        return [
            {"name": "build", "cmd": "go build ./...", "blocking": True},
            {"name": "vet", "cmd": "go vet ./..."},
            {"name": "lint", "cmd": "golangci-lint run", "requires": "golangci-lint", "optional": True},
            {"name": "test", "cmd": "go test ./...", "timeout": 1800},
        ]
    if (root / "Cargo.toml").exists():
        return [
            {"name": "build", "cmd": "cargo build --all-targets", "blocking": True},
            {"name": "lint", "cmd": "cargo clippy --all-targets -- -D warnings",
             "requires": "cargo-clippy", "optional": True},
            {"name": "test", "cmd": "cargo test"},
        ]
    if (root / "package.json").exists():
        steps = _node_steps(root)
        if steps:
            return steps
    if any((root / f).exists() for f in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt")):
        steps = [{"name": "lint", "cmd": "ruff check .", "requires": "ruff", "optional": True}]
        if (root / "mypy.ini").exists() or "[tool.mypy]" in (
                (root / "pyproject.toml").read_text(errors="replace") if (root / "pyproject.toml").exists() else ""):
            steps.append({"name": "typecheck", "cmd": "mypy .", "requires": "mypy"})
        steps.append({"name": "test", "cmd": "python3 -m pytest -q"})
        return steps
    targets = _make_targets(root)
    steps = []
    for name in ("build", "lint", "test"):
        if name in targets:
            step = {"name": name, "cmd": f"make {name}"}
            if name == "build":
                step["blocking"] = True
            steps.append(step)
    return steps


def load_config(root: Path):
    cfg = read_json(config_path(root))
    if not isinstance(cfg, dict) or not cfg.get("steps"):
        return None
    return cfg


# --- preflight: reject configuration commands that can rewrite files ------------------------

_SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "ash"}
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_KEYWORDS = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "case", "esac",
             "!", "{", "}", "function"}
_GENERIC_WRITE_FLAGS = {"--fix", "--fix-only", "--write", "--in-place", "--sync", "--sync-session",
                        "--auto-fix", "--write-back", "--apply"}
_W_OPTIONAL_TOOLS = {"gofmt", "gofumpt", "goimports", "shfmt", "prettier", "clang-format", "dprint"}
_INPLACE_SHORT_TOOLS = {"sed", "perl", "ruby"}
_MAKE_VALUE_OPTS = {"-f", "--file", "--makefile", "-C", "--directory", "-I", "-o", "-W", "--what-if", "--new-file",
                    "-E", "--eval"}
# Target/script names that usually rewrite files (make/just/task targets and `npm run <script>`).
_MUTATING_TARGET = re.compile(
    r"(^|[:._-])(fix|lint-fix|fmt|format|write|update|sync|generate|gen|codegen|autofix|prettier|reformat)($|[:._-])",
    re.I)
_GIT_MUTATING = {"add", "am", "apply", "bisect", "checkout", "cherry-pick", "clean", "clone", "commit",
                 "config", "fetch", "filter-branch", "format-patch", "gc", "init", "merge", "mv", "notes",
                 "pull", "push", "rebase", "reflog", "remote", "reset", "restore", "revert", "rm", "stash",
                 "submodule", "switch", "tag", "update-index", "update-ref", "worktree", "write-tree",
                 "commit-tree", "hash-object", "maintenance", "prune", "repack", "symbolic-ref"}
_GIT_READONLY_CONFIG = {"--get", "--get-all", "--get-regexp", "--list", "-l"}
_GIT_BRANCH_LIST = {"-a", "--all", "-l", "--list", "-r", "--remotes", "--show-current", "-v", "-vv", "--contains",
                    "--merged", "--no-merged", "--points-at"}
_GIT_BRANCH_FILTERS = {"-l", "--list", "--contains", "--merged", "--no-merged", "--points-at", "--show-current"}

# python -m modules and what they may do
_PY_MODULES_REJECT = {"venv": "creates a virtual environment", "ensurepip": "installs pip packages",
                      "http.server": "starts a server", "pip": "manages installed packages",
                      "build": "builds and writes distribution artifacts", "twine": "publishes packages",
                      "flit": "builds or publishes packages", "hatch": "builds or publishes packages",
                      "pyinstaller": "writes a bundled artifact", "uvicorn": "starts a server",
                      "gunicorn": "starts a server", "django": "runs application management commands",
                      "alembic": "migrates databases", "tox": "creates environments and runs isolated builds",
                      "nox": "creates environments", "pre-commit": "installs or rewrites git hooks"}
_PY_MODULES_CONDITIONAL = {"black": ({"--check", "--diff", "--code", "-c"}, "black rewrites files unless --check/--diff"),
                           "isort": ({"--check", "--diff", "--check-only", "-c"}, "isort rewrites files unless --check/--diff"),
                           "ruff": ({"--check", "--diff"}, "ruff rewrites files unless --check/--diff; use `ruff check`")}
_PY_PIP_READONLY = {"list", "show", "freeze", "check", "config", "debug", "hash", "help", "--version", "-V", "index", "inspect"}


def _strip_quotes_aware_split(text: str) -> list:
    """Split shell text on top-level control operators (; && || | & newline), keeping quotes."""
    parts, cur = [], []
    i, n = 0, len(text)
    quote = None
    depth = 0
    while i < n:
        ch = text[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                cur.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"'):
            quote = ch
            cur.append(ch)
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            cur.append(ch)
            cur.append(text[i + 1])
            i += 2
            continue
        if ch == "$" and text[i + 1:i + 2] == "(":
            depth += 1
            cur.append(ch)
            cur.append("(")
            i += 2
            continue
        if ch == "(":
            cur.append(ch)
            i += 1
            continue
        if ch == ")":
            depth = max(0, depth - 1)
            cur.append(ch)
            i += 1
            continue
        if depth == 0 and ch in ";|&\n":
            nxt = text[i + 1:i + 2]
            if ch == "&" and (nxt == ">" or nxt.isdigit()):
                cur.append(ch)
                i += 1
                continue
            if nxt == ch and ch in "|&":
                i += 2
            else:
                i += 1
            parts.append("".join(cur))
            cur = []
            continue
        cur.append(ch)
        i += 1
    if cur:
        parts.append("".join(cur))
    return parts


def _extract_substitutions(text: str) -> list:
    """Find command substitutions and unquoted shell process substitutions."""
    found = []
    i, n = 0, len(text)
    quote = None
    while i < n:
        ch = text[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch in ("'", '"'):
            if ch == "'":
                if quote is None:  # inside double quotes an apostrophe is literal, not a quote opener
                    quote = "'"
            elif quote is None:
                quote = '"'
            elif quote == '"':
                quote = None
            # inside single quotes a literal double quote is not a quote opener
            i += 1
            continue
        if ch == "$" and text[i + 1:i + 2] == "(":
            depth, k = 1, i + 2
            while k < n and depth:
                if text[k] == "(":
                    depth += 1
                elif text[k] == ")":
                    depth -= 1
                k += 1
            if depth == 0:
                found.append(text[i + 2:k - 1])
                i = k
                continue
            i += 1
            continue
        if ch in "<>" and quote is None and text[i + 1:i + 2] == "(":
            # Process substitution `<(...)`/`>(...)` runs a command; unquoted only.
            depth, k = 1, i + 2
            while k < n and depth:
                if text[k] == "(":
                    depth += 1
                elif text[k] == ")":
                    depth -= 1
                k += 1
            if depth == 0:
                found.append(text[i + 2:k - 1])
                i = k
                continue
            i += 1
            continue
        if ch == "`":
            k = i + 1
            while k < n and text[k] != "`":
                if text[k] == "\\" and k + 1 < n:
                    k += 2
                    continue
                k += 1
            found.append(text[i + 1:k])
            i = k + 1
            continue
        i += 1
    return found


_SAFE_REDIRECT_TARGETS = {"&1", "&2", "&-", "/dev/null", "/dev/stdout", "/dev/stderr"}
_SAFE_REDIRECT_PREFIX = ("/dev/fd/", "/dev/null")


def _redirect_writes(tok: str, target: str) -> bool:
    if tok.startswith("<") and tok != "<>":
        return False  # reading or here-doc/here-string; `<>` opens read-write and creates a missing file
    t = target.strip()
    if t in _SAFE_REDIRECT_TARGETS or t.startswith(_SAFE_REDIRECT_PREFIX) or re.fullmatch(r"&\d+", t):
        return False
    if tok in (">&", "<&") and re.fullmatch(r"\d+|-", t):
        return False  # file-descriptor duplication
    return True


_REDIRECT_OP_RE = re.compile(r"&>>|&>|>>|>\||>&|<&|<<-|<<<|<>|<<|>|<")


def _split_lex(segment: str) -> list:
    """Quote-aware split into ('word', text) and ('op', redirect operator) tokens; quotes are stripped."""
    tokens, buf, quoted, i, n = [], [], False, 0, len(segment)
    while i < n:
        ch = segment[i]
        if ch.isspace():
            if buf:
                tokens.append(("word", "".join(buf)))
                buf, quoted = [], False
            i += 1
            continue
        if ch in "'\"":
            j, quoted = i + 1, True
            while j < n and segment[j] != ch:
                if ch == '"' and segment[j] == "\\" and j + 1 < n and segment[j + 1] in '"$`\\\n':
                    j += 2
                    continue
                j += 1
            buf.append(segment[i + 1:j].replace("\\\n", ""))
            i = j + 1
            continue
        if ch == "\\" and i + 1 < n:
            buf.append(segment[i + 1])
            i += 2
            continue
        is_op = ch in "<>" or (ch == "&" and segment[i + 1:i + 2] == ">")
        if is_op:
            # An unquoted all-digit word right before the operator is a file descriptor, not an argument.
            if buf and not (all(c.isdigit() for c in buf) and not quoted):
                tokens.append(("word", "".join(buf)))
            buf, quoted = [], False
            m = _REDIRECT_OP_RE.match(segment, i)
            tokens.append(("op", m.group(0)))
            i += len(m.group(0))
            continue
        buf.append(ch)
        i += 1
    if buf:
        tokens.append(("word", "".join(buf)))
    return tokens


def _lex_words(segment: str) -> tuple:
    """Split one simple command into (words, redirect reasons), dropping safe redirections."""
    tokens = _split_lex(segment)
    words, redirects = [], []
    i = 0
    while i < len(tokens):
        kind, tok = tokens[i]
        if kind == "op":
            target = tokens[i + 1][1] if i + 1 < len(tokens) and tokens[i + 1][0] == "word" else ""
            if _redirect_writes(tok, target):
                redirects.append(f"`{tok} {target}` redirects output into a file; keep the gate output on stdout")
            i += 2 if target or (i + 1 < len(tokens) and tokens[i + 1][0] == "word") else 1
            continue
        words.append(tok)
        i += 1
    return words, redirects


def _unwrap_wrappers(argv: list) -> tuple:
    """Strip assignments and wrapper commands; return (effective argv, error reason or '')."""
    args = list(argv)
    while args:
        head = args[0]
        base = os.path.basename(head)  # `/usr/bin/env`, `/usr/bin/time` are the same wrappers
        if _ASSIGNMENT.match(head):
            # A substitution on the right-hand side is validated as a command by _extract_substitutions;
            # a plain `name=value` assignment only sets a shell variable. Tokens after an unterminated
            # `$(` (the word splitter cut on whitespace inside the substitution) belong to the value.
            args.pop(0)
            balance = head.count("(") - head.count(")")
            while balance > 0 and args:
                tok = args.pop(0)
                balance += tok.count("(") - tok.count(")")
            continue
        if base in _KEYWORDS:
            args.pop(0)
            continue
        if head.startswith("$") or head.startswith("`"):
            return [], "command name comes from a variable or substitution and cannot be validated"
        if base == "env":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag == "--":
                    break
                if flag.partition("=")[0] in ("-S", "--split-string") or flag.startswith("-S"):
                    return [], "`env -S`/`--split-string` splits an opaque command string and cannot be validated"
                if flag in ("-u", "--unset", "-C", "--chdir") and args:
                    args.pop(0)
            continue
        if base in ("sudo", "doas"):
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-u", "-g", "-C", "-D", "-h", "-p", "-r", "-t", "-U", "--user", "--group") and args:
                    args.pop(0)
            continue
        if base == "time":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag == "--":
                    break
                name, eq, _ = flag.partition("=")
                if name in ("-o", "--output") or (flag.startswith("-o") and not flag.startswith("--")):
                    target = flag.split("=", 1)[1] if eq else (flag[2:] if name == "-o" and len(flag) > 2 else "")
                    if not target and args:
                        target = args.pop(0)
                    if target not in _SAFE_REDIRECT_TARGETS and not target.startswith(_SAFE_REDIRECT_PREFIX) \
                            and not re.fullmatch(r"&\d+", target):
                        return [], f"`time {name} {target}` writes timing output to a file"
                elif name in ("-f", "--format") and not eq and args:
                    args.pop(0)
            continue
        if base in ("command", "builtin", "exec", "nohup", "setsid", "unbuffer"):
            args.pop(0)
            while args and args[0].startswith("-"):
                args.pop(0)
            continue
        if base == "nice":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-n", "--adjustment") and args:
                    args.pop(0)
            continue
        if base == "timeout":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-s", "--signal", "-k", "--kill-after") and args:
                    args.pop(0)
            if args:
                args.pop(0)  # duration
            continue
        if base == "stdbuf":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-i", "-o", "-e") and args:
                    args.pop(0)
            continue
        if base == "xargs":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-I", "-L", "-n", "-P", "-s", "-E", "-a", "-d", "--arg-file", "--max-args",
                            "--max-lines", "--max-procs", "--max-chars", "--delimiter", "--eof") and args:
                    args.pop(0)
            continue
        if base == "watch":
            args.pop(0)
            while args and args[0].startswith("-"):
                flag = args.pop(0)
                if flag in ("-n", "--interval") and args:
                    args.pop(0)
            continue
        if base == "eval":
            return [], "`eval` runs arbitrary shell code and cannot be validated"
        break
    return args, ""


def _skip_leading_options(args: list, valued=()) -> int:
    """Index of the first operand after leading options. `--` ends options; `--opt=value`, attached short
    values and valued options consume their argument."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return i + 1
        if not arg.startswith("-") or arg == "-":
            return i
        i += 2 if arg in valued else 1
    return i


def _subcommand(args: list, valued=()) -> tuple:
    """Return (index, word) of the first non-option word, or (-1, '')."""
    i = _skip_leading_options(args, valued)
    return (i, args[i]) if i < len(args) else (-1, "")


def _write_flag(arg: str, tool: str = "") -> bool:
    """True when option `arg` requests rewriting files; golangci-lint accepts an explicit --fix=false."""
    if tool == "golangci-lint" and arg == "--fix=false":
        return False
    return arg.partition("=")[0] in _GENERIC_WRITE_FLAGS


def _flag_present(rest: list, *names: str) -> str:
    for arg in rest:
        for name in names:
            if arg == name or (name.startswith("--") and arg.startswith(name + "=")):
                return arg
    return ""


def _short_flag(arg: str, letter: str) -> bool:
    return arg.startswith("-") and not arg.startswith("--") and len(arg) > 1 and letter in arg[1:]


_GREP_FAMILY = {"grep", "egrep", "fgrep", "rg", "ag"}
_GREP_VALUE_OPTS = {"-e", "-f", "--regexp", "--file", "-m", "--max-count", "-A", "-B", "-C", "--include",
                    "--exclude", "--exclude-dir", "-g", "--glob", "--type", "-t", "--color", "-d", "--directories"}
_COMMENT_PREV = set(" \t\n;|&()<>")


def _strip_comments(text: str) -> str:
    """Remove unquoted shell comments: `#` at word start to end of line; quoted/escaped `#` is kept."""
    out, i, n, quote = [], 0, len(text), None
    while i < n:
        ch = text[i]
        if quote:
            out.append(ch)
            if ch == "\\" and quote == '"' and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "#" and (i == 0 or text[i - 1] in _COMMENT_PREV):
            while i < n and text[i] != "\n":
                i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _grep_option_words(rest: list) -> list:
    """Options of grep-family commands; `--` ends options and `-e/-f` values are patterns, not flags."""
    opts, i = [], 0
    while i < len(rest):
        arg = rest[i]
        if arg == "--":
            break
        if not arg.startswith("-") or arg == "-":
            break  # pattern operand; the rest are files
        opts.append(arg)
        i += 1
        if arg in _GREP_VALUE_OPTS:
            i += 1
    return opts


def _go_flag(arg: str, names: tuple) -> bool:
    """Go flag syntax: `-o x`, `-o=x`, `--o=x`; any value writes a file, caller checks flag position."""
    return arg.partition("=")[0] in names


_GO_GENERATE_BOOL_FLAGS = {"-v", "--v", "-x", "--x", "-race", "--race", "-a", "-trimpath", "-work", "-msan", "-asan"}
_GO_GENERATE_VALUE_FLAGS = {"-run", "--run", "-skip", "--skip", "-tags", "--tags", "-ldflags", "-gcflags",
                            "-asmflags", "-gccgoflags", "-mod", "-modfile", "-buildmode", "-compiler", "-p",
                            "-toolexec", "-overlay", "-pkgdir", "-coverpkg", "-covermode", "-buildvcs"}


def _go_dry_flag_on(arg: str) -> bool:
    """True when `arg` is an apparent `-n` dry-run flag not explicitly turned off."""
    name, eq, val = arg.partition("=")
    return name in ("-n", "--n") and (not eq or val.lower() not in ("false", "0", "f"))


def _go_generate_dry_run(opts: list) -> bool:
    """True only for `go generate` with flags before every package and a non-overridden `-n`."""
    dry, i = False, 0
    while i < len(opts):
        arg = opts[i]
        if not arg.startswith("-") or arg == "-":
            return dry  # a package operand ends the flag list; later flags go to the generator, not go
        if arg == "--":
            return dry
        name, eq, val = arg.partition("=")
        if name in ("-n", "--n"):
            dry = (val.lower() not in ("false", "0", "f")) if eq else True
            i += 1
        elif name in _GO_GENERATE_VALUE_FLAGS and not eq:
            if i + 1 < len(opts) and _go_dry_flag_on(opts[i + 1]):
                return False  # the apparent `-n` is consumed as this flag's value, not a dry run
            i += 2  # value flag: the next token is not a command or dry-run flag
        elif name in _GO_GENERATE_BOOL_FLAGS or eq:
            i += 1
        else:
            # Unknown option without `=`: it may consume the next token as a value, so an apparent -n is ambiguous.
            return False
    return dry


def _check_python(args: list) -> str:
    """args after `python3`; return reason or ''."""
    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] not in ("-m", "-c", "-"):
        flag = rest.pop(0)
        if flag in ("-W", "-X", "-Q") and rest:
            rest.pop(0)
    if rest and rest[0] == "-m":
        mod = rest[1] if len(rest) > 1 else ""
        modargs = rest[2:]
        if mod in _PY_MODULES_REJECT:
            if mod == "pip":
                sub = next((a for a in modargs if not a.startswith("-")), "")
                if sub in _PY_PIP_READONLY:
                    return ""
            return f"`python -m {mod}` {_PY_MODULES_REJECT[mod]}"
        if mod in _PY_MODULES_CONDITIONAL:
            allowed, msg = _PY_MODULES_CONDITIONAL[mod]
            if any(a in allowed for a in modargs):
                return ""
            if mod == "ruff" and "check" in modargs[:1]:
                return ""
            return msg
        return ""
    if rest and rest[0] == "-c":
        return ""  # inline code cannot be validated statically; the fingerprint catches edits it makes
    script = rest[0] if rest else ""
    base = os.path.basename(script)
    sargs = rest[1:]
    if base == "skill_pack.py" and not _flag_present(sargs, "--check", "--dry-run"):
        return "`skill_pack.py` renders and writes client skill packs"
    if base == "eval.py" and sargs and sargs[0] in ("run", "record", "import", "prune"):
        return f"`eval.py {sargs[0]}` writes evaluation records"
    return ""


def _check_tool(name: str, rest: list, depth: int) -> str:
    """Return a reason when [name, *rest] can rewrite files, else ''."""
    if name in ("go", "git"):
        valued = {"-C"} if name == "go" else {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
        while rest and rest[0].startswith("-"):
            rest = rest[2:] if rest[0] in valued else rest[1:]
    flags = [a for a in rest if a.startswith("-") and a != "-"]
    if name in _W_OPTIONAL_TOOLS:
        # Go flag style: `-w`, `--w`, `-w=true`, `-w=false`, and the bundled `-lw`.
        for arg in rest:
            key, eq, val = arg.partition("=")
            on = val.lower() not in ("false", "0", "f") if eq else True
            if key in ("-w", "--w", "--write") and on:
                return f"`{name}` in write mode rewrites files in place; use the check-only variant"
            if eq and not arg.startswith("--") and "w" in key[1:] and len(key) > 2 and on:
                return f"`{name}` in write mode rewrites files in place; use the check-only variant"
            if not eq and (_short_flag(arg, "w") or arg == "-write"):
                return f"`{name}` in write mode rewrites files in place; use the check-only variant"
            if arg == "--":
                break
        if name == "clang-format" and ("-i" in rest or _short_flag(next((a for a in rest if a.startswith("-")), ""), "i")):
            return "`clang-format -i` rewrites files in place; use the check-only variant"
        if name == "dprint" and _subcommand(rest, ("-c", "--config", "-p", "--plugins", "--incremental"))[1] == "fmt":
            return "use `dprint check` instead of `dprint fmt`"
        return ""
    if name in _INPLACE_SHORT_TOOLS:
        for arg in rest:
            if arg == "--in-place" or arg.startswith("--in-place="):
                return f"`{name} --in-place` edits files in place"
            if _short_flag(arg, "i"):
                return f"`{name} -i` edits files in place; write the output to stdout or use a check variant"
        return ""

    if name in _GREP_FAMILY:
        flags = _grep_option_words(rest)
    for flag in flags:
        if _write_flag(flag, name):
            return f"`{flag}` rewrites project files"

    if name in ("python", "python3", "python2", "pypy", "pypy3"):
        return _check_python(rest)
    if name in ("pip", "pip3", "conda", "poetry", "pdm", "pipenv"):
        sub = next((a for a in rest if not a.startswith("-")), "")
        if sub in _PY_PIP_READONLY:
            return ""
        return f"`{name} {sub}` modifies installed packages or project environments".strip()
    if name == "uv":
        sub_idx, sub = _subcommand(rest, ("--project", "--directory", "--config-file", "--cache-dir",
                                          "--python", "--with", "--group", "--extra", "--env-file", "-C"))
        if sub == "run":
            inner = _after_command(rest, sub_idx, ("--with", "--with-editable", "--with-requirements", "--group",
                                                   "--extra", "--python", "--project", "--directory", "-C", "--env-file",
                                                   "--config-file", "--cache-dir", "--index", "--index-url",
                                                   "--extra-index-url", "--find-links", "--constraint"))
            return _check_command(inner, depth + 1) if inner else ""
        if sub == "pip":
            args = rest[sub_idx + 1:]
            tail = next((a for a in args if not a.startswith("-")), "")
            return "" if tail in _PY_PIP_READONLY else "`uv pip` can install or update packages"
        if sub in _PY_PIP_READONLY or sub in ("sync", "lock", "venv", "tool") or sub == "":
            return "" if sub in _PY_PIP_READONLY else "`uv sync/lock/venv/tool` modifies environments"
        return f"`uv {sub}` modifies project environments"
    if name in ("npx", "bunx", "pnpx"):
        if _flag_present(rest, "--no-install", "--no", "--offline"):
            inner = _after_command(rest, -1, ("-p", "--package", "--prefix", "--node-arg", "-n"))
            for i, option in enumerate(rest[:len(rest) - len(inner)]):
                key, sep, value = option.partition("=")
                if key in ("-c", "--call"):
                    payload = value if sep else next(iter(rest[i + 1:]), "")
                    return _check_text(payload, depth + 1)
            return _check_command(inner, depth + 1) if inner else ""
        return f"`{name}` downloads and executes packages; not a deterministic gate step"
    if name in ("tsc",):
        if not _flag_present(rest, "--noEmit", "--noemit"):
            return "`tsc` emits compiled files unless `--noEmit` is given"
        return ""
    if name in ("ruff",):
        _, sub = _subcommand(rest, ("--config", "--exclude", "--extend-exclude", "--select", "--ignore",
                                    "--extend-select", "--extend-ignore", "--per-file-ignores", "--line-length",
                                    "--target-version", "--cache-dir", "--output-format", "--fixable",
                                    "--unfixable", "--preview-rules"))
        if sub == "format":
            if not _flag_present(rest, "--check", "--diff"):
                return "`ruff format` rewrites files unless `--check` is given"
            return ""
        if _flag_present(rest, "--unsafe-fixes"):
            return "`ruff --fix` rewrites source files; use `ruff check .` and run `--fix` as a separate repair"
        return ""
    if name in ("black",):
        if not _flag_present(rest, "--check", "--diff", "--code", "-c"):
            return "`black` rewrites files unless `--check` or `--diff` is given"
        return ""
    if name in ("isort",):
        if not _flag_present(rest, "--check", "--check-only", "--diff", "--code", "-c"):
            return "`isort` rewrites files unless `--check` or `--diff` is given"
        return ""
    if name in ("autopep8", "yapf", "docformatter", "pyupgrade", "django-upgrade"):
        if not _flag_present(rest, "--diff", "-d", "--check") or _flag_present(rest, "-i", "--in-place"):
            return f"`{name}` rewrites files unless a diff/check mode is given"
        return ""
    if name in ("rustfmt", "cargo-fmt"):
        if not _flag_present(rest, "--check"):
            return "`rustfmt` rewrites files unless `--check` is given"
        return ""
    if name in ("clang-tidy",):
        if _flag_present(rest, "--fix-errors", "--fix-notes"):
            return "`clang-tidy --fix` rewrites sources"
        return ""
    if name in ("cargo",):
        _, sub = _subcommand(rest, ("-C", "--config", "--color", "-Z", "--explain"))
        if sub == "fmt":
            if not _flag_present(rest, "--check"):
                return "`cargo fmt` rewrites files; use `cargo fmt --check`"
            return ""
        if sub == "fix":
            return "`cargo fix` rewrites source files"
        if sub in ("add", "remove", "rm", "update", "upgrade", "install", "uninstall", "publish", "init", "new",
                   "vendor", "yank", "login", "logout", "generate-lockfile", "clean", "package"):
            return f"`cargo {sub}` modifies the project manifest, lockfile or artifacts"
        return ""
    if name == "go":
        sub_idx, sub = _subcommand(rest)
        if sub == "fmt":
            return "`go fmt` rewrites Go sources; use `gofmt -l` or `go vet`"
        if sub == "generate":
            if not _go_generate_dry_run(rest[sub_idx + 1:]):
                return "`go generate` rewrites or creates generated sources; run it separately as a repair"
        if sub in ("get", "install"):
            return f"`go {sub}` downloads or installs modules/tools"
        if sub == "mod":
            args = [a for a in rest if not a.startswith("-")]
            action = args[1] if len(args) > 1 else ""
            if rest[sub_idx:] in (["mod", "tidy", "-diff"], ["mod", "edit", "-json"], ["mod", "edit", "-print"]):
                return ""
            if action in ("tidy", "edit", "vendor", "init"):
                return f"`go mod {action}` edits go.mod/go.sum or vendor; run `go mod {action}` separately as a repair"
            return ""
        if sub == "work":
            args = [a for a in rest if not a.startswith("-")]
            action = args[1] if len(args) > 1 else ""
            if action in ("init", "use", "sync", "edit", "vendor"):
                return f"`go work {action}` edits workspace files"
            return ""
        if sub == "build":
            for arg in rest[sub_idx + 1:]:
                if arg == "--":
                    break
                if _go_flag(arg, ("-o", "--o")):
                    return "`go build -o` writes a binary artifact"
        return ""
    if name in _GREP_FAMILY:
        return ""  # literal search patterns are never write flags
    if name in ("git",):
        sub = next((a for a in rest if not a.startswith("-")), "")
        if sub == "branch":
            # Listing (`--list`, `-l`, filters, `--show-current`, or no positional name) stays read-only;
            # delete/move flags or any positional name (creating a topic) modify refs.
            tail = rest[rest.index(sub) + 1:]
            positional = [a for a in tail if not a.startswith("-")]
            flags = {a for a in tail if a.startswith("-")}
            if any(x in flags for x in ("-d", "-D", "-m", "-M", "--delete", "--move", "--copy", "-c", "-C")):
                return "`git branch` modifies refs"
            if flags <= _GIT_BRANCH_LIST and (not positional or flags & _GIT_BRANCH_FILTERS):
                return ""
            return "`git branch` creates or modifies refs; list branches read-only or run the change as a repair"
        if sub in _GIT_MUTATING:
            if sub == "config" and any(a in _GIT_READONLY_CONFIG for a in rest):
                return ""
            if sub in ("add", "rm", "mv", "commit", "checkout", "switch", "reset", "restore", "clean", "stash"):
                return f"`git {sub}` modifies the working tree, index or history"
            return f"`git {sub}` writes to the repository or a remote"
        if _flag_present(rest, "--output", "-o"):
            return "git output flag writes a file"
        return ""
    if name in ("npm", "pnpm", "yarn", "bun"):
        npm_valued = ("--prefix", "-C", "--workspace", "-w", "--filter", "-F", "--cwd", "--dir",
                      "--registry", "--userconfig", "--cache")
        sub_idx, sub = _subcommand(rest, npm_valued)
        if sub == "" and rest:
            sub_idx, sub = 0, rest[0]  # global options only
        if sub in ("install", "i", "ci", "add", "remove", "rm", "uninstall", "un", "update", "up", "upgrade",
                   "link", "unlink", "publish", "init", "create", "dlx", "outdated", "prune", "rebuild", "pack",
                   "version", "login", "logout", "deprecate"):
            if _flag_present(rest, "--dry-run", "-n"):
                return ""
            return f"`{name} {sub}` modifies dependencies, lockfiles or publishes packages"
        tail = rest[sub_idx + 1:] if sub_idx >= 0 else []
        if sub == "run":
            script = tail[_skip_leading_options(tail):]
            if script and _MUTATING_TARGET.search(script[0]):
                return f"`{name} run {script[0]}` usually rewrites files; keep only read-only script names in the gate"
        if sub == "exec":
            # Parse exec options and the `--` separator before validating the executed command.
            exec_valued = ("-p", "--package", "-w", "--workspace", "-C", "--prefix", "--registry",
                           "--userconfig", "--cache")
            i = 0
            while i < len(tail):
                arg = tail[i]
                if arg == "--":
                    i += 1
                    break
                if not arg.startswith("-") or arg == "-":
                    break
                key, sep, value = arg.partition("=")
                if key in ("-c", "--call"):
                    payload = value if sep else (tail[i + 1] if i + 1 < len(tail) else "")
                    reason = _check_text(payload, depth + 1)
                    if reason:
                        return reason
                    i += 1 if sep else 2
                    continue
                i += 2 if (arg in exec_valued and i + 1 < len(tail)) else 1
            inner = tail[i:]
            return _check_command(inner, depth + 1) if inner else ""
        return ""
    if name in ("make", "just", "task"):
        targets, skip = [], False
        for arg in rest:
            if skip:
                skip = False
                continue
            if arg in _MAKE_VALUE_OPTS:
                skip = True
                continue
            if arg.startswith("-") or _ASSIGNMENT.match(arg):
                continue
            targets.append(arg)
        for target in targets:
            if target in ("fmt-check", "format-check", "check-fmt", "check-format"):
                continue
            if _MUTATING_TARGET.search(target):
                return (f"`{name} {target}` usually rewrites files; keep only read-only targets in the gate "
                        f"or run `{name} {target}` separately as a repair")
        return ""
    if name == "find":
        if "-delete" in rest:
            return "`find -delete` removes files"
        i = 0
        while i < len(rest):
            if rest[i] in ("-exec", "-execdir", "-ok", "-okdir"):
                tail, j = [], i + 1
                while j < len(rest) and rest[j] not in (";", "+"):
                    tail.append(rest[j])
                    j += 1
                reason = _check_command(tail, depth + 1) if tail else ""
                if reason:
                    return reason
                i = j + 1  # inspect every action, not only the first
                continue
            i += 1
        return ""
    if name == "golangci-lint":
        sub = rest[0] if rest else ""
        if sub == "fmt" and not _flag_present(rest, "--diff", "--check"):
            return "`golangci-lint fmt` rewrites files unless `--diff` is given"
        return ""
    if name in ("pre-commit", "lefthook"):
        if rest and rest[0] == "run":
            return ""
        return f"`{name}` modifies hooks or configuration"
    if name in ("protoc", "buf", "swagger", "openapi-generator", "graphql-codegen", "prisma", "alembic",
                "terraform", "tofu", "pulumi", "kustomize", "helm", "django-admin"):
        if name == "buf" and rest and rest[0] in ("build", "lint", "breaking", "format"):
            if rest[0] == "format" and not _flag_present(rest, "--diff", "-d", "--exit-code"):
                return "`buf format` rewrites protobuf files unless `--diff` is given"
            return ""
        if name == "terraform" and rest and rest[0] in ("validate", "plan", "fmt", "providers", "version", "show", "output"):
            if rest[0] in ("validate", "plan", "providers", "version", "show", "output"):
                return ""
            if rest[0] == "fmt" and _flag_present(rest, "-check"):
                return ""  # `fmt -check` is read-only; `-list` alone still rewrites
        return f"`{name}` generates or applies changes to project files"
    if name in ("truncate", "tee", "dd", "patch", "shred", "rsync", "install", "mv", "cp", "rm", "touch",
                "chmod", "chown", "mkdir", "ln", "mkfifo", "mknod", "unzip", "tar"):
        return f"`{name}` writes to the filesystem"
    if name in ("gh", "hub", "glab"):
        return f"`{name}` can write to a remote service"
    return ""


def _after_command(rest: list, sub_idx: int, valued=()) -> list:
    """Return the arguments after the command word: applies `sub_idx` (-1 for none) and skips leading options."""
    start = sub_idx + 1 if sub_idx >= 0 else 0
    return rest[start + _skip_leading_options(rest[start:], valued):]


_HELP_FLAGS = ("--help", "-h", "--version", "-V", "-help", "-version")


def _is_help_only(name: str, rest: list) -> bool:
    if any(_write_flag(a, name) for a in rest):
        return False
    # A help token can also be a filename, option value or argument to a nested command.
    if not rest or rest[-1] not in _HELP_FLAGS or "--" in rest:
        return False
    prefix = rest[:-1]
    if not prefix:
        return True
    if name == "go":
        return prefix in (["generate"], ["fmt"], ["build"], ["mod", "tidy"])
    if name in _W_OPTIONAL_TOOLS:
        return all(arg in ("-w", "-l", "-s", "-d") for arg in prefix)
    return len(prefix) == 1 and not prefix[0].startswith("-") and name in (
        "make", "gmake", "ruff", "cargo", "git", "golangci-lint", "npm", "pnpm", "yarn")



_DEPTH_LIMIT = 6
_DEPTH_REASON = "command nesting exceeds the validation depth limit and cannot be validated"


def _check_command(words: list, depth: int) -> str:
    if not words:
        return ""
    if depth > _DEPTH_LIMIT:
        return _DEPTH_REASON
    first = words[0]
    if first in ("for", "select", "case", "in"):
        return ""
    # Function definitions: `name() { body; }`, `name () { body; }` and `function name() { body; }`.
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", first) and words[1:2] == ["()"]:
        return _check_text(" ".join(words[2:]), depth + 1)
    if re.fullmatch(r"([A-Za-z_][A-Za-z0-9_]*)\(\)", first):
        return _check_text(" ".join(words[1:]), depth + 1)
    if first == "function" and len(words) > 1:
        return _check_text(" ".join(words[2:]), depth + 1)
    # `{ body; }` group or leftover keywords: validate the remaining words as a command list
    if first == "{":
        return _check_text(" ".join(words[1:]), depth + 1)
    args, reason = _unwrap_wrappers(words)
    if reason:
        return reason
    if not args:
        return ""
    if args[0].startswith("(") and not args[0].startswith("(("):
        # `(cmd ...)` subshell group: validate the inner command list.
        inner = list(args)
        inner[0] = inner[0][1:]
        if not inner[0]:
            inner.pop(0)
        if inner and inner[-1].endswith(")") and inner[-1].count(")") > inner[-1].count("("):
            inner[-1] = inner[-1][:-1]
        return _check_command([w for w in inner if w != ")"], depth + 1) if inner else ""
    name = os.path.basename(args[0])
    rest = args[1:]
    if name not in _SHELLS and name not in ("xargs", "find", "eval", "watch") and _is_help_only(name, rest):
        return ""  # help and version output never writes
    if name in _SHELLS:
        i = 0
        while i < len(rest):
            arg = rest[i]
            if arg in ("--rcfile", "--init-file") or re.fullmatch(r"[-+][a-bd-zA-Z]*[oO]", arg):
                i += 2  # option name/value is not a command or script
                continue
            if arg == "-c" or (arg[:1] in "-+" and not arg.startswith("--") and "c" in arg[1:]):
                payload = rest[i + 1] if i + 1 < len(rest) else ""
                return _check_text(payload, depth + 1)
            if arg[:1] in "-+":
                if arg == "--":
                    i += 1
                    break
                i += 1
                continue
            break
        if i < len(rest):
            # Shell script invocation (`bash script [args]`): inspect explicit write flags passed to it.
            for arg in rest[i + 1:]:
                if _write_flag(arg):
                    return f"`{name} {rest[i]} {arg}` passes a write flag that may rewrite files"
        return ""
    if name == "xargs":
        return _check_command(rest, depth + 1)
    return _check_tool(name, rest, depth)


def _check_text(text: str, depth: int = 0) -> str:
    if not text.strip():
        return ""
    if depth > _DEPTH_LIMIT:
        return _DEPTH_REASON
    text = _strip_comments(text.replace("\\\n", ""))
    for inner in _extract_substitutions(text):
        reason = _check_text(inner, depth + 1)
        if reason:
            return reason
    group_depth = 0
    for part in _strip_quotes_aware_split(text):
        part = part.strip()
        if not part:
            continue
        # The splitter cuts on `&&`/`;` inside subshell groups; keep track of `(`/`)` left on parts.
        while part.startswith("(") and not part.startswith("(("):
            group_depth += 1
            part = part[1:].lstrip()
        while group_depth and part.endswith(")"):
            group_depth -= 1
            part = part[:-1].rstrip()
        if not part:
            continue
        words, redirects = _lex_words(part)
        if redirects:
            return redirects[0]
        reason = _check_command(words, depth)
        if reason:
            return reason
    return ""


def check_command(cmd) -> str:
    """Return the reason when config `cmd` may rewrite project files, else ''."""
    if not isinstance(cmd, str):
        return "step command must be a string"
    if not cmd.strip():
        return "step command is empty"
    return _check_text(cmd)


def preflight(cfg: dict) -> list:
    """Validate every configured step before any command runs. Returns offending findings."""
    errors = []
    steps = cfg.get("steps") if isinstance(cfg, dict) else None
    if not isinstance(steps, list):
        return [{"step": "", "rule": "schema", "reason": "steps must be a list", "repair": ""}]
    local = cfg.get("local_checks", [])
    if not isinstance(local, list):
        return [{"step": "", "rule": "schema", "reason": "local_checks must be a list", "repair": ""}]
    for rule in local:
        paths = rule.get("paths") if isinstance(rule, dict) else None
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and p.strip() for p in paths):
            errors.append({"step": "", "rule": "schema", "reason": "local checks need path patterns",
                           "repair": "set paths to a non-empty list of globs"})
    for index, step in enumerate(steps + local):
        if not isinstance(step, dict) or not isinstance(step.get("name"), str) or not step["name"].strip():
            errors.append({"step": f"#{index + 1}", "rule": "schema", "reason": "each step needs a non-empty name",
                           "repair": "fix .llm/verify.json"})
            continue
        name = step["name"]
        cmd = step.get("cmd")
        reason = check_command(cmd)
        if reason:
            shown = cmd if isinstance(cmd, str) else repr(cmd)
            errors.append({
                "step": name,
                "cmd": shown,
                "rule": "mutating-command",
                "reason": f"step `{name}` is not allowed in the gate: {reason}",
                "repair": (f"replace step `{name}` ({shown}) with a read-only check that exits non-zero on drift, "
                           "or run the repair command by hand as a separate step, inspect `git diff`, and rerun "
                           "the gate; do not put the repair in .llm/verify.json"),
            })
    return errors


def _preflight_reason(errors: list) -> str:
    return "; ".join(e["reason"] for e in errors)


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, AttributeError):
        proc.kill()


def run_step(root: Path, step: dict, logdir: Path, default_timeout: int) -> dict:
    name, cmd = step["name"], step["cmd"]
    res = {"name": name, "cmd": cmd}
    req = step.get("requires")
    if req and shutil.which(req) is None:
        res.update(status="skipped" if step.get("optional") else "fail", exit_code=None,
                   duration_s=0.0, reason=f"`{req}` not installed")
        return res

    timeout = int(step.get("timeout", default_timeout))
    t0 = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                executable=shutil.which("bash"), start_new_session=True)
    except OSError as e:
        res.update(status="fail", exit_code=None, duration_s=0.0, reason=f"could not start: {e}")
        return res
    try:
        out, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_group(proc)
        out, _ = proc.communicate()
    text = (out or b"").decode(errors="replace")

    log = logdir / f"{name.replace('/', '_')}.log"
    log.write_text(text)
    code = None if timed_out else proc.returncode
    res.update(status="pass" if code == 0 else "fail", exit_code=code,
               duration_s=round(time.monotonic() - t0, 1), log=str(log.relative_to(root)))
    if code != 0:
        res["reason"] = f"timeout after {timeout}s" if timed_out else f"exit {code}"
        res["tail"] = text.splitlines()[-TAIL_LINES:]
        res["failed_hints"] = _extract_failed_hints(text)
    return res


def _update_loop_state(root: Path, summary: dict, label: str | None) -> None:
    path = llm_dir(root) / "loop-state.json"
    state = read_json(path)
    if not isinstance(state, dict):
        return
    state["verify"] = {k: summary[k] for k in ("status", "at", "fingerprint", "failed", "config", "client", "run_id")}
    if label:
        state.setdefault("gates", {})[f"verify@{label}"] = {"status": summary["status"], "at": summary["at"]}
        state["gates_passed"] = sorted(k for k, v in state["gates"].items() if v.get("status") == "pass")
    state["updated"] = summary["at"]
    write_json(path, state)


def cmd_init(args, root: Path) -> int:
    path = config_path(root)
    if path.exists() and not args.force:
        print(json.dumps({"config": str(path.relative_to(root)), "created": False, **read_json(path, {})}, indent=2))
        return 0
    steps = detect(root)
    if steps:
        # Detected commands (e.g. `go fmt`, `ruff --fix`) must pass the same preflight as hand edits.
        bad = preflight({"steps": steps})
        if bad:
            print(json.dumps({"config": str(path.relative_to(root)), "created": False,
                              "status": "invalid", "errors": bad}, indent=2))
            return 2
    cfg = {
        "schema": 1,
        "timeout_s": DEFAULT_TIMEOUT_S,
        "fingerprint_exclude": DEFAULT_FINGERPRINT_EXCLUDE,
        "steps": steps,
    }
    write_json(path, cfg)
    out = {"config": str(path.relative_to(root)), "created": True, **cfg}
    if not steps:
        out["error"] = "no build/test commands detected: fill `steps` in .llm/verify.json with the user"
        print(json.dumps(out, indent=2))
        return 2
    print(json.dumps(out, indent=2))
    return 0


def local_steps(root, cfg):
    """Union matching checks. Unknown scope uses all normal steps as partial evidence."""
    rules = cfg.get("local_checks")
    if not rules:
        return cfg["steps"]
    exclude = cfg.get("fingerprint_exclude", DEFAULT_FINGERPRINT_EXCLUDE)
    spec = ["--", "."] + [f":(exclude){p}" for p in exclude]
    base = ["HEAD"] if git(root, "rev-parse", "--verify", "HEAD") else []
    changed = set()
    for cmd in (["diff", "--no-renames", "--name-only", "-z", *base],
                ["diff", "--cached", "--no-renames", "--name-only", "-z"],
                ["ls-files", "--others", "--exclude-standard", "-z"]):
        data = git(root, *cmd, *spec, binary=True)
        if data is None:
            return cfg["steps"]
        changed.update(os.fsdecode(p) for p in data.split(b"\0") if p)
    selected = set()
    for path in changed:
        matches = {i for i, rule in enumerate(rules) if any(fnmatchcase(path, pat) for pat in rule["paths"])}
        if not matches:
            return cfg["steps"]
        selected.update(matches)
    return [rules[i] for i in sorted(selected)] or cfg["steps"]


def cmd_run(args, root: Path) -> int:
    cfg = load_config(root)
    if cfg is None:
        print(json.dumps({"status": "unconfigured",
                          "error": "no steps in .llm/verify.json - run `verify-gate.py init` and confirm with the user"}))
        return 2
    errors = preflight(cfg)
    if errors:
        # Reject the whole configuration before any command runs, even for --only runs.
        print(json.dumps({"status": "invalid",
                          "error": "verification configuration rejected before execution: "
                                   + _preflight_reason(errors),
                          "errors": errors}, indent=2))
        return 2
    only = {s.strip() for s in args.only.split(",")} if args.only else None
    partial = bool(only) or args.local
    steps = local_steps(root, cfg) if args.local else [s for s in cfg["steps"] if not only or s["name"] in only]
    if not steps:
        print(json.dumps({"status": "unconfigured", "error": f"--only matched no step: {sorted(only or [])}"}))
        return 2

    logdir = results_dir(root)
    logdir.mkdir(parents=True, exist_ok=True)
    if not (logdir / ".gitignore").exists():
        (logdir / ".gitignore").write_text("*\n")  # runtime results never get committed
    initial = verification_key(root, cfg)
    prior = read_json(logdir / "last.json", {})
    comparable = all(prior.get(k) == initial[k] for k in ("config", "client", "run_id"))
    if args.tasks and (partial or not re.fullmatch(r"\d+(,\d+)*", args.tasks)):
        sys.exit("--tasks needs comma-separated task numbers and a full run")
    logs = logdir / "partial" if partial else logdir
    logs.mkdir(exist_ok=True)
    t0 = time.monotonic()
    results, blocked = [], False
    for step in steps:
        if blocked:
            results.append({"name": step["name"], "cmd": step["cmd"], "status": "not_run",
                            "reason": "a blocking step failed earlier"})
            continue
        r = run_step(root, step, logs, int(cfg.get("timeout_s", DEFAULT_TIMEOUT_S)))
        results.append(r)
        if verification_key(root, load_config(root) or {}) != initial:
            r.update(status="fail", reason="tree, verification rules or run changed during verification")
            blocked = True
        if r["status"] == "fail" and step.get("blocking"):
            blocked = True

    failed = [r["name"] for r in results if r["status"] == "fail"]
    summary = {
        "schema": 1,
        "status": "fail" if failed else "pass",
        "label": args.label,
        "at": now_iso(),
        "head": git(root, "rev-parse", "HEAD"),
        **initial,
        "partial": partial,
        "duration_s": round(time.monotonic() - t0, 1),
        "failed": failed,
        "not_run": [r["name"] for r in results if r["status"] == "not_run"],
        "steps": results,
    }
    # A partial run must not overwrite the last full result that `check` relies on.
    out_file = logdir / ("partial.json" if partial else "last.json")
    write_json(out_file, summary)
    prior_green = {r["name"] for r in prior.get("steps", []) if r["status"] == "pass"}
    append_ledger_event(root, {"type": "verify", "repair": args.repair,
                               "regression": bool(prior_green.intersection(failed)) if comparable and args.repair else None,
                               "tasks": args.tasks.split(",") if args.tasks and not failed else [],
                               "label": args.label, "status": summary["status"],
                               "failed": failed, "duration_s": summary["duration_s"], "partial": partial})
    if not partial:
        _update_loop_state(root, summary, args.label)

    brief = {k: summary[k] for k in ("status", "label", "partial", "failed", "not_run", "duration_s", "fingerprint")}
    brief["results"] = str(out_file.relative_to(root))
    brief["steps"] = [{k: r.get(k) for k in ("name", "status", "reason", "log", "failed_hints") if r.get(k) is not None}
                      for r in results]
    print(json.dumps(brief, indent=2))
    return 0 if summary["status"] == "pass" else 1


def cmd_check(args, root: Path) -> int:
    last = read_json(results_dir(root) / "last.json")
    cfg = load_config(root) or {}
    errors = preflight(cfg) if cfg else []
    if errors:
        verdict = {"ok": False, "reason": "verification configuration is invalid: " + _preflight_reason(errors),
                   "errors": errors}
    elif not isinstance(last, dict):
        verdict = {"ok": False, "reason": "no verify run recorded"}
    elif last.get("partial"):
        verdict = {"ok": False, "reason": "last run was partial (--only); run the full gate"}
    elif last.get("status") != "pass":
        verdict = {"ok": False, "reason": f"last run is red: {last.get('failed')}"}
    else:
        key = verification_key(root, cfg)
        current = key["fingerprint"]
        if not cfg or any(last.get(k) != v for k, v in key.items()):
            verdict = {"ok": False, "reason": "code, rules or run changed since the last green run (stale)",
                       "last": last.get("fingerprint"), "current": current}
        else:
            verdict = {"ok": True, "at": last.get("at"), "label": last.get("label")}
            if args.label:
                _update_loop_state(root, {
                    "status": "pass", "at": now_iso(),
                    **key, "failed": [],
                }, args.label)
                verdict["recorded_gate"] = f"verify@{args.label}"
    print(json.dumps(verdict))
    return 0 if verdict["ok"] else 1


def cmd_show(args, root: Path) -> int:
    cfg = load_config(root)
    if cfg is None:
        print(json.dumps({"configured": False, "detected": detect(root)}, indent=2))
        return 2
    errors = preflight(cfg)
    if errors:
        print(json.dumps({**cfg, "status": "invalid", "errors": errors}, indent=2))
        return 2
    print(json.dumps(cfg, indent=2))
    return 0


# --- manifest check: read-only validation of .llm/manifest.json ----------------------------

MANIFEST_SECTIONS = ("documents", "entrypoints")


def _inside(resolved: Path, boundary: Path) -> bool:
    try:
        return os.path.commonpath([str(resolved), str(boundary)]) == str(boundary)
    except ValueError:
        return False


def _manifest_path_error(root: Path, rel: str, kind: str) -> tuple:
    """Return (rule, reason) for an invalid manifest path, or ("", "") when acceptable."""
    if "\x00" in rel:
        return "invalid-path", "path contains a NUL byte"
    if os.path.isabs(rel) or re.match(r"^[A-Za-z]:[\\/]", rel):
        return "invalid-path", "path must be relative to the project root"
    directory = rel.endswith("/")
    parts = (rel[:-1] if directory else rel).split("/")
    if not rel.strip() or any(p in ("", ".", "..") for p in parts):
        return "invalid-path", "path must be a normalized relative path without '.' or '..' segments"
    if ".git" in parts:
        return "invalid-path", "path must not point into .git"
    resolved_root = root.resolve()
    try:
        resolved = root.joinpath(*parts).resolve()
    except (OSError, RuntimeError):
        return "invalid-path", "path cannot be resolved"
    if not _inside(resolved, resolved_root):
        return "escape", "path resolves outside the project root (symlink escape)"
    if ".git" in resolved.relative_to(resolved_root).parts:
        return "invalid-path", "path resolves into .git"
    if not resolved.exists():
        return "missing-path", "path does not exist"
    if directory:
        return ("", "") if resolved.is_dir() else ("invalid-path", "trailing slash requires a directory")
    if kind == "documents" and not resolved.is_file():
        return "invalid-path", "documents[].path must be a file"
    if kind == "entrypoints" and not (os.path.isfile(str(resolved)) or os.path.isdir(str(resolved))):
        return "invalid-path", "entrypoints[].path must be a file or directory"
    return "", ""


def check_manifest(root: Path) -> dict:
    """Validate .llm/manifest.json without writing anything (no state, lock or cache)."""
    result = {"ok": False, "path": ".llm/manifest.json", "documents": 0, "entrypoints": 0, "errors": []}
    errors = result["errors"]

    def add(rule, reason, **fields):
        errors.append({**fields, "rule": rule, "reason": reason})

    path = root / ".llm" / "manifest.json"
    if not path.exists() and not path.is_symlink():
        add("missing-manifest", ".llm/manifest.json does not exist")
        return result
    try:
        target = path.resolve()
    except (OSError, RuntimeError):
        add("invalid-path", "cannot resolve manifest path")
        return result
    if not _inside(target, root.resolve()):
        add("escape", ".llm/manifest.json resolves outside the project root")
        return result
    try:
        if not target.is_file():
            add("unreadable", "manifest must be a regular file")
            return result
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        add("unreadable", "manifest cannot be read: %s" % exc)
        return result
    except ValueError as exc:
        add("invalid-json", "manifest is not valid JSON: %s" % exc)
        return result
    if not isinstance(data, dict):
        add("schema", "manifest root must be a JSON object")
        return result
    if "version" in data and (isinstance(data["version"], bool) or not isinstance(data["version"], int)):
        add("schema", "version must be an integer", field="version")
    if "module" in data and not isinstance(data["module"], str):
        add("schema", "module must be a string", field="module")
    if not any(kind in data for kind in MANIFEST_SECTIONS):
        add("schema", "manifest must declare a documents and/or entrypoints array")

    for kind in MANIFEST_SECTIONS:
        if kind not in data:
            continue
        items = data[kind]
        if not isinstance(items, list):
            add("schema", "%s must be an array" % kind, section=kind)
            continue
        result[kind] = len(items)
        seen_ids = {}
        for index, entry in enumerate(items):
            where = {"section": kind, "index": index}
            if not isinstance(entry, dict):
                add("schema", "%s[%d] must be an object" % (kind, index), **where)
                continue
            ident = entry.get("id")
            if isinstance(ident, str) and ident:
                where["id"] = ident
                if ident in seen_ids:
                    add("duplicate-id", "id %r already used by %s" % (ident, seen_ids[ident]), **where)
                else:
                    seen_ids[ident] = "%s[%d]" % (kind, index)
            for field in ("id", "path", "title"):
                value = entry.get(field)
                if not isinstance(value, str) or not value.strip():
                    add("schema", "%s[%d] needs a non-empty string %r" % (kind, index, field),
                        field=field, **where)
            for field in ("summary",):
                if field in entry and not isinstance(entry[field], str):
                    add("schema", "%s[%d].%s must be a string" % (kind, index, field), field=field, **where)
            for field in ("tags", "related"):
                value = entry.get(field)
                if field in entry and not (
                        isinstance(value, list) and all(isinstance(v, str) for v in value)):
                    add("schema", "%s[%d].%s must be an array of strings" % (kind, index, field),
                        field=field, **where)
            rel = entry.get("path")
            if not isinstance(rel, str) or not rel.strip():
                continue
            where["path"] = rel
            rule, reason = _manifest_path_error(root, rel, kind)
            if rule:
                add(rule, reason, **where)
    result["ok"] = not errors
    return result


def cmd_manifest(args, root: Path) -> int:
    result = check_manifest(root)
    print(json.dumps(result))
    return 0 if result["ok"] else 1


def main() -> int:
    ap = argparse.ArgumentParser(prog="verify-gate.py", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", help="project root (default: git toplevel of cwd)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--force", action="store_true", help="overwrite an existing .llm/verify.json")
    p.set_defaults(fn=cmd_init)
    p = sub.add_parser("run")
    p.add_argument("--label", help="loop step this run gates, e.g. 4.5 (recorded in loop-state + telemetry)")
    selection = p.add_mutually_exclusive_group()
    selection.add_argument("--local", action="store_true", help="select local_checks by changed path (partial only)")
    selection.add_argument("--only", help="comma-separated step names (partial run -> partial.json; never satisfies `check`)")
    p.add_argument("--tasks", help="comma-separated completed task numbers in this batch")
    p.add_argument("--repair", action="store_true", help="compare a post-fix run with previous checks")
    p.set_defaults(fn=cmd_run)
    p_chk = sub.add_parser("check")
    p_chk.add_argument("--label", help="stamp verify@<label>=pass in loop-state when already fresh & green")
    p_chk.set_defaults(fn=cmd_check)
    sub.add_parser("show").set_defaults(fn=cmd_show)
    sub.add_parser("manifest").set_defaults(fn=cmd_manifest)
    args = ap.parse_args()
    root = project_root(Path(args.root) if args.root else None)
    if args.cmd == "manifest":
        return args.fn(args, root)
    if args.cmd == "show" or (args.cmd == "check" and not args.label):
        check_owner(read_json(llm_dir(root) / "loop-state.json", {}))
        return args.fn(args, root)
    with writer(root):
        check_owner(read_json(llm_dir(root) / "loop-state.json", {}))
        return args.fn(args, root)


if __name__ == "__main__":
    sys.exit(main())
