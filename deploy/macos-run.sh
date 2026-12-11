#!/bin/bash
# launchd entry point: run one service with its output in a size-capped log.
# Usage: macos-run.sh <name> <command> [args...]
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
root="$(dirname "$here")"
name="$1"
shift
mkdir -p "$root/logs"
export PYTHONUNBUFFERED=1
exec > >("$root/lab_os/.venv/bin/python" "$here/logpipe.py" "$root/logs/$name.log") 2>&1
exec "$@"
