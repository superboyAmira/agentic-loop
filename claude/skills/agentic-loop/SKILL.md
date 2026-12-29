---
name: agentic-loop
description: >-
  Quick local fix with tests and parent verification, or the full agentic
  work loop for Claude Code: step -1 markup bootstrap → index →
  brainstorm → plan-make → plan review → plan-exec → deterministic verify
  gate → multi-phase review → docs-pr → human handoff. Resumable from
  .llm/loop-state.json. Use when the user says agentic-loop, /agentic-loop,
  run the loop, agentic cycle, resume the loop, or wants the full workflow.
---

# Agentic Loop

```text
-1 Markup bootstrap (if needed)
-> 0 Index -> 1 Brainstorm -> 2 Plan Make -> 3 Plan Review -> 4 Plan Exec
-> 4.5 Verify gate -> 5 Agent Review -> 6 Code Smells -> 7 External Review
-> 8 Critical Review -> 9 Docs & Local Draft -> 10 Human Handoff (+ anonymized skill analytics)
```

## References (load only what applies)

**Core (always read):**
1. [references/model-routing.md](references/model-routing.md) — role -> model resolution
2. [references/limits.md](references/limits.md) — caps, termination conditions, escalation
3. [references/context-discipline.md](references/context-discipline.md) — orchestrator vs subagent boundaries

**On-demand (read when entering those steps/states):**
- [references/stage-report.md](references/stage-report.md) — reporting details and post-loop analytics
- [references/verify-gate.md](references/verify-gate.md) — when running/repairing the gate (Steps 0, 4, 4.5, 5–9)
- [references/loop-state.md](references/loop-state.md) — when resuming an existing `.llm/loop-state.json`
- [references/session-docs.md](references/session-docs.md) — when writing `docs/agentic/<session>/` (Steps 1–2, 4, 9)
- [references/step-minus-one.md](references/step-minus-one.md) — only if `.llm/manifest.json`, `CLAUDE.md`, and `AGENTS.md` are all missing
- [references/telemetry-hooks.md](references/telemetry-hooks.md) — only if `telemetry-report.py status` reports missing hooks/transcripts

```bash
L=~/.claude/agentic-loop
python3 $L/bin/loop-state.py show                      # current checkpoint + next step
python3 $L/bin/verify-gate.py check --label 4.5        # fast fingerprint check (or `run --label 4.5`)
python3 $L/bin/loop-state.py start N
python3 $L/bin/loop-state.py finish N --note "decision and next action"
```

## Steps & roles

You are the **orchestrator**. Steps `0–2` run in the parent session; all heavy work in steps `-1` and `3–9` is delegated to pinned `agentic-loop-*` subagents via the `Agent` tool (`subagent_type`).

| Step | Name | Action | Role |
|------|------|--------|------|
| -1 | Markup bootstrap | `Agent` -> `agentic-loop-bootstrap` (never inline) if unindexed | `cheap` |
| 0 | Index | Below (index files + model gate + baseline gate) | parent (`planner` if 1–2 run) |
| 1 | Brainstorm | `agentic-loop-brainstorm` skill -> `docs/agentic/<session>/` | parent `planner` |
| 2 | Plan Make | `agentic-loop-plan-make` skill -> `docs/plans/*.md` + session docs | parent `planner` |
| 3 | Plan Review | `Agent` x2 -> `agentic-loop-plan-review` (paths only, `LENS: completeness` + `LENS: scope`, one message) | `plan-reviewer` |
| 4 | Plan Exec | `agentic-loop-plan-exec` skill: `Agent` -> `agentic-loop-implementer` per task; tasks sharing a `Parallel group` fan out together, one gate per batch | `executor` |
| 4.5 | Verify gate | `verify-gate.py check --label 4.5` (else `run`) + `agentic-loop-fixer` on red | gate (`executor` on red) |
| 5–8 | Reviews | `agentic-loop-review` skill (`git diff --stat` in parent; pinned reviewers + fixer) | `reviewer` + `external-reviewer` |
| 9 | Docs & Local Draft | `agentic-loop-docs-pr` skill: `Agent` -> `agentic-loop-docs`, gate `check`, local draft `.llm/verify/pr-body.md` | `cheap` |
| 10 | Human Handoff | Handoff + `loop-state.py done` | — |

Native reviewers (`plan-review`, `reviewer`, `external-reviewer`) use inspection tools only and never edit or run shell commands. Research is read-only; plan and progress writing stay with the parent; implementers and fixers are scoped writers; only the parent's gate run counts as verified checks. Run conflicting writers serially or in an isolated worktree only when the base is reachable and the host supports it. Host controls (native reviewer tool lists, launch fields, read-only flags) are preventive; change detection and fingerprints block acceptance after a run; prompt text is advisory. Never create a PR/MR or push from the loop, even with consent: finish with the local draft and hand publication to a human.

