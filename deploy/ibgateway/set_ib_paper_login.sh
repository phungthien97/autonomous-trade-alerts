#!/bin/bash
set -e
CFG=/home/ubuntu/ibc/config.ini
echo
echo "This will set your IBKR PAPER login for the bot."
echo "Do NOT use your live money account here."
echo
IFS= read -r -p "Paper username: " USER
IFS= read -r -s -p "Paper password: " PASS
echo
if [ -z "$USER" ] || [ -z "$PASS" ]; then
  echo "Username or password was empty. Nothing saved."
  exit 1
fi
python3 - "$CFG" "$USER" "$PASS" <<'PY'
from pathlib import Path
import os
import sys
import tempfile
path, user, pw = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
lines = []
for line in path.read_text().splitlines():
    if line.startswith("IbLoginId="):
        lines.append("IbLoginId=" + user)
    elif line.startswith("IbPassword="):
        lines.append("IbPassword=" + pw)
    else:
        lines.append(line)
nl = chr(10)
payload = nl.join(lines) + nl
fd, temp_name = tempfile.mkstemp(prefix=".config.ini.", suffix=".tmp", dir=path.parent)
temp_path = Path(temp_name)
try:
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline=nl) as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_path, path)
except Exception:
    temp_path.unlink(missing_ok=True)
    raise
path.chmod(0o600)
print("Saved.")
if user != user.strip() or pw != pw.strip():
    print("Warning: leading/trailing whitespace was preserved exactly; verify that this is intentional.")
for key in ("IbLoginId", "IbPassword"):
    for line in path.read_text().splitlines():
        if line.startswith(key + "="):
            val = line.split("=", 1)[1]
            print(f"{key}: OK (length {len(val)})")
            break
PY
echo
echo "Saved. Next steps:"
echo "  systemctl restart ibgateway.service"
echo "  # wait ~30-60s"
echo "  ss -ltn | grep 4002"
echo "  systemctl start live-worker.timer"
echo
echo "Done. You can close this window (type: exit)."
