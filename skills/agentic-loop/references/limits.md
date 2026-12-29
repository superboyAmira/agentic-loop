# Limits and termination (agentic-loop)

The parent owns scope, evidence, decisions and handoff. Children propose changes and
verdicts. Inspect disputed lines or tests, rule on duplicates, rejects and severity, and
confirm the actual fix before crediting it. Escalate unresolved material risks to the user.
A passing gate is necessary for handoff. It never approves the work by itself.

## Progress and resumption

- Initialize with a short `--goal`. Start each step with `loop-state.py start N`.
  After judging the result, use `finish N --note "decision, evidence and next action"`.
  The script writes progress and metrics to the session and refreshes
  `.llm/verify/checkpoint.json`. Show the compact line plus any decision needed.
  Record user pauses with `await QUESTION` and restart the active step on return.
- Before compaction use `checkpoint`. After planning and verification (3 and 4.5),
  check the saved goal, decisions, completed and pending tasks, open issues, gate and
  next step. Resume from that file and current state, validating the host and fresh gate.
  Reload only the relevant plan section. Never copy whole transcripts.
- Include the progress limits below in every child brief. After three identical
  action/result pairs or three repeats of a 2–5 action sequence, change approach.
  At five, stop the attempt and report partial. Allow bounded waits with changing results.
  At 30 tools without edits check for new evidence, at 100 reassess scope, at 200
  return partial. These are per attempt, including parent work within a step.
  The parent checks the partial diff, preserves progress and decides whether to split,
  retry within caps or block. Never count a stopped review as clean.
- Include `--cause partial|verification|stalled|transport|scope|budget` on retry bumps.
  On full batch verification pass `--tasks 1,2` for completed tasks only. Add `--repair`
  on a full verification after fixes. Do not pass task numbers for unfinished work.
- For each review round with a green gate run `loop-state.py index --base REF`
  (default branch or HEAD on that branch). Supply `--interface NAME` for confirmed
  API changes. Provide `.llm/verify/change-index.json` to reviewers as a navigation aid.
  Require independent inspection, including untracked files. Never send prior verdicts
  to independent review. Record accepted findings with `findings --ids ID1,ID2`
  alongside counts. Reuse canonical IDs across rounds. Omit IDs for a clean report.

## Step 5 review scope

Use all five roles initially. After fixes repeat `index` with one `--impact` per relevant
category. Include testing for code changes, implementation for behavior, quality for
logic or error handling, documentation for docs or contracts, simplification for
refactors. Use `broad` and all roles for structural or uncertain changes. Recheck
serious issues with their original lens. The parent reviews the suggested coverage,
adds missing lenses and records its rationale. Preserve the dedicated smells,
independent and final critical passes.

## Caps

Single source of truth parsed by `loop-state.py` (rows `` | `key` | number | ``):

| Key | Cap | Counts | `--scope` | On hit |
|-----|-----|--------|-----------|--------|
| `plan_review_rounds` | 2 | step 3 `NEEDS REVISION` -> revise -> re-review rounds (both lenses run in parallel inside one round) | `3` | escalate |
| `task_retries` | 1 | fresh-subagent retries of one plan task | `task-N` | escalate |
| `task_loop_iterations` | 20 | batches in step 4 (a parallel group of 2–3 tasks counts once) | `4` | escalate |
| `verify_repairs` | 2 | fixer runs spent turning a red gate green | gate label (`4-batch-N`, `4.5`, `5`…`9`) | escalate |
| `review_iterations` | 2 | step 5 reviewers -> fixer cycles | `5` | stop cycling, record leftovers, continue |
| `external_iterations` | 2 | step 7 review -> fixer cycles | `7` | stop cycling, record leftovers, continue |
| `replan_cycles` | 1 | returns from reviews to step 4 for new `+` tasks | `loop` | escalate |
| `context_warn_tokens` | 150000 | parent prompt size threshold (from Stage report `context:`) | - | recommend `/compact` or fresh session + `resume` |

Bump **before** each attempt (`exit 0`: proceed; `exit 3`: `LIMIT HIT` -> escalate immediately):

