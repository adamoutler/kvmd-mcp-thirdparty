#!/bin/bash
# Install PiKVM Model Context Protocol Plugin (kvmd-mcp-thirdparty)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if command -v rw >/dev/null 2>&1 && awk '$2=="/" && $4~/(^|,)ro(,|$)/{f=1} END{exit !f}' /proc/mounts; then
    rw
    trap 'ro || true' EXIT
fi

echo "[*] Setting up systemd sysusers..."
cp "${SCRIPT_DIR}/systemd/kvmd-mcp.sysusers" /usr/lib/sysusers.d/kvmd-mcp.conf
systemd-sysusers kvmd-mcp.conf || true

echo "[*] Ensuring state directory exists..."
mkdir -p /var/lib/kvmd-mcp
chown kvmd-mcp:kvmd-mcp /var/lib/kvmd-mcp
chmod 700 /var/lib/kvmd-mcp

echo "[*] Building and installing kvmd_mcp Python package..."
cd "${SCRIPT_DIR}"
python -m build --wheel --no-isolation
python -m installer dist/*.whl

echo "[*] Installing PiKVM Extra manifest & nginx context to /usr/share/kvmd/extras/mcp..."
mkdir -p /usr/share/kvmd/extras/mcp
cp "${SCRIPT_DIR}/extras/mcp/manifest.yaml" /usr/share/kvmd/extras/mcp/manifest.yaml
cp "${SCRIPT_DIR}/extras/mcp/nginx.ctx-http.conf" /usr/share/kvmd/extras/mcp/nginx.ctx-http.conf
cp "${SCRIPT_DIR}/extras/mcp/nginx.ctx-server.conf" /usr/share/kvmd/extras/mcp/nginx.ctx-server.conf

echo "[*] Installing Web UI assets to /usr/share/kvmd/web/extras/mcp..."
mkdir -p /usr/share/kvmd/web/extras/mcp/admin
cp "${SCRIPT_DIR}/web/extras/mcp/admin/index.html" /usr/share/kvmd/web/extras/mcp/admin/index.html
cp "${SCRIPT_DIR}/web/extras/mcp/admin/mcp.css" /usr/share/kvmd/web/extras/mcp/admin/mcp.css
cp "${SCRIPT_DIR}/web/extras/mcp/admin/mcp.js" /usr/share/kvmd/web/extras/mcp/admin/mcp.js
cp "${SCRIPT_DIR}/web/extras/mcp/admin/mcp.svg" /usr/share/kvmd/web/extras/mcp/admin/mcp.svg

mkdir -p /usr/share/kvmd/web/extras/mcp/approve
cp "${SCRIPT_DIR}/web/extras/mcp/approve/index.html" /usr/share/kvmd/web/extras/mcp/approve/index.html
cp "${SCRIPT_DIR}/web/extras/mcp/approve/approve.css" /usr/share/kvmd/web/extras/mcp/approve/approve.css
cp "${SCRIPT_DIR}/web/extras/mcp/approve/approve.js" /usr/share/kvmd/web/extras/mcp/approve/approve.js

echo "[*] Installing and enabling kvmd-mcp.service..."
cp "${SCRIPT_DIR}/systemd/kvmd-mcp.service" /usr/lib/systemd/system/kvmd-mcp.service
systemctl daemon-reload
rm -f /run/kvmd-mcp/mcp.sock /run/kvmd-mcp/admin.sock

if systemctl is-active --quiet kvmd.service; then
    echo "[*] Restarting kvmd.service for group membership refresh..."
    systemctl restart kvmd.service || true
fi

systemctl enable --now kvmd-mcp.service
systemctl restart kvmd-mcp.service

echo "[*] Regenerating nginx config and reloading kvmd-nginx.service..."
if [ -x /usr/bin/kvmd-nginx-mkconf ]; then
    /usr/bin/kvmd-nginx-mkconf /etc/kvmd/nginx/nginx.conf.mako /run/kvmd/nginx.conf
fi
systemctl reload-or-restart kvmd-nginx.service

echo "[+] PiKVM MCP Plugin installed successfully!"
