# Stage reports

Use `python3 ~/.claude/agentic-loop/bin/loop-state.py start N` once per stage.
The parent evaluates scope, disputed findings, repairs, remaining risk and user
decisions. Run `finish N --note "decision, evidence and next action"` after approval.
Use `--goal` if the requirements changed. Show the compact line and material risks.
Progress, telemetry and the checkpoint are written automatically. No separate mark
or pasted report is required. Preserve a checkpoint before compaction.

Use `python3 ~/.claude/agentic-loop/hooks/telemetry-report.py` for optional detailed
`report`, `summary` or `analytics --json` and for the required per-reviewer
`findings` records. Record accepted and rejected counts, severe accepted count and
canonical accepted IDs after the parent verifies each outcome. Omit IDs on zero.
Do not infer missing token counts. `done` and `block` record analytics automatically.
