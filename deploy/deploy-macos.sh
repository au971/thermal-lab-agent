#!/bin/bash
# Install or update a macOS (launchd) deployment and restart its services.
#
# Usage: deploy/deploy-macos.sh [--ref <tag|branch|commit>] [--force]
#
# By default it moves to the newest release tag (vX.Y.Z). It refuses to run
# while a lease is held or a campaign is running (--force overrides). After the
# restart it waits for the backend and agent; if either does not come up, it
# rolls back to the previous version. First-time setup: see deploy/README.md.
set -euo pipefail

ROOT="${LAB_OS_ROOT:-/opt/lab-os}"
export PATH="$HOME/.local/bin:/usr/local/bin:/opt/homebrew/bin:$PATH"
AGENTS="$HOME/Library/LaunchAgents"
SERVICES="backend agent watchdog"
BACKEND="${LAB_OS_BACKEND_URL:-http://127.0.0.1:8000}"
AGENT="${LAB_OS_AGENT_URL:-http://127.0.0.1:3000}"
PYTHON="${LAB_OS_PYTHON:-python3.11}"
HEALTH_TIMEOUT_SEC=60

REF=""
FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF="$2"; shift 2 ;;
    --force) FORCE=1; shift ;;
    *) echo "usage: $0 [--ref <tag|branch|commit>] [--force]" >&2; exit 2 ;;
  esac
done

log() { echo "[deploy] $*"; }
fail() { echo "[deploy] ERROR: $*" >&2; exit 1; }

cd "$ROOT"

# --- what is running now -----------------------------------------------------

busy_reason() {
  # Prints why the lab is busy; prints nothing when idle or the backend is down.
  local token
  token="$(curl -fsS -m 3 "$BACKEND/api/ui/auth-token" 2>/dev/null)" || return 0
  token="$(printf '%s' "$token" | "$PYTHON" -c 'import json,sys; print(json.load(sys.stdin).get("token") or "")')"
  local leases campaigns
  leases="$(curl -fsS -m 5 -H "X-Auth-Token: $token" "$BACKEND/api/leases" 2>/dev/null || echo '{}')"
  campaigns="$(curl -fsS -m 5 -H "X-Auth-Token: $token" "$BACKEND/api/campaigns?status=running" 2>/dev/null || echo '{}')"
  printf '%s\n%s\n' "$leases" "$campaigns" | "$PYTHON" -c '
import json, sys
leases, campaigns = (json.loads(line or "{}") for line in sys.stdin.read().splitlines()[:2])
held = ["%s (%s)" % (l.get("resource"), l.get("owner")) for l in leases.get("leases") or []]
running = [c.get("campaign_id") for c in campaigns.get("campaigns") or []]
if held:
    print("leases held: " + ", ".join(held))
if running:
    print("campaigns running: " + ", ".join(map(str, running)))
'
}

healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT_SEC))
  while [ $SECONDS -lt $deadline ]; do
    if curl -fs -m 3 -o /dev/null "$BACKEND/api/ui/auth-token" 2>/dev/null \
       && [ "$(curl -s -m 3 -o /dev/null -w '%{http_code}' "$AGENT/api/agent/approval-mode")" != "000" ]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

# --- steps -------------------------------------------------------------------

resolve_ref() {
  local ref="$1"
  if [ -z "$ref" ]; then
    ref="$(git tag -l 'v*' --sort=-v:refname | head -1)"
    [ -n "$ref" ] || fail "no release tag found; pass --ref main"
  fi
  if git rev-parse -q --verify "refs/remotes/origin/$ref" >/dev/null; then
    ref="origin/$ref"
  fi
  git rev-parse -q --verify "$ref^{commit}" || fail "unknown ref: $ref"
}

stamp_changed() {
  # stamp_changed <file> <stamp>: true when <file>'s hash differs from <stamp>.
  local hash
  hash="$(shasum -a 256 "$1" | cut -d' ' -f1)"
  [ "$(cat "$2" 2>/dev/null)" != "$hash" ]
}

