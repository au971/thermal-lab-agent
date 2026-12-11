#!/usr/bin/env bash
# Lab OS dev launcher (macOS / Linux): backend, agent, frontend and the power watchdog.
set -e
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PY="$ROOT/lab_os/.venv/bin/python"
[ -x "$PY" ] || PY=python3

echo "Starting Lab OS (4 processes)..."
echo "  Backend : http://localhost:8000"
echo "  Agent   : http://localhost:3000"
echo "  Frontend: http://localhost:5173"

(cd "$ROOT/lab_os" && "$PY" main.py) &
(cd "$ROOT/lab_os" && "$PY" power_watchdog.py) &
(cd "$ROOT/lab_agent" && npm start) &
(cd "$ROOT/lab_frontend" && npm run dev) &

wait
