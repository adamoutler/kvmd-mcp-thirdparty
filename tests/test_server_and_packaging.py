"""Unit, security, and packaging tests for dual-socket server, mkconf, nginx, and Arch packaging."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import zipfile
from pathlib import Path

import aiohttp
import pytest

from kvmd_mcp.config import ServerConfig
from kvmd_mcp.mkconf import generate_nginx_conf
from kvmd_mcp.mkconf import main as mkconf_main
from kvmd_mcp.server import DualSocketServer


@pytest.fixture
async def running_dual_server(tmp_path: Path):
    """Fixture providing a running DualSocketServer instance bound to temporary Unix sockets."""
    mcp_sock = tmp_path / "mcp.sock"
    admin_sock = tmp_path / "admin.sock"
    kvmd_sock = tmp_path / "kvmd.sock"
    pst_sock = tmp_path / "pst.sock"
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    config = ServerConfig(
        mcp_unix=str(mcp_sock),
        admin_unix=str(admin_sock),
        kvmd_unix=str(kvmd_sock),
        pst_unix=str(pst_sock),
        state_dir=str(state_dir),
        dedicated_port=8443,
    )

    repo_root = Path(__file__).resolve().parent.parent
    web_root = repo_root / "web" / "extras" / "mcp"

    server = DualSocketServer(config=config, web_root=web_root)
    await server.start()

    yield {
        "server": server,
        "mcp_sock": mcp_sock,
        "admin_sock": admin_sock,
        "config": config,
    }

    await server.stop()


@pytest.mark.asyncio
async def test_positive_dual_socket_boot_and_content_negotiation(
    running_dual_server: dict[str, object],
    tmp_path: Path,
) -> None:
    """Verify dual Unix domain sockets start with 0o660 permissions and content-negotiated /."""
    mcp_sock = Path(str(running_dual_server["mcp_sock"]))
    admin_sock = Path(str(running_dual_server["admin_sock"]))

    # 1. Verify 0o660 socket permissions
    assert mcp_sock.exists()
    assert admin_sock.exists()
    mcp_mode = stat.S_IMODE(os.stat(mcp_sock).st_mode)
    admin_mode = stat.S_IMODE(os.stat(admin_sock).st_mode)
    assert mcp_mode == 0o660
    assert admin_mode == 0o660

    # 2. Query mcp.sock with aiohttp.UnixConnector
    connector = aiohttp.UnixConnector(path=str(mcp_sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        # GET / with Accept: text/html returns Approval UI HTML
        async with session.get(
            "http://localhost/", headers={"Accept": "text/html", "Host": "localhost"}
        ) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers.get("Content-Type", "")
            body = await resp.text()
            assert "PiKVM" in body
            assert "approval-code" in body or "code" in body.lower()

        # POST / with JSON dispatches to MCP (401 WWW-Authenticate)
        async with session.post(
            "http://localhost/",
            headers={"Host": "localhost"},
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        ) as resp:
            assert resp.status == 401
            assert "WWW-Authenticate" in resp.headers
            assert "Bearer" in resp.headers["WWW-Authenticate"]

        # GET / with Accept: text/event-stream dispatches to MCP SSE stream (401 Unauthorized)
        async with session.get(
            "http://localhost/",
            headers={"Accept": "text/event-stream", "Host": "localhost"},
        ) as resp:
            assert resp.status == 401
            assert "WWW-Authenticate" in resp.headers

        # Unstripped /extras/mcp routes also return 200 OK on mcp.sock
        async with session.get(
            "http://localhost/extras/mcp/llms.txt", headers={"Host": "localhost"}
        ) as resp:
            assert resp.status == 200
            assert "PiKVM" in (await resp.text())

        async with session.get(
            "http://localhost/extras/mcp/.well-known/oauth-protected-resource",
            headers={"Host": "localhost"},
        ) as resp:
            assert resp.status == 200
            meta = await resp.json()
            assert "resource" in meta

        async with session.get(
            "http://localhost/extras/mcp/approve",
            headers={"Accept": "text/html", "Host": "localhost"},
        ) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers.get("Content-Type", "")

    # 3. Test mkconf dual-stack generation
    conf_ipv6 = generate_nginx_conf(port=8443, ipv6=True, disabled=False)
    assert "listen 0.0.0.0:8443 ssl;" in conf_ipv6
    assert "listen [::]:8443 ssl;" in conf_ipv6
    assert "location / {" in conf_ipv6
    assert "location /mcp {" in conf_ipv6

    conf_no_ipv6 = generate_nginx_conf(port=8443, ipv6=False, disabled=False)
    assert "listen 0.0.0.0:8443 ssl;" in conf_no_ipv6
    assert "listen [::]" not in conf_no_ipv6

    conf_disabled = generate_nginx_conf(disabled=True)
    assert "disabled" in conf_disabled
    assert "server {" not in conf_disabled

    # Test CLI execution
    out_file = tmp_path / "test-nginx.conf"
    mkconf_main(["--output", str(out_file), "--port", "9443", "--no-ipv6"])
    assert out_file.exists()
    out_text = out_file.read_text(encoding="utf-8")
    assert "listen 0.0.0.0:9443 ssl;" in out_text
    assert "listen [::]" not in out_text


@pytest.mark.asyncio
async def test_negative_security_socket_isolation_and_nginx_rules(
    running_dual_server: dict[str, object],
) -> None:
    """Verify admin routes are absent on mcp.sock and validate nginx.ctx-server.conf security."""
    mcp_sock = Path(str(running_dual_server["mcp_sock"]))

    # 1. Admin endpoints must return 404 on mcp.sock
    connector = aiohttp.UnixConnector(path=str(mcp_sock))
    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.get("http://localhost/status", headers={"Host": "localhost"}) as resp:
            assert resp.status == 404

        async with session.post(
            "http://localhost/tokens/bearer", headers={"Host": "localhost"}
        ) as resp:
            assert resp.status == 404

        async with session.get(
            "http://localhost/audit/logs", headers={"Host": "localhost"}
        ) as resp:
            assert resp.status == 404

    # 2. Inspect extras/mcp/nginx.ctx-server.conf for security invariants
    repo_root = Path(__file__).resolve().parent.parent
    nginx_conf_path = repo_root / "extras" / "mcp" / "nginx.ctx-server.conf"
    assert nginx_conf_path.is_file()

    content = nginx_conf_path.read_text(encoding="utf-8")

    # Parse all location definitions: location <path> { ... }
    location_regex = re.compile(r"location\s+([^{\s]+)\s*\{([^}]*)\}", re.DOTALL)
    matches = location_regex.findall(content)
    assert len(matches) > 0, "No location directives found in nginx.ctx-server.conf"

    public_locations = [
        "/.well-known/oauth-authorization-server",
        "/.well-known/oauth-protected-resource",
        "/.well-known/openid-configuration",
        "/extras/mcp/.well-known/",
        "/extras/mcp/llms.txt",
        "/extras/mcp/oauth/",
        "/extras/mcp/approve",
        "/extras/mcp/mcp",
        "/extras/mcp",
    ]

    for loc_path, loc_body in matches:
        # Rule 1: Every location MUST start with /extras/mcp or RFC 8414/9728 /.well-known/oauth-*
        assert loc_path.startswith("/extras/mcp") or loc_path.startswith(
            "/.well-known/"
        ), f"Location {loc_path} violates Rule 1 (does not start with /extras/mcp or /.well-known/)"

        # Rule 4: Public locations must strip Basic Auth
        if loc_path in public_locations:
            assert (
                "auth_request off;" in loc_body
            ), f"Public location {loc_path} missing auth_request off;"
            assert (
                "auth_basic off;" in loc_body
            ), f"Public location {loc_path} missing auth_basic off;"

        # Admin locations must NOT strip Basic Auth
        if "/admin/" in loc_path:
            assert (
                "auth_request off;" not in loc_body
            ), f"Admin location {loc_path} unexpectedly has auth_request off;"


def test_boundary_wheel_contents_and_shell_syntax() -> None:
    """Verify clean wheel contents (no tests/ or test stubs) and shell script syntax."""
    repo_root = Path(__file__).resolve().parent.parent

    # 1. Build wheel using uv build --wheel
    build_res = subprocess.run(
        ["uv", "build", "--wheel"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    assert build_res.returncode == 0, f"uv build failed: {build_res.stderr}"

    # Locate generated wheel in dist/
    dist_dir = repo_root / "dist"
    wheels = list(dist_dir.glob("*.whl"))
    assert len(wheels) > 0, "No wheel files found in dist/"
    latest_wheel = sorted(wheels, key=os.path.getmtime)[-1]

    with zipfile.ZipFile(latest_wheel, "r") as zf:
        namelist = zf.namelist()
        # Assert tests/ and pikvm_share_stub are excluded from the wheel
        for name in namelist:
            assert not name.startswith("tests/"), f"Found forbidden test file in wheel: {name}"
            assert (
                "pikvm_share_stub" not in name
            ), f"Found forbidden test stub in wheel: {name}"

        # Assert core module files are included
        assert any(
            name.startswith("kvmd_mcp/server.py") for name in namelist
        ), "server.py missing from wheel"
        assert any(
            name.startswith("kvmd_mcp/mkconf.py") for name in namelist
        ), "mkconf.py missing from wheel"

    # 2. Shell syntax validation (bash -n)
    scripts = [
        repo_root / "install.sh",
        repo_root / "uninstall.sh",
        repo_root / "kvmd-mcp-thirdparty.install",
        repo_root / "PKGBUILD",
    ]
    for script in scripts:
        assert script.is_file(), f"Script {script} not found"
        proc = subprocess.run(
            ["bash", "-n", str(script)],
            capture_output=True,
            text=True,
        )
        assert proc.returncode == 0, f"bash -n failed on {script.name}: {proc.stderr}"
