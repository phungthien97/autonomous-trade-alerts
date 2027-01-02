#!/usr/bin/env bash
# Load operator alert settings, then run the non-trading state backup.
set -euo pipefail

APP_ROOT=${APP_ROOT:-/opt/autonomous-trade-alerts}
VENV_PYTHON=${VENV_PYTHON:-/opt/autonomous-trade-alerts-venv/bin/python}
STATE_ROOT=${STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
RETENTION_COUNT=${RETENTION_COUNT:-30}
OUT_DIR=${BACKUP_OUTPUT_DIR:-/home/ubuntu/autonomous-trade-backups/state-snapshots}
ENV_FILE=${PAPER_ENV_FILE:-/etc/autonomous-trade-alerts/paper.env}

# paper.env is also the documented shell operator environment. It is sourced
# only so a backup failure can send the existing operator email alert; values
# are never printed by this wrapper.
if [ -r "$ENV_FILE" ]; then
  set -a
  . "$ENV_FILE"
  set +a
fi

exec "$VENV_PYTHON" "$APP_ROOT/scripts/backup_paper_state.py" \
  --state-root "$STATE_ROOT" \
  --output-dir "$OUT_DIR" \
  --retention-count "$RETENTION_COUNT"
