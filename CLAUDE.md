# Claude Code in Agentic Loop

@AGENTS.md

The shared file above defines repository scope, safety, source locations,
verification commands and handoff. If imports are unavailable, read it once
before working. Apply the following Claude-specific instructions alongside it.

## Choose one path

Handle an ordinary local edit directly. For work with three or more steps,
use the available task tracker and keep the next check visible. Resolve
material design choices in plan mode before editing. Do not launch extra
reviewers or another workflow just because the task spans several files.

When the user requests Agentic Loop, follow the [native skill](claude/skills/agentic-loop/SKILL.md).
Use `/agentic-loop quick` for a bounded fix, `/agentic-loop full` for the
complete workflow and `/agentic-loop resume` for an existing run. If acting
as a child, execute only the supplied brief and return to the parent.

## Work within the role

- Use `Glob` and `Grep` for discovery, bounded `Read` for evidence and
  `Edit` or `Write` for changes. Reserve Bash for Git and executable checks.
  Avoid shell scans, full transcripts and repeated reads of completed tasks.
- In a loop the parent owns decisions and plan checkboxes. Delegate code
  changes through `Agent` with the exact `agentic-loop-*` subagent type.
  Follow the installed routing reference for the parent check and any
  dynamic override. A Claude Code host can run a corporate model. Verify
  the observed route when available and report unexpected substitutions.
- Give each child one task or review lens, the permitted files, constraints,
  relevant paths, acceptance checks and required return format. Keep the
  stable brief first and append only current evidence or retry hints.
  Parallel edits require a declared group of disjoint, independent tasks.
- Inspect targeted source lines and test evidence before accepting a child
  result. Keep raw logs with the worker. Treat a draft, an interrupted tool
  call or a missing test result as partial. Never infer completion from a
  confident summary. Do not special-case tests.
- Follow [context discipline](claude/skills/agentic-loop/references/context-discipline.md)
  and [stage reports](claude/skills/agentic-loop/references/stage-report.md).
  Run `start N` and `finish N --note "decision, evidence and next action"`
  through the installed state script. Show the compact report. Checkpoint
  before `/compact` and restore the active constraints on resume. After three
  identical action results or repeated cycles, change approach. At five,
  stop the attempt and return partial progress with the remaining blocker.

## Maintain the Claude integration

- `./install.sh` copies repository sources into the configured Claude home
  and merges telemetry hooks. On a corporate Mac use `./install.sh --company wb`.
  Test installer changes with a temporary `CLAUDE_HOME`. Verify existing hooks,
  repeated installation and removal without touching personal settings.
- `./sync-from-local.sh --dry-run` previews the reverse direction from an
  installed Claude copy. An actual sync can stage changes. Keep that operation
  separate from installation and never import generated T3 or Cursor copies.
- Check `tests/test_pipeline.py` for installer, routing, telemetry and HUD
  behavior and `tests/test_efficiency.py` for gate, retry and checkpoint cases.
  For a release, review the [maintainer procedure](README.md#publishing-a-new-version-maintainer-workflow).
  `./release.sh patch` creates a commit and tag even without a push.
- Keep durable shared decisions in the repository. For Claude-only facts that
  are hard to rediscover, update the existing project memory under
  `~/.claude/projects/<project-slug>/memory/`. Use one fact per file with
  `name`, `description` and `metadata.type` frontmatter, related links and one
  entry in `MEMORY.md`. Avoid copying project docs, session logs or Git history.
