#!/usr/bin/env bash
# Hooks must never interrupt the user's request, even on an invalid payload.
set -u
python3 "$(dirname "$0")/telemetry-collect.py" "${1:-unknown}" >/dev/null 2>&1 || true
printf '{}\n'
