"""Comprehensive unit tests for MCP Streamable HTTP, Legacy SSE, and tool registry."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestClient, TestServer

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.mcp_protocol import register_mcp_routes
from kvmd_mcp.scopes import ALL_SCOPES

# -----------------------------------------------------------------------------
# Mock KVMD App & Fixtures
# -----------------------------------------------------------------------------


def create_mock_kvmd_app() -> web.Application:
    app = web.Application()

    async def mock_handler(request: web.Request) -> web.Response:
        path = request.path
        if path == "/streamer/snapshot":
            # 1x1 synthetic JPEG
            synthetic_jpeg = (
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00"
                b"H\x00H\x00\x00\xff\xdb\x00C\x00\xff\xd9"
            )
            return web.Response(body=synthetic_jpeg, content_type="image/jpeg")

        if path == "/atx/power":
            return web.json_response({"ok": True, "result": None})

        if path == "/hid":
            return web.json_response(
                {"ok": True, "result": {"mouse": {"absolute": True}, "keyboard": {}}}
            )

        if path in (
            "/hid/events/send_mouse_move",
            "/hid/events/send_mouse_button",
            "/hid/events/send_key",
        ):
            return web.json_response({"ok": True, "result": None})

        return web.json_response({"ok": True, "result": {}})

    app.router.add_route("*", "/{tail:.*}", mock_handler)
    return app


@pytest.fixture
async def mock_servers(tmp_path: Path) -> Any:
    # 1. Mock KVMD server
    kvmd_app = create_mock_kvmd_app()
    kvmd_server = TestServer(kvmd_app)
    await kvmd_server.start_server()

    audit = AuditBus()
    config = ServerConfig()
    kvmd_client = KvmdClient(
        config=config,
        audit=audit,
        session_factory=lambda: ClientSession(base_url=f"http://127.0.0.1:{kvmd_server.port}"),
    )

    # 2. AuthStore with temp storage
    storage_path = tmp_path / "tokens.json"
    auth = AuthStore(config=config, storage=FileStorageBackend(storage_path), audit=audit)
    await auth.initialize()

    # 3. MCP app
    mcp_app = web.Application()
    protocol_handler = register_mcp_routes(
        app=mcp_app,
        auth=auth,
        kvmd=kvmd_client,
        audit=audit,
        config=config,
    )

    mcp_server = TestServer(mcp_app)
    client = TestClient(mcp_server)
    await client.start_server()

    try:
        yield {
            "client": client,
            "auth": auth,
            "kvmd": kvmd_client,
            "audit": audit,
            "handler": protocol_handler,
        }
    finally:
        await client.close()
        await mcp_server.close()
        await kvmd_client.close()
        await kvmd_server.close()
        await protocol_handler.close()


# =============================================================================
# 1. POSITIVE TESTS: Full lifecycle (HTTP + SSE), screenshot base64, tool exec
# =============================================================================


@pytest.mark.asyncio
async def test_positive_mcp_streamable_http_lifecycle(mock_servers: Any) -> None:
    """Verify Streamable HTTP initialize, tools/list, tools/call, and base64 screenshot."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]
    audit: AuditBus = mock_servers["audit"]

    # Mint admin token with all scopes
    token = await auth.mint_bearer_token("test-agent", ALL_SCOPES)
    headers = {"Authorization": f"Bearer {token}"}

    # 1. initialize
    init_req = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test-client", "version": "1.0"},
        },
    }
    resp = await client.post("/mcp", json=init_req, headers=headers)
    assert resp.status == 200
    assert "Mcp-Session-Id" in resp.headers
    session_id = resp.headers["Mcp-Session-Id"]

    init_res = await resp.json()
    assert init_res["result"]["protocolVersion"] == "2025-03-26"
    assert init_res["result"]["capabilities"]["tools"]["listChanged"] is True
    assert init_res["result"]["serverInfo"]["name"] == "kvmd-mcp"

    # Verify CLIENT_CONNECTED audit event
    connect_events = audit.recent(limit=10, category="CLIENT_CONNECTED")
    assert len(connect_events) == 1
    assert connect_events[0]["client_label"] == "test-agent"

    # 2. tools/list
    list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
    resp = await client.post(
        "/mcp", json=list_req, headers={**headers, "Mcp-Session-Id": session_id}
    )
    assert resp.status == 200
    list_res = await resp.json()
    tool_names = [t["name"] for t in list_res["result"]["tools"]]
    assert "pikvm_screenshot" in tool_names
    assert "pikvm_atx_power" in tool_names
    assert "pikvm_touch_tap" in tool_names

    # 3. tools/call pikvm_screenshot (base64 image + metadata)
    shot_req = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "pikvm_screenshot", "arguments": {"preview": True}},
    }
    resp = await client.post(
        "/mcp", json=shot_req, headers={**headers, "Mcp-Session-Id": session_id}
    )
    assert resp.status == 200
    shot_res = await resp.json()
    assert shot_res["result"]["isError"] is False
    content = shot_res["result"]["content"]
    assert len(content) == 2
    assert content[0]["type"] == "image"
    assert content[0]["mimeType"] == "image/jpeg"
    # Verify base64 decodes cleanly to jpeg magic bytes
    decoded = base64.b64decode(content[0]["data"])
    assert decoded.startswith(b"\xff\xd8")
    assert content[1]["type"] == "text"
    meta = json.loads(content[1]["text"])
    assert "width" in meta
    assert "height" in meta
    assert meta["online"] is True

    # 4. tools/call pikvm_atx_power
    atx_req = {
        "jsonrpc": "2.0",
        "id": 4,
        "method": "tools/call",
        "params": {"name": "pikvm_atx_power", "arguments": {"action": "on"}},
    }
    resp = await client.post(
        "/mcp", json=atx_req, headers={**headers, "Mcp-Session-Id": session_id}
    )
    assert resp.status == 200
    atx_res = await resp.json()
    assert atx_res["result"]["isError"] is False

    # 5. tools/call pikvm_touch_tap
    tap_req = {
        "jsonrpc": "2.0",
        "id": 5,
        "method": "tools/call",
        "params": {
            "name": "pikvm_touch_tap",
            "arguments": {"x": 100, "y": 150, "width": 1920, "height": 1080},
        },
    }
    resp = await client.post(
        "/mcp", json=tap_req, headers={**headers, "Mcp-Session-Id": session_id}
    )
    assert resp.status == 200
    tap_res = await resp.json()
    assert tap_res["result"]["isError"] is False

    # Verify AuditBus recorded live tool executions
    tool_events = audit.recent(limit=20, category="TOOL_EXECUTION")
    executed_names = [e["detail"]["tool"] for e in tool_events]
    assert "pikvm_screenshot" in executed_names
    assert "pikvm_atx_power" in executed_names
    assert "pikvm_touch_tap" in executed_names


