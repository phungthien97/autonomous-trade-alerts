#!/usr/bin/env bash
# Install or refresh the ubuntu user's recurring operational-state backup entry.
set -euo pipefail

APP_ROOT=${APP_ROOT:-/opt/autonomous-trade-alerts}
VENV_PYTHON=${VENV_PYTHON:-/opt/autonomous-trade-alerts-venv/bin/python}
STATE_ROOT=${STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
RETENTION_COUNT=${RETENTION_COUNT:-30}
OUT_DIR=${BACKUP_OUTPUT_DIR:-/home/ubuntu/autonomous-trade-backups/state-snapshots}
LOG_FILE="$OUT_DIR/cron.log"
BEGIN_MARKER="# BEGIN autonomous-trade-alerts-state-backup"
END_MARKER="# END autonomous-trade-alerts-state-backup"

if [ ! -x "$VENV_PYTHON" ]; then
  echo "missing venv python: $VENV_PYTHON" >&2
  exit 1
fi
if [ ! -f "$APP_ROOT/scripts/backup_paper_state.py" ]; then
  echo "missing backup script: $APP_ROOT/scripts/backup_paper_state.py" >&2
  exit 1
fi
mkdir -p "$OUT_DIR"
chmod 700 "$OUT_DIR"

TMP=$(mktemp)
trap 'rm -f "$TMP"' EXIT
crontab -l 2>/dev/null | sed '/# BEGIN autonomous-trade-alerts-state-backup/,/# END autonomous-trade-alerts-state-backup/d' >"$TMP" || true
cat >>"$TMP" <<EOF
$BEGIN_MARKER
24 6 * * * STATE_ROOT=$STATE_ROOT BACKUP_OUTPUT_DIR=$OUT_DIR RETENTION_COUNT=$RETENTION_COUNT bash $APP_ROOT/deploy/ibgateway/run_state_backup.sh >> $LOG_FILE 2>&1
$END_MARKER
EOF
crontab "$TMP"
echo "installed ubuntu crontab entry: daily 06:24 UTC state backup, retention=$RETENTION_COUNT"
