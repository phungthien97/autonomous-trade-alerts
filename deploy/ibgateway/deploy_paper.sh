#!/usr/bin/env bash
# Deploy an exact git commit to the Paper VPS layout.
# Runtime state and secrets live outside the source checkout.
set -euo pipefail

APP_ROOT=/opt/autonomous-trade-alerts
VENV_ROOT=/opt/autonomous-trade-alerts-venv
STATE_ROOT=/var/lib/autonomous-trade-alerts/paper
ENV_FILE=/etc/autonomous-trade-alerts/paper.env
PIP_VERSION=26.2.1
REF=${1:-origin/main}
# Commits before this boundary expect the removed passwordless-sudo/host-write
# operating model. Never roll back across it from routine unprivileged deployment.
SUDO_REDUCTION_BOUNDARY=feec71bb20bb15b20877bfeb431259bc2c6d7d27

SYSTEMD_UNITS=(
  xvfb.service
  ibgateway.service
  ibgateway-api-firewall.service
  gateway-health.service
  gateway-health.timer
  live-worker.service
  live-worker.timer
  picker-rank.service
  picker-rank.timer
  picker-summary.service
  picker-summary.timer
  picker-artifact-retention.service
  picker-artifact-retention.timer
  streamlit-dashboard.service
)
ENABLED_UNITS=(
  xvfb.service
  ibgateway.service
  ibgateway-api-firewall.service
  streamlit-dashboard.service
  gateway-health.timer
  live-worker.timer
  picker-rank.timer
  picker-summary.timer
  picker-artifact-retention.timer
)

log() { printf '[deploy] %s\n' "$*"; }
fail() { printf '[deploy] ERROR: %s\n' "$*" >&2; exit 1; }

MAINTENANCE_LOCK="$STATE_ROOT/.maintenance.lock"

acquire_maintenance_lock() {
  mkdir -p "$STATE_ROOT"
  # Keep fd 8 open for the deployment lifetime. Dashboard/manual maintenance
  # uses the same path through app.atomic.FileLock/flock.
  if ! exec 8<>"$MAINTENANCE_LOCK"; then
    fail "could not open maintenance lock $MAINTENANCE_LOCK"
  fi
  if ! flock -w 10 8; then
    fail "another order-capable maintenance action holds $MAINTENANCE_LOCK"
  fi
  log "acquired maintenance lock $MAINTENANCE_LOCK"
}

unit_idle() {
  local unit=$1 state
  state=$(systemctl show "$unit" -p ActiveState --value 2>/dev/null || printf 'unknown')
  [[ "$state" == "inactive" || "$state" == "failed" ]]
}

wait_for_unit_idle() {
  local unit=$1 timeout_seconds=$2
  local deadline=$((SECONDS + timeout_seconds))
  if unit_idle "$unit"; then
    return 0
  fi
  log "waiting for $unit to finish naturally"
  while ! unit_idle "$unit"; do
    if (( SECONDS >= deadline )); then
      return 1
    fi
    sleep 5
  done
}

wait_for_live_worker_idle() {
  wait_for_unit_idle live-worker.service 600
}

wait_for_gateway_health_idle() {
  wait_for_unit_idle gateway-health.service 360
}

# Never execute the copy inside the checkout while git is replacing it: bash can
# read scripts incrementally. Re-exec a temporary copy first.
if [ "${DEPLOY_SCRIPT_COPY:-0}" != "1" ]; then
  tmp=$(mktemp /tmp/autonomous-deploy-paper.XXXXXX)
  cp "$0" "$tmp"
  export DEPLOY_SCRIPT_COPY=1
  exec bash "$tmp" "$@"
fi

[ -d "$APP_ROOT/.git" ] || fail "$APP_ROOT is not a git checkout"
[ -d "$STATE_ROOT" ] || fail "missing Paper state root $STATE_ROOT; run migrate_paper_layout.sh first"
[ -f "$ENV_FILE" ] || fail "missing environment file $ENV_FILE"

