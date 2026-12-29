# Agentic Loop

Claude Code, T3 Code and Cursor share two modes, six skills, twelve agent
briefs and the same verification rules.

| Mode | When to use it | Process |
|---|---|---|
| `quick` | One small fix or local change | Implementation → tests → parent verification |
| `full` (default) | Architecture, migrations, money, API changes or complex tasks | Complete workflow below |

Replace `full` with `quick` in the start command for your client. Keep the
same profile. For example, use `$agentic-loop-t3 quick Fix the empty list label`.
An executor receives one inline task. The parent runs the project's full
verification gate, inspects the change and test evidence, then reports the
result. Quick runs finish at 4.5 without a plan file, review rounds or local draft.
`resume` keeps the original mode.

```text
-1 Markup bootstrap -> 0 Index -> 1 Brainstorm -> 2 Plan Make -> 3 Plan Review
-> 4 Plan Exec -> 4.5 Verify gate -> 5 Agent Review -> 6 Code Smells
-> 7 External Review -> 8 Critical Review -> 9 Docs & Local Draft -> 10 Human Handoff
```

## Getting started

```bash
git clone https://github.com/superboyAmira/agentic-loop.git
cd agentic-loop
```

Choose one installer for your client and profile.

| Client | Profile | Install | Start a new run |
|---|---|---|---|
| Claude Code | Standard | `./claude/install.sh` | `/agentic-loop full` |
| Claude Code | WB | `./claude/install.sh --company wb` | `/agentic-loop full` |
| T3 Code on macOS | Standard | `./t3code/install.sh` | `$agentic-loop-t3 full` |
| T3 Code on macOS | WB | `./t3code/install.sh --company wb` | `$agentic-loop-t3 full` |
| Cursor | Standard | `./cursor/install.sh` | `/cursor-agentic-loop full` |

The original `./install.sh` and `./install-t3.sh` commands still forward to the
Claude Code and T3 Code installers respectively.

### T3 Code on macOS

The installer lists missing dependencies with install commands and verifies
the selected profile. On a corporate Mac, use WB for both installation and
upgrades. All six skills use the installed profile automatically. Wait for the
gateway and both worker checks to pass before starting a fresh thread.
Resume with `$agentic-loop-t3 resume`. The T3
installer keeps the standalone Claude Code installation intact.

Standard routing has offline test coverage only on the corporate Mac.
See the [T3 installation and recovery guide](t3code/README.md).

### Cursor

Install from the repository root, then reload the Cursor window. Existing
commands keep their `/cursor-agentic-loop` prefix. The installer renders the
current six skills and twelve custom agents from shared sources. See the
[Cursor guide](cursor/README.md) for migration and telemetry. Use this adapter
only where native Cursor inference is permitted. For WB use T3 Code with the
corporate profile.

### Claude Code

Use the install command from the table above. Two additional options control
telemetry and removal.

```bash
./install.sh --no-hooks      # skip telemetry wiring
./install.sh --uninstall     # remove everything
```

`install.sh` copies:

| From | To |
|------|----|
| `claude/skills/agentic-loop*` and shared references | `~/.claude/skills/` |
| `agents/agentic-loop-*.md` | `~/.claude/agents/` |
| `claude/hooks/` and shared reporting scripts | `~/.claude/agentic-loop/hooks/` |
| Shared runtime and `claude/bin/` | `~/.claude/agentic-loop/bin/` |

and merges 5 hook entries (`SessionStart`, `Stop`, `SubagentStop`, `PreCompact`,
`SessionEnd`) into `~/.claude/settings.json` (idempotent, existing hooks preserved,
timestamped backup written). Scripts need `python3` (3.8+) and `git`.

Restart Claude Code so it picks up the new skills.

Settings snippets for running the loop without permission prompts live in
[`claude/examples/`](claude/examples/) — merge them into `~/.claude/settings.json` manually;
`install.sh` only wires hooks, permissions are user-specific.

### Private WB Claude permissions

