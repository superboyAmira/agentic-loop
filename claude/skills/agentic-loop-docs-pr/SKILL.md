---
name: agentic-loop-docs-pr
description: >-
  Finalize documentation and prepare a local PR/MR draft after agentic-loop or
  agentic-loop-plan-exec. Delegates the docs pass to the isolated
  agentic-loop-docs subagent, verifies the gate, and hands publication to a
  human; never pushes or creates a PR/MR. Use when the user says
  agentic-loop-docs-pr, docs-pr, open PR, create PR after the loop, or
  agentic-loop reaches Docs & Local Draft.
---

# Docs & Local Draft (Steps 9–10)

Delegate the documentation pass and local PR/MR draft to **`agentic-loop-docs`** (`cheap` role; fallback: `general-purpose`, `model: <cheap>`) so the parent orchestrator never loads branch diffs or edits markdown sprawl inline. Reviewers are inspection-only; the docs child is a scoped writer limited to in-scope docs, `.llm/manifest.json`, the agreed plan move and `.llm/verify/pr-body.md`.

## Steps

1. **Preconditions & state:** if `.llm/loop-state.json` is missing (standalone or `pr-only`), initialize via `python3 ~/.claude/agentic-loop/bin/loop-state.py init --session <yyyymmdd>-<branch> --entry pr-only`. Check `loop-state.py show` (branch, plan, `open_findings`), confirm reviews are done (or explicitly skipped), and run `verify-gate.py check` (rerun if stale) then `loop-state.py start 9`.
2. **Delegated docs pass (`agentic-loop-docs`):** pass compact paths/summaries only:
   `DEFAULT_BRANCH`, `SESSION_DIR`, `PLAN_FILE_PATH`, `MOVE_PLAN_TO_COMPLETED` (`true` when done & agreed), `VERIFY_STEPS_SUMMARY`, `REVIEWS_SUMMARY` (from `telemetry-report.py summary`), `OPEN_FINDINGS`.
   The subagent updates in-scope docs + `.llm/manifest.json` (`git check-ignore` verified), moves the plan to `docs/plans/completed/` when agreed, writes `.llm/verify/pr-body.md`, and returns `<= 15 lines` (`PR_TITLE`, `COMMIT_MSG`, `DECISIONS_SUMMARY`, etc.). It never commits, pushes or creates a PR/MR.
3. **Verify gate before handoff:**
   - Run `python3 ~/.claude/agentic-loop/bin/verify-gate.py check --label 9`; if non-zero (red or stale after docs edits), run `verify-gate.py run --label 9` + repair loop (`~/.claude/skills/agentic-loop/references/verify-gate.md`). **Never hand off a red or stale draft.**
4. **Local commit (only with explicit user consent):** if the user consents, one focused commit covering docs, plan move and any Step 9 gate repairs (never `--no-verify`). Verify clean working tree (`git status -sb`); if any code changed after the last green run, re-run `verify-gate.py run --label 9` first.
5. **Never publish from the loop:** do not push and do not create a PR/MR with `gh`, `glab` or any client, even with consent. Run a fresh gate after any commit, then `loop-state.py finish 9 --note "local draft ready and gate evidence"`.
6. **Step 10 — Human handoff & analytics:**
   - Print the local draft path `.llm/verify/pr-body.md`, suggested branch, title, body, `DECISIONS_SUMMARY` and the commands a human may run to publish, then hand off (`Human Handoff — your turn`). In evaluation or draft-only runs, do not print publish commands as executed steps.
   - Run `loop-state.py start 10`, `loop-state.py finish 10 --note "handoff decision and residual risks"`, then `loop-state.py done`.
