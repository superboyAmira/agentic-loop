#!/usr/bin/env bash
# Pull your locally-installed copy (~/.claude/skills, ~/.claude/agents,
# ~/.claude/agentic-loop/{hooks,bin}) back into this repo, so edits you made
# while testing an installed skill/agent/script get published instead of lost.
#
# The installed Claude Code skills use the same paths as their source files,
# so syncing them requires no path rewriting.
#
#   ./sync-from-local.sh              # stage changes, show diff, ask before commit
#   ./sync-from-local.sh --commit "msg"   # stage + commit with this message
#   ./sync-from-local.sh --commit "msg" --push   # also push to origin
#   ./sync-from-local.sh --dry-run    # show what would change, touch nothing
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CLAUDE_HOME="${CLAUDE_HOME:-$HOME/.claude}"
SRC_SKILLS="$CLAUDE_HOME/skills"
SRC_AGENTS="$CLAUDE_HOME/agents"
SRC_HOOKS="$CLAUDE_HOME/agentic-loop/hooks"
SRC_BIN="$CLAUDE_HOME/agentic-loop/bin"

DRY_RUN=0
COMMIT_MSG=""
DO_PUSH=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --commit) COMMIT_MSG="${2:-}"; shift 2 ;;
    --push) DO_PUSH=1; shift ;;
    -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
    *) echo "unknown arg: $1" >&2; exit 2 ;;
  esac
done

SKILLS=(
  agentic-loop
  agentic-loop-brainstorm
  agentic-loop-plan-make
  agentic-loop-plan-exec
  agentic-loop-review
  agentic-loop-docs-pr
)
AGENTS=(
  agentic-loop-bootstrap
  agentic-loop-plan-review
  agentic-loop-implementer
  agentic-loop-quality
  agentic-loop-implementation
  agentic-loop-testing
  agentic-loop-documentation
  agentic-loop-simplification
  agentic-loop-smells
  agentic-loop-fixer
  agentic-loop-external-review
  agentic-loop-docs
)
HOOK_FILES=(
  telemetry-collect.sh
  telemetry-collect.py
  telemetry-report.py
  merge-hooks.py
  _watch.py
  _ledger.py
  _analytics.py
  hooks.template.json
)
BIN_FILES=(
  _workflow.py
  _common.py
  verify-gate.py
  loop-state.py
  check-models.py
  eval.py
  loop-hud.mjs
)

INSTALLED_COMPANY="default"
if [[ -f "$CLAUDE_HOME/agentic-loop/company" ]]; then
  INSTALLED_COMPANY="$(tr -d '[:space:]' < "$CLAUDE_HOME/agentic-loop/company")"
  [[ -z "$INSTALLED_COMPANY" ]] && INSTALLED_COMPANY="default"
fi

# Older clients predate the shared routing sections and state helpers. Check
# before rsync --delete or any script copies can discard the T3 integration.
if [[ "$DRY_RUN" -eq 0 && -f "$ROOT/t3code/bin/t3_routing.py" ]]; then
  python3 - "$SRC_SKILLS/agentic-loop/references" "$INSTALLED_COMPANY" <<'PY'
import sys
from pathlib import Path

maps = ["model-routing.md"]
if sys.argv[2] == "default":
    maps.append("model-routing.wb.md")
for name in maps:
    path = Path(sys.argv[1]) / name
    if not path.is_file() or "## T3 routing" not in path.read_text().splitlines():
        sys.exit("Legacy routing copy would overwrite T3 routing. Preserve local edits and update the Claude copy before sync.")
    if sys.argv[2] == "default" and name == "model-routing.md" and "## Cursor routing" not in path.read_text().splitlines():
        sys.exit("Legacy routing copy would overwrite Cursor routing. Update the Claude copy before sync.")
PY
fi

echo "→ pulling installed copy from $CLAUDE_HOME (profile: $INSTALLED_COMPANY)"
missing=0
# Claude installs an overlay of shared references and Claude-specific prompts.
# Route each file back to its source. Never mirror generated host packages.
python3 - "$ROOT" "$SRC_SKILLS" "$INSTALLED_COMPANY" "$DRY_RUN" "${SKILLS[@]}" <<'PYTHON'
from pathlib import Path
import shutil
import sys

root, source = map(Path, sys.argv[1:3])
company, dry = sys.argv[3:5]
for name in sys.argv[5:]:
    for path in (source / name).rglob("*.md"):
        rel = path.relative_to(source)
        if "analytics" in rel.parts or path.name == "model-routing.default.md":
            continue
        if company != "default" and path.name == "model-routing.md":
            rel = rel.with_name("model-routing." + company + ".md")
        target = root / "skills" / rel
        if not target.exists():
            target = root / "claude/skills" / rel
        if target.is_file() and target.read_bytes() == path.read_bytes():
            continue
        if dry == "1":
            print("  would update: " + str(target.relative_to(root)))
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
PYTHON

