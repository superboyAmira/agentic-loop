# Model routing — WB profile (`./install.sh --company wb`)

Installed as `~/.claude/skills/agentic-loop/references/model-routing.md` when `--company wb` is used.

## Role map

```text
# role              = model                        effort   # context (in/out)
planner             = msk(coder-medium, coder)     high     # 512k/24k peak | 512k/16k offpeak · parent steps 0-2
plan-reviewer       = msk(coder-medium, coder)     high     # 512k/24k peak | 512k/16k offpeak · step 3
external-reviewer   = msk(coder-medium, coder)     high     # 512k/24k peak | 512k/16k offpeak · step 7
reviewer            = coder-medium                 high     # 512k/24k · steps 5, 6, 8
executor            = coder-mini                   medium   # 256k/16k · step 4 implementer + fixer
cheap               = coder-mini                   low      # 256k/16k · step -1 bootstrap + step 9 docs
```

`msk(peak, offpeak)` resolves by `Europe/Moscow` (`UTC+3`):
- **Peak (`coder-medium`):** Mon–Fri `10:00–19:00` MSK.
- **Off-peak (`coder`):** `19:00–10:00` MSK and Sat–Sun (4x RPM, `coder` open on base token).
- Override: `CLAUDE_LOOP_WB_WINDOW=offpeak|peak|auto` (default `auto`).

## Alias map

Matches `ANTHROPIC_DEFAULT_{FABLE,OPUS,SONNET}_MODEL` for live mid-session `Agent(model=...)` overrides:

```text
coder        = fable
coder-medium = opus
coder-mini   = sonnet
```

## Agent map

```text
agentic-loop-bootstrap        -> cheap
agentic-loop-plan-review      -> plan-reviewer
agentic-loop-implementer      -> executor
agentic-loop-quality          -> reviewer
agentic-loop-implementation   -> reviewer
agentic-loop-testing          -> reviewer
agentic-loop-documentation    -> reviewer
agentic-loop-simplification   -> reviewer
agentic-loop-smells           -> reviewer
agentic-loop-fixer            -> executor
agentic-loop-external-review  -> external-reviewer
agentic-loop-docs             -> cheap
```

## Runtime rules

- **`SessionStart` hook** records the boot window per `session_id` in `~/.claude/agentic-loop/runtime-routing.json` (before rewriting) and refreshes `model:` in `~/.claude/agents/*.md` for the current MSK window so parallel sessions never clobber each other.
- **Before Step 0, Step 3, and Step 7**, run `python3 ~/.claude/agentic-loop/bin/check-models.py --resolve --sync` (auto-detects `~/.claude` root and active `session_id`):
  - Step 0 (when steps 0–2 run): parent must match `parent_allowed_models` (`/model coder` off-peak, `/model coder-medium` peak).
  - Steps 3 & 7: omit `model` on `Agent` calls when `pass_model_override` is `null`; pass `model: <pass_model_override>` (`fable` or `opus`) if the session crossed `10:00`/`19:00` MSK without restart.
- **Output policy:** the service allows 24k for the peak planner and 16k for the other two models. Use a conservative 16k client cap — prefer targeted `Edit` over large full-file `Write` calls.

## T3 routing

This block is read only by the T3 installer and dispatcher. Reuse the Agent map above.
The T3 profile stays fixed across Moscow windows. The proxy omits high for the core worker. Explicit medium fails on that endpoint. The manual time-limited alias is never scheduled.

```json
{
  "roles": {
    "planner": "parent",
    "plan-reviewer": "core",
    "executor": "core",
    "reviewer": "core",
    "external-reviewer": "parent",
    "cheap": "support"
  },
  "targets": {
    "parent": {
      "driver": "codex",
      "instance": "codex",
      "model": "gpt-6.3-astra",
      "options": {
        "reasoningEffort": "high",
        "serviceTier": "default"
      },
      "budget": 180000
    },
    "core": {
      "driver": "claudeAgent",
      "instance": "wb",
      "model": "coder-medium",
      "options": {
        "effort": "high"
      },
      "budget": 128000,
      "window": 161000,
      "effective": "server_default"
    },
    "support": {
      "driver": "claudeAgent",
      "instance": "wb",
      "model": "coder-mini",
      "options": {
        "effort": "low"
      },
      "budget": 80000,
      "window": 113000
    }
  },
  "manual": [
    "coder",
    "llm-medium",
    "llm-small",
    "Muse-Glimmer-1.5-30B",
    "BerryLM-OS"
  ]
}
```
