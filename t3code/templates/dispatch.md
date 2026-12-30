# T3 execution contract

Run from the project root. Use the following executable paths in every shell. Examples below abbreviate them as S, G and T. Expand each to the quoted path. Do not assume variables persist between calls.

```sh
L="$HOME/Library/Application Support/agentic-loop/t3/current"
S="$L/bin/loop-state.py"
G="$L/bin/verify-gate.py"
T="$L/hooks/telemetry-report.py"
python3 "$S" show --json
```

## Visible stage reports

The parent owns the chat report. Apply this on every entry and resume.

1. Run `python3 "$S" start N` for each individual step, including bootstrap when used,
   4.5, each review from 5 through 8, and handoff. After judging the result, run
   `python3 "$S" finish N --note "decision, evidence and next action"` on its own.
2. Immediately send a visible assistant message in the user's language with the
   returned telemetry, your verdict and the next action. Do this before the next
   command, delegation, question or pause. Keep one compact line per step.
   Shell output, task cards and files alone do not put a report in chat.
   Preserve unknown usage. Child tokens exclude the parent.
3. During long step 4, include a cumulative update after each verified batch.
   On a mid-step pause or failure, label the update in progress or blocked and
   state the reason. Use `python3 "$T" report --step N` for current figures or
   to recover a missed report. Never finish a step just to obtain a report.
4. Include the compact recap printed by `python3 "$S" done` in the final answer
   so it stays visible when intermediate activity is collapsed. For an early
   handoff, include the reports for steps completed in this turn and the blocker.
   Never paste raw events, tool logs or full job tables.

## Parent and state

- For both init and resume, pass `--snapshot PATH` with a temporary JSON file containing only T3's inheritedModel, inheritedProviderInstanceId, inheritedOptions and providers. For each relevant provider include providerInstanceId, driverKind, canRunChildTask, canRunCrossProviderChildTask and the required models with id and options (id and values). Use the actual capability response. Never include credentials or prompts. Remove the temporary file afterwards. If a short catalog omits the exact target, resolve it via T3 catalog search before continuing. Do not fabricate entries.
- Use T3's `orchestrator_capabilities` for this thread before the first delegation. Read the inherited provider, model and options. Confirm the configured parent, high reasoning and standard service tier. Never guess the parent or ask a child to switch it. WB runs must start on the AGC-backed parent after installation or a readiness check has confirmed the gateway. Never call external model endpoints directly.
- The installer selects the profile for every entry, including standalone skills and evaluations. To identify providers for the capability snapshot, read only `selectedProfile` from `$L/.t3-release`. Never pass a company flag at runtime. Stop on a missing selection, requested override or profile mismatch.
- New entry: `python3 "$S" init --t3 --session YYYYMMDD-slug --entry MODE --provider INSTANCE --model MODEL`. Include `--plan PATH` where supplied. Pass actual inherited values. Confirm the returned profile and routing before doing work. On missing delegation, unsupported options, a blocked provider or an existing unfinished run, stop and report the specific cause. Never use force, implicit fallbacks or change profile to recover.
- Resume: `python3 "$S" t3-resume --provider INSTANCE --model MODEL`. Read `show --json`, the current plan, session progress and outstanding job IDs. Reconcile pending tasks with T3 before proceeding. Never run an accepted task twice or repeat an unfinished launch on a timeout. If the provider reports an error, preserve the checkpoint. On 401 stop for renewal. On 429 respect Retry-After and the retry cap. Do not repeat a cancelled job without authorization.
- Use `await QUESTION` for human decisions and `block REASON` for blockers. Preserve user gates. Record before any capped action with `bump COUNTER --scope SCOPE`. Exit 3 stops that loop. Consult references/limits.md. At 150k parent context checkpoint before compaction. Hand off to a fresh context with resume by 180k. Read steps using sibling SKILL.md paths relative to this skill instead of invoking another model.
- Never hand-edit state. The parent alone records checkpoints and marks plan checkboxes after verification. Keep .llm/t3.lock, .llm/loop-state*.json, .llm/verify/ and .llm/telemetry/ out of version control. Keep .llm/verify.json and .llm/manifest.json trackable.

## Launch each child through T3