@pytest.mark.asyncio
async def test_positive_legacy_sse_protocol(mock_servers: Any) -> None:
    """Verify Legacy SSE GET /sse and POST /messages flow."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]

    token = await auth.mint_bearer_token("sse-client", ["system"])
    headers = {"Authorization": f"Bearer {token}"}

    # Connect to GET /sse
    resp = await client.get("/sse", headers=headers)
    assert resp.status == 200
    assert "text/event-stream" in resp.headers.get("Content-Type", "")

    # Read endpoint initial event
    line1 = await resp.content.readline()
    line2 = await resp.content.readline()
    line3 = await resp.content.readline()
    data_line = (line1 + line2 + line3).decode("utf-8")
    assert "event: endpoint" in data_line
    assert "/messages?session_id=" in data_line

    session_id = data_line.split("session_id=")[1].strip()

    # Send POST /messages
    rpc_req = {"jsonrpc": "2.0", "id": 10, "method": "ping", "params": {}}
    post_resp = await client.post(
        f"/messages?session_id={session_id}",
        json=rpc_req,
        headers=headers,
    )
    assert post_resp.status == 200
    post_res = await post_resp.json()
    assert post_res["id"] == 10
    assert post_res["result"] == {}


# =============================================================================
# 2. NEGATIVE / SECURITY TESTS: Scopes, Basic Auth reject, Origin blocking
# =============================================================================


@pytest.mark.asyncio
async def test_negative_granular_scope_isolation(mock_servers: Any) -> None:
    """Verify token scoped ONLY to 'atx' only lists ATX tools and rejects other calls."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]
    audit: AuditBus = mock_servers["audit"]

    # Token scoped ONLY to ["atx"]
    atx_token = await auth.mint_bearer_token("atx-restricted", ["atx"])
    headers = {"Authorization": f"Bearer {atx_token}"}

    # 1. tools/list must return only ATX tools
    list_req = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    resp = await client.post("/mcp", json=list_req, headers=headers)
    assert resp.status == 200
    list_res = await resp.json()
    tools = list_res["result"]["tools"]
    tool_names = {t["name"] for t in tools}
    assert tool_names == {"pikvm_atx_state", "pikvm_atx_power", "pikvm_atx_click"}

    # 2. Attempt unauthorized call to pikvm_keyboard_key
    key_req = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "pikvm_keyboard_key", "arguments": {"key": "Enter"}},
    }
    resp = await client.post("/mcp", json=key_req, headers=headers)
    assert resp.status == 200
    key_res = await resp.json()
    assert "error" in key_res
    assert key_res["error"]["code"] == -32003
    assert "Scope 'keyboard' denied" in key_res["error"]["message"]
    assert key_res["error"]["data"]["required_scope"] == "keyboard"
    assert "atx" in key_res["error"]["data"]["granted_scopes"]

    # 3. Attempt unauthorized call to pikvm_msd_remove
    msd_req = {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": "pikvm_msd_remove", "arguments": {"image": "test.iso"}},
    }
    resp = await client.post("/mcp", json=msd_req, headers=headers)
    assert resp.status == 200
    msd_res = await resp.json()
    assert msd_res["error"]["code"] == -32003
    assert "msd_rwd" in msd_res["error"]["data"]["required_scope"]

    # Verify AuditBus recorded SCOPE_DENIED
    denied_events = audit.recent(limit=10, category="SCOPE_DENIED")
    assert len(denied_events) == 2
    for dev in denied_events:
        assert dev["severity"] == "warn"


