# Agentic Loop in T3 Code on macOS

## Corporate Mac

From the repository root, run one command before starting a new T3 parent thread.

```bash
./t3code/install.sh --company wb
```

The installer checks dependencies first. If any are missing, follow the printed instructions and repeat the same command. It checks AGC, the proxy, all six skills and the provider catalogs, then sends synthetic text and tool requests to both WB workers. Wait for `"ready": true`. If T3 has cached a previous configuration, restart the app or refresh the affected provider. Use a **fresh** Codex thread with high reasoning and the default service tier. Select the parent in the [WB routing map](../skills/agentic-loop/references/model-routing.wb.md#t3-routing).

Check that the skill picker lists `agentic-loop-t3` and its five siblings with suffixes `-brainstorm`, `-plan-make`, `-plan-exec`, `-review` and `-docs-pr`. In the T3 chat, enter the skill invocation followed by your task and constraints.

```text
$agentic-loop-t3 full
```

For a small local fix, use `$agentic-loop-t3 quick` followed by
the task. Expect two chat reports covering the fix and tests (4) and the
parent's verification (4.5). The same WB routing and full project gate apply.
Use `full` (the default) for architecture, migrations, money, API changes and
complex tasks. Resume either mode with `$agentic-loop-t3 resume`.

**Check the gateway before sending even the first message.** A skill runs after the parent receives the message. It cannot redirect that request or enforce network policy for unrelated T3 features. Keep all external inference, including independent review, summaries and background work, on the approved AGC connection. Do not use direct providers for those features. The installer checks local configuration and the T3 provider cache. It does not inspect individual outbound packets.

The installer configures providers only. Model picker order, hidden models,
themes, shortcuts and other interface preferences stay local, including when
removing an older installation that previously managed picker settings.

### What the installer checks

- AGC must report the configured Codex host, active login, reachable gateway and refresh job. The selected Codex provider, zone `kz`, API path, token expiry and T3 endpoint must agree. For a first connection run `agc guardrail setup --zone kz --host codex` before using T3. On failure, stop and inspect `agc guardrail status`. For a 401, renew with `agc guardrail login` if needed, restart the provider and rerun the installer. Never paste tokens into a prompt.
- Internal tasks use a dedicated WB Claude Agent instance at `http://127.0.0.1:8787`. The installer checks the single listener, proxy script hash, upstream, health, Keychain item, configured windows, output cap and catalog. The checks use no project files. Keep image-dependent work out of this profile because the proxy drops image blocks.
- Start the approved proxy with `node "$HOME/claude-wb-proxy/proxy.mjs"` if no listener is present. Obtain the approved script from your corporate distribution if missing. The installer verifies its pinned SHA-256 and reuses the running proxy. It does not download software or manage proxy startup. It can create a dedicated WB provider and launcher if needed.
- The launcher reads the base token from macOS Keychain, service `T3Code-WB-LLM`, account `claude-wb`. The installer prompts without echo if missing. Use Keychain Access to rotate it and restart the WB provider. Keep the standalone Claude CLI settings and aliases separate.

## Standard Mac

On an unrestricted Mac, run `./t3code/install.sh`. Complete native T3 sign-in for Codex and Antigravity, then connect OpenRouter through OpenCode. Refresh the providers and repeat the install if prompted. Installation verifies the local catalogs without sending prompts. Use `$agentic-loop-t3 full` in a fresh T3 thread. This path does not install or check AGC, configure a proxy, or require WB credentials. It preserves existing endpoint overrides.

The [standard routing map](../skills/agentic-loop/references/model-routing.md#t3-routing) lists required catalog IDs and reasoning options. This profile was tested **offline only** on the corporate Mac. Account entitlements, actual model identifiers and tool support require confirmation on an unrestricted machine. An unavailable ID or option blocks that route. There is no automatic substitution. Standard smoke via the installer is intentionally unsupported.

## Requirements and coverage

Use macOS on Apple Silicon or Intel with Bash, Git and Python 3.8+ (3.11+ for WB TOML validation). The installer prints commands for missing dependencies. Run them yourself and repeat the install. The suggested package commands use [Homebrew](https://brew.sh). Existing installations on PATH are supported.

| Profile | Installation commands for missing software |
|---|---|
| Both | `brew install python git` and `brew install --cask t3-code t3-code-cli codex` |
| WB | `brew install node` and `brew install --cask claude-code`, then follow the [AGC installation guide](https://gitlab.wildberries.ru/security-public/devsecops/agent-connect) and start the approved proxy |
| Standard | `brew install --cask antigravity-cli` and `brew install opencode` |

Open T3 once to initialize settings. Complete account sign-in in the provider UI. These versions describe the reference setup, not a compatibility guarantee for other builds.

| Component | Reference evidence |
|---|---|
| T3 Code Beta | 0.1.18, desktop settings, provider cache and Codex skill discovery |
| Codex | 0.180.0, shared parent and fresh independent reviewer |
| Claude Code | 2.1.358, dedicated WB provider |
| AGC | 2.5.4, Codex host in zone `kz` |
| WB proxy | 2.1.0, pinned script, Node 18+ |
| Antigravity and OpenCode with OpenRouter | Synthetic catalog fixtures only |

The installer uses `T3CODE_HOME` (default `~/.t3`), `userdata/settings.json` and `caches/<instance>.json`. Six links in the configured Codex home's `skills` directory point to `~/Library/Application Support/agentic-loop/t3/current/entries`. The runtime, briefs and helpers share the fixed `current` directory. WB launcher files created by this installer live in the sibling `wb` directory. Analytics and evaluations stay under `data`. Keep the selected homes consistent across installation and execution.

## Running and resuming

The installer selects the profile for all six skills, including `quick`, `full`, `from-plan`, `review-only`, `pr-only` and `eval`. Install with `--company wb` on a corporate Mac. A standard installation selects the standard profile. Both profiles can be installed, but only the selected one is used. Run skills without company flags. Resume checks the saved profile, provider, model, options and routing revision. If a profile switch fails validation or a saved run needs another profile, reinstall the intended profile. Automatic fallback is disabled.

```text
$agentic-loop-t3 resume
```

During plan execution, `python3 "$S" t3-batch --preview` shows the next group.
After bumping the iteration counter, `python3 "$S" t3-batch` reserves one implementer
per task in one state update. The T3 parent launches the returned jobs via the host.
List exact paths in the Files block and add `Depends on: none` or earlier task
numbers such as `Depends on: 1, 2`. Use `Serial` on a separate line before the
checkboxes for shared state. Allocation preserves plan order and stops at three,
at a conflict or at an unresolved dependency. Unknown file scopes, aliases, globs
and deferred failures prevent parallel execution. Legacy explicit groups remain
boundaries. Unannotated legacy tasks run alone. The parser cannot infer hidden
dependencies in application logic. Quick mode stays single-task.

The parent launches fresh children with a bounded brief and records T3 job IDs. Check pending jobs against T3 before retrying. After a 429, honor Retry-After and the retry cap. Only the parent accepts verified changes and updates the plan. Research is read-only, plan and progress writing stay with the parent, implementers are scoped to their task `Files:` block, fixers to `ALLOWED_FILES` or confirmed findings, and only the parent's gate run counts as verified checks. Writers that overlap in files or shared state run serially; an isolated worktree is used only when the base is reachable and the host supports it.

`t3-dispatch` returns the provider and model in `target`, the `brief` path, the intended `access`, the host settings in `launch` and a context `budget`. All children may read project files within their scope. Pass the launch fields unchanged on every attempt, including batch jobs and retries.

| Agents | Access | Role | Interaction | Runtime |
|---|---|---|---|---|
| All reviewers, including `implementation` and `external-review` | `read-only` | `review` | `plan` | `auto-accept-edits` |
| `bootstrap`, `implementer`, `fixer`, `docs` | `scoped-write` | `implementation` | `default` | `auto` |

T3 has no dedicated read-only runtime. The inspection-only brief is advisory. Providers may permit edits or prompt for individual operations. Strict isolation requires a host-enforced read-only workspace. If the provider rejects a mode, stop without inheriting parent permissions or switching modes.

Reviewers use native inspection tools. If unavailable, the T3 brief allows a host-approved single-file read with `cat -- PATH`. A denied read stops the attempt. The index points to a private full-context patch for tracked files and lists untracked files for direct inspection, including the project manifest and verification config. A legacy review without an initial snapshot must be rerun.
On completion of a review, T3 compares the recorded review inputs (tracked tree, untracked code, plan file, change index, comparison patch, verification config and manifest) with the current checkout. Changed inputs mark the job `changed-inputs` and block acceptance until the parent discards the output, reconciles with evidence and reruns the gate and review. A route mismatch takes precedence over changed inputs and is never masked. T3 has no common live tool hook for every provider, so this is post-run detection rather than a preventive lock. Children receive the progress rules in their briefs. When counts are reported, record them with `t3-record`. A child reporting 200 or more tool calls requires a partial handoff and parent review.
Failed, partial or cancelled work must be reconciled explicitly using `t3-reconcile`
with a successful replacement job or a reason for discarding the attempt. Failed,
partial and cancelled outcomes and their reconciliation records are preserved.
A route mismatch blocks the run until the parent discards the output, checks for
unwanted edits and revalidates the connection. A fresh gate is still required.
For intermediate changes, `python3 "$G" run --local --label 4` selects the union of
`local_checks` in the project's verify.json. Each entry has a name, a read-only
command in `cmd` and a `paths` list of repository-relative shell patterns. A star
can match slashes. The selector includes staged, unstaged and untracked paths
outside the fingerprint exclusions. Missing rules, unknown paths and unavailable
Git information fall back to all standard steps. The result remains partial.
Inspect `.llm/verify/partial.json` and its separate logs. Run the full gate once
at the batch or repair checkpoint and check freshness before acceptance.

The T3 ledger is under `.llm/telemetry/t3/`. Existing Claude ledgers remain intact.
A red or stale gate blocks reviews, documentation, local draft handoff and final completion. Re-run verification after repairs. Never edit `.llm/loop-state.json` manually. The loop ends at a verified local draft (`.llm/verify/pr-body.md`) and human handoff; no agent pushes or creates a PR/MR, even with consent. A local commit needs explicit consent, and publication is a human action.

### Stage reports in chat

The parent posts a compact message after each step, including 4.5 and each review.
It includes elapsed time, verification status, agent counts, reported child usage,
any review decisions and the next action. Step 4 also gets a cumulative update per
verified batch. The final answer repeats the stage summaries so they remain visible
when T3 collapses intermediate messages. Only the parent can post these messages.

From the project root, retrieve a saved summary or inspect the current step without
closing it. Omit `--step 4` for the current step. Child tokens exclude the parent.
If any child lacks complete usage data, the total is shown as `n/a`.
Run `python3 "$T" summary --json` again after a turn closes to refresh late counters.
Use `--all-history` for earlier runs. Child job records and parent turns carry run,
session, stage and attempt identifiers. The local reader queries scalar fields of
T3's SQLite turn projection in read-only mode. It uses complete main-agent usage
and preserves explicit reported values, including zero. Missing data stays unknown.
Parent turns that cross a stage or pause boundary have a null step and are excluded
from stage totals. A long turn may cover several loops. Count its turn ID only once.
Older logs may lack parent thread IDs. No message bodies are read.

```sh
python3 "$HOME/Library/Application Support/agentic-loop/t3/current/hooks/telemetry-report.py" report --step 4
```

### Effort and context

| Role | WB | Standard |
|---|---|---|
| Parent and independent reviewer | High, 180k budget | Same |
| Plan and internal reviewers | High requested, server default, about 128k | High, 128k budget |
| Implementation and repairs | High requested, server default, about 128k | High, 128k budget |
| Bootstrap and documentation | Low, about 80k | Low, 80k budget |

The WB proxy omits the high reasoning field. Explicit medium failed with HTTP 400 for the core worker. Scoped WB windows of 161000 and 113000 reserve approximately 33000 tokens in the current client. Output is capped at 16000. Actual SDK compaction can differ. Manual picker models stay outside the automatic loop, including the time-limited base-token option.

Checkpoint the parent at 150k and hand off by 180k. Existing Codex instances keep their native trigger. The current T3 model options do not expose per-thread compaction. Doctor reports whether the shared launch arguments match the suggested dedicated configuration `-c model_auto_compact_token_limit=180000 -c model_auto_compact_token_limit_scope=total`. Do not set it globally to enforce a single loop. Other drivers keep native compaction. Bound context between jobs when usage is unavailable.

## Diagnostics, upgrades and recovery

Run the same installer to upgrade or recheck. Missing software stops installation before settings change. An incomplete sign-in or failed model check returns a nonzero exit code. Skills may already be installed. Refresh the affected provider and repeat. Optional diagnostics remain available with `--dry-run` for dependencies and `--doctor` for a detailed readiness report. Diagnostics use the selected profile. Only a WB install and WB `--doctor --smoke` send synthetic requests.

Updates replace the fixed runtime after staging. A failed file or settings update restores the previous copy. The first upgrade from the original installer replaces its `current` symlink with a directory and leaves the old snapshots in `releases/` as an inactive backup. Later updates create no release history. The runtime marker tracks installed profiles, integrity and provider changes for safe removal. Finish active jobs before changing routing revisions.

Run `./t3code/install.sh --uninstall` to remove the selected profile’s owned settings and files. To remove a specific inactive profile, pass its name to the installer with `--company`. After removing the active profile, reinstall the intended remaining profile before starting a new run. Shared skills remain while a profile is installed. Adopted providers, existing proxies, credentials, shared packages, project data and analytics remain. The standalone `install.sh` and `sync-from-local.sh` handle the Claude copy separately. Never import a generated T3 release through legacy sync.

To evaluate a recorded test case with the selected profile, use the installed runtime.

```bash
L="$HOME/Library/Application Support/agentic-loop/t3/current"
python3 "$L/bin/eval.py" run --t3 --case CASE_ID
```

The runner registers a disposable T3 project and retains the checkout on timeout or when input is needed. Use `--keep` for inspection. Check the result with `python3 "$L/hooks/telemetry-report.py" summary --json` from the project. Unknown usage remains null. The T3 report excludes Claude child transcripts.

## Corporate acceptance

Use a disposable repository with an agreed verification command. Run the installer twice and check both automatic worker test results. In a fresh thread confirm discovery, bootstrap, both plan reviews and a scoped implementation. Introduce a controlled failing case and verify the gate blocks reviews until repaired. Pause after step 4.5. Resume in fresh context, confirm accepted jobs are retained, invalidate the fingerprint with a temporary edit, then restore and run the gate. Verify the five internal reviews, smells, independent read-only review, critical checks, local documentation draft and human handoff. Keep publication disabled. See the [implementation record](../docs/plans/20261228-t3-macos.md).
