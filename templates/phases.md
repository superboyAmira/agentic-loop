## agentic-loop

Read the execution contract and limits first. The parent judges evidence, confirms coverage and resolves conflicting findings before advancing. Accept `quick`, `full` (default), `from-plan PATH`, `review-only`, `pr-only`, `resume` and `eval PATH`. {{profile}} Initialize once, passing the resolved profile through every phase. For resume validate the existing checkpoint in `.llm/verify/checkpoint.json` against state and continue at the next unfinished step. Never reset completed work.

Role boundaries: research is read-only; planning and session-doc writing stay in the planning phase and parent; reviewers use inspection tools only and never edit; implementers edit only their task `Files:` block; the fixer edits only `ALLOWED_FILES` or confirmed finding scope; only the parent's gate run counts as verified checks. Run conflicting or overlapping writers serially; use isolated worktrees only when the base is reachable and the host supports them. Host controls (reviewer tool lists, launch fields, read-only agent flags) are preventive; change detection and fingerprints block acceptance after a run; prompt text is advisory only. Never create a PR/MR or push from the loop: prepare the local draft and hand publication to a human.

For `quick` or a resumed quick entry, follow [quick mode](references/quick.md) only. One local fix, tests and parent verification (4 → 4.5 → done). Use `full` for architecture, migrations, money, API changes and complex tasks.

- Full loop: when no index or project rules exist dispatch `bootstrap` at step -1. At 0 read project rules, manifest and repository status. Check verify.json against the build, lint and test commands. Initialize with G init if missing and confirm with the user. Run the baseline gate. Stop on red for a user decision.
- Steps 1–3: read and follow [brainstorm](../{{entry}}-brainstorm/SKILL.md) then [planning](../{{entry}}-plan-make/SKILL.md) in this parent. Respect user decisions before execution.
- Steps 4–4.5: [implementation](../{{entry}}-plan-exec/SKILL.md). Start here for from-plan and eval. Eval uses a disposable project, no publishing, no user interaction and stops at a verified handoff or a blocker.
- Steps 5–8: [review](../{{entry}}-review/SKILL.md). For review-only verify first, then stop after review unless asked to continue.
- Steps 9–10: [docs and handoff](../{{entry}}-docs-pr/SKILL.md). Confirm before this phase unless explicitly requested. For pr-only confirm earlier reviews or an explicit user waiver. Never bypass the verify gate.

## agentic-loop-brainstorm

Step 1, parent only. Read the manifest, project rules, recent changes and relevant sources. Use the project's brainstorming rules when present. Clarify unresolved goals, constraints and success criteria one at a time. Compare feasible approaches and agree the design. Persist decisions, questions and constraints according to [session docs](references/session-docs.md). Offer planning, direct execution for a tiny agreed task, or stopping. Do not repeat decisions already supplied.

## agentic-loop-plan-make

Step 2, parent only. Read session docs and project planning rules. Write docs/plans/YYYYMMDD-slug.md from the [plan template](references/plan-template.md). Include files, constraints, separate tests and verification aligned with the gate. Group only contiguous independent tasks with disjoint files, at most three. Record planning and documentation debt using [session docs](references/session-docs.md). Set S set --plan PATH.

Step 3: dispatch two fresh `plan-review` children with PLAN_FILE_PATH, SESSION_DIR, .llm/verify.json and distinct LENS values completeness and scope. The plan reviewers are inspection-only; only the parent revises the plan. Merge and deduplicate findings, record yield for both. On a major or critical issue bump plan_review_rounds --scope 3 before revising. Repeat affected lenses with REJECTED reasons, both after structural changes. Require approval or a documented user override, then S gate plan-review pass. Ask whether to implement, revise or finish.

## agentic-loop-plan-exec

Step 4. Resolve the plan path, constraints, verification and next unchecked section. Set S set --plan PATH. Confirm the branch and commit policy unless already settled. Never push and never create a PR/MR. For each batch bump task_loop_iterations --scope 4. Use one task unless 2–3 contiguous siblings share an explicit Parallel group, have disjoint Files and no dependencies or deferred failures.

