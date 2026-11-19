#!/bin/bash
# Uninstall PiKVM Model Context Protocol Plugin (kvmd-mcp-thirdparty)
set -euo pipefail

if command -v rw >/dev/null 2>&1; then
    rw
    trap 'ro || true' EXIT
fi

systemctl disable --now kvmd-mcp.service 2>/dev/null || true
rm -f /usr/lib/systemd/system/kvmd-mcp.service
rm -f /usr/lib/sysusers.d/kvmd-mcp.conf
rm -f /usr/bin/kvmd-mcp /usr/bin/kvmd-mcp-mkconf
rm -rf /usr/lib/python*/site-packages/kvmd_mcp*
rm -rf /usr/share/kvmd/extras/mcp
rm -rf /usr/share/kvmd/web/extras/mcp
rm -rf /run/kvmd-mcp
systemctl daemon-reload

if [ -x /usr/bin/kvmd-nginx-mkconf ]; then
    /usr/bin/kvmd-nginx-mkconf /etc/kvmd/nginx/nginx.conf.mako /run/kvmd/nginx.conf || true
fi
systemctl restart kvmd-nginx.service || true

echo "[+] PiKVM MCP Plugin removed (persisted state in /var/lib/kvmd-mcp was preserved)."