@pytest.mark.asyncio
async def test_negative_basic_auth_rejection(mock_servers: Any) -> None:
    """Verify Authorization: Basic ... returns 401 with WWW-Authenticate: Bearer ..."""
    client: TestClient = mock_servers["client"]

    basic_auth = base64.b64encode(b"admin:admin").decode("ascii")
    headers = {"Authorization": f"Basic {basic_auth}"}

    req = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    resp = await client.post("/mcp", json=req, headers=headers)
    assert resp.status == 401
    auth_header = resp.headers.get("WWW-Authenticate", "")
    assert auth_header.startswith("Bearer ")
    assert "Basic" not in auth_header
    assert "resource_metadata=" in auth_header

    body = await resp.json()
    assert body["error"]["code"] == -32001
    assert "Basic auth forbidden" in body["error"]["message"]


@pytest.mark.asyncio
async def test_negative_dns_rebinding_origin_blocked(mock_servers: Any) -> None:
    """Verify evil cross-origin requests are rejected with 403 Forbidden."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]

    token = await auth.mint_bearer_token("safe-agent", ["system"])
    headers = {
        "Authorization": f"Bearer {token}",
        "Origin": "https://attacker.example.com",
    }

    req = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    resp = await client.post("/mcp", json=req, headers=headers)
    assert resp.status == 403
    assert "Origin forbidden" in await resp.text()


# =============================================================================
# 3. BOUNDARY TESTS: Live mid-stream revocation & explicit revocation messages
# =============================================================================


@pytest.mark.asyncio
async def test_boundary_live_stream_revocation_teardown(mock_servers: Any) -> None:
    """Verify revoking token terminates live SSE stream within <1.0s and subsequent calls 401."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]

    token_str = await auth.mint_bearer_token("revocable-agent", ["system", "atx"])
    token_rec = auth.verify_token(token_str)
    token_id = token_rec.token_id

    headers = {"Authorization": f"Bearer {token_str}"}

    # Open live stream on GET /mcp
    stream_resp = await client.get("/mcp", headers=headers)
    assert stream_resp.status == 200

    # Ensure background listener is running
    await asyncio.sleep(0.05)

    # Revoke the token
    revocation_start = asyncio.get_running_loop().time()
    revoked_success = await auth.revoke_token(token_id)
    assert revoked_success is True

    # Read notification from SSE stream
    received_bytes = b""
    while True:
        chunk = await stream_resp.content.readline()
        if not chunk:
            break
        received_bytes += chunk
        if b"notifications/auth/revoked" in received_bytes:
            break

    elapsed = asyncio.get_running_loop().time() - revocation_start
    assert elapsed < 1.0, f"Revocation teardown took {elapsed:.3f}s (exceeds 1.0s limit)"

    stream_text = received_bytes.decode("utf-8")
    assert "notifications/auth/revoked" in stream_text
    assert "token_revoked" in stream_text

    # Next POST /mcp with revoked token must return 401 with exact revoked_at timestamp
    post_req = {"jsonrpc": "2.0", "id": 99, "method": "ping"}
    fail_resp = await client.post("/mcp", json=post_req, headers=headers)
    assert fail_resp.status == 401

    auth_header = fail_resp.headers.get("WWW-Authenticate", "")
    assert 'error="invalid_token"' in auth_header
    assert "Token revoked at" in auth_header

    fail_body = await fail_resp.json()
    assert fail_body["error"]["code"] == -32001
    assert "Access token was revoked by the PiKVM administrator at" in fail_body["error"]["message"]
    assert "Ask the user to issue a new approval code." in fail_body["error"]["message"]


