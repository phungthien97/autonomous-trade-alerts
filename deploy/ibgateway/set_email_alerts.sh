#!/usr/bin/env bash
set -euo pipefail

APP=/opt/autonomous-trade-alerts
VENV=/opt/autonomous-trade-alerts-venv
ENV_FILE=/etc/autonomous-trade-alerts/paper.env

if [ ! -w "$ENV_FILE" ] && ! sudo -n true 2>/dev/null; then
  echo "Updating $ENV_FILE requires root or explicit write permission."
  echo "This host has intentionally removed passwordless sudo; use the provider recovery console or another approved host-admin path before rotating alert secrets."
  exit 1
fi

echo
echo "Set Gmail alerts for the Paper bot (values stay on the VPS only)."
echo "You need a Google App Password (not your normal Gmail password):"
echo "  https://myaccount.google.com/apppasswords"
echo
read -r -p "Gmail address (from): " GUSER
read -r -s -p "Gmail App Password (16 chars): " GPASS
echo
read -r -p "Alert recipient email (to): " GTO
if [ -z "$GUSER" ] || [ -z "$GPASS" ] || [ -z "$GTO" ]; then
  echo "A field was empty. Nothing saved."
  exit 1
fi
GPASS=$(printf '%s' "$GPASS" | tr -d ' ')
ENV_TMP=$(mktemp /tmp/autonomous-paper-env.XXXXXX)

python3 - "$ENV_FILE" "$ENV_TMP" "$GUSER" "$GPASS" "$GTO" <<'PY'
from pathlib import Path
import sys
source, target = Path(sys.argv[1]), Path(sys.argv[2])
needed = {
    "GMAIL_USER": sys.argv[3],
    "GMAIL_APP_PASSWORD": sys.argv[4],
    "ALERT_TO_EMAIL": sys.argv[5],
}
lines = source.read_text(encoding="utf-8").splitlines() if source.exists() else []
keys = set()
out = []
for line in lines:
    if "=" in line and not line.strip().startswith("#"):
        key = line.split("=", 1)[0].strip()
        if key in needed:
            out.append(f"{key}={needed[key]}")
            keys.add(key)
        else:
            out.append(line)
    else:
        out.append(line)
for key, value in needed.items():
    if key not in keys:
        out.append(f"{key}={value}")
target.write_text("\n".join(out) + "\n", encoding="utf-8")
target.chmod(0o600)
PY
if [ -w "$ENV_FILE" ]; then
  cat "$ENV_TMP" >"$ENV_FILE"
elif sudo -n true 2>/dev/null; then
  sudo install -o root -g ubuntu -m 0640 "$ENV_TMP" "$ENV_FILE"
else
  rm -f "$ENV_TMP"
  echo "Lost write permission to $ENV_FILE; nothing saved." >&2
  exit 1
fi
rm -f "$ENV_TMP"
echo "Saved to $ENV_FILE"

cd "$APP"
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a
"$VENV/bin/python" - <<'PY'
from app.notifier import send_signal_email
ok = send_signal_email(
    "Trade bot email test",
    "If you got this, Paper bot alerts are configured.\nYou will get fills, rejects, disconnects, risk stops, weekly 2FA, and Gateway health checks.",
)
print("TEST_EMAIL_SENT" if ok else "TEST_EMAIL_FAILED")
raise SystemExit(0 if ok else 1)
PY
echo
echo "Done. Check your inbox (and spam)."
