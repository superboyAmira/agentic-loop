# Cursor execution contract

Run in the workspace root. Resolve the commands below in each new shell.
In the phase instructions S, G and T mean the respective Python commands.

```sh
L={{runtime}}
S="$L/bin/loop-state.py"
G="$L/bin/verify-gate.py"
T="$L/hooks/telemetry-report.py"
python3 "$S" show --json
```

## Start or resume

Use the native Cursor picker and the installed [role map](model-routing.md).
Check the actual parent and the enabled Task models. Stop on a missing route
or an unsupported connection. Never use direct external inference where a
corporate gateway is required. This adapter has no WB transport.

For a new task use `python3 "$S" init --session YYYYMMDD-slug --entry MODE`.
Include `--plan PATH` for a supplied plan. For resume read `show --json`, progress,
the current plan and open findings. Reconcile outstanding tasks before continuing.
Do not reinitialize an unfinished loop, force a reset or replay accepted work.
Use the parent's existing session for all interactive decisions.

For each step use `python3 "$S" start N` then `python3 "$S" finish N --note "parent decision and next action"`. Follow the limits reference for progress checks and checkpoints.
Only the parent changes plan checkboxes, decides disputes and approves handoff.
Use `await QUESTION` for user decisions and `block REASON` for blockers.
Run `bump COUNTER --scope SCOPE` before capped actions. Exit 3 stops the loop.
Checkpoint at the context warning and resume in a fresh chat.

## Dispatch and validation

Use Cursor's Task tool with the installed custom agent `cursor-agentic-loop-AGENT`
for the short name in each phase. Pass the exact model in the map if Task
requires it. Include the task, constraints, file scope and required output.
Start each review in a fresh read-only context on the actual checkout, including
untracked files. Cursor's `readonly: true` agent frontmatter is a preventive host
control for reviewers; their prompt text and tool names remain advisory beyond
those host flags. Cursor has no review input-change detector, so the parent
compares the plan and tracked and untracked code before and after each review
(post-run detection), discards a review whose inputs changed, records that
outcome and reruns the gate before a fresh review. Never delegate recursively.
Role boundaries: research is read-only; plan-only writing stays with planning and
the parent; implementers edit only their task Files block; the fixer edits only
ALLOWED_FILES or confirmed finding scope; only the parent's gate run is a
verified check. Allow concurrent edits only for disjoint tasks in the same
explicit parallel group. Writers whose files overlap or share state run serially;
use an isolated worktree only when the base is reachable and the host supports
it. Wait for every sibling before the next batch. Record a stable task key,
outcome and remaining work in progress.md.

Run `python3 "$G" run --label N` after each batch and repair. Require
`python3 "$G" check --label N` before reviews, documentation and handoff.
On a red or stale gate stop progression. Use `bump verify_repairs --scope N`,
dispatch a scoped fixer with the failed hints and allowed files and rerun the
full gate. Never weaken tests. Record each review with
`python3 "$T" findings --step N --reviewer NAME --iteration I --total N --accepted A --rejected R --severe-accepted S --ids ID1,ID2` (omit IDs when zero accepted).
Preserve failed, partial and cancelled tasks and their recovery notes. Ask for
explicit authorization before a local commit. Never create a PR/MR or push from
the loop, even with consent: prepare the verified local draft
(`.llm/verify/pr-body.md`) and hand publication to a human. Never commit or
publish in evaluation mode. Finish with `python3 "$T" summary`.
