"""Check macOS prerequisites and set up only the selected T3 providers."""
from __future__ import annotations

import getpass
import json
import re
import shlex
import subprocess
import sys
from pathlib import Path

from t3_providers import ACCOUNT, SERVICE, WB_URL, binary, keychain_present, output
from t3_routing import require, runtime_home, t3_home

LABEL = "local.agentic-loop.wb-proxy"
AGC_INSTALL = "https://gitlab.wildberries.ru/security-public/devsecops/agent-connect/-/raw/main/scripts/install.sh"


def desktop_app():
    for directory in (Path("/Applications"), Path.home() / "Applications"):
        for name in ("T3 Code (Beta).app", "T3 Code.app"):
            if (directory / name).is_dir():
                return directory / name
    return None


def dependencies(company):
    """Return actionable instructions. Never install software or start a login."""
    missing = {}
    programs = {"git": "git", "t3": "--cask t3-code-cli", "codex": "--cask codex"}
    if company == "wb":
        programs.update(claude="--cask claude-code", node="node")
        if sys.version_info < (3, 11):
            missing["Python 3.11+"] = "brew install python (use the installed python3 on PATH)"
    else:
        programs.update(agy="--cask antigravity-cli", opencode="opencode")
    if not desktop_app():
        missing["T3 Code"] = "brew install --cask t3-code"
    for program, package in programs.items():
        try:
            path = binary(program)
        except ValueError:
            missing[program] = "brew install " + package
            continue
        if program == "node":
            version = output([path, "--version"]).lstrip("v").split(".")[0]
            if not version.isdigit() or int(version) < 18:
                missing["Node 18+"] = "brew upgrade node"
    if company == "wb":
        try:
            binary("agc")
        except ValueError:
            missing["agc"] = "curl -fsSL " + AGC_INSTALL + " | bash"
    return missing


def ensure_token():
    if keychain_present():
        return
    require(sys.stdin.isatty(), "create the T3Code-WB-LLM Keychain entry interactively and retry")
    token = getpass.getpass("WB base token (stored in macOS Keychain): ").strip()
    require(re.fullmatch(r"[!-~]+", token), "empty or invalid WB token")
    command = "add-generic-password -s %s -a %s -X %s\n" % (SERVICE, ACCOUNT, token.encode().hex())
    subprocess.run(["/usr/bin/security", "-i"], input=command.encode(), capture_output=True, check=True)
    require(keychain_present(), "could not create Keychain item")


def wb_instance(spec, launcher, preferences):
    core, support = (spec["targets"][k] for k in ("core", "support"))
    env = {
        "ANTHROPIC_BASE_URL": WB_URL, "ANTHROPIC_MODEL": core["model"],
        "ANTHROPIC_DEFAULT_FABLE_MODEL": spec["manual"][0],
        "ANTHROPIC_DEFAULT_OPUS_MODEL": core["model"],
        "ANTHROPIC_DEFAULT_SONNET_MODEL": support["model"],
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": support["model"],
        "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY": "0",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": "16000",
    }
    models = []
    for target in (core, support):
        effort = target["options"]["effort"]
        levels = ("low", "high") if target == core else ("low", "medium")
        options = [{"id": v, "label": v.capitalize(), "isDefault": v == effort} for v in levels]
        descriptor = dict(id="effort", label="Reasoning", type="select", options=options, currentValue=effort)
        models.append(dict(slug=target["model"], name=target["model"],
                           capabilities={"optionDescriptors": [descriptor]}))
    return dict(driver="claudeAgent", enabled=True, displayName="WB",
                environment=[dict(name=k, value=v, sensitive=False) for k, v in env.items()],
                config=dict(binaryPath=str(launcher), launchArgs="--settings " + shlex.quote(str(preferences)),
                            customModels=models + spec["manual"]))


def configure(spec, tx):
    doc = tx.doc
    providers = doc.setdefault("providerInstances", {})
    if spec["company"] == "wb":
        ensure_token()
        existing = providers.get("wb")
        if existing:
            env = {e["name"]: e.get("value") for e in existing.get("environment", [])}
            require(existing.get("driver") == "claudeAgent" and env.get("ANTHROPIC_BASE_URL") == WB_URL,
                    "wb provider ID already in use")
            return
        folder = runtime_home() / "wb"
        launcher = folder / "claude-wb"
        config = folder / "settings.json"
        prefs = {t["model"]: {"effortLevel": t["options"]["effort"], "autoCompactWindow": t["window"]}
                 for t in spec["targets"].values() if "window" in t}
        tx.file(config, json.dumps({"autoCompactEnabled": True, "modelSettings": prefs}).encode())
        script = """#!/bin/sh
set -eu
unset ANTHROPIC_API_KEY CLAUDE_CODE_OAUTH_TOKEN CLAUDE_CODE_USE_BEDROCK CLAUDE_CODE_USE_VERTEX CLAUDE_CODE_USE_FOUNDRY
export ANTHROPIC_BASE_URL=%s CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
ANTHROPIC_AUTH_TOKEN="$(/usr/bin/security find-generic-password -s %s -a %s -w)" || exit 1
[ -n "$ANTHROPIC_AUTH_TOKEN" ] || exit 1
export ANTHROPIC_AUTH_TOKEN
exec %s "$@"
""" % (WB_URL, SERVICE, ACCOUNT, shlex.quote(binary("claude")))
        tx.file(launcher, script.encode(), mode=0o700)
        tx.patch("providerInstances", "wb", wb_instance(spec, launcher, config))
        order = [spec["targets"][k]["model"] for k in ("core", "support")] + spec["manual"]
        cache = t3_home() / "caches/claudeAgent.json"
        hidden = [m["slug"] for m in json.loads(cache.read_text())["models"]
                  if m["slug"] not in order] if cache.exists() else []
        if "wb" not in (doc.get("providerModelPreferences") or {}):
            tx.patch("providerModelPreferences", "wb", dict(modelOrder=order, hiddenModels=hidden))
    else:
        for driver in ("antigravity", "opencode"):
            if driver not in providers:
                tx.patch("providerInstances", driver, {"driver": driver, "enabled": True})
            else:
                require(providers[driver].get("driver") == driver and providers[driver].get("enabled", True),
                        "enable the existing " + driver + " provider in T3")
