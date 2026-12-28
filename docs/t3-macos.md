# Agentic Loop in T3 Code on macOS

## Corporate Mac

Run these commands from the repository before starting a new T3 parent thread.

```bash
./install-t3.sh --dry-run --company wb
./install-t3.sh --company wb
./install-t3.sh --doctor --company wb --smoke
```

Wait for `ready: true` and a successful smoke check for both workers. On first installation, finish any requested device login, T3 initialization or provider sign-in and repeat the install. If T3 has cached a previous configuration, restart the app or refresh the affected provider. Use a **fresh** Codex thread with high reasoning and the default service tier. Select the parent in the [WB routing map](../skills/agentic-loop/references/model-routing.wb.md#t3-routing).

Check that the skill picker lists `agentic-loop-t3` and its five siblings with suffixes `-brainstorm`, `-plan-make`, `-plan-exec`, `-review` and `-docs-pr`. In the T3 chat, enter the skill invocation followed by your task and constraints.

```text
$agentic-loop-t3 full --company wb
```

**Check the gateway before sending even the first message.** A skill runs after the parent receives the message. It cannot redirect that request or enforce network policy for unrelated T3 features. Keep all external inference, including independent review, summaries and background work, on the approved AGC connection. Do not use direct providers for those features. The installer checks local configuration and the T3 provider cache. It does not inspect individual outbound packets.

### What the installer checks

- AGC must report the configured Codex host, active login, reachable gateway and refresh job. The selected Codex provider, zone `kz`, API path, token expiry and T3 endpoint must agree. A missing connection triggers `agc guardrail setup --zone kz --host codex` during installation. On failure, stop and inspect `agc guardrail status`. For a 401, renew with `agc guardrail login` if needed, restart the provider and run doctor again. Never paste tokens into a prompt.
- Internal tasks use a dedicated WB Claude Agent instance at `http://127.0.0.1:8787`. The installer checks the single listener, proxy script hash, upstream, health, Keychain item, configured windows, output cap and catalog. Smoke sends synthetic text and a harmless streaming tool request for each internal worker. It uses no project files. Keep image-dependent work out of this profile because the proxy drops image blocks.
- A compatible running proxy and WB instance remain in place. With no listener, supply the approved proxy at `~/claude-wb-proxy/proxy.mjs` or set `WB_PROXY_SOURCE` to a local file or a credential-free HTTPS URL. The private distribution is not bundled. The installer verifies the pinned SHA-256, then creates a user LaunchAgent and a dedicated launcher when needed. Resolve unknown port owners before retrying.
- The launcher reads the base token from macOS Keychain, service `T3Code-WB-LLM`, account `claude-wb`. The installer prompts without echo if missing. Use Keychain Access to rotate it and restart the WB provider. Keep the standalone Claude CLI settings and aliases separate.

## Standard Mac

On an unrestricted Mac, run `./install-t3.sh`. Complete native T3 sign-in for Codex and Antigravity, then connect OpenRouter through OpenCode. Refresh the providers and run `./install-t3.sh --doctor`. Use `$agentic-loop-t3 full` in a fresh T3 thread. This path does not install or check AGC, configure a proxy, or require WB credentials. It preserves existing endpoint overrides.

The [standard routing map](../skills/agentic-loop/references/model-routing.md#t3-routing) lists required catalog IDs and reasoning options. This profile was tested **offline only** on the corporate Mac. Account entitlements, actual model identifiers and tool support require confirmation on an unrestricted machine. An unavailable ID or option blocks that route. There is no automatic substitution. Standard smoke via the installer is intentionally unsupported.

## Requirements and coverage

Use macOS on Apple Silicon or Intel with Bash, Git and Python 3.8+ (3.11+ for WB TOML validation). Missing packages use Homebrew, which must already be available for those installs. Availability depends on upstream packages for the architecture. AGC uses the corporate installation script. These versions describe the reference setup, not a compatibility guarantee for other builds.

| Component | Reference evidence |
|---|---|
| T3 Code Beta | 0.1.18, desktop settings, provider cache and Codex skill discovery |
| Codex | 0.180.0, shared parent and fresh independent reviewer |
| Claude Code | 2.1.358, dedicated WB provider |
| AGC | 2.5.4, Codex host in zone `kz` |
| WB proxy | 2.1.0, pinned script, Node 18+ |
| Antigravity and OpenCode with OpenRouter | Synthetic catalog fixtures only |

The installer uses `T3CODE_HOME` (default `~/.t3`), `userdata/settings.json` and `caches/<instance>.json`. It installs six links in the configured Codex home's `skills` directory and stores versioned releases and an ownership manifest under `~/Library/Application Support/agentic-loop/t3`. The desktop must have initialized settings. The T3 CLI is required for the evaluation runner. Keep the selected homes consistent across installation and execution.

## Running and resuming

For a new run, no company flag selects standard. Append `--company wb` explicitly to every new corporate invocation, including `from-plan PATH`, `review-only`, `pr-only` and `eval PATH`. Install order does not select a profile. Resume checks the saved provider, model, options and routing revision. Conflicting profiles and missing installations stop the run.

```text
$agentic-loop-t3 resume --company wb
```

The parent launches fresh children with a bounded brief and records T3 job IDs. Check pending jobs against T3 before retrying. After a 429, honor Retry-After and the retry cap. Only the parent accepts verified changes and updates the plan. A red or stale gate blocks reviews, documentation and final completion. Re-run verification after repairs. Never edit `.llm/loop-state.json` manually. Publication requires separate permission.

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

Installed means the links and release are present. Authenticated means the provider reports a signed-in account. Routable means each exact target and option resolves. Verified requires a successful live test. Doctor prints JSON, checks release integrity and reports catalog versions and context policy. A missing sign-in can leave installed skills visible with a nonzero readiness result. Refresh the named provider and repeat. T3 confirms actual delegation capabilities in the parent thread.

Repeat the same installation command to upgrade. The installer stages a release and switches the `current` link. A failed publish rolls back the staged changes. To revert a published release, run the installer from the previous source version after finishing active jobs. Keep the matching route revision for resume. Changes to user settings or managed files can require manual reconciliation. Package installs, logins and Keychain changes persist independently of publishing.

Use `./install-t3.sh --uninstall --company wb` to remove owned WB settings and files, or `./install-t3.sh --uninstall` for standard. Shared skills remain while a profile is installed. Adopted providers, existing proxies, credentials, shared packages, project data and analytics remain. The standalone `install.sh` and `sync-from-local.sh` handle the Claude copy separately. Never import a generated T3 release through legacy sync.

For an explicit WB evaluation of a previously recorded test case, use the installed runtime.

```bash
L="$HOME/Library/Application Support/agentic-loop/t3/current"
python3 "$L/bin/eval.py" run --t3 --company wb --case CASE_ID
```

The runner registers a disposable T3 project and retains the checkout on timeout or when input is needed. Use `--keep` for inspection. Check the result with `python3 "$L/hooks/telemetry-report.py" summary --json` from the project. Unknown usage remains null. The T3 report excludes Claude child transcripts.

## Corporate acceptance

Use a disposable repository with an agreed verification command. Run the installer twice and smoke once. In a fresh thread confirm discovery, bootstrap, both plan reviews and a scoped implementation. Introduce a controlled failing case and verify the gate blocks reviews until repaired. Pause after step 4.5. Resume in fresh context, confirm accepted jobs are retained, invalidate the fingerprint with a temporary edit, then restore and run the gate. Verify the five internal reviews, smells, independent read-only review, critical checks, local documentation draft and human handoff. Keep publication disabled. See the [implementation record](plans/20261228-t3-macos.md).