The encrypted `claude/wb-permissions.json.gpg` contains only `autoMode`,
`permissions.allow` and `permissions.deny`. Normal installs leave these local
settings alone. On a trusted WB machine, use GnuPG and the snapshot passphrase.
Use `AI_SYNC_PASSWORD_FILE` for a protected password file or GnuPG pinentry.
Keep the password outside the repository. Restore explicitly to replace these
three fields, including tool permissions. Other settings and hooks are preserved.

```bash
python3 claude/bin/wb-permissions.py restore
python3 claude/bin/wb-permissions.py check
```

Use `save` to replace the encrypted archive from this Mac after reviewing the
local policy. Only commit the encrypted file. Home-relative paths are remapped
when the receiving account has a different home directory.

## Claude Code commands

| Command | Does |
|---------|------|
| `/agentic-loop` | the whole loop, with user gates |
| `/agentic-loop quick` | one local fix, tests and parent verification |
| `/agentic-loop full` | same, explicit |
| `/agentic-loop from-plan` | skip -1..3, start at Plan Exec |
| `/agentic-loop review-only` | verify gate, then steps 5-8 |
| `/agentic-loop pr-only` | gate check, then Docs & Local Draft (human handoff) |
| `/agentic-loop resume` | continue from `.llm/loop-state.json` |
| `/agentic-loop eval <plan>` | non-interactive replay (used by the eval harness) |
| `/agentic-loop-brainstorm` | step 1 standalone |
| `/agentic-loop-plan-make` | step 2 standalone |
| `/agentic-loop-plan-exec` | steps 4-4.5 standalone |
| `/agentic-loop-review` | steps 5-8 standalone |
| `/agentic-loop-docs-pr` | step 9 standalone |

Claude Code delegates work through the `Agent` tool. T3 Code delegates through
its provider instances. Cursor runs custom Task agents. All three clients enforce the verification gate and
retry limits, save checkpoints and report progress after each step.

