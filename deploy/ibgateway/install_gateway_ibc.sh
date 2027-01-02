#!/usr/bin/env bash
set -euo pipefail

IB_GATEWAY_VERSION="10.50.1e"
IB_GATEWAY_INSTALLER="ibgateway-${IB_GATEWAY_VERSION}-standalone-linux-x64.sh"
IB_GATEWAY_SHA256="6c55775003698accc78b52df49092128143f1360fdef4f52cce977a1d377d28f"
IB_GATEWAY_URL="https://github.com/gnzsnz/ib-gateway-docker/releases/download/ibgateway-stable%4010.50.1e/${IB_GATEWAY_INSTALLER}"
IB_GATEWAY_MAJOR="1050"
IB_GATEWAY_BUILD="Build ${IB_GATEWAY_VERSION}"

IBC_VERSION="3.24.2"
IBC_ARCHIVE="IBCLinux-${IBC_VERSION}.zip"
IBC_SHA256="cc097ca1dfa75413a5fbe02e4743050af15f3308eb6a97c769b3cff9850c80c5"
IBC_JAR_SHA256="ba4a359e7c55ad000074fb71a10323eb0886764fef45b1fe4d164a47b2a78365"
IBC_URL="https://github.com/IbcAlpha/IBC/releases/download/${IBC_VERSION}/${IBC_ARCHIVE}"

fail() {
  echo "ERROR: $*" >&2
  exit 1
}

[[ "$(id -un)" == "ubuntu" ]] || fail "run as the ubuntu service user, not root"

sha256_of() {
  sha256sum "$1" | awk '{print $1}'
}

verify_sha256() {
  local path="$1"
  local expected="$2"
  local actual
  actual="$(sha256_of "$path")"
  [[ "$actual" == "$expected" ]] || fail "SHA-256 mismatch for $path: got $actual, expected $expected"
}

download_verified() {
  local url="$1"
  local dest="$2"
  local expected="$3"
  if [[ -f "$dest" ]] && [[ "$(sha256_of "$dest")" == "$expected" ]]; then
    echo "Using cached verified artifact: $dest"
    return
  fi
  local tmp="${dest}.tmp"
  rm -f "$tmp"
  echo "Downloading pinned artifact: $url"
  wget -q -O "$tmp" "$url" || fail "download failed: $url"
  verify_sha256 "$tmp" "$expected"
  mv "$tmp" "$dest"
}

mkdir -p "$HOME/downloads" "$HOME/ibc" "$HOME/Jts"
cd "$HOME/downloads"

echo "=== Installing pinned IB Gateway ${IB_GATEWAY_VERSION} ==="
download_verified "$IB_GATEWAY_URL" "$IB_GATEWAY_INSTALLER" "$IB_GATEWAY_SHA256"
chmod +x "$IB_GATEWAY_INSTALLER"
ls -lh "$IB_GATEWAY_INSTALLER"

if [[ ! -f "$HOME/Jts/ibgateway/$IB_GATEWAY_MAJOR/.install4j/i4jparams.conf" ]]; then
  echo "=== Installing IB Gateway (silent) ==="
  "./$IB_GATEWAY_INSTALLER" -q -dir "$HOME/Jts/ibgateway" || "./$IB_GATEWAY_INSTALLER" -q
fi

grep -Fq "$IB_GATEWAY_BUILD" "$HOME/Jts/ibgateway/$IB_GATEWAY_MAJOR/.install4j/i4jparams.conf" \
  || fail "installed IB Gateway build does not match $IB_GATEWAY_BUILD"

echo "Jts tree:"
find "$HOME/Jts" -maxdepth 4 \( -type d -o -name 'ibgateway*' -o -name '*.vmoptions' \) 2>/dev/null | head -50

echo "=== Installing pinned IBC ${IBC_VERSION} ==="
download_verified "$IBC_URL" "$IBC_ARCHIVE" "$IBC_SHA256"
[[ ! -L /opt/ibc ]] || fail "/opt/ibc must not be a symlink"
if [[ ! -d /opt/ibc ]]; then
  mkdir /opt/ibc 2>/dev/null || fail "prepare /opt/ibc first as host administrator: install -d -o ubuntu -g ubuntu /opt/ibc"
fi
[[ -w /opt/ibc ]] || fail "/opt/ibc must be writable by ubuntu; repair with: chown ubuntu:ubuntu /opt/ibc"
extract_dir="$(mktemp -d)"
trap 'rm -rf "$extract_dir"' EXIT
unzip -q -o "$IBC_ARCHIVE" -d "$extract_dir"
[[ "$(cat "$extract_dir/version" 2>/dev/null)" == "$IBC_VERSION" ]] \
  || fail "downloaded IBC version does not match $IBC_VERSION"