python3 - "$STATE_ROOT" <<'PY'
import json
import sys
from pathlib import Path
root = Path(sys.argv[1])
marker = json.loads((root / ".bot-deployment.json").read_text(encoding="utf-8"))
if marker.get("deployment") != "paper":
    raise SystemExit("state root is not marked as paper")
registry = json.loads((root / "bot_accounts.json").read_text(encoding="utf-8"))
if not registry.get("accounts"):
    raise SystemExit("paper account registry is empty")
if not (root / "accounts").is_dir():
    raise SystemExit("paper accounts directory is missing")
PY

cd "$APP_ROOT"

require_source_free_of_runtime() {
  local bad
  for bad in .env accounts bot_accounts.json .bot-deployment.json picker_monday_summary_status.json; do
    [ ! -e "$APP_ROOT/$bad" ] || fail "runtime artifact $bad exists inside the source checkout"
  done
  for bad in config.json state.json allocation.json capital_plan.json queue.json risk.json outage.json last_cycle.json alert_cooldown.json; do
    [ ! -e "$APP_ROOT/state_live/$bad" ] || fail "runtime state_live/$bad exists inside the source checkout"
  done
  if find "$APP_ROOT/state_picker" -mindepth 1 -maxdepth 1 ! -name .gitkeep -print 2>/dev/null | grep -q .; then
    fail "runtime picker artifacts exist inside the source checkout"
  fi
}

require_clean_checkout() {
  local dirty
  dirty=$(git status --porcelain --untracked-files=normal)
  if [ -n "$dirty" ]; then
    printf '%s\n' "$dirty" >&2
    fail "checkout is dirty; refusing deployment"
  fi
}

artifact_problems=()

check_root_file() {
  local src=$1 dst=$2 wanted_meta=$3 label=$4
  if [ ! -f "$dst" ]; then
    artifact_problems+=("$label is missing at $dst")
    return
  fi
  if ! cmp -s "$src" "$dst"; then
    artifact_problems+=("$label content differs at $dst")
  fi
  local meta
  meta=$(stat -c '%a:%U:%G' "$dst" 2>/dev/null || printf 'unknown')
  if [ "$meta" != "$wanted_meta" ]; then
    artifact_problems+=("$label has mode/owner $meta at $dst; expected $wanted_meta")
  fi
}