Dispatch `implementer` per task with PLAN_FILE_PATH, TASK_SECTION, CONSTRAINTS, relevant MANIFEST_ENTRIES, RULE_FILES, VERIFY_STEPS, PROGRESS_FILE, RETRY_NOTES and PARALLEL: true even for a single task. Implementers are scoped writers: edit only the task Files block, run scoped checks and record their results; research children are read-only. Only the parent writes plan and progress. Writers that would touch the same files or shared state run serially; use an isolated worktree only when the base is reachable and the host supports it. Run G run --label 4 --tasks N,M once per completed batch. Omit --tasks if incomplete. Add --repair after fixes. Check edited and untracked files. For one failed task bump task_retries --scope task-N and retry only that task with hints. For shared failures bump verify_repairs --scope 4-batch-N and dispatch `fixer` with ALLOWED_FILES and failed hints. Re-run the gate. Preserve failed, partial and cancelled outcomes and their reconciliation records. Mark completed tasks only after green. Log decisions and deviations.

Step 4.5. Run G check --label 4.5 or the full gate with repair. Stop on red. Advance to review only on green.

## agentic-loop-review

Require a fresh gate. Generate S index --base REF before each round following the limits reference. Supply reviewers the index path, the actual base branch, paths to plan and rules and scope. Read the local unified diff at `comparison.patch` in the index for prior text and deletions. Inspect untracked files directly. Report binary changes that cannot be inspected. Reviewers use inspection tools only and never edit files. Follow the host inspection limits in the reviewer brief. Include uncommitted and untracked files in inspection. Never hand over a previous reviewer's conclusions to a fresh reviewer. Record each reviewer's yield even when clean. Merge duplicate findings. For fixes dispatch `fixer` with exact findings, scope, evidence and rejection history, then rerun the gate. Escalate unresolved serious findings via S open add. Before re-entering step 4 for new tasks bump replan_cycles --scope loop and ask for consent.

- Step 5: bump review_iterations --scope 5 before each round. In round one dispatch `quality`, `implementation`, `testing`, `documentation` and `simplification` independently in bounded waves. Select subsequent lenses by impact using the step 5 rules in the limits reference. The parent judges every proposed fix and records why each repeated lens is needed. Stop if clean, no fixes accepted or only minor findings remain after one fix.
- Step 6: dispatch `smells` once and handle findings.
- Step 7: bump external_iterations --scope 7 before each new `external-review`. Fresh context and read-only access to the exact diff. Supply the original requirements and base, no author rationale. Repair and repeat while major issues remain and progress is made.
- Step 8: dispatch fresh `quality` and `implementation` with MODE: critical-only. Resolve critical and major issues or report blockers. Confirm a fresh gate and ask whether to continue to docs.

On hosts with change detection, a completed review whose inputs (plan, tracked and untracked code, verification config and manifest) changed during the run is rejected and blocks acceptance. Discard it, rerun the gate and review fresh inputs; never credit a changed or discarded review.

## agentic-loop-docs-pr

Step 9. Confirm reviews or documented waiver and a fresh gate. Dispatch `docs` with DEFAULT_BRANCH, SESSION_DIR, PLAN_FILE_PATH, MOVE_PLAN_TO_COMPLETED (only on consent), VERIFY_STEPS_SUMMARY, REVIEWS_SUMMARY and OPEN_FINDINGS. The docs child is a scoped writer: update only in-scope docs and the manifest, move the plan only when agreed, and write the local `.llm/verify/pr-body.md` draft without committing, pushing or creating a PR/MR. Validate `.llm/verify/pr-body.md` and run G check --label 9 or a full run after changes. Require explicit consent separately for any local commit. The loop never creates a PR/MR or pushes, even with consent: finish with the verified local draft, suggested branch, title, body and commands for a human to run. In test, evaluation or draft-only runs never commit or publish.

Step 10. Hand off the verified diff, local draft, remaining findings and test summary to the human for publication. Run S finish 10 --note "handoff decision and evidence" and S done.