The loop ends at a verified local draft: step 9 writes `.llm/verify/pr-body.md`
and the parent hands the branch, title, body and verification results to a
human. No agent creates a PR/MR or pushes, even with consent; a local commit
needs explicit consent. See [local handoff and trust layers](#local-draft-and-trust-layers).

## Local draft and trust layers

- **What a run produces:** verified changes, the docs pass, `.llm/verify/pr-body.md`
  and a short handoff. Publication, pushing, opening a PR/MR and any release are
  human actions; maintainer scripts in [Publishing a new version](#publishing-a-new-version-maintainer-workflow)
  remain separate.
- **Preventive host controls:** native reviewers have only `Read`, `Grep` and
  `Glob`; Cursor installs reviewer agents with `readonly: true`; T3 returns
  explicit launch fields for review (`role: "review"`, `interactionMode: "plan"`,
  `approval-required`) and scoped implementation (`auto-accept-edits`).
  Only the user can select full access for a writer. T3 approval modes do
  not enforce filesystem isolation. Strict review needs a read-only host.
- **Post-run detection:** T3 records review inputs (tracked tree, untracked
  code, plan, verification config and manifest) at reservation and compares them when a review
  completes. Changed inputs mark the job `changed-inputs` and block acceptance
  until the parent discards it, reconciles with evidence and reruns the gate and
  review. Route mismatch takes precedence and is never masked. Failed, partial
  and cancelled jobs keep their outcomes and reconciliation records.
- **Advisory instructions:** briefs, phase text and skill instructions describe
  the boundaries but cannot grant access. Role boundaries are research is
  read-only, plan-only writing stays with planning and the parent, reviewers
  inspect only, implementers edit only their task `Files:` block and fixers only
  `ALLOWED_FILES` or confirmed findings; only the parent's gate run counts.
  Overlapping or conflicting writers run serially, or in an isolated worktree
  only when the base is reachable and the host supports it.

## What keeps the loop honest

### Deterministic verify gate (step 4.5, and after every fixer)

LLM reviewers are subjective and expensive; the compiler, linter and tests are objective and
cheap. `bin/verify-gate.py` runs the project's build / vet / lint / test commands from
`.llm/verify.json` (detected at Step 0, confirmed by you, committed), writes machine-readable
results to `.llm/verify/last.json`, and exits non-zero on red. Step 5 never starts on red;
neither does any later review phase or local draft handoff. A green run is bound to the client, run ID and verification rules. Edits during a check fail the run. A green run also goes stale as soon as code changes
(tree fingerprint), and only the orchestrator's gate run counts - a subagent saying "tests pass"
does not. Red -> fixer with the failing output -> re-run, at most 2 times, then it asks you.

### Caps and termination conditions

Step repetition and not knowing when to stop are the two most common multi-agent failure modes.
Every repeatable action has a cap in
[`limits.md`](skills/agentic-loop/references/limits.md) (task retries, gate repairs, review
iterations, plan-review rounds, replans), enforced by `loop-state.py bump`, which exits `3` when a
cap is exceeded. A review phase also stops early when the parent confirms no progress. Every
step has an explicit "done when"; reviews never loop back to plan-exec without asking you.

### Resumable state & HUD

`.llm/loop-state.json` (JSON, gitignored, managed via `bin/loop-state.py` and updated by `bin/verify-gate.py`) records the
session, plan, branch, current step, gates passed, counters and open findings. A session that
ends at step 6 can continue in the same client with `/agentic-loop resume` in
Claude Code or `$agentic-loop-t3 resume` in T3 Code. The saved profile must match the installed profile.

If you use `claude-hud` (requires optional `node`), pass `--extra-cmd "node ~/.claude/agentic-loop/bin/loop-hud.mjs"` to display compact pipeline progress (`✓`/`→`/`?`/`-`/`⚠`), step name, and open-findings badge (`!N`).

### Parent decisions and progress

The orchestrator chooses scope, adjudicates conflicting evidence, checks fixes and
approves each handoff. A green gate allows review. The parent still decides whether
the work meets the requirements. The five initial lenses remain independent.
Repeat reviews follow the impact of fixes. Code changes always retain testing.
Broad or uncertain changes get a full review. Smells, external review and final
critical checks remain separate.

Use the installed `loop-state.py` in the project root. `start N` marks a stage and
`finish N --note "decision, evidence and next action"` records the parent verdict,
progress, local metrics and `.llm/verify/checkpoint.json`. Pass a compact `--goal`
at initialization. Read the checkpoint after planning, after step 4.5 and on resume.
Use `index --base REF` to build `.llm/verify/change-index.json` from the real checkout
including untracked files. Related tests and interfaces are hints. Supply a confirmed
`--interface NAME` and repeat `--impact` for each affected area. The index contains
no reviewer conclusions. See [progress and review scope](skills/agentic-loop/references/limits.md).

Tool hooks in Claude and Cursor compare digests per step and worker. Repeated results
trigger feedback after three identical actions or cycles of up to five actions.
After five repeats a pre-tool hook rejects the next repetition. Workers with an
agent ID stop getting tools at 200 calls. The parent can still record and resolve
the block. Progress checks at 30 calls without edits and 100 total let the parent
reassess evidence. Hooks require native event fields and enabled hook support.
For providers without these events the rules travel in the brief and the parent
checks observed counts and partial results. No separate daemon is required.

### Context discipline

Every plan task runs in a fresh subagent that gets only the plan, its own task section, the
plan's Constraints and the matching manifest entries. Subagents return short summaries, raw
material stays in files, and the Stage report shows the parent's prompt size so you know when to
`/compact` or resume in a fresh session.

### Review yield telemetry

Every reviewer invocation records findings produced and fixes the parent confirmed
(`telemetry-report.py findings`), into a user-wide log. After 15-20 loops,
`telemetry-report.py yield` shows which review pass earns its cost and which produces 2 accepted
findings out of 40. Canonical accepted IDs allow deduplication within a reviewer.

Use `telemetry-report.py analytics --json` for per-run efficiency data. Activity is
estimated from observed intervals capped at 120 seconds, excluding explicit user
pauses. Scoped token averages divide reported loop usage by distinct task numbers
passed to full successful verification with `--tasks`. A repair recorded with
`--repair` compares newly failing checks with the prior run under the same rules.
Investigate the cause before attributing a regression to a repair. Missing usage stays unknown.
Anonymized analytics exclude raw commands, tool responses and decision text.

### Eval loop

`bin/eval.py` replays recorded real tasks (`record` after a loop, `run` in a throwaway git
worktree at the original base commit, `report` / `compare` across labels) and measures verify
gate pass rate, hidden acceptance checks, completion and review yield. Every attempt counts
toward end-to-end and first-pass success rates. Reports show time and cost per success,
partial token counts and missing observations by field. See [`evals/README.md`](evals/README.md).

## Design decision: bounded parallel execution

Plan tasks run **one batch at a time**, and there is no "team of implementer agents". Coding
tasks share files and the build, so parallel implementers mostly produce conflicts and duplicated
work at several times the token cost; Anthropic's own multi-agent write-up notes that most coding
tasks have far fewer truly parallelizable parts than research. So parallelism is opt-in and
bounded: a plan may mark 2-3 tasks with the same `Parallel group:` line only when their `Files:`
blocks are pairwise-disjoint and no task needs another's output. Those fan out as one message of
implementers behind **one** gate per group; everything else runs alone, in plan order. Group
members do not write the plan or progress file - the orchestrator marks their checkboxes once
the group gate is green - so two agents never race the same file.

Step 3 uses the same rule for a read-only split: two `agentic-loop-plan-review` agents, one
looking for gaps (`LENS: completeness`), one for excess (`LENS: scope`), in one message with a
merged verdict. Step 5 keeps its five independent review dimensions. Subagents exist here for
**context isolation** (a fresh, small context per task), not for role-play.

## Model routing

Skills, agent prompts and this README refer to **roles** - `planner`, `plan-reviewer`,
`executor`, `reviewer`, `external-reviewer`, `cheap`. The only files that map roles to models are
[`model-routing.md`](skills/agentic-loop/references/model-routing.md) (standard) and
[`model-routing.wb.md`](skills/agentic-loop/references/model-routing.wb.md) (WB).

- Claude Code uses the role map to generate agent frontmatter with
  `python3 bin/check-models.py --fix`. The WB session hook selects the route at
  session start based on Moscow time and the day of the week.
- T3 Code reads the **T3 routing** section of the selected map, checks provider
  capabilities and pins the chosen routes through resume. Its WB routes are
  independent of the time of day.
- Cursor uses the **Cursor routing** section of the standard map for its picker
  and Task agents. Missing models block dispatch.

| Agent | Role | Job |
|-------|------|-----|
| `agentic-loop-bootstrap` | `cheap` | step -1 - isolated repo scan, `.llm/manifest.json`, `.llm/verify.json`, `.gitignore` |
| `agentic-loop-plan-review` | `plan-reviewer` | step 3 - plan quality gate, one lens each (`completeness` / `scope`), two run in parallel |
| `agentic-loop-implementer` | `executor` | step 4 - implements one plan task in a fresh context (1-3 in parallel inside a `Parallel group`) |
| `agentic-loop-quality` | `reviewer` | review - best practices |
| `agentic-loop-implementation` | `reviewer` | review - conformance to plan |
| `agentic-loop-testing` | `reviewer` | review - coverage / edge cases |
| `agentic-loop-documentation` | `reviewer` | review - comments / docstrings |
| `agentic-loop-simplification` | `reviewer` | review - redundancy / YAGNI |
| `agentic-loop-smells` | `reviewer` | step 6 - project conventions / code smells |
| `agentic-loop-fixer` | `executor` | applies confirmed findings, repairs a red gate |
| `agentic-loop-external-review` | `external-reviewer` | step 7 - adversarial fresh-context pass |
| `agentic-loop-docs` | `cheap` | step 9 - isolated docs pass, manifest update & local `.llm/verify/pr-body.md` draft |

## Telemetry

T3 Code records delegated jobs and reported token counts. See the
[T3 reporting instructions](t3code/README.md#diagnostics-upgrades-and-recovery).

### Claude Code telemetry

```bash
T=~/.claude/agentic-loop/hooks/telemetry-report.py
python3 $T status
python3 $T mark   "Step 4 · Plan Exec"
python3 $T report --step 4 --name "Plan Exec"
python3 $T summary            # per-step wall, parent + subagent tokens, findings, gate runs
python3 $T record-loop        # post-loop: write anonymized run metrics into skill analytics/
python3 $T analytics          # aggregated cross-project bottlenecks from skill analytics/
python3 $T yield              # review acceptance rate per reviewer, across all projects
```

The `SessionStart` hook records the live transcript path in
`<project>/.llm/telemetry/session.json`, and session hooks record the transcript path, so a loop
resumed across several sessions is still summed completely. The reporter collapses the
transcript's per-content-block rows by message id (summing rows over-counts tokens 2-3x), adds
subagent usage from `<session>/subagents/agent-*.jsonl`, and reports the parent's last prompt
size as `context`.

Ledger location: `<project>/.llm/telemetry/` when `.llm/` exists, else
`~/.claude/agentic-loop/telemetry/<project>-<hash>/`, overridable with
`$CLAUDE_LOOP_TELEMETRY_DIR`. Never committed (`.gitignore` + a self-ignoring
`.gitignore` in the dir).

After every loop (`loop-state.py done` / `block` or explicit `telemetry-report.py record-loop`),
a strictly anonymized record (zero project names, paths, branches, plan text, or code) is upserted
into `~/.claude/skills/agentic-loop/analytics/{loops.jsonl,summary.md}` (and mirrored into
`skills/agentic-loop/analytics/` of the local clone), so the skill itself can be analyzed and
optimized without opening any working project repositories (see
[`skills/agentic-loop/analytics/README.md`](skills/agentic-loop/analytics/README.md)).

## Project files the loop maintains

| Path | Committed | What |
|------|-----------|------|
| `.llm/manifest.json` | yes | navigation index |
| `.llm/verify.json` | yes | verify gate commands |
| `.llm/loop-state.json` | no | checkpoint for resume |
| `.llm/verify/` | no | gate results + logs |
| `.llm/telemetry/` | no | hook ledger |
| `docs/agentic/<session>/` | project's choice | brainstorm, planning, progress, telemetry |
| `docs/plans/` | yes | executable plans |

## Publishing a new version (maintainer workflow)

```bash
# 1. You edited an installed skill/agent/script directly in ~/.claude while testing it.
#    Pull those edits back into the repo (stages them, shows a diff, doesn't push):
./sync-from-local.sh
./sync-from-local.sh --commit "tune plan-exec retry wording"
./sync-from-local.sh --commit "..." --push

# 2. Changed a model? Edit the Role map in model-routing.md, then:
python3 bin/check-models.py --fix

# 3. Cut a release: bump VERSION, prepend a CHANGELOG entry, commit + tag.
./release.sh patch            # 1.1.0 -> 1.1.1
./release.sh minor --push     # 1.1.1 -> 1.2.0, and push commit + tag
./release.sh 2.0.0            # set an explicit version
```

`sync-from-local.sh` never pushes unless you pass `--push`. `release.sh` never pushes
unless you pass `--push`, and refuses to release with model-routing drift. Neither force-pushes.

Only the standalone Claude Code installation supports reverse sync. Edit shared sources and reinstall for Cursor and T3 Code.

## Layout

```text
agentic-loop/
├── claude/      Native skills, installer, reverse sync, HUD, hooks and settings examples
├── t3code/      macOS installer, provider checks, dispatch, job reports and guide
├── cursor/      Installer, Task dispatch instructions, hook collector and reports
├── agents/      Twelve shared agent briefs
├── skills/      Shared routing, limits, session docs, plan template and analytics
├── templates/   Common phase instructions for generated T3 and Cursor skills
├── bin/         State, verification, model checks, skill rendering and evaluation
├── hooks/       Shared ledger, reporting commands and analytics
├── tests/       Offline regression suites for all three clients
└── release.sh   Version, changelog and tags
```

## Credit

Agentic Loop was inspired by [umputun/cc-thingz](https://github.com/umputun/cc-thingz).
