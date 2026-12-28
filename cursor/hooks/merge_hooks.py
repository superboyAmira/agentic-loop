"""Merge Cursor hook entries while preserving unrelated commands and configuration."""


def merge(config, template, uninstall=False):
    config.setdefault("version", 1)
    hooks = config.setdefault("hooks", {})
    for event, entries in template["hooks"].items():
        # Retire only the exact commands shipped by the old installer.
        ours = {e["command"] for e in entries} | {"./hooks/telemetry-collect.sh " + event}
        kept = [e for e in hooks.get(event, []) if not isinstance(e, dict) or e.get("command") not in ours]
        merged = kept if uninstall else kept + entries
        if merged:
            hooks[event] = merged
        else:
            hooks.pop(event, None)
    return config
