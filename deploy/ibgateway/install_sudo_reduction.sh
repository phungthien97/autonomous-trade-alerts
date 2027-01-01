#!/usr/bin/env bash
# One-time transition from cloud-init passwordless sudo to scoped polkit
# service control. This script intentionally requires the pre-existing broad
# sudo permission; after success, routine application automation must not need
# sudo at all.
set -euo pipefail

APP_ROOT=${APP_ROOT:-/opt/autonomous-trade-alerts}
STATE_ROOT=${STATE_ROOT:-/var/lib/autonomous-trade-alerts/paper}
RULE_SOURCE="$APP_ROOT/deploy/ibgateway/51-autonomous-trade-alerts.rules"
RULE_DEST=/etc/polkit-1/rules.d/51-autonomous-trade-alerts.rules
SUDOERS_FILE=/etc/sudoers.d/90-cloud-init-users
BACKUP_DIR=/var/backups/autonomous-trade-alerts-sudo-reduction
TEST_TIMER=picker-summary.timer

log() { printf '[sudo-reduction] %s\n' "$*"; }
fail() { printf '[sudo-reduction] ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -un)" = "ubuntu" ] || fail "run as the ubuntu operator user, not root"
[ "${CONFIRM_SUDO_REDUCTION:-}" = "YES" ] || \
  fail "set CONFIRM_SUDO_REDUCTION=YES after verifying SSH key recovery and scoped polkit behavior"
[ -f "$RULE_SOURCE" ] || fail "missing polkit rule source $RULE_SOURCE"
command -v visudo >/dev/null || fail "visudo is required"
sudo -n true 2>/dev/null || fail "this transition requires the existing passwordless sudo permission"

install_polkit_rule() {
  log "installing scoped polkit service-control rule"
  sudo install -d -o root -g root -m 0755 /etc/polkit-1/rules.d
  if [ -f "$RULE_DEST" ] && ! cmp -s "$RULE_SOURCE" "$RULE_DEST"; then
    sudo cp -a "$RULE_DEST" "$RULE_DEST.pre-autonomous.$(date -u +%Y%m%dT%H%M%SZ)"
  fi
  sudo install -o root -g root -m 0644 "$RULE_SOURCE" "$RULE_DEST"
  sleep 1
}

verify_scoped_service_control() {
  log "verifying exact unprivileged start/stop delegation with $TEST_TIMER"
  if ! systemctl stop "$TEST_TIMER" 2>/dev/null; then
    fail "unprivileged stop of $TEST_TIMER is not delegated; refusing sudo reduction"
  fi
  if ! systemctl start "$TEST_TIMER" 2>/dev/null; then
    sudo systemctl start "$TEST_TIMER" 2>/dev/null || true
    fail "unprivileged start of $TEST_TIMER is not delegated; refusing sudo reduction"
  fi
  systemctl is-active --quiet "$TEST_TIMER" || fail "$TEST_TIMER did not return to active state"
  if systemctl daemon-reload >/dev/null 2>&1; then
    fail "unprivileged daemon-reload is unexpectedly allowed; refusing to treat the delegation as narrowly scoped"
  fi
  log "scoped service control verified; daemon-reload remains denied"
}

remove_passwordless_sudo() {
  local stamp tmp filtered backup
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  backup="$BACKUP_DIR/90-cloud-init-users.$stamp"
  tmp=$(mktemp)
  filtered=$(mktemp)

  log "backing up $SUDOERS_FILE"
  sudo install -d -o root -g root -m 0700 "$BACKUP_DIR"
  sudo cp -a "$SUDOERS_FILE" "$backup"
  sudo chmod 0600 "$backup"

  sudo cat "$SUDOERS_FILE" >"$tmp"
  grep -v -E '^ubuntu[[:space:]]+ALL=\(ALL\)[[:space:]]+NOPASSWD:[[:space:]]*ALL[[:space:]]*$' "$tmp" >"$filtered" || true
  if cmp -s "$tmp" "$filtered"; then
    rm -f "$tmp" "$filtered"
    fail "did not find the exact ubuntu NOPASSWD rule; refusing manual sudoers edits"
  fi

  if ! visudo -cf "$filtered" >/dev/null 2>&1; then
    rm -f "$tmp" "$filtered"
    fail "replacement sudoers fragment failed visudo validation"
  fi

  log "removing only the exact ubuntu passwordless-sudo rule"
  sudo install -o root -g root -m 0440 "$filtered" "$SUDOERS_FILE"
  rm -f "$tmp" "$filtered"

  if sudo -n true 2>/dev/null; then
    sudo cp -a "$backup" "$SUDOERS_FILE" 2>/dev/null || true
    fail "noninteractive sudo still works after replacement; attempted backup restore"
  fi
  log "passwordless sudo removed; backup retained at $backup"

  mkdir -p "$STATE_ROOT"
  python3 - "$STATE_ROOT" "$backup" <<'PY'
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
root = Path(sys.argv[1])
payload = {
    "completed_at_utc": datetime.now(timezone.utc).isoformat(),
    "removed_rule": "ubuntu ALL=(ALL) NOPASSWD:ALL",
    "sudoers_backup": sys.argv[2],
    "service_control": "scoped polkit start/stop/restart rules",
}
path = root / "sudo-reduction.json"
path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
print(path)
PY
}

install_polkit_rule
verify_scoped_service_control
remove_passwordless_sudo
verify_scoped_service_control

log "SUDO_REDUCTION_OK"