write_stamp() { shasum -a 256 "$1" | cut -d' ' -f1 > "$2"; }

install_deps() {
  if [ ! -x lab_os/.venv/bin/python ]; then
    log "create venv ($("$PYTHON" -V))"
    "$PYTHON" -m venv lab_os/.venv
  fi
  if stamp_changed lab_os/requirements.txt lab_os/.venv/.deploy-requirements; then
    log "python deps"
    lab_os/.venv/bin/pip install -q --upgrade pip
    lab_os/.venv/bin/pip install -q -r lab_os/requirements.txt
    write_stamp lab_os/requirements.txt lab_os/.venv/.deploy-requirements
  fi
  for dir in lab_agent lab_frontend; do
    if [ ! -d "$dir/node_modules" ] || stamp_changed "$dir/package-lock.json" "$dir/node_modules/.deploy-lock"; then
      log "npm ci ($dir)"
      (cd "$dir" && npm ci --no-audit --no-fund --loglevel=error)
      write_stamp "$dir/package-lock.json" "$dir/node_modules/.deploy-lock"
    fi
  done
  if [ ! -f lab_frontend/dist/index.html ] || [ "$(cat lab_frontend/dist/.deploy-commit 2>/dev/null)" != "$(git rev-parse HEAD)" ]; then
    log "build web console"
    (cd lab_frontend && npm run build --silent)
    git rev-parse HEAD > lab_frontend/dist/.deploy-commit
  fi
}

install_agents() {
  mkdir -p "$ROOT/logs" "$AGENTS"
  local node
  node="$(command -v node)" || fail "node not found on PATH"
  for s in $SERVICES; do
    sed -e "s#/usr/local/bin/node#$node#" -e "s#/opt/lab-os#$ROOT#g" \
      "deploy/lab-os-$s.plist" > "$AGENTS/com.lab-os.$s.plist"
  done
}

restart() {
  local domain="gui/$(id -u)"
  for s in $SERVICES; do
    launchctl bootout "$domain/com.lab-os.$s" 2>/dev/null || true
  done
  # bootout returns before the job is gone; bootstrap fails until it is.
  for s in $SERVICES; do
    local waited=0
    while launchctl print "$domain/com.lab-os.$s" >/dev/null 2>&1; do
      [ $waited -lt 30 ] || fail "com.lab-os.$s did not stop"
      sleep 1
      waited=$((waited + 1))
    done
  done
  for s in $SERVICES; do
    launchctl bootstrap "$domain" "$AGENTS/com.lab-os.$s.plist"
  done
}

switch_to() {
  git checkout -q --detach "$1"
  install_deps
  install_agents
  restart
}

# --- main --------------------------------------------------------------------

if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  fail "tracked files in $ROOT have local changes; refusing to update"
fi

log "fetch"
git fetch -q --tags --prune origin
TARGET="$(resolve_ref "$REF")"
PREVIOUS="$(git rev-parse HEAD)"
label="$(git describe --tags --always "$TARGET")"

if [ "$FORCE" -eq 0 ]; then
  reason="$(busy_reason)"
  [ -z "$reason" ] || fail "the lab is busy ($reason); stop it first or pass --force"
fi

log "deploy $label (from $(git describe --tags --always "$PREVIOUS"))"
switch_to "$TARGET"

log "wait for backend and agent"
if healthy; then
  log "done: $label is running"
  exit 0
fi

if [ "$PREVIOUS" = "$TARGET" ]; then
  fail "services did not come up; see $ROOT/logs/"
fi
log "services did not come up; rolling back to $(git describe --tags --always "$PREVIOUS")"
switch_to "$PREVIOUS"
healthy && fail "rolled back; $label did not start (see $ROOT/logs/)"
fail "rollback did not come up either; see $ROOT/logs/"
