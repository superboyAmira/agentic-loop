# Quick mode

Use only for one small, local fix with a clear expected result. For architecture,
migrations, money, API changes or complex work, explain why and recommend `full`
before initialization. If the scope grows mid-run, preserve the work, block and
ask before switching. Never silently expand the task or force a new run.

Use the host's normal routing, limits and visible stage reports. Here S means
`loop-state.py` and G means `verify-gate.py`. Read applicable project rules and
check git status for existing edits. Initialize once with `--entry quick`,
`--goal "fix and expected result"` and the host's normal session and provider arguments.
On resume follow the saved entry, goal, decisions and next unfinished step.
Keep completed work. Do not create a plan or run bootstrap, planning, reviewer
rounds, docs or PR stages.

1. **Implement and test (4).** Run `S start 4`. Check the project's
   `.llm/verify.json`. If missing, use `G init` and confirm the commands with the
   user. Identify a relevant test or regression check before editing. Run
   `S bump task_loop_iterations --scope 4` and dispatch one `implementer` with
   `MODE: quick`, an inline `TASK_SECTION` containing the goal, acceptance check
   and allowed files, constraints, applicable rules and verification commands.
   Require scoped tests and their results. Inspect partial work before a retry
   (`S bump task_retries --scope task-1 --cause partial`). After completion run
   `G run --label 4 --tasks 1` for the full project gate. Finish with
   `S finish 4 --note "change, test evidence and next check"` and show the report.
2. **Verify (4.5).** Run `S start 4.5`. The parent inspects the affected lines,
   new files and tests against the goal and initial scope. Confirm the reported
   tests exercise the fix. Require `G check --label 4.5`. On stale evidence rerun
   the full gate and inspect the changes again. Only after accepting the result
   run `S finish 4.5 --note "verdict, evidence and residual risk"`, show the report
   and run `S done`. If both steps already finished on resume, check freshness and
   go directly to `S done`. Reopen 4.5 for a changed tree. Summarize the result
   and tests in chat and stop. No automatic commit or publication.

On a failed check or rejected fix, run `S bump verify_repairs --scope N` before a
scoped `fixer`, then run `G run --label N --repair` and reassess. Block on
exhausted limits or missing test evidence. Never waive the gate.
