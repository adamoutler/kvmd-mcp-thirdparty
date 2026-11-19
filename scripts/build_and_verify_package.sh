#!/bin/bash
# Reproducible Local & CI Packaging Verification Script for kvmd-mcp-thirdparty
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${SCRIPT_DIR}"

echo "========================================================================"
echo " Stage 1: Static Analysis & Strict Type Checking"
echo "========================================================================"
uv run ruff check kvmd_mcp tests
uv run mypy --strict kvmd_mcp

echo "========================================================================"
echo " Stage 2: Shell & Pacman Script Syntax Validation"
echo "========================================================================"
bash -n install.sh uninstall.sh kvmd-mcp-thirdparty.install PKGBUILD

echo "========================================================================"
echo " Stage 3: Python Wheel Build"
echo "========================================================================"
mkdir -p dist build/pkgdir
rm -rf build/pkgdir/* dist/*.whl dist/*.tar.zst dist/pkgdir-manifest.txt
uv build --wheel --out-dir dist/

WHEEL_PATH=$(ls -t dist/*.whl | head -n 1)
echo "[+] Built wheel: ${WHEEL_PATH}"

echo "========================================================================"
echo " Stage 4: Simulating Arch Linux ARM PKGBUILD package() Staging Tree"
echo "========================================================================"
PKGDIR="${SCRIPT_DIR}/build/pkgdir"

# 1. Systemd service and sysusers
mkdir -p "${PKGDIR}/usr/lib/systemd/system" "${PKGDIR}/usr/lib/sysusers.d"
install -Dm644 systemd/kvmd-mcp.service "${PKGDIR}/usr/lib/systemd/system/kvmd-mcp.service"
install -Dm644 systemd/kvmd-mcp.sysusers "${PKGDIR}/usr/lib/sysusers.d/kvmd-mcp.conf"

# 2. Extras manifest and nginx context configs
mkdir -p "${PKGDIR}/usr/share/kvmd/extras/mcp"
install -Dm644 extras/mcp/manifest.yaml "${PKGDIR}/usr/share/kvmd/extras/mcp/manifest.yaml"
install -Dm644 extras/mcp/nginx.ctx-http.conf "${PKGDIR}/usr/share/kvmd/extras/mcp/nginx.ctx-http.conf"
install -Dm644 extras/mcp/nginx.ctx-server.conf "${PKGDIR}/usr/share/kvmd/extras/mcp/nginx.ctx-server.conf"

# 3. Web UI assets (Admin Console & Approve Code-Entry UI)
mkdir -p "${PKGDIR}/usr/share/kvmd/web/extras/mcp/admin"
mkdir -p "${PKGDIR}/usr/share/kvmd/web/extras/mcp/approve"
install -Dm644 web/extras/mcp/admin/index.html "${PKGDIR}/usr/share/kvmd/web/extras/mcp/admin/index.html"
install -Dm644 web/extras/mcp/admin/mcp.css "${PKGDIR}/usr/share/kvmd/web/extras/mcp/admin/mcp.css"
install -Dm644 web/extras/mcp/admin/mcp.js "${PKGDIR}/usr/share/kvmd/web/extras/mcp/admin/mcp.js"
install -Dm644 web/extras/mcp/admin/mcp.svg "${PKGDIR}/usr/share/kvmd/web/extras/mcp/admin/mcp.svg"

install -Dm644 web/extras/mcp/approve/index.html "${PKGDIR}/usr/share/kvmd/web/extras/mcp/approve/index.html"
install -Dm644 web/extras/mcp/approve/approve.css "${PKGDIR}/usr/share/kvmd/web/extras/mcp/approve/approve.css"
install -Dm644 web/extras/mcp/approve/approve.js "${PKGDIR}/usr/share/kvmd/web/extras/mcp/approve/approve.js"

# 4. State directory (mode 0700)
mkdir -p "${PKGDIR}/var/lib/kvmd-mcp"
chmod 700 "${PKGDIR}/var/lib/kvmd-mcp"

# 5. Extract built Python wheel to site-packages
SITEDIR="${PKGDIR}/usr/lib/python3.14/site-packages"
mkdir -p "${SITEDIR}"
unzip -q -o "${WHEEL_PATH}" -d "${SITEDIR}"

# Install console script entrypoints to /usr/bin/
mkdir -p "${PKGDIR}/usr/bin"
cat <<'EOF' > "${PKGDIR}/usr/bin/kvmd-mcp"
#!/usr/bin/python3
import sys
from kvmd_mcp.server import main
if __name__ == '__main__':
    sys.exit(main())
EOF
chmod 755 "${PKGDIR}/usr/bin/kvmd-mcp"

cat <<'EOF' > "${PKGDIR}/usr/bin/kvmd-mcp-mkconf"
#!/usr/bin/python3
import sys
from kvmd_mcp.mkconf import main
if __name__ == '__main__':
    sys.exit(main())
EOF
chmod 755 "${PKGDIR}/usr/bin/kvmd-mcp-mkconf"

echo "========================================================================"
echo " Stage 5: Security Auditing Staging Tree (Zero Leakage Checks)"
echo "========================================================================"
# Ensure no test files, stubs, git files, or secrets leaked into pkgdir
FORBIDDEN=(
    "tests"
    "pikvm_share_stub"
    ".coverage"
    ".git"
    "tokens.json"
    ".pytest_cache"
)

for item in "${FORBIDDEN[@]}"; do
    if find "${PKGDIR}" -name "*${item}*" | grep -q .; then
        echo "[-] ERROR: Forbidden pattern '${item}' detected in staged package!"
        find "${PKGDIR}" -name "*${item}*"
        exit 1
    fi
done
echo "[+] Zero test or credential leakage verified."

echo "========================================================================"
echo " Stage 6: Generating Staging Manifest & Arch Package Root Archive"
echo "========================================================================"
MANIFEST="${SCRIPT_DIR}/dist/pkgdir-manifest.txt"
(
    cd "${PKGDIR}"
    find . -type f -exec ls -la {} + | sort -k9
) > "${MANIFEST}"

echo "[+] Staging manifest generated at ${MANIFEST} ($(wc -l < "${MANIFEST}") files)"

ARCHIVE="${SCRIPT_DIR}/dist/kvmd-mcp-thirdparty-pkgroot.tar.zst"
tar --zstd -cf "${ARCHIVE}" -C "${PKGDIR}" .
echo "[+] Package root archive created: ${ARCHIVE} ($(du -h "${ARCHIVE}" | cut -f1))"

echo "========================================================================"
echo " [SUCCESS] All verification, staging, and packaging stages passed!"
echo "========================================================================"