@pytest.mark.asyncio
async def test_capture_wire_samples(mock_servers: Any, tmp_path: Path) -> None:
    """Capture wire samples for docs/qa/PIKVMMCP-4/wire-samples.json."""
    client: TestClient = mock_servers["client"]
    auth: AuthStore = mock_servers["auth"]

    samples: dict[str, Any] = {}

    # 1. Unauthenticated 401
    resp1 = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
    samples["unauthenticated_401"] = {
        "status": resp1.status,
        "headers": {"WWW-Authenticate": resp1.headers.get("WWW-Authenticate", "")},
        "body": await resp1.json(),
    }

    # 2. initialize 200
    token_all = await auth.mint_bearer_token("wire-all", ALL_SCOPES)
    resp2 = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {}},
        headers={"Authorization": f"Bearer {token_all}"},
    )
    samples["initialize_200"] = {
        "status": resp2.status,
        "headers": {"Mcp-Session-Id": resp2.headers.get("Mcp-Session-Id", "")},
        "body": await resp2.json(),
    }

    # 3. tools_list_atx_only
    token_atx = await auth.mint_bearer_token("wire-atx", ["atx"])
    resp3 = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}},
        headers={"Authorization": f"Bearer {token_atx}"},
    )
    samples["tools_list_atx_only"] = {
        "status": resp3.status,
        "body": await resp3.json(),
    }

    # 4. scope_denied_32003
    resp4 = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "pikvm_keyboard_key", "arguments": {"key": "Tab"}},
        },
        headers={"Authorization": f"Bearer {token_atx}"},
    )
    samples["scope_denied_32003"] = {
        "status": resp4.status,
        "body": await resp4.json(),
    }

    # 5. revoked_token_401
    token_rev = await auth.mint_bearer_token("wire-rev", ["system"])
    tid = auth.verify_token(token_rev).token_id
    await auth.revoke_token(tid)
    resp5 = await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 5, "method": "ping"},
        headers={"Authorization": f"Bearer {token_rev}"},
    )
    samples["revoked_token_401"] = {
        "status": resp5.status,
        "headers": {"WWW-Authenticate": resp5.headers.get("WWW-Authenticate", "")},
        "body": await resp5.json(),
    }

    # Write samples directly to /tmp/wire-samples.json
    Path("/tmp/wire-samples.json").write_text(json.dumps(samples, indent=2), encoding="utf-8")
    assert len(samples) == 5
