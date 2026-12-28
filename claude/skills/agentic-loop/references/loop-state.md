# Loop state and resume

`.llm/loop-state.json` is gitignored runtime state managed **exclusively** through `loop-state.py` (never edit by hand). `limits` are snapshotted at `init`.

## Commands

```bash
S=~/.claude/agentic-loop/bin/loop-state.py
python3 $S init --session <yyyymmdd-slug> --entry <quick|full|from-plan|…> [--force]
python3 $S set --plan docs/plans/<file>.md --branch <branch>
python3 $S show [--json]                                  # current position + next step
python3 $S start N
python3 $S finish N --note "decision and evidence"
python3 $S checkpoint
python3 $S index --base REF [--impact CATEGORY]
python3 $S step N skipped|blocked [--note TEXT]
python3 $S gate <name> pass|fail|skipped [--note TEXT]
python3 $S bump <counter> --scope <x>                     # exit 3 -> LIMIT HIT
python3 $S reset <counter> --scope <x> --reason "<user approval>"
python3 $S open add --step <N> --severity <S> "<summary>"
python3 $S open close [<id>] [--step <N>] [--reason TEXT]
python3 $S await "<question>"
python3 $S block "<reason>"                               # also records anonymized analytics
python3 $S done                                           # also records anonymized analytics
```

Task progress lives in plan `[x]` checkboxes; autonomous calls live in `docs/agentic/<session>/progress.md`.

## Resume procedure (`/agentic-loop resume`)

1. `python3 $S show` -> inspect session, plan, branch, next step, counters, `open_findings`, verify freshness.
2. If checked-out git branch differs from state `branch`, ask the user before proceeding.
3. Read `.llm/verify/checkpoint.json` if present and validate the run ID. Load only the relevant plan section, `docs/agentic/<session>/progress.md`, last Stage report in `telemetry.md`, `open_findings`.
4. If status is `blocked`, show `blocked_reason` and escalate ([limits.md](limits.md)); if `awaiting_user`, re-ask the pending question.
5. If next step is `5` or later, run `verify-gate.py check` — if stale or red, run `verify-gate.py run --label <step>` + repair loop first.
6. For a saved `quick` entry follow [quick mode](quick.md), including handoff after 4.5. Otherwise `loop-state.py start N` and continue at step `N`.