require_unprivileged_host_artifacts() {
  artifact_problems=()
  local unit src dst
  for unit in "${SYSTEMD_UNITS[@]}"; do
    src="$APP_ROOT/deploy/ibgateway/$unit"
    dst="/etc/systemd/system/$unit"
    if ! systemd-analyze verify "$src" >/dev/null 2>&1; then
      artifact_problems+=("source unit $unit fails systemd-analyze verify")
    fi
    check_root_file "$src" "$dst" '644:root:root' "systemd unit $unit"
  done
  check_root_file \
    "$APP_ROOT/deploy/ibgateway/ibgateway-api-firewall.sh" \
    /usr/local/sbin/ibgateway-api-firewall \
    '755:root:root' \
    'Gateway API firewall helper'
  check_root_file \
    "$APP_ROOT/deploy/ibgateway/51-autonomous-trade-alerts.rules" \
    /etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules \
    '644:root:root' \
    'scoped polkit service-control rule'

  if ((${#artifact_problems[@]})); then
    printf '%s\n' "${artifact_problems[@]}" >&2
    fail "host-level artifacts differ. Routine deployment is intentionally unprivileged; review and apply the host-level change as a root administrator, then rerun deployment"
  fi

  local enabled
  for enabled in "${ENABLED_UNITS[@]}"; do
    systemctl is-enabled --quiet "$enabled" 2>/dev/null || \
      fail "$enabled is not enabled; enabling unit files is a host-level operation outside unprivileged deployment"
  done
}

require_source_free_of_runtime

if [ "${DEPLOY_PHASE:-pre}" = "post" ]; then
  TARGET_SHA=${DEPLOY_TARGET_SHA:?missing DEPLOY_TARGET_SHA}
  PREVIOUS_SHA=${DEPLOY_PREVIOUS_SHA:-unknown}
else
  require_clean_checkout
  PREVIOUS_SHA=$(git rev-parse HEAD)
  log "current commit $PREVIOUS_SHA"
  log "fetching origin"
  git fetch --prune origin

  if target=$(git rev-parse --verify --quiet "$REF^{commit}"); then
    TARGET_SHA=$target
  elif target=$(git rev-parse --verify --quiet "origin/$REF^{commit}"); then
    TARGET_SHA=$target
  else
    fail "cannot resolve git ref $REF"
  fi
  log "target commit $TARGET_SHA"

  if ! git merge-base --is-ancestor "$SUDO_REDUCTION_BOUNDARY" "$TARGET_SHA"; then
    fail "target commit predates the sudo-reduction boundary; cross-boundary rollback requires the documented external host-admin incident path"
  fi

  acquire_maintenance_lock

  log "stopping Gateway health timer (Gateway and Xvfb stay running)"
  if ! systemctl stop gateway-health.timer 2>/dev/null; then
    fail "could not stop gateway-health.timer; refusing deployment while service control is unproven"
  fi
  if ! wait_for_gateway_health_idle; then
    fail "gateway-health.service did not become idle; refusing deployment because it can restart the worker timer"
  fi

  log "stopping app timers"
  if ! systemctl stop \
    live-worker.timer picker-rank.timer picker-summary.timer picker-artifact-retention.timer \
    2>/dev/null; then
    fail "could not stop app timers; refusing deployment while future worker activation is unproven"
  fi

  if ! wait_for_live_worker_idle; then
    fail "live-worker.service did not become idle; refusing deployment while broker order state may be in flight"
  fi

  log "stopping app services after worker became idle"
  if ! systemctl stop \
    picker-rank.service picker-summary.service picker-artifact-retention.service streamlit-dashboard.service \
    2>/dev/null; then
    fail "could not stop app services; refusing deployment while old application code may still be running"
  fi

  git checkout --detach "$TARGET_SHA"
  require_clean_checkout

  new_script=$APP_ROOT/deploy/ibgateway/deploy_paper.sh
  if ! cmp -s "$0" "$new_script"; then
    post_copy=$(mktemp /tmp/autonomous-deploy-paper-post.XXXXXX)
    cp "$new_script" "$post_copy"
    export DEPLOY_PHASE=post
    export DEPLOY_TARGET_SHA=$TARGET_SHA
    export DEPLOY_PREVIOUS_SHA=$PREVIOUS_SHA
    exec bash "$post_copy" "$TARGET_SHA"
  fi
fi

[ "$(git rev-parse HEAD)" = "$TARGET_SHA" ] || fail "checkout is not at requested commit $TARGET_SHA"
log "deploying $TARGET_SHA"

PYTHON_BIN=$(command -v python3.12 || command -v python3 || true)
[ -n "$PYTHON_BIN" ] || fail "python3.12 is required"
"$PYTHON_BIN" - <<'PY'
import sys
if sys.version_info[:2] != (3, 12):
    raise SystemExit(f"Python 3.12 is required, got {sys.version.split()[0]}")
PY

if [ ! -d "$VENV_ROOT" ]; then
  fail "missing virtualenv parent $VENV_ROOT; creating root-level directories is a host bootstrap operation"
fi
[ -w "$VENV_ROOT" ] || fail "virtualenv parent $VENV_ROOT is not writable by the ubuntu deploy user"
if [ ! -x "$VENV_ROOT/bin/python" ]; then
  log "creating Python virtualenv"
  "$PYTHON_BIN" -m venv "$VENV_ROOT"
fi

log "installing locked Python dependencies"
"$VENV_ROOT/bin/python" -m pip install --disable-pip-version-check --no-cache-dir "pip==$PIP_VERSION"
"$VENV_ROOT/bin/python" -m pip install --disable-pip-version-check --no-cache-dir -r "$APP_ROOT/requirements.lock"
"$VENV_ROOT/bin/python" -m pip check >/dev/null

log "checking host-level systemd, firewall, and polkit artifacts"
require_unprivileged_host_artifacts

log "installing ubuntu-owned Gateway and operator helper scripts"
if ! cmp -s "$APP_ROOT/deploy/ibgateway/gateway-health.sh" /home/ubuntu/ibc/gateway-health.sh; then
  install -m 0755 \
    "$APP_ROOT/deploy/ibgateway/gateway-health.sh" \
    /home/ubuntu/ibc/gateway-health.sh
fi
for operator_helper in set_ib_paper_login.sh set_email_alerts.sh; do
  if ! cmp -s "$APP_ROOT/deploy/ibgateway/$operator_helper" "/home/ubuntu/$operator_helper"; then
    install -m 0755 \
      "$APP_ROOT/deploy/ibgateway/$operator_helper" \
      "/home/ubuntu/$operator_helper"
  fi
done

log "checking LF line endings in deployment shell/unit files"
if grep -q $'\r' "$APP_ROOT"/deploy/ibgateway/*.sh "$APP_ROOT"/deploy/ibgateway/*.service "$APP_ROOT"/deploy/ibgateway/*.timer; then
  fail "CR bytes found in deployment scripts or units"
fi

log "running test suite"
cd "$APP_ROOT"
export BOT_DEPLOYMENT=paper
export BOT_STATE_ROOT=$STATE_ROOT
"$VENV_ROOT/bin/python" -m pytest tests -q
"$VENV_ROOT/bin/python" scripts/check_live_imports.py >/dev/null

log "starting dashboard and timers"
systemctl start streamlit-dashboard.service
systemctl start live-worker.timer picker-rank.timer picker-summary.timer picker-artifact-retention.timer gateway-health.timer

log "validating services"
systemctl is-active --quiet xvfb.service || fail "xvfb.service is not active"
systemctl is-active --quiet ibgateway.service || fail "ibgateway.service is not active"
systemctl is-active --quiet ibgateway-api-firewall.service || fail "ibgateway-api-firewall.service is not active"
systemctl is-active --quiet streamlit-dashboard.service || fail "streamlit-dashboard.service is not active"
systemctl is-active --quiet live-worker.timer || fail "live-worker.timer is not active"
systemctl is-active --quiet picker-rank.timer || fail "picker-rank.timer is not active"
systemctl is-active --quiet picker-summary.timer || fail "picker-summary.timer is not active"
systemctl is-active --quiet picker-artifact-retention.timer || fail "picker-artifact-retention.timer is not active"
systemctl is-active --quiet gateway-health.timer || fail "gateway-health.timer is not active"
gateway_port_ok=0
for _ in $(seq 1 36); do
  if ss -ltn | grep -q ':4002'; then
    gateway_port_ok=1
    break
  fi
  log "waiting for Gateway API port 4002"
  sleep 5
done
[ "$gateway_port_ok" = "1" ] || fail "Gateway API port 4002 is not listening"

dashboard_ok=0
for _ in $(seq 1 24); do
  if curl -fsS --max-time 3 http://127.0.0.1:8501 >/dev/null 2>&1; then
    dashboard_ok=1
    break
  fi
  sleep 5
done
[ "$dashboard_ok" = "1" ] || fail "dashboard did not answer on 127.0.0.1:8501"

require_source_free_of_runtime
require_clean_checkout
mkdir -p "$STATE_ROOT/deployments"
python3 "$APP_ROOT/deploy/ibgateway/write_deployment_record.py" "$STATE_ROOT" "$PREVIOUS_SHA" "$TARGET_SHA"

log "deployment complete: $TARGET_SHA"
