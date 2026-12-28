"""Local provider preflight and synthetic WB installation checks."""
from __future__ import annotations

import base64
import http.client
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from t3_routing import catalog, require, resolve, t3_home

GATEWAY = "https://aigateway.wb.ru/gateway"
WB_URL = "http://127.0.0.1:8787"
UPSTREAM = "https://llm.wb.ru/api"
SERVICE = "T3Code-WB-LLM"
ACCOUNT = "claude-wb"
PROXY_SHA = "00b26ea25b793208de0fd317796f643eb6b8988b9e384f3cdc33bdd350d3e5df"


def binary(name):
    path = shutil.which(name)
    if not path:
        for directory in (Path.home() / ".local/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin")):
            if os.access(directory / name, os.X_OK):
                return str(directory / name)
    require(path, "install " + name)
    return path


def output(args, timeout=15, **kwargs):
    proc = subprocess.run(args, capture_output=True, timeout=timeout, **kwargs)
    require(proc.returncode == 0, Path(args[0]).name + " failed")
    return proc.stdout.decode().strip()


def settings():
    path = t3_home() / "userdata/settings.json"
    require(path.is_file(), "open T3 Code once to initialize settings")
    doc = json.loads(path.read_text())
    require(isinstance(doc, dict) and isinstance(doc.get("providerInstances", {}), dict),
            "unsupported T3 settings")
    return doc


def codex_home():
    provider = settings().get("providerInstances", {}).get("codex", {})
    config = provider.get("config", {})
    env = {e["name"]: e.get("value") for e in provider.get("environment", [])}
    home = config.get("homePath") or env.get("CODEX_HOME") or os.getenv("CODEX_HOME") or "~/.codex"
    return Path(home).expanduser().resolve()


def check_gateway():
    try:
        import tomllib
    except ImportError:
        raise ValueError("WB preflight requires Python 3.11+ for TOML validation")
    instance = settings().get("providerInstances", {}).get("codex", {})
    require(instance.get("enabled", True) and instance.get("driver", "codex") == "codex",
            "enable the T3 Codex instance")
    config = instance.get("config", {})
    args = shlex.split(config.get("launchArgs", ""))
    while args:
        require(len(args) >= 2 and args[0] == "-c" and re.fullmatch(
            r"model_auto_compact_token_limit(?:=\d+|_scope=total)", args[1]),
            "check Codex launch overrides before WB use")
        args = args[2:]
    require(not config.get("shadowHomePath") and not any(
        e["name"] in ("OPENAI_BASE_URL", "CODEX_HOME", "CODEX_CONFIG") for e in instance.get("environment", [])),
        "resolve custom Codex environment before WB use")
    path = codex_home() / "config.toml"
    require(path.is_file(), "configure AGC for Codex with agc guardrail setup --zone kz --host codex")
    try:
        cfg = tomllib.loads(path.read_text())
        provider = cfg["model_providers"]["agc_guardrail"]
        headers = provider["http_headers"]
        part = headers["x-keycloak-token"].split(".")[1]
        expires = json.loads(base64.urlsafe_b64decode(part + "==="))["exp"]
    except (KeyError, IndexError, TypeError, ValueError):
        raise ValueError("check agc guardrail status and run agc guardrail setup --zone kz --host codex") from None
    require(cfg.get("model_provider") == "agc_guardrail" and not cfg.get("profile") and
            provider.get("base_url", "").rstrip("/") == GATEWAY + "/chatgpt/backend-api/codex" and
            provider.get("wire_api") == "responses" and headers.get("x-guardrails-zone") == "kz",
            "expected AGC Codex route in zone kz")
    require(isinstance(expires, (float, int)) and expires > time.time() + 30,
            "renew AGC with agc guardrail login and restart the provider session")
    data = json.loads(output([binary("agc"), "guardrail", "status", "--json"], 25))
    require(data.get("url") == GATEWAY and data.get("filter_reachable") and
            data.get("login", {}).get("logged_in") and data.get("refresh_job") == "installed" and
            any(a.get("agent") == "codex" for a in data.get("agents", [])),
            "AGC not ready: check agc guardrail status and renew with agc guardrail login")
    require(catalog("codex").get("auth", {}).get("endpoint", "").rstrip("/") == "https://aigateway.wb.ru",
            "refresh T3 Codex: gateway endpoint not confirmed")


def proxy_source():
    """Identify the process before sending credentials to a loopback listener."""
    import hashlib
    proc = subprocess.run(["/usr/sbin/lsof", "-nP", "-iTCP:8787", "-sTCP:LISTEN", "-Fpn"],
                          capture_output=True, timeout=5)
    if proc.returncode == 1 and not proc.stdout and not proc.stderr:
        return None
    lines = proc.stdout.decode().splitlines()
    require([x for x in lines if x.startswith("n")] == ["n127.0.0.1:8787"], "unexpected listener on port 8787")
    pid = next(x[1:] for x in lines if x.startswith("p"))
    cwd = output(["/usr/sbin/lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"]).splitlines()[-1][1:]
    cmd = output(["/bin/ps", "-p", pid, "-o", "command="])
    match = re.fullmatch(r"(?:.*/)?node (.*proxy\.mjs)", cmd)
    require(match, "unrecognized WB proxy command")
    source = Path(cwd) / match[1]
    require(hashlib.sha256(source.read_bytes()).hexdigest() == PROXY_SHA, "unrecognized WB proxy build")
    environment = output(["/bin/ps", "eww", "-p", pid, "-o", "command="])
    upstream = re.search(r"(?:^|\s)UPSTREAM_BASE_URL=(\S*)", environment)
    require(not upstream or upstream[1].rstrip("/") == UPSTREAM, "unexpected WB upstream")
    conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=3)
    try:
        conn.request("GET", "/healthz")
        response = conn.getresponse()
        require(response.status == 200 and json.loads(response.read(1024)).get("status") == "ok",
                "WB health check failed")
    finally:
        conn.close()
    return source


