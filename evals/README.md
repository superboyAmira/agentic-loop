# Eval loop

Replay the same tasks under two labels to measure the effect of a change. Keep
private plans, repository paths, hidden tests and result rows outside Git.
The installed Claude runner uses `~/.claude/agentic-loop/evals/`.

```bash
E=~/.claude/agentic-loop/bin/eval.py
EVAL_HOME=~/.claude/agentic-loop/evals
```

For T3, use its installed runner and its own data directory. See the
[T3 guide](../t3code/README.md) for the live runner and provider checks.

```bash
L="$HOME/Library/Application Support/agentic-loop/t3"
E="$L/current/bin/eval.py"
EVAL_HOME="$L/data/evals"
```

## Calibrate a Go regression offline

Choose a trusted, locally available fix and a plan describing only the intended
behavior. Keep expected answers, test names and the fixed revision out of the
plan. Use one case per independent change. Run this command in the harness
checkout with the appropriate local evaluation home.

```bash
python3 evals/calibrate.py --repo "$HOME/src/example" --revision "$FIX" \
  --home "$EVAL_HOME" --id calendar-boundary --plan "$HOME/plans/calendar.md" \
  --package internal/calendar --file internal/calendar/window_test.go \
  --test TestWindowBoundary
python3 "$E" list
```

Repeat `--file` and `--test` for additional test files or top-level test names
in the same package. The helper extracts regular files from local Git archives.
It overlays the selected fixed test files on both revisions using Go's
`-overlay`. The checker uses `go list` and the Go parser to locate each active
test in a protected file while retaining shared helpers from the package.
Every selected test must pass on the fix and fail on its first parent.
The checker records the nested subtest names on the fix and requires the same
set on the parent and during replay. Skipped or unfinished subtests invalidate
the check. Use stable subtest names. Build errors, missing or unprotected tests, skips and timeouts
disqualify the case. Comments, strings and build constraints never count as
test definitions. The helper
publishes no data and makes no model calls. It requires a local Go toolchain,
cached dependencies and a module that works without a Go workspace. It disables
Go downloads and denies network access to the test process on macOS. Elsewhere
run trusted tests in a network-disabled sandbox for network isolation.

A validated case contains a plan, a private copy of the checker, its test
inputs and a case record with no remote URL. Existing cases are preserved.
Keep the case at its original absolute path. The runner copies only the plan
to the task checkout. After the attempt, the checker overlays the held-out
files on the candidate code and requires all selected tests to pass. This
separation keeps answers out of prompts. It cannot prevent an unrestricted
agent from inspecting Git history or local files. Use an isolated runner for
blind trials. For a historical revision with a writing check, place a reviewed read-only
`verify.json` alongside `case.json` in the private case directory. Preserve
the original coverage. The runner stages this config in the disposable checkout
before launching the model. With no config it tries normal gate detection.
Invalid rules stop the attempt before inference. Changing the verification
rules during a replay invalidates the result.

Calibration validates the checks. Only a separate replay measures a model.
Compare matching case sets, report missing observations and keep correlated
tests within one case when counting successes.

## 1. Record cases from real loops

After a loop finishes in a project (plan in `docs/plans/completed/`), from that project:

```bash
python3 "$E" record --id calendar-example \
  --plan docs/plans/completed/20260910-calendar.md \
  --acceptance "go test ./internal/calendar/..." \
  --notes "calendar edge cases; external review found the TZ bug"
```

- `--base` defaults to the merge-base of `HEAD` with the default branch: the code the loop
  started from. Pass it explicitly if the branch was rebased.
- `--acceptance` (repeatable) is a hidden check the loop never sees - e.g. the tests the human
  wrote or kept after review. Exit 0 means pass and exit 1 means failure. Other exits
  and timeouts leave the result unknown. A failed check takes precedence over unknown
  checks. Missing evidence never counts as a successful run.
- Aim for 10-20 cases that cover your usual work: small fixes, features, refactors, one or two
  that went badly.

`python3 "$E" list` shows what is recorded.

## 2. Run

```bash
python3 "$E" run --all --label v1.1.0
python3 "$E" run --case calendar-example --label reviewer-prompt-b --keep
```