if [[ "$DRY_RUN" -eq 0 ]] && [[ -f "$SRC_SKILLS/agentic-loop/analytics/loops.jsonl" ]] && command -v python3 >/dev/null 2>&1; then
  python3 - "$SRC_SKILLS/agentic-loop/analytics" "$ROOT/skills/agentic-loop/analytics" "$ROOT/hooks" <<'PY'
import json, sys
from pathlib import Path
src_d, dst_d, hooks_d = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(hooks_d))
from _analytics import _atomic_write_text, load_all_records, render_summary_md
from _ledger import ensure_analytics_dir
merged = load_all_records([dst_d, src_d])
if merged:
    ensure_analytics_dir(dst_d)
    _atomic_write_text(dst_d / "loops.jsonl", "".join(json.dumps(r, separators=(",", ":"), ensure_ascii=False) + "\n" for r in merged))
    _atomic_write_text(dst_d / "summary.md", render_summary_md(merged, include_evals=False))
PY
fi

for name in "${AGENTS[@]}"; do
  if [[ ! -f "$SRC_AGENTS/$name.md" ]]; then
    echo "  ! not installed, skipping: agents/$name.md" >&2
    missing=1
    continue
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    diff -q "$SRC_AGENTS/$name.md" "$ROOT/agents/$name.md" >/dev/null 2>&1 || echo "  would update: agents/$name.md"
  else
    cp "$SRC_AGENTS/$name.md" "$ROOT/agents/$name.md"
  fi
done

if [[ "$DRY_RUN" -eq 0 && "$INSTALLED_COMPANY" != "default" ]] && command -v python3 >/dev/null 2>&1; then
  # Keep prompt body edits from ~/.claude/agents, while restoring default profile frontmatter in the repo.
  python3 "$ROOT/bin/check-models.py" --root "$ROOT" --company default --fix >/dev/null
fi

for f in "${HOOK_FILES[@]}"; do
  target=hooks/$f
  if [[ -f "$ROOT/claude/$target" ]]; then target=claude/$target; fi
  if [[ ! -f "$SRC_HOOKS/$f" ]]; then
    echo "  ! not installed, skipping: hooks/$f" >&2
    missing=1
    continue
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    diff -q "$SRC_HOOKS/$f" "$ROOT/$target" >/dev/null 2>&1 || echo "  would update: $target"
  else
    cp "$SRC_HOOKS/$f" "$ROOT/$target"
  fi
done

for f in "${BIN_FILES[@]}"; do
  target=bin/$f
  if [[ -f "$ROOT/claude/$target" ]]; then target=claude/$target; fi
  if [[ ! -f "$SRC_BIN/$f" ]]; then
    echo "  ! not installed, skipping: bin/$f" >&2
    missing=1
    continue
  fi
  if [[ "$DRY_RUN" -eq 1 ]]; then
    diff -q "$SRC_BIN/$f" "$ROOT/$target" >/dev/null 2>&1 || echo "  would update: $target"
  else
    cp "$SRC_BIN/$f" "$ROOT/$target"
  fi
done

if [[ "$missing" -eq 1 ]]; then
  echo "  (some pieces aren't installed locally — run ./install.sh first if that's unexpected)" >&2
fi

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "→ dry run only, nothing written"
  exit 0
fi

cd "$ROOT"
CHANGED="$(git status --porcelain -- skills agents hooks bin claude/skills claude/hooks claude/bin)"
if [[ -z "$CHANGED" ]]; then
  echo "→ no changes — installed copy already matches the repo"
  exit 0
fi

echo
echo "→ changes pulled in:"
echo "$CHANGED"

git add skills agents hooks bin claude/skills claude/hooks claude/bin

if ! python3 bin/check-models.py --root "$ROOT"; then
  echo "  ! model-routing drift pulled in - fix with: python3 bin/check-models.py --fix" >&2
fi

echo
echo "→ diff summary:"
git --no-pager diff --cached --stat -- skills agents hooks bin claude/skills claude/hooks claude/bin

if [[ -z "$COMMIT_MSG" ]]; then
  echo
  echo "Staged but not committed. Review with 'git diff --cached', then:"
  echo "  git commit -m 'your message'"
  echo "  git push"
  exit 0
fi

git commit -m "$COMMIT_MSG"
echo "→ committed: $COMMIT_MSG"

if [[ "$DO_PUSH" -eq 1 ]]; then
  git push
  echo "→ pushed to $(git remote get-url origin)"
else
  echo "→ not pushed. Run: git push"
fi
