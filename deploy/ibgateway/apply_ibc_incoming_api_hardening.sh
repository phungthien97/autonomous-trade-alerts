#!/usr/bin/env bash
# Report or apply item-14 IBC incoming-API hardening.
# restart-verify intentionally changes runtime state and requires explicit confirmation.
set -euo pipefail

APP=/opt/autonomous-trade-alerts
VENV=/opt/autonomous-trade-alerts-venv
STATE_ROOT=${BOT_STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
REPORT_DIR="$STATE_ROOT/ibc_hardening_reports"
PAUSE_FILE="$STATE_ROOT/live-worker.pause"
MAINTENANCE_LOCK="$STATE_ROOT/.maintenance.lock"
IBC_CONFIG=${IBC_CONFIG:-/home/ubuntu/ibc/config.ini}
JTS_INI=${JTS_INI:-/home/ubuntu/Jts/jts.ini}
API_PORT=${IBKR_API_PORT:-${IB_PORT:-4002}}
WORKER_WAIT_SECONDS=${WORKER_WAIT_SECONDS:-600}
MODE=${1:-report}
CONFIG_BACKUP_DIR=""

usage() {
  cat >&2 <<'EOF'
usage:
  bash apply_ibc_incoming_api_hardening.sh report
  bash apply_ibc_incoming_api_hardening.sh execute
  CONFIRM_GATEWAY_RESTART=YES bash apply_ibc_incoming_api_hardening.sh restart-verify

report          inspect configuration only
execute         update configuration but do not restart Gateway
restart-verify  update configuration, restart Gateway, probe localhost and the
                VPS Tailscale address, then resume the worker only if all pass
                Set SKIP_UNTRUSTED_PROBE=YES only if there is intentionally no
                non-local probe path and rejection will be verified another way.
EOF
}

acquire_maintenance_lock() {
  mkdir -p "$STATE_ROOT"
  # Keep this fd open for the lifetime of the maintenance process. Dashboard
  # manual order actions use the same file through app.atomic.FileLock/flock.
  if ! exec 9<>"$MAINTENANCE_LOCK"; then
    echo "Could not open maintenance lock: $MAINTENANCE_LOCK" >&2
    return 1
  fi
  if ! flock -w 10 9; then
    echo "Another order-capable maintenance action holds $MAINTENANCE_LOCK" >&2
    return 1
  fi
  echo "Acquired maintenance lock: $MAINTENANCE_LOCK"
}

run_python() {
  (cd "$APP" && "$VENV/bin/python" scripts/report_ibc_api_hardening.py \
    --ibc-config "$IBC_CONFIG" \
    --jts-ini "$JTS_INI" \
    --api-port "$API_PORT" \
    --report-dir "$REPORT_DIR" \
    "$@")
}

create_config_backups() {
  local stamp parent
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  parent="$REPORT_DIR/backups"
  mkdir -p "$parent"
  chmod 700 "$parent"
  CONFIG_BACKUP_DIR=$(mktemp -d "$parent/${stamp}.XXXXXX")
  chmod 700 "$CONFIG_BACKUP_DIR"
  cp -p -- "$IBC_CONFIG" "$CONFIG_BACKUP_DIR/config.ini"
  cp -p -- "$JTS_INI" "$CONFIG_BACKUP_DIR/jts.ini"
  chmod 600 "$CONFIG_BACKUP_DIR/config.ini" "$CONFIG_BACKUP_DIR/jts.ini"
  (cd "$CONFIG_BACKUP_DIR" && sha256sum config.ini jts.ini > SHA256SUMS)
  chmod 600 "$CONFIG_BACKUP_DIR/SHA256SUMS"
  echo "Timestamped config backup: $CONFIG_BACKUP_DIR"
}

worker_service_idle() {
  local state
  state=$(systemctl show live-worker.service -p ActiveState --value 2>/dev/null || printf 'unknown')
  [[ "$state" == "inactive" || "$state" == "failed" ]]
}

wait_for_worker_idle() {
  local deadline
  if worker_service_idle; then
    return 0
  fi
  echo "Waiting for live-worker.service to finish naturally before maintenance..."
  deadline=$((SECONDS + WORKER_WAIT_SECONDS))
  while ! worker_service_idle; do
    if (( SECONDS >= deadline )); then
      echo "live-worker.service did not become idle within ${WORKER_WAIT_SECONDS}s" >&2
      return 1
    fi
    sleep 5
  done
  echo "live-worker.service is idle."
}

restore_worker_state() {
  if [[ "$created_pause" -eq 1 ]]; then
    rm -f "$PAUSE_FILE"
  fi
  if [[ "$worker_was_active" -eq 1 && "$preexisting_pause" -eq 0 ]]; then
    systemctl start live-worker.timer || true
  fi
}

case "$MODE" in
  report)
    run_python
    exit $?
    ;;
  execute)
    if ! acquire_maintenance_lock; then
      echo "Refusing configuration mutation without the shared maintenance lock." >&2
      exit 1
    fi
    if ! create_config_backups; then
      echo "Could not create timestamped config backups; refusing to mutate configuration." >&2
      exit 1
    fi
    run_python --execute --require-hardened
    exit $?
    ;;
  restart-verify)
    ;;
  -h|--help|help)
    usage
    exit 0
    ;;
  *)
    usage
    exit 2
    ;;
