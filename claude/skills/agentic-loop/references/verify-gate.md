# Verify gate (deterministic, blocking)

Reviews (5–8) and local draft handoff (9) never run on a red or stale tree. Only the orchestrator's `verify-gate.py` result counts.

## Commands

```bash
G=~/.claude/agentic-loop/bin/verify-gate.py
python3 $G init                 # detect commands -> .llm/verify.json (confirm with user)
python3 $G run --label 4.5      # full run -> compact JSON stdout + .llm/verify/last.json (exit 0 green, 1 red, 2 unconfigured)
python3 $G check --label 4.5    # exit 0 if last full run passed AND tree fingerprint is unchanged (records verify@4.5=pass)
python3 $G show                 # print active config
python3 $G manifest             # read-only check of .llm/manifest.json (exit 0 ok, 1 invalid)
```

## Manifest check (`manifest`)

`manifest` validates `.llm/manifest.json` without writing anything: no lock, no state, no cache, no `.llm/verify` files. It is read-only and safe to run in tests or on any checkout. Output is one JSON object: `ok`, `path`, `documents`, `entrypoints`, `errors[]` with `rule`, `reason` and the offending `section`/`index`/`id`/`field`/`path`.

- Both `documents` and `entrypoints` accept arrays of objects with string `id`, `path` and `title`. In `documents`, use a trailing slash for directories. In `entrypoints`, directories also work without a trailing slash. Optional `summary`, `tags` and `related` must keep their types. The root must be an object declaring at least one of the arrays. Ids are unique within a section.
- Every `path` must be a normalized relative path that exists, stays inside the project root after resolving symlinks (escapes are `escape`), and does not point into `.git`. Missing targets are `missing-path`.
- A missing, unreadable or non-JSON manifest fails with `missing-manifest`, `unreadable` or `invalid-json`.
- This check verifies presence and shape only. Git-trackability (`git check-ignore -v -- <path>` empty) remains the bootstrap and docs rule; the command never runs git or modifies the index.

Run it from unittest discovery in the test step so a broken index fails the gate, and run it separately on the live index.

In `.llm/verify.json`: `blocking: true` skips later steps when a build fails; `requires` + `optional: true` marks missing tools `skipped` instead of `fail`.

## Preflight (before any command runs)

Every run validates the **entire** configuration first, including `--only` partial runs and `check` of a prior result. A rejected configuration exits `2` with `"status": "invalid"` and one `errors[]` entry per offending step (`step`, `cmd`, `rule`, `reason`, `repair`): name the step, give the separate repair command, and never execute an earlier step, write `last.json`/`partial.json`, or stamp a gate. `check` reports `"ok": false` with `"reason": "verification configuration is invalid: …"` instead of a stale success; `show` prints the config with `status: invalid` and exits `2`.

Rejected (run separately as a repair, then keep a check-only variant in the gate):

- Formatting and lint writes: `gofmt -w`/`gofumpt`/`goimports -w`, `go fmt`, `shfmt -w`, `ruff --fix`/`ruff format` without `--check`, `black`/`isort` without `--check`/`--diff`, `eslint --fix`, `prettier --write`, `cargo fmt` without `--check`, `cargo fix`, `cargo clippy --fix`, `golangci-lint --fix`, `clang-tidy --fix`, `sed -i`, `perl -pi`, generic `--fix`/`--write`/`--in-place` flags.
- Generators and module/dependency edits: `go mod tidy`/`edit`/`vendor`, `go generate`, `go get`/`install`, `go work` edits, `cargo add`/`update`/`vendor`, `npm install`/`ci`/`add`/`publish`, `pnpm`/`yarn`/`bun` equivalents, `uv pip install`/`sync`, `pip install`, `python -m venv`, `python3 bin/check-models.py --fix`, `python3 bin/skill_pack.py`, `python3 bin/eval.py run`, `npx` package downloads, script names such as `npm run fix`/`format`, `make`/`just`/`task` targets such as `lint-fix`, `fmt`, `format`, `generate`/`gen`, `update`/`sync`, `autofix`.
- Other writes: `git add`/`commit`/`checkout`/`config` writes, `tsc` without `--noEmit`, `go build -o`, output redirection to real files (`>`/`>>`/`&>`), `tee`, `patch`, `cp`/`mv`/`rm`/`touch`, `gh …`.
- Shell structure: the same rules apply inside `&&`, `||`, `;`, pipes, `$(…)`, backticks, `for`/`if`/subshell and brace group bodies (`(…)`, `{ …; }`), `bash -c`, `sh -c`, `env`/`sudo`/`time`/`timeout`/`nohup`/`xargs`/`find -exec`/`watch` wrappers, and command substitutions assigned to a variable (`d=$(dirname "$m")`). `eval` and command names taken from variables are rejected because they cannot be validated. Benign `for …; do d=$(dirname "$m"); (cd "$d" && go test ./...); done` loops and `echo`/`grep` arguments that only mention mutating text are accepted.

Accepted: read-only checks such as `ruff check .`, `ruff format --check .`, `black --check .`, `prettier --check .`, `cargo fmt --check`, `cargo test`, `go vet/test/build ./...`, `go mod verify`, `python3 -m unittest`, `py_compile`, `node --check`, `git diff --check`, `git status/log/config --get`, `make`/`npm run` steps with read-only names, `--help`/`--version`, benign redirections (`2>&1`, `>/dev/null`, fd duplication) and the `for … bash -n` shell-syntax loop. Existing fingerprints, explicit failing steps and their `failed_hints` are unchanged.

Remaining trust boundary: arbitrary inline code (`python -c`, `node -e`, shell scripts or `make` recipes) cannot be classified statically; a changed tree fingerprint fails the run. Install or run generators and `--fix` commands only as separate repair steps, then run the gate. Preflight checks the complete `steps` list before filtering with `--only`, so a rejected `--only` run runs nothing and leaves prior results untouched.

## Where it runs

- **Step 0 (`--label 0`):** red baseline -> ask user: **Fix first** (top task in plan) / **Narrow `.llm/verify.json`** (with user consent + `[deviation]`) / **Stop**.
- **Step 4 (`--label 4`):** after each batch; red -> attribute via `failed_hints` in stdout -> `task_retries` (single culprit) or `verify_repairs --scope 4-batch-<B>` (unattributable group failure).
- **Step 4.5 (`--label 4.5`):** `check --label 4.5` first, else `run --label 4.5`; blocks Step 5.
- **Steps 5–8 (`--label 5`…`8`):** `run` after every fixer edit; blocks next iteration/phase.
- **Step 9 (`--label 9`):** `check --label 9` (else `run --label 9` + repair loop) before handing the local draft to a human. Only a human may push or create a PR/MR.

## Red -> repair loop

1. `loop-state.py bump verify_repairs --scope <label>` (`exit 3` -> escalate per [limits.md](limits.md)).
2. Spawn `agentic-loop-fixer` passing **only** failing step names (`G1: <step> (<reason>)`) + compact `failed_hints` from stdout, path `.llm/verify/last.json` (or `results` path), and `PLAN_FILE_PATH` — do **not** read/paste `.llm/verify/*.log` or 60-line tails in the parent.
3. Re-run `verify-gate.py run --label <label> --repair`; repeat until green or `LIMIT HIT`.

## Unconfigured (`exit 2`)

Ask the user for build/test commands and write `.llm/verify.json`. Docs-only repos with nothing to run: `loop-state.py gate verify@4.5 skipped --note "<user's words>"`.
