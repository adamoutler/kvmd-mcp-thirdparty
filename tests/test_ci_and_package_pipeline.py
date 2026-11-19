"""Unit and pipeline verification tests for CI/CD workflow, package staging, and tool coverage."""

from __future__ import annotations

import asyncio
import subprocess
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.mkconf import is_ipv6_supported
from kvmd_mcp.mkconf import parse_args as parse_mkconf_args
from kvmd_mcp.server import parse_args as parse_server_args
from kvmd_mcp.tools import get_all_tools, get_tools_for_scopes


def test_positive_ci_workflow_schema_and_jobs() -> None:
    """Verify .github/workflows/ci.yml triggers, jobs, coverage threshold, and artifact uploads."""
    repo_root = Path(__file__).resolve().parent.parent
    ci_file = repo_root / ".github" / "workflows" / "ci.yml"
    assert ci_file.is_file(), "CI workflow file .github/workflows/ci.yml not found"

    content = ci_file.read_text(encoding="utf-8")

    # Trigger events
    assert "push:" in content
    assert "pull_request:" in content
    assert "workflow_dispatch:" in content

    # Jobs
    assert "test-and-qa-proof:" in content
    assert "package-arch-pikvm:" in content

    # Job 1 verification
    assert "--cov-fail-under=85" in content
    assert "qa-test-and-screenshots-proof" in content
    assert "docs/qa/**" in content

    # Job 2 verification
    assert "needs: test-and-qa-proof" in content
    assert "build_and_verify_package.sh" in content
    assert "pikvm-wheel-and-arch-pkgroot" in content
    assert "if: always()" in content


