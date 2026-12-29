# Reviewer prompts and dimensions

Pinned `agentic-loop-*` reviewer agents only (`tools: Read, Grep, Glob`). Never substitute a general-purpose or shell-capable agent; if a pinned agent is unavailable, fail closed and report it.

Inputs passed to every reviewer: `CHANGE_INDEX` (`.llm/verify/change-index.json`), `DEFAULT_BRANCH` (context only; reviewers do not run git), `PLAN_FILE_PATH` (or `none`), `REJECTED` (or `none`), and `MODE: critical-only` where applicable. Reviewers inspect directly with `Read`, `Grep` and `Glob`: read the change index for changed and untracked paths, read the `comparison.patch` path recorded in the index (a project-relative local unified diff including deletions), and read new untracked files directly. Never run shell commands, git or diffs, and never edit files.

Output contract:
- `<= 15` lines, most severe first: `<ID> <CRITICAL|MAJOR|MINOR|NIT> <path>:<line> | <problem> | <fix>` (extras: `+N more MINOR/NIT omitted`)
- Do not re-raise `REJECTED` items without new evidence
- Clean -> `NO ISSUES FOUND`

## Dimensions
- **`quality` (`Q`):** correctness, edge cases, error handling, races, resource leaks, security, API breaks (ignore pure style nits).
- **`implementation` (`I`):** diff vs `PLAN_FILE_PATH` & `Constraints` — missing requirements, scope creep, wrong layer.
- **`testing` (`T`):** missing success/error/branch coverage, brittle tests, deleted/skipped/weakened tests (`>= MAJOR`).
- **`documentation` (`D`):** stale/misleading comments, missing docs for behavior changes (skip trivial renames).
- **`simplification` (`S`):** dead code, unnecessary abstractions, YAGNI violations.
- **`smells` (`SM`):** project conventions (`CLAUDE.md`, `AGENTS.md`, `.claude/rules`), duplication vs abstraction, naming/layout/logging.
- **`external` (`X`):** independent adversarial review (`CRITICAL` / `MAJOR` / `MINOR` only).
- **`critical` (`CQ` / `CI`):** `quality` (`CQ1…`) + `implementation` (`CI1…`) reporting `CRITICAL` and `MAJOR` only.