verify_sha256 "$extract_dir/IBC.jar" "$IBC_JAR_SHA256"
find /opt/ibc -mindepth 1 -maxdepth 1 -exec rm -rf {} +
cp -a "$extract_dir"/. /opt/ibc/
chmod -R a+rX /opt/ibc
find /opt/ibc -name "*.sh" -exec chmod +x {} \;

[[ "$(cat /opt/ibc/version 2>/dev/null)" == "$IBC_VERSION" ]] \
  || fail "installed IBC version does not match $IBC_VERSION"
verify_sha256 /opt/ibc/IBC.jar "$IBC_JAR_SHA256"
ls -la /opt/ibc | head -30

# Seed IBC config template (credentials filled later on the host only)
if [[ ! -f "$HOME/ibc/config.ini" ]]; then
  if [[ -f /opt/ibc/config.ini ]]; then
    cp /opt/ibc/config.ini "$HOME/ibc/config.ini"
  elif [[ -f /opt/ibc/IBC/config.ini ]]; then
    cp /opt/ibc/IBC/config.ini "$HOME/ibc/config.ini"
  else
    config_template="$(find /opt/ibc -name config.ini | head -1)"
    [[ -n "$config_template" ]] || fail "no IBC config.ini template found"
    cp "$config_template" "$HOME/ibc/config.ini"
  fi
fi

if [[ ! -f "$HOME/ibc/gatewaystart.sh" ]]; then
  launcher_tmp="$(mktemp "$HOME/ibc/gatewaystart.sh.XXXXXX")"
  cp /opt/ibc/gatewaystart.sh "$launcher_tmp"
  python3 - "$launcher_tmp" "$HOME" "$IB_GATEWAY_MAJOR" <<'PYSTART'
from pathlib import Path
import sys
path = Path(sys.argv[1])
home = sys.argv[2]
major = sys.argv[3]
replacements = {
    "TWS_MAJOR_VRSN": major,
    "IBC_INI": f"{home}/ibc/config.ini",
    "TRADING_MODE": "paper",
    "IBC_PATH": "/opt/ibc",
    "TWS_PATH": f"{home}/Jts",
    "LOG_PATH": f"{home}/ibc/logs",
    "APP": "GATEWAY",
}
lines = path.read_text(encoding="utf-8").splitlines()
seen = set()
out = []
for line in lines:
    key = line.split("=", 1)[0] if "=" in line else ""
    if key in replacements:
        out.append(f"{key}={replacements[key]}")
        seen.add(key)
    else:
        out.append(line)
missing = sorted(set(replacements) - seen)
if missing:
    raise SystemExit(f"gatewaystart.sh template missing keys: {', '.join(missing)}")
path.write_text("\n".join(out) + "\n", encoding="utf-8")
path.chmod(0o755)
PYSTART
  mv "$launcher_tmp" "$HOME/ibc/gatewaystart.sh"
fi

grep -qx "TWS_MAJOR_VRSN=$IB_GATEWAY_MAJOR" "$HOME/ibc/gatewaystart.sh" \
  || fail "home gatewaystart.sh does not use TWS_MAJOR_VRSN=$IB_GATEWAY_MAJOR"
grep -qx "TRADING_MODE=paper" "$HOME/ibc/gatewaystart.sh" \
  || fail "home gatewaystart.sh does not use TRADING_MODE=paper"
[[ -x "$HOME/ibc/gatewaystart.sh" ]] || fail "home gatewaystart.sh is not executable"

# New host builds must not inherit IBC's unsafe incoming-dialog auto-acceptance.
if [[ -f "$HOME/ibc/config.ini" ]]; then
  python3 - "$HOME/ibc/config.ini" <<'PYCFG'
from pathlib import Path
import sys
path = Path(sys.argv[1])
replacement = "AcceptIncomingConnectionAction=reject"
lines = path.read_text(encoding="utf-8").splitlines()
out = []
found = False
for line in lines:
    if line.startswith("AcceptIncomingConnectionAction="):
        out.append(replacement)
        found = True
    else:
        out.append(line)
if not found:
    out.append(replacement)
path.write_text("\n".join(out) + "\n", encoding="utf-8")
path.chmod(0o600)
PYCFG
fi

echo "DONE pinned IB Gateway $IB_GATEWAY_VERSION / IBC $IBC_VERSION"
