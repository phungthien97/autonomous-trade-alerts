#!/usr/bin/env bash
# Human-readable Paper bot status board. Run on the VPS anytime.
set -u

APP=/opt/autonomous-trade-alerts
VENV=/opt/autonomous-trade-alerts-venv
ENV_FILE=/etc/autonomous-trade-alerts/paper.env
STATE_ROOT=${BOT_STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
EASTERN=$(TZ=America/Toronto date +"%Y-%m-%d %I:%M:%S %p %Z")

echo "============================================"
echo " PAPER BOT STATUS  ($EASTERN)"
echo "============================================"
echo
echo "-- Services --"
printf "xvfb:               %s\n" "$(systemctl is-active xvfb 2>/dev/null || true)"
printf "ibgateway:          %s\n" "$(systemctl is-active ibgateway 2>/dev/null || true)"
printf "live-worker.timer:  %s\n" "$(systemctl is-active live-worker.timer 2>/dev/null || true)"
printf "picker-rank.timer:  %s\n" "$(systemctl is-active picker-rank.timer 2>/dev/null || true)"
printf "picker-retention:   %s\n" "$(systemctl is-active picker-artifact-retention.timer 2>/dev/null || true)"
printf "gateway-health:     %s\n" "$(systemctl is-active gateway-health.timer 2>/dev/null || true)"
printf "dashboard:          %s\n" "$(systemctl is-active streamlit-dashboard.service 2>/dev/null || true)"
if ss -ltn 2>/dev/null | grep -q ':4002'; then
  echo "API port 4002:      LISTEN"
else
  echo "API port 4002:      DOWN"
fi
ibc_action=$(awk -F= '/^AcceptIncomingConnectionAction=/{print $2; exit}' /home/ubuntu/ibc/config.ini 2>/dev/null || true)
trusted_ips=$(awk -F= '/^TrustedIPs=/{print $2; exit}' /home/ubuntu/Jts/jts.ini 2>/dev/null || true)
printf "IBC dialog action:  %s\n" "${ibc_action:-missing}"
printf "Gateway TrustedIPs: %s\n" "${trusted_ips:-missing}"
echo
echo "-- Deployment --"
python3 - "$APP" "$STATE_ROOT" <<'PY'
import json
import subprocess
import sys
from pathlib import Path
app, state = map(Path, sys.argv[1:3])
try:
    commit = subprocess.check_output(["git", "-C", str(app), "rev-parse", "--short=12", "HEAD"], text=True).strip()
except Exception:
    commit = "unknown"
print(f"  git commit:     {commit}")
print(f"  state root:     {state}")
last = state / "deployments" / "last-successful.json"
if last.exists():
    try:
        row = json.loads(last.read_text(encoding="utf-8"))
        print(f"  last deploy:    {row.get('deployed_at_utc')}")
    except Exception:
        pass
PY
echo
echo "-- Last worker journal lines --"
journalctl -u live-worker.service -n 8 --no-pager 2>/dev/null | sed 's/^/  /' || echo "  (none)"
echo
echo "-- Accounts and last cycle --"
python3 - "$STATE_ROOT" <<'PY'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

root = Path(sys.argv[1])
registry_path = root / "bot_accounts.json"
if not registry_path.exists():
    print(f"  No account registry at {registry_path}")
    raise SystemExit(0)
try:
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"  Could not read account registry: {exc}")
    raise SystemExit(0)
accounts = registry.get("accounts") or {}
if not accounts:
    print("  Registry contains no accounts")
    raise SystemExit(0)

for account_id, row in sorted(accounts.items()):
    alias = row.get("alias") or account_id
    live = root / "accounts" / account_id / "live"
    registry_budget = row.get("budget_usd")
    live_budget = None
    config_path = live / "config.json"
    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
            raw_budget = config.get("trading_budget_usd")
            if isinstance(raw_budget, (int, float)) and not isinstance(raw_budget, bool):
                live_budget = float(raw_budget)
        except Exception:
            pass
    print(f"  {alias} [{account_id}] status={row.get('setup_status')}")
    if live_budget is None:
        print("    active budget: live hard budget not configured")
    else:
        print(f"    active budget: ${live_budget:,.2f} USD live hard budget")
    print(f"    registry setup budget: {registry_budget} (setup metadata only; not active)")
    cycle_path = live / "last_cycle.json"
    state_path = live / "state.json"
    if not cycle_path.exists():
        print("    no last_cycle.json yet")
    else:
        try:
            cycle = json.loads(cycle_path.read_text(encoding="utf-8"))
            age = None
            try:
                at = datetime.fromisoformat(str(cycle.get("at_utc", "")).replace("Z", "+00:00"))
                age = (datetime.now(timezone.utc) - at).total_seconds() / 60.0
            except Exception:
                pass
            print(f"    last cycle:   {cycle.get('at_eastern') or cycle.get('at_utc')}")
            if age is not None:
                print(f"    cycle age:    {age:.1f} minutes")
            print(f"    ok/rth:       {cycle.get('ok')} / {cycle.get('rth_ok')}")
            print(f"    price source: {cycle.get('price_source')}")
            print(f"    cash/budget:  {cycle.get('cash_usd')} / {cycle.get('trading_budget_usd')}")
            print(f"    orders today: {cycle.get('orders_today')}")
            actions = cycle.get("actions") or []
            skipped = cycle.get("skipped") or []
            if actions:
                print(f"    actions:      {actions}")
            if skipped:
                print(f"    skipped:      {skipped}")
            for d in cycle.get("decisions") or []:
                print(
                    f"    {d.get('symbol')}: px={d.get('price')} signal={d.get('signal')} "
                    f"plan={d.get('plan')} action={d.get('action')} shares={d.get('shares')}"
                )
                if d.get("signal_reason"):
                    print(f"      reason: {d.get('signal_reason')}")
        except Exception as exc:
            print(f"    could not read last_cycle.json: {exc}")
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
            print(f"    state cash:   {state.get('cash_usd')}")
            for symbol, asset in sorted((state.get("assets") or {}).items()):
                print(
                    f"    {symbol}: shares={asset.get('shares')} last={asset.get('last_price')} "
                    f"peak={asset.get('peak')} trough={asset.get('trough')}"
                )
        except Exception as exc:
            print(f"    could not read state.json: {exc}")
    print()
PY

echo "Tip: from Windows PowerShell run:  .\deploy\ibgateway\check_bot.ps1"
echo "============================================"

# Optional: EMAIL=1 ./status.sh  -> email this board once
if [ "${EMAIL:-0}" = "1" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$ENV_FILE" 2>/dev/null || true
  set +a
  if [ -n "${GMAIL_USER:-}" ] && [ -n "${GMAIL_APP_PASSWORD:-}" ] && [ -n "${ALERT_TO_EMAIL:-}" ] && [ -x "$VENV/bin/python" ]; then
    cd "$APP"
    BODY=$(EMAIL=0 bash "$0" | sed '/Tip:/,$d')
    export STATUS_BODY="$BODY"
    "$VENV/bin/python" - <<'PY'
import os
from app.notifier import send_signal_email
print("email_sent" if send_signal_email("Paper bot status", os.environ["STATUS_BODY"]) else "email_skipped")
PY
  fi
fi
