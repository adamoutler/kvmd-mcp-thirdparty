"""Comprehensive End-to-End Multi-Actor Wire Integration Suite for PiKVM MCP Server.

Validates the complete lifecycle across physical Unix domain sockets (mcp.sock and admin.sock),
stateful mock kvmd.sock, and mock pst.sock.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import secrets
from pathlib import Path
from typing import Any, AsyncGenerator

import aiohttp
import pytest
from aiohttp import web

from kvmd_mcp.config import ServerConfig
from kvmd_mcp.server import DualSocketServer


class StatefulMockKvmd:
    """Mock KVMD daemon recording calls and simulating upstream hardware endpoints."""

    def __init__(self) -> None:
        self.recorded_calls: list[str] = []
        self.hid_reset_count: int = 0
        self.last_hid_active_time: float = 0.0

    async def handle_request(self, request: web.Request) -> web.Response:
        path = request.path
        method = request.method
        call_key = f"{method} {path}"
        self.recorded_calls.append(call_key)

        if path == "/info":
            return web.json_response(
                {"ok": True, "result": {"version": "3.100", "platform": "v3-hdmi"}}
            )

        if path == "/streamer/snapshot":
            # 1x1 synthetic JPEG
            synthetic_jpeg = (
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00"
                b"H\x00H\x00\x00\xff\xdb\x00C\x00\xff\xd9"
            )
            return web.Response(body=synthetic_jpeg, content_type="image/jpeg")

        if path == "/streamer":
            return web.json_response(
                {"ok": True, "result": {"online": True, "stream": {"fps": 30}}}
            )

        if path == "/streamer/ocr":
            return web.json_response(
                {"ok": True, "result": {"text": "BOOT MENU", "boxes": []}}
            )

        if path == "/hid":
            return web.json_response(
                {"ok": True, "result": {"mouse": {"absolute": True}, "keyboard": {}}}
            )

        if path.startswith("/hid/events/"):
            self.last_hid_active_time = asyncio.get_event_loop().time()
            return web.json_response({"ok": True, "result": None})

        if path == "/hid/reset":
            self.hid_reset_count += 1
            return web.json_response({"ok": True, "result": None})

        if path == "/atx":
            return web.json_response(
                {"ok": True, "result": {"power": True, "led": True}}
            )

        if path == "/atx/power":
            return web.json_response({"ok": True, "result": {"action": "on"}})

        if path == "/atx/click":
            return web.json_response({"ok": True, "result": {"button": "power"}})

        if path == "/msd":
            return web.json_response(
                {
                    "ok": True,
                    "result": {"connected": False, "storage": {"images": ["test.iso"]}},
                }
            )

        if path == "/msd/params":
            return web.json_response({"ok": True, "result": None})

        if path == "/msd/write_remote":
            return web.json_response({"ok": True, "result": {"job_id": "job-1"}})

        if path == "/msd/reset":
            return web.json_response({"ok": True, "result": None})

        if path == "/gpio":
            return web.json_response(
                {"ok": True, "result": {"pins": {"__wol__": {"value": False}}}}
            )

        if path == "/gpio/pulse":
            return web.json_response(
                {"ok": True, "result": {"channel": "__wol__", "pulse_sec": 0.5}}
            )

        if path == "/switch":
            return web.json_response(
                {"ok": True, "result": {"active_port": 1, "ports": [1, 2]}}
            )

        if path == "/switch/port":
            return web.json_response({"ok": True, "result": {"port": 2}})

        return web.json_response({"ok": True, "result": {}})


@pytest.fixture
async def e2e_environment(
    tmp_path: Path,
) -> AsyncGenerator[dict[str, Any], None]:
    """Spins up a full mock KVMD server and DualSocketServer on temporary Unix sockets."""
    mcp_sock = tmp_path / "mcp.sock"
    admin_sock = tmp_path / "admin.sock"
    kvmd_sock = tmp_path / "kvmd.sock"
    pst_sock = tmp_path / "pst.sock"
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True, exist_ok=True)

    # 1. Start mock KVMD server on kvmd.sock
    mock_kvmd = StatefulMockKvmd()
    kvmd_app = web.Application()
    kvmd_app.router.add_route("*", "/{tail:.*}", mock_kvmd.handle_request)
    kvmd_runner = web.AppRunner(kvmd_app)
    await kvmd_runner.setup()
    kvmd_site = web.UnixSite(kvmd_runner, path=str(kvmd_sock))
    await kvmd_site.start()

    # 2. Start DualSocketServer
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
        "config": config,
        "mcp_sock": mcp_sock,
        "admin_sock": admin_sock,
        "kvmd_sock": kvmd_sock,
        "mock_kvmd": mock_kvmd,
        "state_dir": state_dir,
        "web_root": web_root,
    }

    await server.stop()
    await kvmd_runner.cleanup()


# =============================================================================
# Journey 1: Bidirectional OAuth 2.1 PKCE Flow, Scope Filtering & Revoke
# =============================================================================


@pytest.mark.asyncio
async def test_positive_e2e_journey_oauth_redirect_and_scope_filtering_and_revoke(
    e2e_environment: dict[str, Any],
) -> None:
    """Verify full PKCE authorization flow, granular scope tool filtering, and revocation."""
    mcp_sock = str(e2e_environment["mcp_sock"])
    admin_sock = str(e2e_environment["admin_sock"])
    mock_kvmd: StatefulMockKvmd = e2e_environment["mock_kvmd"]

    mcp_conn = aiohttp.UnixConnector(path=mcp_sock)
    admin_conn = aiohttp.UnixConnector(path=admin_sock)

    async with (
        aiohttp.ClientSession(connector=mcp_conn) as mcp_session,
        aiohttp.ClientSession(connector=admin_conn) as admin_session,
    ):
        # 1. Unauthenticated MCP call returns 401 with WWW-Authenticate
        async with mcp_session.post(
            "http://localhost/mcp",
            json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        ) as resp:
            assert resp.status == 401
            assert "WWW-Authenticate" in resp.headers

        # 2. OAuth Protected Resource & Auth Server Discovery
        async with mcp_session.get(
            "http://localhost/.well-known/oauth-protected-resource"
        ) as resp:
            assert resp.status == 200
            res_meta = await resp.json()
            assert "resource" in res_meta

        async with mcp_session.get(
            "http://localhost/.well-known/oauth-authorization-server"
        ) as resp:
            assert resp.status == 200
            as_meta = await resp.json()
            assert "token_endpoint" in as_meta
            assert "authorization_endpoint" in as_meta
            assert "S256" in as_meta["code_challenge_methods_supported"]

        # 3. Dynamic Client Registration (DCR)
        reg_payload = {
            "client_name": "E2E Agent",
            "redirect_uris": ["http://127.0.0.1:9999/callback"],
        }
        async with mcp_session.post(
            "http://localhost/oauth/register",
            json=reg_payload,
        ) as resp:
            assert resp.status == 201
            client_data = await resp.json()
            client_id = client_data["client_id"]

        # 4. Initiate Authorization Request with PKCE S256 (requesting atx and touch only)
        code_verifier = secrets.token_urlsafe(32)
        code_challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest())
            .decode()
            .rstrip("=")
        )

        auth_params = {
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9999/callback",
            "response_type": "code",
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "scope": "atx touch",
            "state": "e2e-state-1",
        }
        async with mcp_session.get(
            "http://localhost/oauth/authorize",
            params=auth_params,
            allow_redirects=False,
        ) as resp:
            assert resp.status == 302
            location = resp.headers["Location"]
            assert "/approve" in location
            assert "req_id=" in location
            req_id = location.split("req_id=")[1].split("&")[0]

        # 5. Admin generates 12-char Crockford approval code on admin.sock
        admin_headers = {"X-KVMD-MCP": "1", "Content-Type": "application/json"}
        async with admin_session.post(
            "http://localhost/api/codes/generate",
            json={"scopes": ["atx", "touch"], "ttl_sec": 300, "label": "E2E Agent"},
            headers=admin_headers,
        ) as resp:
            assert resp.status == 200
            code_data = await resp.json()
            approval_code = code_data["result"]["code"]
            assert len(approval_code.replace("-", "")) == 12

        # 6. Public User submits approval code on /oauth/approve
        approve_headers = {"X-KVMD-MCP-Approve": "1"}
        async with mcp_session.post(
            "http://localhost/oauth/approve",
            json={"approval_code": approval_code, "req_id": req_id},
            headers=approve_headers,
        ) as resp:
            assert resp.status == 200
            approve_res = await resp.json()
            assert approve_res["ok"] is True
            redirect_to = approve_res["result"]["redirect_to"]
            assert "code=" in redirect_to
            auth_code = redirect_to.split("code=")[1].split("&")[0]

        # 7. Exchange authorization code for access token at /oauth/token
        token_payload = {
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": auth_code,
            "code_verifier": code_verifier,
            "redirect_uri": "http://127.0.0.1:9999/callback",
        }
        async with mcp_session.post(
            "http://localhost/oauth/token",
            json=token_payload,
        ) as resp:
            assert resp.status == 200
            token_data = await resp.json()
            access_token = token_data["access_token"]
            token_type = token_data.get("token_type", "Bearer")
            assert token_type == "Bearer"

        # 8. Query MCP tools/list with token - verify only atx and touch tools exposed
        auth_header = {"Authorization": f"Bearer {access_token}"}
        async with mcp_session.post(
            "http://localhost/mcp",
            json={"jsonrpc": "2.0", "id": 10, "method": "tools/list"},
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            list_res = await resp.json()
            tool_names = [t["name"] for t in list_res["result"]["tools"]]

            assert "pikvm_atx_power" in tool_names
            assert "pikvm_touch_tap" in tool_names
            assert "pikvm_keyboard_type" not in tool_names
            assert "pikvm_screenshot" not in tool_names

        # 9. Invoke permitted tool: pikvm_atx_power
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "pikvm_atx_power", "arguments": {"action": "on"}},
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            call_res = await resp.json()
            assert not call_res.get("error")

        # 10. Attempt forbidden tool: pikvm_keyboard_type -> -32003 ScopeDeniedError
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_keyboard_type",
                    "arguments": {"text": "reboot"},
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            call_res = await resp.json()
            assert call_res.get("error")
            assert call_res["error"]["code"] == -32003

        # 11. Connect to Admin WebSocket telemetry to verify live audit stream
        async with admin_session.ws_connect("http://localhost/api/ws") as ws:
            # Receive initial state
            msg = await ws.receive_json(timeout=3.0)
            valid_types = ("snapshot", "CONNECTED", "SYNC", "STATE", "INITIAL")
            assert msg.get("type") in valid_types or msg.get("ok")

        # 12. Trigger touch action to simulate recent HID activity (< 30s)
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 13,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_touch_tap",
                    "arguments": {"x": 100, "y": 100, "width": 1920, "height": 1080},
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200

        # 13. Admin clicks Revoke All on admin.sock
        async with admin_session.post(
            "http://localhost/api/tokens/revoke_all",
            json={"confirmed": True},
            headers=admin_headers,
        ) as resp:
            assert resp.status == 200
            rev_res = await resp.json()
            assert rev_res["ok"] is True
            assert rev_res["result"]["hid_reset"] is True

        # 14. Verify failsafe: mock kvmd received POST /hid/reset
        assert mock_kvmd.hid_reset_count >= 1

        # 15. Verify immediate post-revocation 401 lockout on mcp.sock
        async with mcp_session.post(
            "http://localhost/mcp",
            json={"jsonrpc": "2.0", "id": 14, "method": "tools/list"},
            headers=auth_header,
        ) as resp:
            assert resp.status == 401


# =============================================================================
# Journey 2: Headless Agent 1-Step Approval Code, SSRF Check & Device Flow
# =============================================================================


@pytest.mark.asyncio
async def test_positive_e2e_journey_headless_code_and_device_flow_and_tools(
    e2e_environment: dict[str, Any],
) -> None:
    """Verify llms.txt discovery, 1-step headless code exchange, tool suite, and SSRF guard."""
    mcp_sock = str(e2e_environment["mcp_sock"])
    admin_sock = str(e2e_environment["admin_sock"])

    mcp_conn = aiohttp.UnixConnector(path=mcp_sock)
    admin_conn = aiohttp.UnixConnector(path=admin_sock)

    async with (
        aiohttp.ClientSession(connector=mcp_conn) as mcp_session,
        aiohttp.ClientSession(connector=admin_conn) as admin_session,
    ):
        # 1. Fetch llms.txt onboarding doc
        async with mcp_session.get("http://localhost/llms.txt") as resp:
            assert resp.status == 200
            text = await resp.text()
            assert "PiKVM" in text
            assert "oauth" in text

        # 2. Register Client
        async with mcp_session.post(
            "http://localhost/oauth/register",
            json={"client_name": "Headless Bot", "redirect_uris": ["http://localhost/cb"]},
        ) as resp:
            assert resp.status == 201
            assert (await resp.json())["client_id"]

        # 3. Admin generates approval code with multi-tool scopes
        admin_headers = {"X-KVMD-MCP": "1", "Content-Type": "application/json"}
        async with admin_session.post(
            "http://localhost/api/codes/generate",
            json={
                "scopes": ["vision", "ocr", "msd_ro", "msd_rwd", "gpio", "switch"],
                "ttl_sec": 300,
                "label": "Headless Multi-Tool Bot",
            },
            headers=admin_headers,
        ) as resp:
            assert resp.status == 200
            code = (await resp.json())["result"]["code"]

        # 4. Headless 1-step code exchange (urn:pikvm:params:oauth:grant-type:approval_code)
        headless_payload = {
            "grant_type": "urn:pikvm:params:oauth:grant-type:approval_code",
            "code": code,
            "client_name": "Headless Bot",
        }
        async with mcp_session.post(
            "http://localhost/oauth/token",
            json=headless_payload,
        ) as resp:
            assert resp.status == 200
            token_data = await resp.json()
            access_token = token_data["access_token"]

        auth_header = {"Authorization": f"Bearer {access_token}"}

        # 5. Invoke tools across scopes:
        # pikvm_screenshot
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 20,
                "method": "tools/call",
                "params": {"name": "pikvm_screenshot", "arguments": {}},
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert not res.get("error")

        # pikvm_ocr
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 21,
                "method": "tools/call",
                "params": {"name": "pikvm_ocr", "arguments": {}},
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert not res.get("error")

        # pikvm_msd_select_ro
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 22,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_msd_select_ro",
                    "arguments": {"image": "test.iso"},
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert not res.get("error")

        # pikvm_msd_upload_url SSRF guard: loopback URL blocked
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 23,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_msd_upload_url",
                    "arguments": {
                        "url": "http://127.0.0.1:8080/exploit.iso",
                        "name": "exploit.iso",
                    },
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert res.get("error") or res.get("result", {}).get("isError") is True
            assert "SSRF" in str(res)

        # pikvm_gpio_pulse
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 24,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_gpio_pulse",
                    "arguments": {"channel": "__wol__", "duration_sec": 0.5},
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert not res.get("error")

        # pikvm_switch_select_port
        async with mcp_session.post(
            "http://localhost/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 25,
                "method": "tools/call",
                "params": {
                    "name": "pikvm_switch_select_port",
                    "arguments": {"port": 2},
                },
            },
            headers=auth_header,
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert not res.get("error")


# =============================================================================
# Journey 3: Static Bearer Fallback Lifecycle & Persistence Across Restarts
# =============================================================================


@pytest.mark.asyncio
async def test_positive_e2e_journey_static_bearer_and_persistence(
    e2e_environment: dict[str, Any],
) -> None:
    """Verify static Bearer token generation, reload from storage, and instant revoke."""
    mcp_sock = str(e2e_environment["mcp_sock"])
    admin_sock = str(e2e_environment["admin_sock"])
    config: ServerConfig = e2e_environment["config"]
    web_root: Path = e2e_environment["web_root"]
    server: DualSocketServer = e2e_environment["server"]

    mcp_conn = aiohttp.UnixConnector(path=mcp_sock)
    admin_conn = aiohttp.UnixConnector(path=admin_sock)

    async with (
        aiohttp.ClientSession(connector=mcp_conn) as mcp_session,
        aiohttp.ClientSession(connector=admin_conn) as admin_session,
    ):
        admin_headers = {"X-KVMD-MCP": "1", "Content-Type": "application/json"}

        # 1. Admin mints static Bearer token (pikvm_mcp_pat_...)
        async with admin_session.post(
            "http://localhost/api/tokens/bearer",
            json={"label": "E2E Static PAT", "scopes": ["vision", "mouse"]},
            headers=admin_headers,
        ) as resp:
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            raw_token = data["result"]["token"]
            token_id = data["result"]["token_id"]
            assert raw_token.startswith("pikvm_mcp_pat_")

        # 2. Token works for MCP call
        pat_header = {"Authorization": f"Bearer {raw_token}"}
        async with mcp_session.post(
            "http://localhost/mcp",
            json={"jsonrpc": "2.0", "id": 30, "method": "tools/list"},
            headers=pat_header,
        ) as resp:
            assert resp.status == 200
            list_res = await resp.json()
            assert not list_res.get("error")

    # 3. Simulate daemon restart pointing to same persistent storage
    await server.stop()
    new_server = DualSocketServer(config=config, web_root=web_root)
    await new_server.start()

    new_mcp_conn = aiohttp.UnixConnector(path=mcp_sock)
    new_admin_conn = aiohttp.UnixConnector(path=admin_sock)

    try:
        async with (
            aiohttp.ClientSession(connector=new_mcp_conn) as mcp_session2,
            aiohttp.ClientSession(connector=new_admin_conn) as admin_session2,
        ):
            # 4. Token persists and remains valid after server restart
            async with mcp_session2.post(
                "http://localhost/mcp",
                json={"jsonrpc": "2.0", "id": 31, "method": "tools/list"},
                headers=pat_header,
            ) as resp:
                assert resp.status == 200
                list_res = await resp.json()
                assert not list_res.get("error")

            # 5. Revoke token via Admin API
            async with admin_session2.post(
                f"http://localhost/api/tokens/{token_id}/revoke",
                headers=admin_headers,
            ) as resp:
                assert resp.status == 200
                rev_res = await resp.json()
                assert rev_res["ok"] is True

            # 6. Immediate 401 Unauthorized lockout
            async with mcp_session2.post(
                "http://localhost/mcp",
                json={"jsonrpc": "2.0", "id": 32, "method": "tools/list"},
                headers=pat_header,
            ) as resp:
                assert resp.status == 401
    finally:
        await new_server.stop()
