#!/usr/bin/env bash
# Report or apply item-14 IBC incoming-API hardening.
# restart-verify intentionally changes runtime state and requires explicit confirmation.
set -euo pipefail

APP=/opt/autonomous-trade-alerts
VENV=/opt/autonomous-trade-alerts-venv
STATE_ROOT=${BOT_STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
REPORT_DIR="$STATE_ROOT/ibc_hardening_reports"
PAUSE_FILE="$STATE_ROOT/live-worker.pause"
IBC_CONFIG=${IBC_CONFIG:-/home/ubuntu/ibc/config.ini}
JTS_INI=${JTS_INI:-/home/ubuntu/Jts/jts.ini}
MODE=${1:-report}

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

run_python() {
  (cd "$APP" && "$VENV/bin/python" scripts/report_ibc_api_hardening.py \
    --ibc-config "$IBC_CONFIG" \
    --jts-ini "$JTS_INI" \
    --report-dir "$REPORT_DIR" \
    "$@")
}

case "$MODE" in
  report)
    run_python
    exit $?
    ;;
  execute)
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
sudo systemctl stop live-worker.timer 2>/dev/null || true

echo "Applying IBC incoming-API hardening configuration..."
if ! run_python --execute --require-hardened; then
  echo "Configuration hardening failed before Gateway restart; restoring worker state." >&2
  if [[ "$created_pause" -eq 1 ]]; then
    rm -f "$PAUSE_FILE"
  fi
  if [[ "$worker_was_active" -eq 1 && "$preexisting_pause" -eq 0 ]]; then
    sudo systemctl start live-worker.timer || true
  fi
  exit 1
fi

echo "Restarting ibgateway.service for the approved maintenance window..."
if ! sudo systemctl restart ibgateway.service; then
  echo "Gateway restart command failed; worker remains paused for inspection." >&2
  exit 1
fi

port_up=0
for _ in $(seq 1 36); do
  sleep 5
  if ss -ltn | grep -q ':4002'; then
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
    sudo systemctl start live-worker.timer
  fi
  echo "IBC_INCOMING_API_HARDENING_OK"
  exit 0
fi

echo "IBC_INCOMING_API_HARDENING_VERIFY_FAILED" >&2
echo "Worker remains paused and live-worker.timer remains stopped for manual inspection." >&2
echo "Inspect: journalctl -u ibgateway.service -n 120 --no-pager" >&2
exit 1