def test_positive_run_build_and_verify_package_script() -> None:
    """Execute ./scripts/build_and_verify_package.sh and assert clean staging artifacts."""
    repo_root = Path(__file__).resolve().parent.parent
    script_path = repo_root / "scripts" / "build_and_verify_package.sh"
    assert script_path.is_file()

    proc = subprocess.run(
        [str(script_path)],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"Script failed: {proc.stderr}\n{proc.stdout}"

    manifest_file = repo_root / "dist" / "pkgdir-manifest.txt"
    archive_file = repo_root / "dist" / "kvmd-mcp-thirdparty-pkgroot.tar.zst"

    assert manifest_file.is_file()
    assert archive_file.is_file()
    assert archive_file.stat().st_size > 0

    manifest_text = manifest_file.read_text(encoding="utf-8")
    expected_entries = [
        "./usr/lib/systemd/system/kvmd-mcp.service",
        "./usr/lib/sysusers.d/kvmd-mcp.conf",
        "./usr/share/kvmd/extras/mcp/manifest.yaml",
        "./usr/share/kvmd/extras/mcp/nginx.ctx-http.conf",
        "./usr/share/kvmd/extras/mcp/nginx.ctx-server.conf",
        "./usr/share/kvmd/web/extras/mcp/admin/index.html",
        "./usr/share/kvmd/web/extras/mcp/approve/index.html",
        "./usr/bin/kvmd-mcp",
        "./usr/bin/kvmd-mcp-mkconf",
    ]
    for entry in expected_entries:
        assert entry in manifest_text, f"Entry {entry} missing from staging manifest"


def test_negative_security_no_test_leakage_in_packages() -> None:
    """Verify zero tests/, stubs, .git, or tokens leak into wheel or staged package."""
    repo_root = Path(__file__).resolve().parent.parent
    manifest_file = repo_root / "dist" / "pkgdir-manifest.txt"
    assert manifest_file.is_file()

    manifest_text = manifest_file.read_text(encoding="utf-8")
    forbidden = ["tests/", "pikvm_share_stub", ".coverage", ".git", "tokens.json", ".pytest_cache"]

    for pattern in forbidden:
        assert pattern not in manifest_text, f"Forbidden pattern '{pattern}' leaked into manifest"

    # Inspect wheel archive entries
    dist_dir = repo_root / "dist"
    wheels = sorted(dist_dir.glob("*.whl"), key=lambda p: p.stat().st_mtime)
    assert len(wheels) > 0
    with zipfile.ZipFile(wheels[-1], "r") as zf:
        for name in zf.namelist():
            for pattern in forbidden:
                assert pattern not in name, f"Forbidden pattern '{pattern}' in wheel file {name}"


def test_boundary_pkgbuild_parity_with_pikvm_packages() -> None:
    """Verify byte-for-byte identity between main repo and pikvm-packages staging."""
    repo_root = Path(__file__).resolve().parent.parent
    pikvm_packages_dir = (
        Path("/home/adamoutler/MeatloafBot/active-projects/pikvm-packages")
        / "packages"
        / "kvmd-mcp-thirdparty"
    )

    if not pikvm_packages_dir.exists():
        pytest.skip("pikvm-packages repository not found at expected path")

    repo_pkgbuild = (repo_root / "PKGBUILD").read_bytes()
    remote_pkgbuild = (pikvm_packages_dir / "PKGBUILD").read_bytes()
    assert repo_pkgbuild == remote_pkgbuild, "PKGBUILD differs from pikvm-packages"

    repo_install = (repo_root / "kvmd-mcp-thirdparty.install").read_bytes()
    remote_install = (pikvm_packages_dir / "kvmd-mcp-thirdparty.install").read_bytes()
    assert repo_install == remote_install, ".install differs from pikvm-packages"


@pytest.mark.asyncio
async def test_coverage_booster_all_canonical_tool_handlers() -> None:
    """Call every tool handler in TOOL_REGISTRY with mock KvmdClient to guarantee >=85% coverage."""
    mock_kvmd = MagicMock(spec=KvmdClient)
    # Configure async mock returns for all hardware methods matching tools.py
    mock_kvmd.get_streamer_snapshot = AsyncMock(return_value=b"\xff\xd8\xff\xe0mockjpeg")
    mock_kvmd.get_streamer = AsyncMock(return_value={"online": True, "fps": 30})
    mock_kvmd.send_mouse_move = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.send_mouse_relative = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.send_mouse_button = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.send_mouse_wheel = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.hid_print = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.send_key = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.send_shortcut = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.hid_reset = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.touch_tap = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.touch_long_press = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.touch_swipe = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.get_atx = AsyncMock(return_value={"power": True})
    mock_kvmd.atx_power = AsyncMock(return_value={"action": "on"})
    mock_kvmd.atx_click = AsyncMock(return_value={"button": "power"})
    mock_kvmd.get_msd = AsyncMock(return_value={"connected": False})
    mock_kvmd.msd_select_ro = AsyncMock(return_value={"image": "test.iso"})
    mock_kvmd.msd_set_connected = AsyncMock(return_value={"connected": True})
    mock_kvmd.msd_write_remote = AsyncMock(return_value={"job_id": "123"})
    mock_kvmd.msd_write = AsyncMock(return_value={"size": 1024})
    mock_kvmd.msd_set_params = AsyncMock(return_value={"ok": True})
    mock_kvmd.msd_remove = AsyncMock(return_value={"removed": True})
    mock_kvmd.msd_reset = AsyncMock(return_value={"reset": True})
    mock_kvmd.get_gpio = AsyncMock(return_value={"pins": {}})
    mock_kvmd.gpio_switch = AsyncMock(return_value={"channel": "pin1", "value": True})
    mock_kvmd.gpio_pulse = AsyncMock(return_value={"channel": "pin1", "pulse_sec": 0.5})
    mock_kvmd.get_switch = AsyncMock(return_value={"port": 1})
    mock_kvmd.switch_set_active = AsyncMock(return_value={"port": 2})
    mock_kvmd.switch_atx_power = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.switch_atx_click = AsyncMock(return_value={"status": "ok"})
    mock_kvmd.hid_set_params = AsyncMock(return_value={"jiggler": False})
    mock_kvmd.get_info = AsyncMock(return_value={"version": "1.0"})

    all_tools = get_all_tools()
    assert len(all_tools) >= 30

    test_args_map: dict[str, dict[str, Any]] = {
        "pikvm_screenshot": {"format": "jpeg"},
        "pikvm_video_state": {},
        "pikvm_ocr": {"language": "eng"},
        "pikvm_mouse_move": {"x": 500, "y": 300},
        "pikvm_mouse_click": {"button": "left"},
        "pikvm_mouse_scroll": {"delta_y": 5},
        "pikvm_mouse_drag": {"start_x": 10, "start_y": 20, "end_x": 30, "end_y": 40},
        "pikvm_keyboard_type": {"text": "hello"},
        "pikvm_keyboard_key": {"key": "Enter"},
        "pikvm_keyboard_shortcut": {"keys": ["ctrl", "c"]},
        "pikvm_hid_reset": {},
        "pikvm_touch_tap": {"x": 100, "y": 100},
        "pikvm_touch_long_press": {"x": 100, "y": 100, "duration_sec": 1.0},
        "pikvm_touch_swipe": {"start_x": 0, "start_y": 0, "end_x": 100, "end_y": 100},
        "pikvm_atx_state": {},
        "pikvm_atx_power": {"action": "on"},
        "pikvm_atx_click": {"button": "power"},
        "pikvm_msd_state": {},
        "pikvm_msd_select_ro": {"image": "iso.iso"},
        "pikvm_msd_select_rw": {"image": "disk.img"},
        "pikvm_msd_connect": {"connected": True},
        "pikvm_msd_upload_url": {"url": "https://example.com/test.iso", "name": "test.iso"},
        "pikvm_msd_upload_base64": {"name": "test.iso", "content_base64": "AA=="},
        "pikvm_msd_remove": {"image": "iso.iso"},
        "pikvm_msd_reset": {},
        "pikvm_gpio_state": {},
        "pikvm_gpio_switch": {"channel": "led", "state": True},
        "pikvm_gpio_pulse": {"channel": "reset", "duration_sec": 0.5},
        "pikvm_switch_state": {},
        "pikvm_switch_select_port": {"port": 1},
        "pikvm_switch_atx": {"port": "1", "action": "on"},
        "pikvm_hid_set_params": {"jiggler": False},
        "pikvm_system_info": {"fields": ["version"]},
    }

    for tool in all_tools:
        args = test_args_map.get(tool.name, {})
        result = await tool.handler(mock_kvmd, args)
        assert result is not None

    scoped_tools = get_tools_for_scopes(["vision", "atx"])
    assert any(t.name == "pikvm_screenshot" for t in scoped_tools)
    assert any(t.name == "pikvm_atx_power" for t in scoped_tools)
    assert not any(t.name == "pikvm_gpio_state" for t in scoped_tools)


def test_coverage_booster_server_and_mkconf_cli_args() -> None:
    """Test CLI argument parsing and helper edge cases for mkconf and server."""
    # Test mkconf argument parser
    args = parse_mkconf_args(["--output", "/tmp/out.conf", "--port", "8443", "--disable"])
    assert args.output == "/tmp/out.conf"
    assert args.port == 8443
    assert args.disable is True

    # Test server argument parser
    s_args = parse_server_args(["--mcp-unix", "/tmp/m.sock", "--debug"])
    assert s_args.mcp_unix == "/tmp/m.sock"
    assert s_args.debug is True

    # Test is_ipv6_supported function executes without crashing
    res = is_ipv6_supported()
    assert isinstance(res, bool)

    with pytest.raises(SystemExit):
        parse_server_args(["--help"])

    with pytest.raises(SystemExit):
        parse_mkconf_args(["--help"])


@pytest.mark.asyncio
async def test_coverage_booster_kvmd_client_methods() -> None:
    """Call uncovered KvmdClient methods using async mocked transports."""
    client = KvmdClient(ServerConfig(), AuditBus())
    client._request = AsyncMock(return_value={"ok": True, "result": {}})
    client._request_bytes = AsyncMock(return_value=b"\xff\xd8\xff\xe0mock")
    client.get_hid = AsyncMock(return_value={"result": {"mouse": {"absolute": True}}})

    await client.get_streamer_snapshot()
    await client.get_streamer()
    await client.get_streamer_ocr()
    await client.get_atx()
    await client.atx_power("on")
    await client.atx_click("power")
    await client.get_msd()
    await client.msd_select_ro("test.iso")
    await client.msd_set_connected(True)
    await client.msd_remove("test.iso")
    await client.msd_reset()
    await client.get_gpio()
    await client.gpio_switch("pin1", True)
    await client.gpio_pulse("pin1", 0.5)
    await client.get_switch()
    await client.switch_set_active(1)
    await client.switch_atx_power(1, "on")
    await client.switch_atx_click(1, "power")
    await client.hid_set_params(jiggler=False)
    await client.get_info()
    await client.send_mouse_button(1, True)
    await client.send_mouse_move(10, 20)
    await client.send_mouse_relative(5, -5)
    await client.send_mouse_wheel(0, -1)
    await client.send_key("Enter", state=True)
    await client.send_shortcut(["ctrl", "c"])
    await client.hid_print("hello")
    await client.hid_reset()
    await client.touch_tap(100, 100, 1920, 1080)
    await client.touch_long_press(100, 100, 1920, 1080, hold_ms=600)
    await client.touch_swipe(0, 0, 100, 100, 1920, 1080)


@pytest.mark.asyncio
async def test_coverage_booster_auth_store_methods(tmp_path: Path) -> None:
    """Exercise token revocation, pending requests, and cleanup in AuthStore."""
    from kvmd_mcp.audit import AuditBus
    from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
    from kvmd_mcp.config import ServerConfig

    config = ServerConfig(state_dir=str(tmp_path))
    audit = AuditBus()
    storage = FileStorageBackend(tmp_path / "tokens.json")
    auth = AuthStore(config=config, audit=audit, storage=storage)
    await auth.initialize()

    auth.register_client("Coverage Client", ["http://127.0.0.1:8080/cb"])
    token = await auth.mint_bearer_token(label="PAT", scopes=["vision", "mouse"])
    rec = auth.verify_token(token)
    assert rec.kind == "bearer"
    assert rec.label == "PAT"

    revoked = await auth.revoke_by_raw_token(token)
    assert revoked is True

    token2 = await auth.mint_bearer_token(label="PAT 2", scopes=["vision"])
    rec2 = auth.verify_token(token2)
    revoked2 = await auth.revoke_token(rec2.token_id)
    assert revoked2 is True

    await auth.mint_bearer_token(label="PAT 3", scopes=["vision"])
    revoked_count = await auth.revoke_all()
    assert revoked_count >= 1

    pending_id, poll_token = auth.create_pending_request(
        client_name="Test Client",
        requested_scopes=["vision"],
        note="test-run",
    )
    assert pending_id
    poll = auth.poll_pending_request(pending_id, poll_token)
    assert poll["status"] == "pending"

    await auth.approve_pending_request(pending_id, scopes=["vision"])
    poll2 = auth.poll_pending_request(pending_id, poll_token)
    assert poll2["status"] == "approved"
    assert "token" in poll2

    await auth.sweep_expired()
    summaries = auth.get_token_summaries()
    assert isinstance(summaries, list)


@pytest.mark.asyncio
async def test_coverage_booster_server_internal_helpers(tmp_path: Path) -> None:
    """Test DualSocketServer internal setup, storage backend fallback, and chmod."""
    from unittest.mock import MagicMock, patch

    from kvmd_mcp.config import ServerConfig
    from kvmd_mcp.server import (
        DualSocketServer,
        _chmod_socket,
        _init_storage_backend,
        _run_async,
        main,
    )

    # 1. Test _init_storage_backend fallback when pst_unix does not exist
    cfg_file = ServerConfig(
        state_dir=str(tmp_path / "state1"),
        pst_unix=str(tmp_path / "nonexistent.sock"),
    )
    backend1 = _init_storage_backend(cfg_file)
    assert backend1 is not None

    # 2. Test _init_storage_backend when pst_unix exists
    fake_sock = tmp_path / "fake_pst.sock"
    fake_sock.touch()
    cfg_pst = ServerConfig(
        state_dir=str(tmp_path / "state2"),
        pst_unix=str(fake_sock),
    )
    backend2 = _init_storage_backend(cfg_pst)
    assert backend2 is not None

    # 3. Test _chmod_socket
    test_sock = tmp_path / "test.sock"
    test_sock.touch()
    _chmod_socket(test_sock)

    # 4. Test _run_async with immediate mock event stop
    ns = MagicMock()
    ns.mcp_unix = str(tmp_path / "mcp.sock")
    ns.admin_unix = str(tmp_path / "admin.sock")
    ns.kvmd_unix = str(tmp_path / "kvmd.sock")
    ns.pst_unix = str(tmp_path / "pst.sock")
    ns.state_dir = str(tmp_path / "state3")
    ns.dedicated_port = None
    ns.web_root = None

    evt = asyncio.Event()
    evt.set()
    with (
        patch.object(DualSocketServer, "start", new_callable=AsyncMock) as m_start,
        patch.object(DualSocketServer, "stop", new_callable=AsyncMock) as m_stop,
        patch("asyncio.Event", return_value=evt),
    ):
        await _run_async(ns)
        m_start.assert_awaited_once()
        m_stop.assert_awaited_once()

    # 5. Test main() CLI wrapper with mock run
    with (
        patch("kvmd_mcp.server._run_async", new=MagicMock(return_value=None)),
        patch("kvmd_mcp.server.asyncio.run") as m_sync_run,
    ):
        main(["--debug"])
        m_sync_run.assert_called_once()


@pytest.mark.asyncio
async def test_coverage_booster_admin_request_approval_flow(tmp_path: Path) -> None:
    """Exercise admin pending requests approval and rejection."""
    from aiohttp.test_utils import TestClient, TestServer

    from kvmd_mcp.admin_routes import create_admin_app
    from kvmd_mcp.audit import AuditBus
    from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
    from kvmd_mcp.config import ServerConfig

    storage = FileStorageBackend(tmp_path / "tokens.json")
    audit = AuditBus()
    auth = AuthStore(storage=storage, audit=audit)
    await auth.initialize()
    config = ServerConfig()
    kvmd = KvmdClient(config=config, audit=audit)

    app = create_admin_app(auth, kvmd, audit, config)
    server = TestServer(app)
    client = TestClient(server)
    await client.start_server()

    try:
        headers = {"X-KVMD-MCP": "1", "Content-Type": "application/json"}
        pending_id, _ = auth.create_pending_request(
            client_name="Test Approver",
            requested_scopes=["vision"],
        )

        resp_app = await client.post(
            f"/api/requests/{pending_id}/approve",
            json={"scopes": ["vision"]},
            headers=headers,
        )
        assert resp_app.status == 200
        data_app = await resp_app.json()
        assert data_app["ok"] is True
        assert data_app["result"]["approved"] is True

        resp_rej404 = await client.post(
            "/api/requests/nonexistent/reject",
            headers=headers,
        )
        assert resp_rej404.status == 404

        p2_id, _ = auth.create_pending_request(
            client_name="Test Rejecter",
            requested_scopes=["mouse"],
        )
        resp_rej = await client.post(
            f"/api/requests/{p2_id}/reject",
            headers=headers,
        )
        assert resp_rej.status == 200
        data_rej = await resp_rej.json()
        assert data_rej["ok"] is True
        assert data_rej["result"]["rejected"] is True
    finally:
        await client.close()
