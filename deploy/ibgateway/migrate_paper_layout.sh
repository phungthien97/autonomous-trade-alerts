#!/usr/bin/env bash
# One-time migration from the legacy mixed checkout/state layout to:
#   source:  /opt/autonomous-trade-alerts
#   venv:    /opt/autonomous-trade-alerts-venv
#   state:   /var/lib/autonomous-trade-alerts/paper
#   secrets: /etc/autonomous-trade-alerts/paper.env
# Default is a dry run; pass --execute to perform the migration.
set -euo pipefail

APP_ROOT=/opt/autonomous-trade-alerts
STATE_ROOT=/var/lib/autonomous-trade-alerts/paper
ENV_FILE=/etc/autonomous-trade-alerts/paper.env
BACKUP_BASE=/home/ubuntu/autonomous-trade-backups
REPO_URL=https://github.com/phungthien97/autonomous-trade-alerts.git
REF=origin/main
EXECUTE=0

usage() {
  cat <<USAGE
Usage: bash deploy/ibgateway/migrate_paper_layout.sh --execute [git-ref]

Dry-run is the default. The optional git-ref defaults to origin/main.
USAGE
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --execute) EXECUTE=1 ;;
    --help|-h) usage; exit 0 ;;
    *) REF=$1 ;;
  esac
  shift
done

log() { printf '[migrate] %s\n' "$*"; }
fail() { printf '[migrate] ERROR: %s\n' "$*" >&2; exit 1; }

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
BACKUP_DIR=$BACKUP_BASE/item6-layout-$STAMP

cat <<PLAN
Migration plan:
  backup:  $BACKUP_DIR
  state:   $STATE_ROOT
  secrets: $ENV_FILE
  source:  fresh clone of $REPO_URL at $REF
  old tree: moved intact into the backup directory
PLAN

if [ "$EXECUTE" != "1" ]; then
  log "dry run only; pass --execute to perform this migration"
  exit 0
fi

CLONE_PARENT=$(mktemp -d /home/ubuntu/autonomous-clean-clone.XXXXXX)
CLONE_DIR=$CLONE_PARENT/checkout

[ -d "$APP_ROOT" ] || fail "$APP_ROOT does not exist"
[ -f "$APP_ROOT/bot_accounts.json" ] || fail "missing bot_accounts.json in current layout"
[ -d "$APP_ROOT/accounts" ] || fail "missing accounts/ in current layout"
[ -f "$APP_ROOT/.env" ] || [ -f "$ENV_FILE" ] || fail "missing .env and $ENV_FILE"
command -v git >/dev/null || fail "git is required"
sudo -n true 2>/dev/null || fail "passwordless sudo is required for this migration"

log "creating fresh clone before stopping services"
git clone "$REPO_URL" "$CLONE_DIR" >/dev/null
git -C "$CLONE_DIR" fetch --prune origin >/dev/null
if target=$(git -C "$CLONE_DIR" rev-parse --verify --quiet "$REF^{commit}"); then
  TARGET_SHA=$target
elif target=$(git -C "$CLONE_DIR" rev-parse --verify --quiet "origin/$REF^{commit}"); then
  TARGET_SHA=$target
else
  fail "cannot resolve git ref $REF"
fi
git -C "$CLONE_DIR" checkout --quiet --detach "$TARGET_SHA"
log "target commit $TARGET_SHA"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
log "recording service and package baseline"
systemctl list-timers --all --no-pager >"$BACKUP_DIR/systemd-timers.before.txt" 2>&1 || true
systemctl is-active live-worker.timer picker-rank.timer picker-summary.timer streamlit-dashboard.service ibgateway.service xvfb.service gateway-health.timer >"$BACKUP_DIR/service-state.before.txt" 2>&1 || true
if [ -x "$APP_ROOT/.venv/bin/pip" ]; then
  "$APP_ROOT/.venv/bin/pip" freeze | sort >"$BACKUP_DIR/pip-freeze.before.txt"
fi

log "stopping app timers/services (Gateway and Xvfb stay running)"
sudo systemctl stop \
  live-worker.timer picker-rank.timer picker-summary.timer gateway-health.timer \
  live-worker.service picker-rank.service picker-summary.service streamlit-dashboard.service \
  2>/dev/null || true

log "copying runtime state snapshot into backup"
SNAPSHOT=$BACKUP_DIR/state-snapshot
mkdir -p "$SNAPSHOT"
for name in accounts bot_accounts.json .bot-deployment.json picker_monday_summary_status.json state_live state_picker .env; do
  if [ -e "$APP_ROOT/$name" ]; then
    cp -a "$APP_ROOT/$name" "$SNAPSHOT/$name"
  fi
done
find "$APP_ROOT/accounts" -type f -printf '%P %s\n' 2>/dev/null | sort >"$BACKUP_DIR/accounts-files.before.txt" || true

