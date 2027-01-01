#!/bin/bash
# Idempotent host-access hardening helper for the trading VPS.
# Apply mode deliberately requires an explicit confirmation because SSH mistakes can lock out operators.
set -euo pipefail

MODE=${1:-report}
SSHD_DROPIN=/etc/ssh/sshd_config.d/00-autonomous-trade-alerts-hardening.conf
F2B_JAIL=/etc/fail2ban/jail.d/sshd-autonomous.conf

report() {
  echo "passwordauthentication=$(sudo sshd -T 2>/dev/null | awk '$1 == "passwordauthentication" {print $2}')"
  echo "pubkeyauthentication=$(sudo sshd -T 2>/dev/null | awk '$1 == "pubkeyauthentication" {print $2}')"
  echo "kbdinteractiveauthentication=$(sudo sshd -T 2>/dev/null | awk '$1 == "kbdinteractiveauthentication" {print $2}')"
  echo "fail2ban=$(systemctl is-active fail2ban.service 2>/dev/null || echo inactive)"
  if sudo test -f "$SSHD_DROPIN"; then
    echo "sshd_dropin=present"
  else
    echo "sshd_dropin=missing"
  fi
  if sudo test -f "$F2B_JAIL"; then
    echo "fail2ban_sshd_jail=present"
  else
    echo "fail2ban_sshd_jail=missing"
  fi
}

apply() {
  if [ "${CONFIRM_HOST_ACCESS_HARDENING:-}" != "YES" ]; then
    echo "Refusing host hardening without CONFIRM_HOST_ACCESS_HARDENING=YES" >&2
    echo "Verify at least two key-based SSH logins before applying this." >&2
    exit 2
  fi

  export DEBIAN_FRONTEND=noninteractive
  if ! dpkg -s fail2ban >/dev/null 2>&1; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq fail2ban
  fi
  printf '%s\n' '[sshd]' 'enabled = true' 'backend = systemd' | sudo tee "$F2B_JAIL" >/dev/null
  sudo systemctl enable --now fail2ban.service

  backup=/etc/ssh/sshd-config-backup-$(date -u +%Y%m%dT%H%M%SZ)
  sudo mkdir -p "$backup"
  sudo cp -a /etc/ssh/sshd_config "$backup/sshd_config"
  sudo cp -a /etc/ssh/sshd_config.d "$backup/sshd_config.d" 2>/dev/null || true

  printf '%s\n' 'PasswordAuthentication no' 'KbdInteractiveAuthentication no' | sudo tee "$SSHD_DROPIN" >/dev/null
  sudo chmod 0644 "$SSHD_DROPIN"
  if ! sudo sshd -t; then
    sudo rm -f "$SSHD_DROPIN"
    echo "Invalid sshd config; dropped hardening file and left service unchanged" >&2
    exit 1
  fi
  sudo systemctl reload ssh.service
  echo "sshd_config_backup=$backup"
  report
}

case "$MODE" in
  report)
    report
    ;;
  apply)
    apply
    ;;
  *)
    echo "usage: $0 [report|apply]" >&2
    exit 2
    ;;
esac
