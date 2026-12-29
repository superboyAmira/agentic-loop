"""Shared phase instructions and child briefs for generated skill packs."""
import re
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENTRIES = {
    "agentic-loop": "Run or resume a quick local fix or the full coding loop with verified delegation.",
    "agentic-loop-brainstorm": "Explore requirements and design a change in the parent.",
    "agentic-loop-plan-make": "Write an implementation plan and delegate two independent plan reviews.",
    "agentic-loop-plan-exec": "Implement a plan with isolated tasks, scoped fixes and deterministic gates.",
    "agentic-loop-review": "Run a multi-phase review of the current changes behind a fresh verification gate.",
    "agentic-loop-docs-pr": "Delegate documentation, verify the result and prepare a local PR draft.",
}


def brief(source, gate, t3=False):
    body = source.split("\n---\n", 1)[1]
    body = re.sub(r"(?m)^(- )?Tool discipline:.*$", "Use native inspection and execution tools within scope.", body)
    body = body.replace("`Read`/`Grep`", "native inspection tools")
    body = body.replace("via `Bash`", "in the shell")
    body = body.replace("`Bash`", "the shell").replace("~/.claude/agentic-loop/bin/verify-gate.py", gate)
    if t3:
        if "Inspection only." in body:
            body = body.replace(" Do not run shell commands.", "")
            body = body.replace("Use `Read`, `Grep` and `Glob` only. Do not run shell commands or edit files",
                                "Use native read/search tools. If unavailable, use only host-permitted "
                                "single-file reads via `exec_command` with `cat -- PATH` and a safely "
                                "quoted project file path. No shell operators, redirects, substitutions, "
                                "tests, edits or elevation. Return partial if inspection is unavailable")
        body = body.replace("`.llm/loop-state.*.json`", "`.llm/loop-state.*.json`, `.llm/t3.lock`")
    if "git diff" in body:
        body = ("For an unborn branch inspect the index and untracked files directly. "
                "Exclude runtime state, telemetry and scratch files.\n" + body)
    return "Use only the shared project. No further delegation, commits or publishing.\n" + body


def render(out_dir, host, slug, state_command, resume, profile_note):
    text = (ROOT / "templates/phases.md").read_text()
    sections = re.split(r"^## (agentic-loop[\w-]*)\n", text, flags=re.M)
    phases = dict(zip(sections[1::2], sections[2::2]))
    if phases.keys() != ENTRIES.keys():
        raise ValueError("incomplete skill phases")
    reference = ROOT / "skills/agentic-loop/references"
    for name, description in ENTRIES.items():
        entry = slug + name[len("agentic-loop"):]
        out = out_dir / entry
        refs = out / "references"
        refs.mkdir(parents=True)
        shutil.copyfile(ROOT / host / "templates/dispatch.md", refs / "dispatch.md")
        if name == "agentic-loop":
            shutil.copyfile(reference / "quick.md", refs / "quick.md")
        for file in ("limits.md", "session-docs.md"):
            content = (reference / file).read_text()
            content = content.replace("~/.claude/agentic-loop/bin/loop-state.py", state_command)
            content = content.replace("/agentic-loop resume", resume)
            content = content.replace("recommend `/compact` or fresh session", "recommend a fresh session")
            content = content.replace("and PR created, or user stops", "and local draft ready, or user stops")
            (refs / file).write_text(content)
        if name == "agentic-loop-plan-make":
            plan = (ROOT / "skills" / name / "references/plan-template.md").read_text()
            if host == "t3code":
                plan = re.sub(r"(?m)^- `Parallel group:.*$",
                              "- Declare dependencies for each task. Use exact, repository-relative files. "
                              "Use `Serial` for shared state. The dispatcher selects up to three independent "
                              "neighbors. Explicit groups remain optional boundaries.", plan)
                plan = re.sub(r"(?m)^Parallel group:.*$", "Depends on: none", plan)
                plan = plan.replace("a `Parallel group` of", "an automatic batch of")
                plan = plan.replace("## Implementation Steps", "## Implementation Steps\n"
                                    "Replace `Depends on: none` with prerequisite IDs such as "
                                    "`Depends on: 1, 2` where needed.")
            (refs / "plan-template.md").write_text(plan)
        client = {"t3code": "T3 Code", "cursor": "Cursor"}[host]
        header = (f"---\nname: {entry}\ndescription: {client} workflow. {description}\n---\n\n"
                  "Read [the execution contract](references/dispatch.md) before proceeding. "
                  "Follow [loop limits](references/limits.md). Inherit an active run's profile. "
                  "For standalone use, initialize once with the requested entry and installed profile.\n")
        if host == "t3code":
            header += ("\n**Required chat telemetry.** After every numbered step, including 4.5, "
                       "run `finish N --note` with your verdict. Immediately send the stage summary "
                       "and next action in a visible assistant message before advancing or waiting. "
                       "Include the stage recap in the final answer. Tool output alone is insufficient.\n")
        body = phases[name].replace("{{entry}}", slug).replace("{{profile}}", profile_note)
        batch = ("Use one task unless 2–3 contiguous siblings share an explicit Parallel group, "
                 "have disjoint Files and no dependencies or deferred failures.")
        if host == "t3code":
            batch = ('Run `python3 "$S" t3-batch` once for automatic allocation. It reserves the jobs. '
                     "Use each returned task number, job, target, brief and launch settings directly. "
                     "Do not reserve those jobs again. Launch the independent siblings asynchronously "
                     "before collecting results. Stop on conflicts or missing scope. Use t3-dispatch for retries.")
        (out / "SKILL.md").write_text(header + body.replace("{{batch}}", batch))