**Entry arguments** (`/agentic-loop <arg>`):
- `quick`: one small local fix → tests → parent verification. Follow [quick mode](references/quick.md) only, including when resuming a quick entry. Check existing state first. Use the Step 0 init command with `--entry quick` and start at 4. Dispatch `agentic-loop-implementer` via `Agent` and `agentic-loop-fixer` for repairs. Stop after 4.5 and `done`.
- `full` (default): `-1 -> 10` with user gates
- `from-plan`: skip `-1..3`, start at `4`
- `review-only`: `4.5 -> 8` (gate runs first)
- `pr-only`: `9 -> 10` (`verify-gate.py check` first; ends with local draft handoff)
- `resume`: continue from `.llm/loop-state.json`
- `eval <plan>`: non-interactive replay (`AGENTIC_LOOP_EVAL=1`)

Use `full` for architecture, migrations, money, API changes and complex work.

## Every step protocol

1. Follow [limits and progress](references/limits.md). Once initialized, run
   `loop-state.py start N`, then delegate bounded work. Use `bump` before capped actions.
2. Judge the evidence. Inspect disputed lines, confirm scope and tests, settle
   conflicting recommendations and keep user decisions explicit. When waiting
   for the user run `loop-state.py await "question"`.
3. Run `loop-state.py finish N --note "decision, evidence and next action"`.
   Show its compact line and any risks. See [stage reports](references/stage-report.md).
   Before compaction run `checkpoint`. On resume compare it with `show --json`.
4. At handoff run `done` after verification. Use `telemetry-report.py record-loop --status stopped`
   for an early user stop. The loop ends at the verified local draft; a human publishes.

## Step 0 — Index, state, model gate, baseline

1. **Existing state:** if `.llm/loop-state.json` exists and status != `done`, run `loop-state.py show` and ask **resume** / **start fresh**.
2. **Parent model gate (steps 0–2):** follow the *Step 0 parent gate* rule in the active profile's `~/.claude/skills/agentic-loop/references/model-routing.md` (static profile: just check the parent model; dynamic profile: it prescribes `check-models.py --resolve --sync`). Skip on `skip model gate`, `from-plan`, `review-only`, `pr-only`, `resume` past step 2, `eval`. Before Steps 3 & 7 the profile's runtime rules apply too: pass `model:` to `Agent` only when the profile yields a non-null override.
3. Read `.llm/manifest.json` -> `CLAUDE.md` -> `AGENTS.md` -> `README.md` (note stack, packages, business docs).
4. **Git & `.gitignore`:** run `git status -sb` + `git log --oneline -5`. Ensure `.gitignore` lists `.llm/telemetry/`, `.llm/verify/`, `.llm/loop-state.json`, `.llm/loop-state.*.json` (never `.llm/` as a whole; `.llm/manifest.json` and `.llm/verify.json` stay git-trackable).
5. **Init state (before baseline gate):** `loop-state.py init --session <yyyymmdd-slug> --entry <mode> --goal "short requirements"` and `loop-state.py start 0` (if Step -1 ran, also mark `loop-state.py step -1 done`).
6. **Verify config:** if `.llm/verify.json` is missing, run `verify-gate.py init`, cross-check with `CLAUDE.md` / `Makefile` / CI, and confirm steps with user.
7. **Baseline:** `verify-gate.py run --label 0` (records `verify@0` into `.llm/loop-state.json`). Red -> ask user: fix first / narrow gate / stop.
8. Print compact index summary -> `loop-state.py finish 0 --note "baseline decision"` -> proceed.

## User gates (must ask)

- Step 0: resume vs start fresh; red baseline handling
- After brainstorm: Write plan / Start now / Done
- After plan-make: Auto review / Revise / Implement / Stop
- Before plan-exec: plan path + `commit_per_task` (default `false`)
- Any `LIMIT HIT` / `blocked` state, or `needs-plan-change` review finding (`+` tasks / defer / stop)
- After reviews: Docs & Local Draft / Stop
- Before any local commit: explicit consent (the loop never pushes or creates a PR/MR, even with consent)

## Hard rules

- Orchestrator never writes/fixes code, never runs full `git diff` (use `git diff --stat`), never reads `.llm/verify/*.log` or pastes failure tails, and never runs Step -1 or Step 9 inline
- No step 5–9 or local draft handoff on a red or stale gate; only the orchestrator's `verify-gate.py` result counts
- Never delete, skip, or weaken tests, lint rules, or `.llm/verify.json` to get green
- Reviews never loop back to step 4 without user approval; no push, no PR/MR creation, no merge

## Eval mode (`/agentic-loop eval <plan>`)

Non-interactive replay (`AGENTIC_LOOP_EVAL=1`): entry=`from-plan`, `commit_per_task=false`, skip model gate and `AskUserQuestion`, skip Step 9 (no commits, push, PR/MR creation or local draft). Missing `.llm/verify.json` -> `verify-gate.py init` as-is. Red baseline, `LIMIT HIT`, or `needs-plan-change` -> `loop-state.py block` and stop. Still emit state, marks, findings, and Stage reports; end Step 8 with `loop-state.py done`.
