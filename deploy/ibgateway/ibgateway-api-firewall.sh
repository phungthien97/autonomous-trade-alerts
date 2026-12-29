#!/usr/bin/env bash
# Idempotently block public-interface access to the IB Gateway API port.
# localhost and tailscale0 are intentionally not matched by these rules.
set -euo pipefail

PUBLIC_IFACE="${IBGW_PUBLIC_IFACE:-ens3}"
API_PORT="${IBGW_API_PORT:-4002}"

v4_exists() {
  iptables -C INPUT -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP 2>/dev/null
}

v6_exists() {
  ip6tables -C INPUT -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP 2>/dev/null
}

start() {
  if ! v4_exists; then
    iptables -I INPUT 1 -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP
  fi

  if command -v ip6tables >/dev/null 2>&1 && ! v6_exists; then
    ip6tables -I INPUT 1 -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP
  fi
}

stop() {
  while v4_exists; do
    iptables -D INPUT -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP
  done

  if command -v ip6tables >/dev/null 2>&1; then
    while v6_exists; do
      ip6tables -D INPUT -i "$PUBLIC_IFACE" -p tcp --dport "$API_PORT" -j DROP
    done
  fi
}

status() {
  echo "IPv4 INPUT rules for ${PUBLIC_IFACE}:${API_PORT}:"
  iptables -vnL INPUT --line-numbers 2>/dev/null | grep -E "DROP.*${PUBLIC_IFACE}.*tcp dpt:${API_PORT}" || true
  echo "IPv6 INPUT rules for ${PUBLIC_IFACE}:${API_PORT}:"
  ip6tables -vnL INPUT --line-numbers 2>/dev/null | grep -E "DROP.*${PUBLIC_IFACE}.*tcp dpt:${API_PORT}" || true
}

case "${1:-start}" in
  start) start ;;
  stop) stop ;;
  status) status ;;
  *)
    echo "usage: $0 {start|stop|status}" >&2
    exit 2
    ;;
esac