1. For step 4 plan batches, use the reservations returned by `t3-batch` and skip the individual reservation. For other work reserve a stable job key (example `4-task2-attempt1`) using `python3 "$S" t3-dispatch JOB AGENT`. AGENT is the short brief name. Run reservations and all state writes serially even in a parallel batch. On failure stop. Compare the returned exact target with T3 capabilities. Check cross-provider availability and options. The local cache is advisory. Never replace the model with an unverified name. Honor the returned budget with bounded task context and fresh children. No image tasks on WB.
2. Read the returned brief. Pass the exact `target` and all returned launch fields
   (`role`, `interactionMode`, `runtimeMode`, `mode`, `isolation`) to T3 `delegate_task`.
   Use a stable clientRequestId based on run_id and job. Apply this on every attempt,
   including batches and retries. Stop if the provider rejects the requested mode.
   Never omit the runtime, inherit parent permissions or switch modes to retry.
   - All children may read project files within scope. Prefer native read/search tools.
   - Reviews use `role: "review"`, `interactionMode: "plan"` and `runtimeMode: "auto-accept-edits"`.
     Reviewers only inspect files. Without native tools, use only the single-file read
     in the inspection brief. A denial ends the attempt. Never approve reviewer writes.
     T3 may allow edits in this mode. Strict isolation requires a read-only host or mount.
   - Only `bootstrap`, `implementer`, `fixer` and `docs` use `role: "implementation"`,
     `interactionMode: "default"` and `runtimeMode: "auto"`. Limit edits to the assigned scope.

   Include the actual brief text, inputs, file scope and constraints in the task.
   No nested delegation, secrets, parent transcript, commits, pushes or PR/MR creation.
   Use the same checkout to include working-tree changes and new files.
   Never delegate a raw agent name alone.
3. Immediately run `python3 "$S" t3-record JOB running --task-id ID --child-thread-id CHILD_THREAD_ID` (use the returned childThreadId, omit that flag if absent). Follow T3's completion instructions, including its next action. Do not poll or spin. Launch only disjoint jobs concurrently. Writers whose files overlap or share state run serially; an isolated worktree only when the base is reachable and the host supports it. Wait for all siblings before applying fixes. Cancel obsolete tasks through T3. Check result format and changes against allowed files and role boundaries. Reject unauthorized writes or incomplete outputs. Research is read-only, plan-only writing stays with planning and the parent, implementers are scoped to their Files block, fixers to ALLOWED_FILES, and only the parent's gate run is a verified check.
4. Finish with `python3 "$S" t3-record JOB done` or `failed`, `partial`, `cancelled`. Include observed `--provider`, `--model`, `--effort`, `--input-tokens`, `--output-tokens`, `--compacts` `--tool-errors`, `--tools`, `--first-edit` (one-based) and `--repeats` only when reported. Never infer actual usage from requested settings. Use a new key only after accounting for retries. Stop on mismatched routing. For a review job, completion also rechecks its recorded inputs (tracked tree, untracked code, plan file, change index, comparison patch, verify.json and manifest.json) as post-run detection, not a preventive lock. If inputs changed, the job is marked `changed-inputs`, the run is blocked and its output cannot be accepted. Preserve failed, partial and cancelled outcomes and reconciliation records in session progress.
5. Include the per-attempt progress rules in the brief. There is no universal tool stream.
   On a reported stall or 200 tools request a partial handoff. Respect T3 completion
   instructions. Never poll. After inspecting results, reconcile an unsuccessful job
   with `S t3-reconcile JOB --replacement SUCCESS_JOB --reason EVIDENCE` or explicitly
   `--discard` instead of `--replacement` for abandoned work. Route mismatch and
   changed review inputs block the run: inspect and isolate changes, then discard
   the output with `--discard` and revalidate before retrying the step. A mismatched
   route takes precedence over changed inputs and is never masked. Pass the same
   validated parent arguments and fresh capability snapshot as on resume. Restart
   the step only after resolving the block and rerun the gate. Never credit a
   discarded, blocked or stale review.

## Gate

During local edits and individual repairs, run `python3 "$G" run --local --label N` when verify.json has local_checks. Otherwise use `--only` with relevant step names or scoped project tests. Inspect partial.json and fix failures before the next checkpoint. Group related repairs within a round. Partial checks never authorize task completion. At the completed batch, after the round of fixes and before accepting a quick change, run the full `python3 "$G" run --label N` once (add --repair after fixes). Before review or docs and again after final edits, `python3 "$G" check --label N` must pass or run the full gate. A red or stale gate blocks review and local draft handoff. Use `bump verify_repairs --scope N` before a fixer. Pass only failed hints, scoped allowed files and .llm/verify/last.json. Never relax tests or integrity checks. Escalate on cap. Keep accepted review counts with `python3 "$T" findings --step N --reviewer NAME --iteration I --total N --accepted A --rejected R --severe-accepted S --ids ID1,ID2` (omit IDs when zero accepted).

The loop never pushes or creates a PR/MR, even with consent. Stop after the verified local draft (`.llm/verify/pr-body.md`), branch, suggested title and commands for the human. Hand publication to the user.