def keychain_present():
    return subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", ACCOUNT],
                          capture_output=True, timeout=10).returncode == 0


def check_transport():
    check_gateway()
    require(proxy_source(), 'start the approved WB proxy with node "$HOME/claude-wb-proxy/proxy.mjs" on loopback port 8787')


def check_wb(spec):
    check_transport()
    wb = settings().get("providerInstances", {}).get("wb", {})
    env = {item["name"]: item["value"] for item in wb.get("environment", [])}
    require(wb.get("driver") == "claudeAgent" and wb.get("enabled", True) and
            env.get("ANTHROPIC_BASE_URL") == WB_URL and catalog("wb")["auth"].get("endpoint") == WB_URL,
            "WB instance must use the local proxy")
    cfg = wb.get("config", {})
    args = shlex.split(cfg.get("launchArgs", ""))
    require(len(args) == 2 and args[0] == "--settings" and os.access(cfg.get("binaryPath", ""), os.X_OK),
            "check the dedicated WB launcher and --settings file")
    path = Path(args[1]).expanduser()
    require(path.is_file(), "missing scoped WB settings")
    prefs = json.loads(path.read_text())
    require(prefs.get("autoCompactEnabled") and not cfg.get("autoCompactWindow") and
            not env.get("CLAUDE_AUTOCOMPACT_PCT_OVERRIDE") and
            env.get("CLAUDE_CODE_MAX_OUTPUT_TOKENS") == "16000", "check WB compaction and output limits")
    for key in ("core", "support"):
        target = spec["targets"][key]
        model = prefs.get("modelSettings", {}).get(target["model"], {})
        require(model.get("autoCompactWindow") == target["window"] and
                model.get("effortLevel") == target["options"]["effort"],
                "check scoped WB effort and autoCompactWindow for " + key)
    require(keychain_present(), "missing WB Keychain entry")
    return wb


def preflight(spec):
    if spec["company"] == "wb":
        check_wb(spec)
    routes = {}
    for name in spec["targets"]:
        roles = [r for r, key in spec["roles"].items() if key == name]
        try:
            routes[name] = resolve(spec, name)
        except ValueError as exc:
            raise ValueError(", ".join(roles) + ": " + str(exc)) from None
    return routes


def context_policy(spec):
    parent = spec["targets"]["parent"]
    launch = settings().get("providerInstances", {}).get(parent["instance"], {}).get("config", {})
    flags = ["-c", "model_auto_compact_token_limit=" + str(parent["budget"]),
             "-c", "model_auto_compact_token_limit_scope=total"]
    return {"handoffTokens": {k: t["budget"] for k, t in spec["targets"].items()},
            "windows": {k: t["window"] for k, t in spec["targets"].items() if "window" in t},
            "parentLaunchOverrideMatches": shlex.split(launch.get("launchArgs", "")) == flags,
            "suggestedDedicatedLaunchArgs": " ".join(flags),
            "nativeTrigger": "provider controlled"}


def smoke(spec):
    """Use configured clients with no inherited project files, hooks or real tools."""
    require(spec["company"] == "wb", "use a T3 session for standard provider validation")
    wb = check_wb(spec)
    cfg = wb["config"]
    env = dict(os.environ, **{v["name"]: v["value"] for v in wb["environment"]})
    results = {}
    with tempfile.TemporaryDirectory() as cwd:
        for key in ("core", "support"):
            target = spec["targets"][key]
            args = [cfg["binaryPath"], *shlex.split(cfg["launchArgs"]), "--bare", "--no-session-persistence",
                    "--strict-mcp-config", "--tools", "", "--system-prompt", "Return the requested text.",
                    "--model", target["model"], "--effort", target["options"]["effort"],
                    "--output-format", "json", "-p", "Reply with only OK."]
            reply = json.loads(output(args, 60, env=env, cwd=cwd))
            require(not reply.get("is_error") and target["model"] in reply.get("modelUsage", {}) and
                    reply.get("result", "").strip().upper() == "OK", "unexpected response from " + key)
            require(proxy_source(), "WB proxy is unavailable")
            token = output(["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", ACCOUNT, "-w"])
            conn = http.client.HTTPConnection("127.0.0.1", 8787, timeout=40)
            try:
                body = {"model": target["model"], "max_tokens": 2048, "stream": True,
                        "output_config": target["options"],
                        "messages": [{"role": "user", "content": "Use the check tool with value OK."}],
                        "tools": [{"name": "check", "description": "Check a value",
                                   "input_schema": {"type": "object", "properties": {"value": {"type": "string"}},
                                                    "required": ["value"]}}]}
                conn.request("POST", "/v1/messages", json.dumps(body),
                             {"Authorization": "Bearer " + token, "Content-Type": "application/json",
                              "anthropic-version": "2023-06-01"})
                resp = conn.getresponse()
                data = resp.read(200000)
                require(resp.status == 200 and b"tool_use" in data and b"message_stop" in data and b"OK" in data,
                        "WB streaming tool check failed for " + key)
                results[key] = "text and tool call passed"
            finally:
                conn.close()
    return results
