#!/bin/bash
# macOS installer for T3 Code. The original Claude installer is independent.
set -euo pipefail
root="$(cd "$(dirname "$0")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$root/bin/t3-install.py" "$@"
