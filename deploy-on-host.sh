#!/bin/bash
# Run ON a host: sets up ~/pc-mcp (venv, secrets, systemd user service).
# Required env: PCMCP_BASE_URL. Optional: PCMCP_PORT (default 18766), PCMCP_NAME.
set -euo pipefail
BASE_URL="${PCMCP_BASE_URL:?PCMCP_BASE_URL required}"
LOCAL_PORT="${PCMCP_PORT:-18766}"
NAME="${PCMCP_NAME:-pc-control}"
cd ~/pc-mcp
python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q fastmcp argon2-cffi
[ -f secret.key ] || head -c 32 /dev/urandom | base64 > secret.key
if [ ! -f login.hash ]; then
  .venv/bin/python - <<'PYEOF'
import secrets
from argon2 import PasswordHasher
pw = secrets.token_urlsafe(24)
open("login-password.txt", "w").write(pw + "\n")
open("login.hash", "w").write(PasswordHasher().hash(pw) + "\n")
PYEOF
  chmod 600 login-password.txt login.hash secret.key
fi
USERID=$(id -u)
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/pc-mcp.service <<EOF
[Unit]
Description=PC control MCP server (OAuth)
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/home/ryu/pc-mcp
ExecStart=/home/ryu/pc-mcp/.venv/bin/python /home/ryu/pc-mcp/server.py
Restart=on-failure
RestartSec=3
Environment=PCMCP_BASE_URL=${BASE_URL}
Environment=PCMCP_HOST=127.0.0.1
Environment=PCMCP_PORT=${LOCAL_PORT}
Environment=PCMCP_NAME=${NAME}
Environment=PCMCP_ROOT_PATH=${PCMCP_ROOT_PATH:-}
Environment=XDG_RUNTIME_DIR=/run/user/${USERID}
Environment=WAYLAND_DISPLAY=wayland-0
Environment=DISPLAY=:0
Environment=DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/${USERID}/bus

[Install]
WantedBy=default.target
EOF
# KillMode=process: commands launched through the MCP server (long-lived
# dev servers, downloads) live in this unit's cgroup. Restarting the MCP
# server must not take them down with it.
mkdir -p ~/.config/systemd/user/pc-mcp.service.d
cat > ~/.config/systemd/user/pc-mcp.service.d/killmode.conf <<'KMEOF'
[Service]
KillMode=process
KMEOF
systemctl --user daemon-reload
systemctl --user enable --now pc-mcp
sleep 3
systemctl --user --no-pager status pc-mcp | head -6
curl -s -o /dev/null -w "login page HTTP %{http_code}\n" "http://127.0.0.1:${LOCAL_PORT}/login"
