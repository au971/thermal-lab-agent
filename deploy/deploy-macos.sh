#!/bin/bash
# Update and restart a macOS (launchd) install in /opt/lab-os:
# pull -> install dependencies -> build the web console -> (re)install the
# launchd agents -> restart backend, agent and power watchdog.
# First-time setup: see deploy/README.md. Run as the deploy user.
set -euo pipefail

# Homebrew lives in /usr/local (Intel) or /opt/homebrew (Apple Silicon)
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
ROOT=/opt/lab-os
AGENTS="$HOME/Library/LaunchAgents"
SERVICES="backend agent watchdog"
cd "$ROOT"

echo "[deploy] git pull ..."
git pull

echo "[deploy] python deps ..."
"$ROOT/lab_os/.venv/bin/pip" install -r lab_os/requirements.txt

echo "[deploy] agent deps (npm ci) ..."
(cd lab_agent && npm ci)

echo "[deploy] web console build ..."
(cd lab_frontend && npm ci && npm run build)

echo "[deploy] install launchd agents ..."
mkdir -p "$ROOT/logs" "$AGENTS"
NODE="$(command -v node)"
for s in $SERVICES; do
  sed "s#/usr/local/bin/node#$NODE#" "deploy/lab-os-$s.plist" > "$AGENTS/com.lab-os.$s.plist"
done

echo "[deploy] restart services ..."
for s in $SERVICES; do
  launchctl bootout "gui/$(id -u)/com.lab-os.$s" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$AGENTS/com.lab-os.$s.plist"
done

echo "[deploy] done"
