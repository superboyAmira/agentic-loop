#!/bin/bash
# macOS installer for T3 Code. The original Claude installer is independent.
set -euo pipefail
if ! command -v python3 >/dev/null || ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' 2>/dev/null; then
  echo 'Python 3.8+ required (3.11+ for WB). Run "brew install python" and put python3 on PATH.' >&2
  exit 2
fi
root="$(cd "$(dirname "$0")" && pwd)"
export PYTHONDONTWRITEBYTECODE=1
exec python3 "$root/bin/t3-install.py" "$@"
