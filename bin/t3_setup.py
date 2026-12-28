"""macOS provisioning. Shared dependencies are never uninstalled by this pack."""
from __future__ import annotations

import getpass
import hashlib
import json
import os
import platform
import plistlib
import re
import shlex
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from t3_providers import (ACCOUNT, PROXY_SHA, SERVICE, UPSTREAM, WB_URL, binary, keychain_present,
                          output, proxy_source, settings)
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
    result = {"t3": "t3-code-cli", "codex": "codex"}
    if company == "wb":
        result.update(claude="claude-code", node="node", agc="agc")
    else:
        result.update(agy="antigravity-cli", opencode="opencode")
    missing = [] if desktop_app() else ["t3-code"]
    for program, package in result.items():
        try:
            binary(program)
        except ValueError:
            missing.append(package)
    return missing


def provision(company, missing):
    require(platform.machine() in ("arm64", "x86_64"), "unsupported Mac architecture")
    if company == "wb":
        require(sys.version_info >= (3, 11), "install Python 3.11+ for WB gateway preflight")
    for package in missing:
        if package == "agc":
            with tempfile.TemporaryDirectory() as tmp:
                installer = Path(tmp) / "agc.sh"
                subprocess.run(["/usr/bin/curl", "--proto", "=https", "--proto-redir", "=https",
                                "-fsSL", AGC_INSTALL, "-o", str(installer)], check=True)
                subprocess.run(["/bin/bash", str(installer)], check=True)
        else:
            flags = [] if package in ("node", "opencode") else ["--cask"]
            subprocess.run([binary("brew"), "install", *flags, package], check=True)
    if company == "wb":
        version = output([binary("node"), "--version"])
        require(int(version.lstrip("v").split(".")[0]) >= 18, "WB requires Node 18+")
        status = subprocess.run([binary("agc"), "guardrail", "status", "--json"],
                                capture_output=True, timeout=30)
        if status.returncode and (Path.home() / ".config/agent-connect/guardrail-host.json").exists():
            raise ValueError("AGC status failed, restore gateway access and retry")
        data = json.loads(status.stdout) if not status.returncode else {}
        if not any(a.get("agent") == "codex" for a in data.get("agents", [])):
            subprocess.run([binary("agc"), "guardrail", "setup", "--zone", "kz", "--host", "codex"],
                           check=True)
        elif not data.get("login", {}).get("logged_in"):
            subprocess.run([binary("agc"), "guardrail", "login"], check=True)
    if not (t3_home() / "userdata/settings.json").exists():
        app = desktop_app()
        if app:
            subprocess.run(["/usr/bin/open", str(app)], check=True)
        raise ValueError("finish T3 first launch and sign-in, then repeat this command")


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


def proxy_agent(tx):
    if proxy_source():
        return
    location = os.environ.get("WB_PROXY_SOURCE", "~/claude-wb-proxy/proxy.mjs")
    if location.startswith("https://"):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "proxy.mjs"
            subprocess.run(["/usr/bin/curl", "--proto", "=https", "--proto-redir", "=https",
                            "-fsSL", location, "-o", str(source)], check=True)
            code = source.read_bytes()
    else:
        source = Path(location).expanduser()
        require(source.is_file(), "provide approved proxy.mjs via WB_PROXY_SOURCE (local path or HTTPS)")
        code = source.read_bytes()
    require(hashlib.sha256(code).hexdigest() == PROXY_SHA, "unsupported WB proxy build")
    directory = runtime_home() / "wb"
    proxy = directory / "proxy.mjs"
    tx.file(proxy, code)
    agent = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")
    managed = str(agent) in tx.owned["files"] and agent.is_file()
    plist = dict(Label=LABEL, ProgramArguments=[binary("node"), str(proxy)], RunAtLoad=True,
                 WorkingDirectory=str(directory), KeepAlive=True, ThrottleInterval=10,
                 EnvironmentVariables={"PROXY_HOST": "127.0.0.1", "PROXY_PORT": "8787",
                                       "UPSTREAM_BASE_URL": UPSTREAM, "QUIET": "1"})
    tx.file(agent, plistlib.dumps(plist))
    domain = "gui/" + str(os.getuid())
    if subprocess.run(["launchctl", "print", domain + "/" + LABEL], capture_output=True).returncode:
        subprocess.run(["launchctl", "bootstrap", domain, str(agent)], check=True)
        tx.undo.append(lambda: subprocess.run(["launchctl", "bootout", domain, str(agent)], capture_output=True))
    else:
        require(managed, "LaunchAgent label already in use")
        subprocess.run(["launchctl", "kickstart", domain + "/" + LABEL], check=True)
    for _ in range(30):
        time.sleep(0.2)
        if proxy_source():
            return
    raise ValueError("WB LaunchAgent did not become ready")


def configure(spec, tx):
    doc = settings()
    providers = doc.setdefault("providerInstances", {})
    if spec["company"] == "wb":
        proxy_agent(tx)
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