log "creating split state and configuration directories"
sudo install -d -o ubuntu -g ubuntu -m 0755 /var/lib/autonomous-trade-alerts
sudo install -d -o ubuntu -g ubuntu -m 0750 "$STATE_ROOT"
sudo install -d -o ubuntu -g ubuntu -m 0750 "$STATE_ROOT/state_picker"
sudo install -d -o ubuntu -g ubuntu -m 0750 "$STATE_ROOT/state_live"
sudo install -d -o ubuntu -g ubuntu -m 0750 "$STATE_ROOT/deployments"
sudo install -d -o root -g ubuntu -m 0750 /etc/autonomous-trade-alerts

move_if_present() {
  local src=$1 dst=$2
  if [ -e "$dst" ]; then
    log "already exists, not overwriting: $dst"
  elif [ -e "$src" ]; then
    mv "$src" "$dst"
    log "moved $src -> $dst"
  fi
}

move_if_present "$APP_ROOT/accounts" "$STATE_ROOT/accounts"
move_if_present "$APP_ROOT/bot_accounts.json" "$STATE_ROOT/bot_accounts.json"
move_if_present "$APP_ROOT/.bot-deployment.json" "$STATE_ROOT/.bot-deployment.json"
move_if_present "$APP_ROOT/picker_monday_summary_status.json" "$STATE_ROOT/picker_monday_summary_status.json"
move_if_present "$APP_ROOT/state_picker/slippage_calibration.json" "$STATE_ROOT/state_picker/slippage_calibration.json"
move_if_present "$APP_ROOT/state_live/alert_cooldown.json" "$STATE_ROOT/state_live/alert_cooldown.json"

log "writing protected environment file"
SOURCE_ENV=$ENV_FILE
if [ -f "$APP_ROOT/.env" ]; then
  SOURCE_ENV=$APP_ROOT/.env
fi
ENV_TMP=$(mktemp /tmp/autonomous-paper-env.XXXXXX)
python3 - "$SOURCE_ENV" "$ENV_TMP" "$STATE_ROOT" <<'PY'
import sys
from pathlib import Path
source, target, state_root = map(Path, sys.argv[1:4])
updates = {
    "BOT_DEPLOYMENT": "paper",
    "BOT_STATE_ROOT": str(state_root),
}
lines = source.read_text(encoding="utf-8").splitlines()
seen = set()
out = []
for line in lines:
    if "=" in line and not line.lstrip().startswith("#"):
        key = line.split("=", 1)[0].strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            seen.add(key)
            continue
    out.append(line)
for key, value in updates.items():
    if key not in seen:
        out.append(f"{key}={value}")
target.write_text("\n".join(out) + "\n", encoding="utf-8")
target.chmod(0o600)
PY
sudo install -o root -g ubuntu -m 0640 "$ENV_TMP" "$ENV_FILE"
rm -f "$ENV_TMP"

log "validating moved state"
python3 - "$STATE_ROOT" <<'PY'
import json
import sys
from pathlib import Path
root = Path(sys.argv[1])
required = [
    root / "accounts",
    root / "bot_accounts.json",
    root / ".bot-deployment.json",
]
missing = [str(path) for path in required if not path.exists()]
if missing:
    raise SystemExit("missing required state: " + ", ".join(missing))
marker = json.loads((root / ".bot-deployment.json").read_text(encoding="utf-8"))
if marker.get("deployment") != "paper":
    raise SystemExit("state root marker is not paper")
registry = json.loads((root / "bot_accounts.json").read_text(encoding="utf-8"))
if not registry.get("accounts"):
    raise SystemExit("account registry is empty")
PY
find "$STATE_ROOT/accounts" -type f -printf '%P %s\n' 2>/dev/null | sort >"$BACKUP_DIR/accounts-files.after.txt" || true
if ! cmp -s "$BACKUP_DIR/accounts-files.before.txt" "$BACKUP_DIR/accounts-files.after.txt"; then
  fail "accounts file manifest changed during migration; inspect $BACKUP_DIR"
fi

[ ! -e "$BACKUP_DIR/opt-autonomous-trade-alerts" ] || fail "backup old-tree path already exists"
log "replacing contaminated checkout with the fresh clone"
if sudo mv "$APP_ROOT" "$BACKUP_DIR/opt-autonomous-trade-alerts"; then
  if ! sudo mv "$CLONE_DIR" "$APP_ROOT"; then
    sudo mv "$BACKUP_DIR/opt-autonomous-trade-alerts" "$APP_ROOT" || true
    fail "failed to move fresh clone into place; original checkout was restored"
  fi
else
  fail "could not move old checkout into backup; no replacement performed"
fi
rmdir "$CLONE_PARENT" 2>/dev/null || true

cd "$APP_ROOT"
[ "$(git rev-parse HEAD)" = "$TARGET_SHA" ] || fail "new checkout is not at $TARGET_SHA"
[ -z "$(git status --porcelain --untracked-files=normal)" ] || fail "new checkout is not clean"

log "layout migration complete"
log "backup: $BACKUP_DIR"
log "next: bash $APP_ROOT/deploy/ibgateway/deploy_paper.sh $TARGET_SHA"
