# Agentic Loop for Cursor

From the repository root, run `./cursor/install.sh` with Bash and Python 3.8+
available. Reload the Cursor window. Use `/cursor-agentic-loop quick` for one
local fix with tests and parent verification, `/cursor-agentic-loop full` for the complete workflow
and `/cursor-agentic-loop resume` to resume. The six original command names
remain available. The same entry accepts `from-plan PATH`, `review-only`,
`pr-only` and `eval PATH`.

This client uses the standard Cursor model picker and native Task agents.
Check the [Cursor role map](../skills/agentic-loop/references/model-routing.md#cursor-routing)
against your account. The IDs came from the prior Cursor installation. The
installer does not query providers, authenticate, or supply an AI Gateway
connection. On a corporate Mac requiring the gateway, use
[the WB profile in T3 Code](../t3code/README.md) for live work.

## Updating an existing installation

The installer renders six skills from [shared phases](../templates/phases.md)
and twelve custom agents from [shared briefs](../agents/). It checks for local
differences before writing. Upgrades compare generated files against a local ownership manifest. Unmodified managed copies update automatically. Back up edited skills and agents first. Use
`./cursor/install.sh --force` to replace a legacy or locally modified pack after reviewing
those changes. Unrelated agents and hook commands are preserved.

- `--no-hooks` leaves the existing hook configuration untouched.
- `--uninstall` removes unchanged generated files and the pack's registrations.
  It leaves telemetry and analytics in place.
- `CURSOR_HOME` defaults to `~/.cursor`. `CURSOR_SKILLS_DIR` and
  `CURSOR_AGENTS_DIR` override the corresponding subdirectories. Use the same
  paths on updates and removal.

## Telemetry and verification

The hook collector records usage, tool outcomes, subagent activity, edited
paths and compaction events. It omits prompts, diffs and tool output. The
reporter counts a generation only once. Run from the workspace root.

```bash
L="${CURSOR_HOME:-$HOME/.cursor}/agentic-loop/runtime"
python3 "$L/hooks/telemetry-report.py" status
python3 "$L/hooks/telemetry-report.py" summary --json
python3 "$L/bin/loop-state.py" show
python3 "$L/bin/verify-gate.py" check
```

The ledger lives in `.llm/telemetry/cursor/` after initialization. Before
initialization the collector uses the user-level project directory under
`~/.cursor/agentic-loop/telemetry/`. Set `CURSOR_LOOP_TELEMETRY_DIR` to override
both locations. Old ledgers are left in place. Keep `.llm/telemetry/`,
`.llm/verify/` and `.llm/loop-state*.json` out of version control.

## Access controls and local handoff

The installer marks reviewer agents (`plan-reviewer`, `reviewer`,
`external-reviewer`) with `readonly: true` and keeps writers (`implementer`,
`fixer`, `docs`, `bootstrap`) `readonly: false`. That frontmatter is a
preventive host control; agent prompt text and tool names are advisory beyond
it. Plan-only and session-doc writing stay with the parent, implementers edit
only their task `Files:` block, fixers only `ALLOWED_FILES` or confirmed
findings, and only the parent's gate run counts as verified checks. Overlapping
writers run serially, or in an isolated worktree only when the base is reachable
and the host supports it. Cursor has no review input-change detector, so the
parent compares review inputs around a review (post-run detection) and discards
a review whose inputs changed; a route mismatch or failed, partial or cancelled
task keeps its outcome and reconciliation note in `progress.md`.

The loop ends at a verified local draft: step 9 and `pr-only` write
`.llm/verify/pr-body.md` and hand the branch, title, body and publication
commands to a human. No agent creates a PR/MR or pushes, even with consent; a
local commit needs explicit consent. Publication is a human action.