Per case: a detached `git worktree` at the base commit (your checkout is untouched), the plan
copied into `docs/plans/`, then the runner - by default

```bash
claude -p "/agentic-loop eval docs/plans/<plan>.md" --output-format json \
  --permission-mode auto --permission-prompts none --max-budget-usd 20
```

with `AGENTIC_LOOP_EVAL=1` and the telemetry ledger pointed into the worktree. After the loop,
the harness runs its own checks: the verify gate, the case's acceptance commands, the loop state
and the telemetry summary. The worktree is removed unless `--keep`.

Override the runner, permission mode, budget or timeout in `~/.claude/agentic-loop/evals/config.json`:

```json
{"runner": "claude -p \"/agentic-loop eval {plan}\" --output-format json --permission-mode {permission_mode} --permission-prompts none --max-budget-usd {budget_usd}",
 "permission_mode": "auto", "budget_usd": 20, "timeout_s": 7200}
```

The loop runs project commands (build, tests) unattended. Run evals on your own repositories; use
`bypassPermissions` only inside a container or VM.

## 3. Read the results

```bash
python3 "$E" report                         # one row per label
python3 "$E" compare v1.1.0 reviewer-prompt-b   # only cases both labels ran
```

| Metric | Meaning |
|--------|---------|
| `runs` | attempted rows in the label (the denominator for outcome rates) |
| `errors` | harness failures and runner exits that are non-zero or timed out |
| `success` | end-to-end success over **all** attempts: no error, exit 0, verify and acceptance pass, status `done`, zero open findings. Errors, timeouts, absent checks and blocked runs count as failures |
| `first_pass` | confirmed success with zero red gates, retries, limit hits or requests for user input, over all attempts |
| `intervention` | observed requests for human input (awaiting_user) over runs with ledger evidence. This measures requests, not whether the user replied |
| `retry` | attempts needing a retry counter (`task_retries`, `verify_repairs`, `replan_cycles`) or a limit hit; conditional - legacy rows without counters are excluded from the denominator and counted under `missing` |
| `regressions` | runs whose repair-gate telemetry recorded a new failed check; unknown when no repair-gate observation exists |
| `verify_pass` | the harness's own gate run is green after the loop (conditional: runs without a check are excluded) |
| `acceptance_pass` | the hidden acceptance commands pass (conditional) |
| `finished` | the loop reached `done` instead of `blocked` or a missing state file |
| `escaped_defects` | runs the loop declared `done` whose hidden acceptance check failed, over `done` runs with an acceptance result |
| `finding_acceptance` | accepted / produced review findings (review yield) |
| `open_findings` | findings left open at the end |
| `cost_usd` | mean `total_cost_usd` from the runner's JSON output |
| `cost_per_success` | summed observed cost of all attempts divided by successes; `n/a (unknown)` if any attempt lacks cost |
| `tokens` | mean of complete token totals. A one-sided observation sets `tokens_partial` in `results.jsonl` |
| `tokens_partial` | rows with one-sided token evidence (partial, not a total) |
| `wall_s` | mean runner wall time; recorded on failures too |
| `time_per_success` | summed observed wall time of all attempts divided by successes; `n/a (unknown)` if any attempt lacks wall time |
| `missing` | rows missing at least one observable field |
| `missing_by` | JSON counts of missing observations per field, omitting zero counts |

Percentages show their denominator (`67% (2/3)`). Conditional metrics exclude rows that lack the
observation, and every missing field is counted in `missing` / `missing_by`; `n/a (unknown)`
means no evidence rather than zero. Compare still uses only cases both labels ran. Recorded
origins have credentials and query strings stripped before they are written locally.

Both clients store rows in `$EVAL_HOME/results.jsonl` and per-run output, gate results,
telemetry summaries and acceptance logs under `$EVAL_HOME/runs/`. Use the directory for
your installed client shown above.

## How to use it

- Change one thing per label (a reviewer prompt, a cap, a role's model), run the same cases,
  `compare`. Two or three runs per case per label smooth out run-to-run variance.
- Pair it with `telemetry-report.py yield` from real work: yield tells you which reviewer looks
  weak; the eval tells you whether cutting it hurts `acceptance_pass`.
- Keep a regression set: when a real loop fails in a new way, record it as a case.
