#!/usr/bin/env python3
"""Save, verify or explicitly restore the three private WB Claude policy fields."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ARCHIVE = Path(__file__).resolve().parents[1] / "wb-permissions.json.gpg"
HOME_MARKER = "@@AI_SYNC_HOME@@"


def policy(settings):
    auto = settings["autoMode"]
    permissions = {k: settings["permissions"][k] for k in ("allow", "deny")}
    if not isinstance(auto, dict) or not all(isinstance(v, list) and all(isinstance(rule, str) for rule in v)
                                            for v in permissions.values()):
        raise ValueError("invalid Claude policy")
    return {"autoMode": auto, "permissions": permissions}


def transform(value, old, new):
    if isinstance(value, str):
        return value.replace(old + "/", new + "/")
    if isinstance(value, dict):
        return {k: transform(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [transform(v, old, new) for v in value]
    return value


def crypt(data, encrypt):
    args = ["gpg", "--no-options", "--no-symkey-cache", "--output", "-"]
    password = os.environ.get("AI_SYNC_PASSWORD_FILE")
    if password:
        args += ["--batch", "--pinentry-mode", "loopback", "--passphrase-file", password]
    args += ["--symmetric", "--cipher-algo", "AES256"] if encrypt else ["--decrypt"]
    return subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True).stdout


def replace(path, data, original):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(data)
    try:
        if path.is_symlink() or (path.read_bytes() if path.exists() else None) != original:
            raise ValueError("target changed, retry")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def run(command, settings, archive):
    if settings.is_symlink() or archive.is_symlink():
        raise ValueError("refusing a linked settings file or archive")
    raw = settings.read_bytes() if settings.exists() else None
    current = json.loads(raw) if raw is not None else {}
    blob = archive.read_bytes() if archive.exists() else None
    if command == "save":
        subset = transform(policy(current), str(Path.home()), HOME_MARKER)
        encrypted = crypt(json.dumps(subset).encode(), True)
        if json.loads(crypt(encrypted, False)) != subset:
            raise ValueError("round-trip validation failed")
        replace(archive, encrypted, blob)
        return
    if not blob:
        raise ValueError("missing policy archive")
    restored = transform(policy(json.loads(crypt(blob, False))), HOME_MARKER, str(Path.home()))
    if command == "check":
        if policy(current) != restored:
            raise ValueError("local policy differs")
        return
    current["autoMode"] = restored["autoMode"]
    current.setdefault("permissions", {}).update(restored["permissions"])
    if raw is None or json.loads(raw) != current:
        replace(settings, (json.dumps(current, indent=2, ensure_ascii=False) + "\n").encode(), raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("save", "check", "restore"))
    args = parser.parse_args()
    try:
        home = Path(os.environ.get("CLAUDE_HOME") or Path.home() / ".claude")
        run(args.command, home / "settings.json", ARCHIVE)
    except (OSError, ValueError, KeyError, TypeError, subprocess.CalledProcessError):
        parser.exit(1, "Policy operation failed. Check GnuPG, the password, settings and archive.\n")
    print("Claude policy " + args.command + " OK")