esac

if [[ "${CONFIRM_GATEWAY_RESTART:-}" != "YES" ]]; then
  echo "Refusing Gateway restart without CONFIRM_GATEWAY_RESTART=YES" >&2
  exit 2
fi
if [[ ! -x "$VENV/bin/python" ]]; then
  echo "Missing venv python: $VENV/bin/python" >&2
  exit 1
fi
if ! acquire_maintenance_lock; then
  echo "Refusing Gateway restart without the shared maintenance lock." >&2
  exit 1
fi

preexisting_pause=0
created_pause=0
worker_was_active=0
[[ -e "$PAUSE_FILE" ]] && preexisting_pause=1
systemctl is-active --quiet live-worker.timer 2>/dev/null && worker_was_active=1

if [[ "$preexisting_pause" -eq 0 ]]; then
  mkdir -p "$(dirname "$PAUSE_FILE")"
  printf '{"reason":"ibc incoming api hardening","created_at_utc":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$PAUSE_FILE"
  created_pause=1
fi
if ! systemctl stop live-worker.timer 2>/dev/null; then
  echo "Could not stop live-worker.timer; refusing maintenance while future worker cycles may still start." >&2
  restore_worker_state
  exit 1
fi

if ! wait_for_worker_idle; then
  echo "Refusing maintenance while the worker may still have in-flight broker activity; no configuration or runtime changes were made." >&2
  restore_worker_state
  exit 1
fi

echo "Checking for open broker orders before Gateway restart..."
if ! (cd "$APP" && "$VENV/bin/python" scripts/check_ibkr_open_orders.py --port "$API_PORT" --timeout 12); then
  echo "Open-order preflight failed or open broker orders remain; no configuration or runtime changes were made." >&2
  restore_worker_state
  exit 1
fi

if ! create_config_backups; then
  echo "Could not create timestamped config backups; refusing to mutate configuration." >&2
  restore_worker_state
  exit 1
fi

echo "Applying IBC incoming-API hardening configuration..."
if ! run_python --execute --require-hardened; then
  echo "Configuration hardening failed before Gateway restart; restoring worker state." >&2
  echo "Backup before mutation: $CONFIG_BACKUP_DIR" >&2
  restore_worker_state
  exit 1
fi

echo "Restarting ibgateway.service for the approved maintenance window..."
if ! systemctl restart ibgateway.service; then
  echo "Gateway restart command failed; worker remains paused for inspection." >&2
  echo "Backup before mutation: $CONFIG_BACKUP_DIR" >&2
  exit 1
fi

port_up=0
for _ in $(seq 1 36); do
  sleep 5
  if ss -ltnH "sport = :$API_PORT" 2>/dev/null | grep -q .; then
    port_up=1
    break
  fi
done

verified=0
if [[ "$port_up" -eq 1 ]]; then
  probe_args=(--require-hardened --probe-local --probe-timeout 12)
  negative_probe_ready=0
  tailscale_ip=$(ip -4 -o addr show dev tailscale0 2>/dev/null | awk 'NR==1 {split($4,a,"/"); print a[1]}' || true)
  if [[ -n "$tailscale_ip" ]]; then
    probe_args+=(--probe-untrusted-host "$tailscale_ip")
    negative_probe_ready=1
    echo "Verifying localhost API access and rejection of untrusted Tailscale-source API access ($tailscale_ip)..."
  elif [[ "${SKIP_UNTRUSTED_PROBE:-}" == "YES" ]]; then
    negative_probe_ready=1
    echo "Verifying localhost API access; untrusted negative probe explicitly skipped."
  else
    echo "No tailscale0 IPv4 address found; set SKIP_UNTRUSTED_PROBE=YES only with an alternate negative-test plan." >&2
  fi
  if [[ "$negative_probe_ready" -eq 1 ]] && run_python "${probe_args[@]}"; then
    verified=1
  fi
fi

if [[ "$verified" -eq 1 ]]; then
  if [[ "$created_pause" -eq 1 ]]; then
    rm -f "$PAUSE_FILE"
  fi
  if [[ "$worker_was_active" -eq 1 && "$preexisting_pause" -eq 0 ]]; then
    systemctl start live-worker.timer
  fi
  echo "IBC_INCOMING_API_HARDENING_OK"
  exit 0
fi

echo "IBC_INCOMING_API_HARDENING_VERIFY_FAILED" >&2
echo "Worker remains paused and live-worker.timer remains stopped for manual inspection." >&2
echo "Backup before mutation: $CONFIG_BACKUP_DIR" >&2
echo "Inspect: journalctl -u ibgateway.service -n 120 --no-pager" >&2
exit 1
