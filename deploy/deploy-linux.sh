#!/bin/bash
# Update and restart a Linux (systemd) install in /opt/lab-os:
# pull -> install dependencies -> build the web console -> (re)install the
# systemd units -> restart backend, agent and power watchdog.
# First-time setup: see deploy/README.md. Needs sudo for systemctl.
set -euo pipefail
export PATH="$HOME/.local/bin:/usr/local/bin:$PATH"
ROOT=/opt/lab-os
SERVICES="lab-os-backend lab-os-agent lab-os-watchdog"
cd "$ROOT"

echo "[deploy] git pull ..."
git pull

echo "[deploy] python deps ..."
"$ROOT/lab_os/.venv/bin/pip" install -r lab_os/requirements.txt

echo "[deploy] agent deps (npm ci) ..."
(cd lab_agent && npm ci)

echo "[deploy] web console build ..."
(cd lab_frontend && npm ci && npm run build)

echo "[deploy] install systemd units ..."
NODE="$(command -v node)"
for s in $SERVICES; do
  sed "s#/usr/bin/node#$NODE#" "deploy/$s.service" | sudo tee "/etc/systemd/system/$s.service" > /dev/null
done
sudo systemctl daemon-reload
sudo systemctl enable $SERVICES

echo "[deploy] restart services ..."
sudo systemctl restart $SERVICES

echo "[deploy] done"
