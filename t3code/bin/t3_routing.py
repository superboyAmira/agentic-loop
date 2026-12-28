"""Compile the T3 section and bind exact model/option IDs to a T3 catalog."""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if not (ROOT / ".t3-release").is_file():
    ROOT = ROOT.parent
ROLES = {"planner", "plan-reviewer", "executor", "reviewer", "external-reviewer", "cheap"}


def t3_home():
    return Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3").expanduser().resolve()


def runtime_home():
    return Path.home() / "Library/Application Support/agentic-loop/t3"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def selected_profile():
    marker = runtime_home() / "current/.t3-release"
    require(marker.is_file() and not marker.is_symlink(), "install Agentic Loop for T3 first")
    data = json.loads(marker.read_text())
    selected = data.get("selectedProfile")
    require(selected in ("wb", "default") and selected in data["profiles"],
            "no active T3 profile, rerun the installer for the intended profile")
    return selected


def block(text, title):
    match = re.search(r"^## " + re.escape(title) + r"\s+.*?^```[^\n]*\n(.*?)^```", text, re.M | re.S)
    require(match, "missing " + title)
    return match[1]


def profile(company, root=ROOT):
    require(company in ("default", "wb"), "unknown T3 profile")
    filename = "model-routing.wb.md" if company == "wb" else "model-routing.md"
    text = (root / "skills/agentic-loop/references" / filename).read_text()
    spec = json.loads(block(text, "T3 routing"))
    agents = re.findall(r"^(agentic-loop-[\w-]+)\s+->\s+([\w-]+)", block(text, "Agent map"), re.M)
    spec["agents"] = dict(agents)
    require(len(agents) == len(spec["agents"]) == 12, "expected twelve distinct agent briefs")
    require(set(spec["roles"]) == ROLES and set(spec["roles"].values()) == set(spec["targets"]),
            "incomplete role or target map")
    require(set(spec["agents"].values()) == ROLES - {"planner"}, "incomplete agent map")
    for role, key in spec["roles"].items():
        t = spec["targets"][key]
        driver = ("codex" if role in ("planner", "external-reviewer") else
                  "claudeAgent" if company == "wb" else
                  "antigravity" if role in ("plan-reviewer", "reviewer") else "opencode")
        require(t["driver"] == driver and re.fullmatch(r"[A-Za-z][\w-]*", t["instance"]),
                "invalid provider for " + role)
        require(t["model"] and t["options"] and t["budget"] > 0, "invalid target for " + role)
        if driver == "opencode":
            require(t["model"].startswith("openrouter/"), "OpenRouter model required")
        if driver == "claudeAgent":
            require(t["window"] - 33000 == t["budget"] and t["options"]["effort"] in ("low", "high"),
                    "invalid WB window or effort")
    require(spec["roles"]["planner"] == spec["roles"]["external-reviewer"], "parent/reviewer drift")
    spec["company"] = company
    spec["revision"] = hashlib.sha256(json.dumps(spec, sort_keys=True).encode()).hexdigest()[:16]
    return spec


def bind(target, catalog, resolved_options=None):
    """Accept a full T3 provider cache entry or a normalized capabilities entry."""
    instance = target["instance"]
    require(catalog.get("instanceId", catalog.get("providerInstanceId")) == instance and
            catalog.get("driver", catalog.get("driverKind")) == target["driver"], "provider mismatch: " + instance)
    if "status" in catalog:
        advisory = catalog.get("compatibilityAdvisory") or {}
        require(advisory.get("status") not in ("unsupported", "incompatible", "outdated"),
                "update the provider CLI for " + instance)
        require(catalog.get("enabled") and catalog["status"] == "ready" and
                catalog.get("auth", {}).get("status") == "authenticated", "authenticate " + instance)
    else:
        require(catalog.get("canRunChildTask") and catalog.get("canRunCrossProviderChildTask"),
                "delegation unavailable for " + instance)
    models = [m for m in catalog["models"] if m.get("slug", m.get("id")) == target["model"]]
    require(len(models) == 1, "missing or ambiguous model: " + target["model"])
    model = models[0]
    descriptors = model.get("options") or model.get("capabilities", {}).get("optionDescriptors", [])
    options = {}
    for key, value in target["options"].items():
        # Live T3 capabilities expose IDs and values only. The desktop cache
        # maps a provider-specific option ID to the semantic reasoning role.
        matches = [d for d in descriptors if d["id"] == key or
                   (key == "reasoning" and (d.get("role") == "reasoning" or
                                            d["id"] in (resolved_options or {})))]
        require(len(matches) == 1, "missing or ambiguous " + key + " for " + instance)
        descriptor = matches[0]
        values = descriptor.get("values") or [x["id"] for x in descriptor.get("options", [])]
        require(value in values, "unsupported " + key + " for " + instance)
        options[descriptor["id"]] = value
    return {"providerInstanceId": instance, "model": target["model"], "options": options}


def catalog(instance):
    path = t3_home() / "caches" / (instance + ".json")
    require(path.is_file(), "open T3 and refresh provider " + instance)
    return json.loads(path.read_text())


def resolve(spec, key, snapshot=None, resolved_options=None):
    target = spec["targets"][key]
    instance = target["instance"]
    if snapshot is None:
        return bind(target, catalog(instance))
    matches = [p for p in snapshot["providers"] if p["providerInstanceId"] == instance]
    require(len(matches) == 1, "missing or ambiguous provider " + instance)
    return bind(target, matches[0], resolved_options)