```bash
python3 ~/.claude/agentic-loop/bin/loop-state.py bump verify_repairs --scope 4.5
```

## Termination conditions

For `quick`, step 4 requires one completed local fix, test evidence and a green
gate. Step 4.5 requires the parent's verdict on the verified changes. End with
`done` there. The plan and review requirements below apply to the full workflow.

| Step | Done when | Also ends when |
|------|-----------|----------------|
| -1 | manifest + `.llm/verify.json` written, `.gitignore` updated | - |
| 0 | index summary written, loop state initialised, baseline gate recorded | red baseline -> user gate |
| 1 | user picks Write plan / Start now / Done, and `brainstorm.md` written | user stops |
| 2 | plan file + `planning.md` written | user stops |
| 3 | plan review `APPROVE`, or user overrides | `plan_review_rounds` -> escalate |
| 4 | every plan checkbox is `[x]` **and** the last batch gate is green | `task_retries` / `task_loop_iterations` -> escalate |
| 4.5 | `verify-gate.py check` exits 0 | `verify_repairs[4.5]` -> escalate |
| 5 | all selected reviewers clean, **or** only `MINOR`/`NIT` in round (fixed once), **or** parent accepted 0, **or** `review_iterations`; gate green | `verify_repairs[5]` -> escalate |
| 6 | one smells pass (+ fixer if needed); gate green | `verify_repairs[6]` -> escalate |
| 7 | no `CRITICAL`/`MAJOR` left, **or** no progress, **or** `external_iterations`; gate green | `verify_repairs[7]` -> escalate |
| 8 | one critical-only pass (+ fixer if needed); gate green | `verify_repairs[8]` -> escalate |
| 9 | `verify-gate.py check` green and local draft ready, or user stops | `verify_repairs[9]` -> escalate |
| 10 | handoff + analytics recorded; agent stops | - |

## Role boundaries and trust

- **Research:** read-only inspection in a fresh context; report evidence and paths, do not edit.
- **Plan-only writing:** the parent and planning phase write plans and session docs; children never rewrite the plan or progress during implementation, and reviewers never edit.
- **Scoped implementation:** an implementer edits only its task `Files:` block; the fixer edits only `ALLOWED_FILES` or the confirmed finding scope.
- **Verified checks:** only the parent's gate run counts; children run narrowly scoped checks and never delete, skip or weaken tests, lint rules or `.llm/verify.json`.
- **Conflicting writers:** run overlapping edits serially; use isolated worktrees only when the base is reachable and the host supports them. Parallel groups stay limited to disjoint `Files:` with no shared state.
- **Trust layers:** host controls are preventive (native reviewer tool lists, Cursor `readonly: true`, T3 launch fields and permissions). Completion checks and fingerprints are post-run detection and block acceptance when inputs changed. Prompt text is advisory and never grants access or authorization. Human publication is outside the loop; a PR/MR draft is local only.

## Anti-repetition & plan-change findings

- **No progress or minor-only = stop:** in steps 5 and 7, if the parent accepted 0 findings or the round raised only `MINOR`/`NIT` (fixed once), end that phase.
- **Do not re-send rejected findings:** pass rejected IDs/reasons to next round reviewers ("already rejected — do not re-raise without new evidence") and drop exact repeats before calling the fixer.
- **Retries must differ:** carry failure diagnosis (`failed` steps, `.llm/verify/last.json` path, `git diff --stat`).
- **Scope/design findings (`needs-plan-change`):** fixer rejects with `needs-plan-change: <why>`; orchestrator records `loop-state.py open add --step N --severity MAJOR "<summary>"` and asks user at step end: add `+` tasks & re-enter Step 4 (`bump replan_cycles`), defer, or stop.

## Escalation protocol

1. `loop-state.py block "<counter/condition>: <reason>"` + Stage report (`status: blocked`).
2. Present what hit the cap, what was tried, and ask the user:
   - grant more tries -> `loop-state.py reset <counter> --scope X --reason "<user's words>"`
   - skip gate -> `loop-state.py gate <name> skipped --note "<user's words>"` (explicit instruction only)
   - stop -> leave `blocked` for `/agentic-loop resume`.
3. In `eval` mode: block and stop immediately.
