"""Unit and Playwright UI tests for Hardened Admin Socket API and Admin Console."""

from __future__ import annotations

import asyncio
import socket
import struct
import time
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest
from aiohttp import ClientSession, WSMsgType, web
from aiohttp.test_utils import make_mocked_request
from playwright.async_api import async_playwright

from kvmd_mcp.admin_routes import _create_security_middleware, create_admin_app
from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient


class MockKvmdClient(KvmdClient):
    """Mock KvmdClient simulating streamer OCR and tracking HID reset calls."""

    def __init__(self, config: ServerConfig, audit: AuditBus) -> None:
        super().__init__(config=config, audit=audit)
        self.hid_reset_calls: int = 0
        self.ocr_available: bool = True

    async def get_streamer_ocr(self) -> dict[str, Any]:
        if not self.ocr_available:
            raise Exception("Streamer offline")
        return {"ok": True, "result": {"available": True}}

    async def reset_hid_failsafe(self) -> bool:
        self.hid_reset_calls += 1
        self.audit.publish(
            severity="info",
            category="HID_FAILSAFE_RESET",
            message="HID failsafe reset executed successfully",
            detail={"success": True},
        )
        return True


@pytest.fixture
async def admin_test_server(tmp_path: Path) -> AsyncGenerator[dict[str, Any], None]:
    """Fixture spinning up an ephemeral admin aiohttp server with share fixture stubs."""
    storage = FileStorageBackend(tmp_path / "tokens.json")
    audit = AuditBus(maxlen=200)
    auth = AuthStore(storage=storage, audit=audit)
    await auth.initialize()
    config = ServerConfig()
    kvmd = MockKvmdClient(config=config, audit=audit)

    repo_root = Path(__file__).resolve().parent.parent
    web_root = repo_root / "web" / "extras" / "mcp" / "admin"
    share_stub_dir = repo_root / "tests" / "fixtures" / "pikvm_share_stub"

    app = create_admin_app(
        auth=auth, kvmd=kvmd, audit=audit, config=config, web_root=web_root
    )

    # Stub for /share/js/bb.js needed by tools.js
    async def handle_bb_js(_request: web.Request) -> web.Response:
        bb_content = (
            "export function getUrlParam(name) { "
            "return (new URLSearchParams(window.location.search)).get(name); }\n"
            "export var browser = {};\n"
        )
        return web.Response(
            text=bb_content, content_type="application/javascript; charset=utf-8"
        )

    async def handle_svg_stub(_request: web.Request) -> web.Response:
        svg_content = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"></svg>'
        return web.Response(text=svg_content, content_type="image/svg+xml")

    app.router.add_get("/share/js/bb.js", handle_bb_js)
    app.router.add_get("/share/svg/select-arrow-normal.svg", handle_svg_stub)
    app.router.add_static("/share/", path=str(share_stub_dir), name="share_static")

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="127.0.0.1", port=0)
    await site.start()

    assert site._server is not None
    sockets = site._server.sockets
    assert sockets is not None and len(sockets) > 0
    port = sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"

    yield {
        "base_url": base_url,
        "auth": auth,
        "audit": audit,
        "kvmd": kvmd,
        "app": app,
        "config": config,
    }

    await runner.cleanup()


# =============================================================================
# 1. Positive Tests (Code, Bearer, WS Push, Revoke + HID Reset)
# =============================================================================


@pytest.mark.asyncio
async def test_positive_code_and_bearer_and_revoke_hid(
    admin_test_server: dict[str, Any],
) -> None:
    """Verify code generation with ATX scope, bearer creation, and revoke with HID reset."""
    base_url = admin_test_server["base_url"]
    auth: AuthStore = admin_test_server["auth"]
    kvmd: MockKvmdClient = admin_test_server["kvmd"]
    audit: AuditBus = admin_test_server["audit"]

    async with ClientSession() as session:
        # A. Status snapshot
        async with session.get(f"{base_url}/status") as resp:
            assert resp.status == 200
            data = await resp.json()
            assert data["ok"] is True
            assert len(data["result"]["scopes_catalog"]) == 12
            assert data["result"]["ocr_available"] is True

        # B. Generate single-use approval code with only ATX scope
        post_headers = {"X-KVMD-MCP": "1", "Content-Type": "application/json"}
        async with session.post(
            f"{base_url}/codes/generate",
            json={"scopes": ["atx"], "ttl_sec": 600, "label": "ATX Power Controller"},
            headers=post_headers,
        ) as resp:
            assert resp.status == 200
            code_res = await resp.json()
            assert code_res["ok"] is True
            code = code_res["result"]["code"]
            assert len(code.replace("-", "")) == 12
            assert code_res["result"]["scopes"] == ["atx"]

        # C. Connect to WebSocket and verify live event stream
        ws_url = base_url.replace("http://", "ws://") + "/ws"
        async with session.ws_connect(
            ws_url, headers={"Host": base_url.replace("http://", "")}
        ) as ws:
            # 1. First message must be snapshot
            snap_msg = await ws.receive_json(timeout=5.0)
            assert snap_msg["type"] == "snapshot"

            # 2. Generate bearer token and verify "BEARER_CREATED" event on WS
            async with session.post(
                f"{base_url}/tokens/bearer",
                json={
                    "label": "CI Robot Agent",
                    "scopes": ["vision", "mouse", "keyboard"],
                    "ttl_sec": 86400,
                },
                headers=post_headers,
            ) as bearer_resp:
                assert bearer_resp.status == 200
                b_res = await bearer_resp.json()
                assert b_res["ok"] is True
                token = b_res["result"]["token"]
                token_id = b_res["result"]["token_id"]
                assert token.startswith("pikvm_mcp_pat_")

            # Verify WebSocket receives audit event
            event_received = False
            while True:
                msg = await ws.receive(timeout=5.0)
                if msg.type == WSMsgType.TEXT:
                    data = msg.json()
                    if (
                        data.get("type") == "audit"
                        and data.get("data", {}).get("category") == "BEARER_CREATED"
                    ):
                        event_received = True
                        break
            assert event_received is True

        # D. Simulate HID usage on the token and verify revoke triggers HID reset
        auth.record_tool_call(token_id=token_id, tool_name="mouse_click", scope="mouse")
        initial_hid_resets = kvmd.hid_reset_calls

        async with session.post(
            f"{base_url}/tokens/{token_id}/revoke",
            json={"force_hid_reset": True},
            headers=post_headers,
        ) as rev_resp:
            assert rev_resp.status == 200
            rev_res = await rev_resp.json()
            assert rev_res["ok"] is True
            assert rev_res["result"]["revoked"] is True
            assert rev_res["result"]["hid_reset"] is True

        assert kvmd.hid_reset_calls > initial_hid_resets

        # E. Emergency Revoke All requires confirmed: true
        async with session.post(
            f"{base_url}/tokens/revoke_all",
            json={"confirmed": True},
            headers=post_headers,
        ) as rev_all_resp:
            assert rev_all_resp.status == 200
            rev_all_res = await rev_all_resp.json()
            assert rev_all_res["ok"] is True
            assert rev_all_res["result"]["hid_reset"] is True

        # F. Clear Audit Log
        audit.publish("info", "TEST", "Test audit message")
        assert len(audit.recent()) > 0
        async with session.post(
            f"{base_url}/audit/clear",
            json={},
            headers=post_headers,
        ) as clear_resp:
            assert clear_resp.status == 200
            assert len(audit.recent()) == 0


# =============================================================================
# 2. Negative & Security Tests (SO_PEERCRED, CSRF, Sec-Fetch-Site, XSS)
# =============================================================================


@pytest.mark.asyncio
async def test_negative_security_peercred_csrf_and_xss(
    admin_test_server: dict[str, Any],
) -> None:
    """Verify unauthorized socket UID block, missing CSRF 403, and Sec-Fetch-Site enforcement."""
    base_url = admin_test_server["base_url"]
    config = ServerConfig(allowed_admin_uids=frozenset({0, 1000}))
    middleware = _create_security_middleware(config)

    # A. SO_PEERCRED block unauthorized local UID (e.g. kvmd-webterm UID 9999)
    class MockSocket:
        family = socket.AF_UNIX

        def getsockopt(self, _level: int, _optname: int, _buflen: int) -> bytes:
            return struct.pack("3i", 1234, 9999, 9999)

    mock_transport = type(
        "MockTransport",
        (),
        {"get_extra_info": lambda self, key: MockSocket() if key == "socket" else None},
    )()

    req = make_mocked_request("GET", "/status", transport=mock_transport)

    async def dummy_handler(_request: web.Request) -> web.StreamResponse:
        return web.Response(text="ok")

    resp = await middleware(req, dummy_handler)
    assert resp.status == 403

    # B. CSRF Header missing -> 403
    async with ClientSession() as session:
        async with session.post(
            f"{base_url}/codes/generate",
            json={"scopes": ["vision"]},
            headers={"Content-Type": "application/json"},
        ) as post_no_csrf:
            assert post_no_csrf.status == 403
            err = await post_no_csrf.json()
            assert "X-KVMD-MCP" in err["error"]

        # C. Content-Type not application/json -> 415
        async with session.post(
            f"{base_url}/codes/generate",
            data="raw text body",
            headers={"X-KVMD-MCP": "1", "Content-Type": "text/plain"},
        ) as post_bad_ctype:
            assert post_bad_ctype.status == 415

        # D. Sec-Fetch-Site: cross-site -> 403
        async with session.post(
            f"{base_url}/codes/generate",
            json={"scopes": ["vision"]},
            headers={
                "X-KVMD-MCP": "1",
                "Content-Type": "application/json",
                "Sec-Fetch-Site": "cross-site",
            },
        ) as post_cross_site:
            assert post_cross_site.status == 403

        # E. WebSocket Origin Mismatch -> 403
        ws_url = base_url.replace("http://", "ws://") + "/ws"
        with pytest.raises(Exception):
            async with session.ws_connect(
                ws_url,
                headers={
                    "Host": base_url.replace("http://", ""),
                    "Origin": "http://evil.hacker.com",
                },
            ):
                pass


# =============================================================================
# 3. Visual & UI Verification (Playwright Headless Chromium)
# =============================================================================


@pytest.mark.asyncio
async def test_visual_playwright_admin_console(
    admin_test_server: dict[str, Any],
) -> None:
    """Capture required screenshots across Desktop, Tablet, and Mobile with zero errors."""
    base_url = admin_test_server["base_url"]
    auth: AuthStore = admin_test_server["auth"]
    audit: AuditBus = admin_test_server["audit"]

    repo_root = Path(__file__).resolve().parent.parent
    screenshots_dir = repo_root / "docs" / "qa" / "PIKVMMCP-6" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    # Seed client and token for UI display
    xss_payload = '<script>window.__pwn=1</script>'
    client_label = f"Admin Agent {xss_payload}"
    _ = await auth.mint_bearer_token(
        label=client_label,
        scopes=["vision", "mouse", "keyboard"],
        ttl_sec=86400,
    )
    token_hash = list(auth._tokens.keys())[0]
    token_rec = auth._tokens[token_hash]
    token_rec.last_seen_at = "2026-11-19T14:00:00"
    token_rec.call_count = 42
    token_rec.denied_count = 1

    # Seed failure audit log
    audit.publish(
        severity="error",
        category="SCOPE_DENIED",
        message=f"Scope 'atx' denied for {xss_payload}",
        client_label=client_label,
        detail={"denied_scope": "atx"},
    )

    console_errors: list[str] = []
    failed_requests: list[str] = []

    eval_dims = "() => [document.documentElement.scrollWidth, window.innerWidth]"

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on(
            "response",
            lambda resp: (
                failed_requests.append(f"{resp.status} {resp.url}")
                if resp.status >= 400
                else None
            ),
        )

        admin_url = f"{base_url}/"

        # 1. Desktop Viewport (1920x1080)
        await page.set_viewport_size({"width": 1920, "height": 1080})
        t0 = time.time()
        await page.goto(admin_url, wait_until="networkidle")
        load_time_ms = (time.time() - t0) * 1000.0

        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, (
            f"Desktop overflow: scrollWidth {scroll_w} > innerWidth {inner_w}"
        )
        await page.screenshot(path=str(screenshots_dir / "responsive-desktop.png"))

        # 2. Checkboxes all checked by default
        await page.screenshot(
            path=str(screenshots_dir / "scopes-all-checked-before.png")
        )

        # 3. Unselect all, then select ONLY atx and touch
        await page.click("#btn-unselect-all")
        await page.check("#scope-atx")
        await page.check("#scope-touch")
        await page.screenshot(
            path=str(screenshots_dir / "scopes-atx-touch-only-after.png")
        )

        # 4. Generate OAuth Code
        if await page.is_hidden("#code-drawer-content"):
            await page.click("#btn-toggle-code-drawer")
        await page.click("#btn-gen-code")
        await page.wait_for_selector("#oauth-code-display:not(.hidden)", timeout=3000)
        await page.screenshot(
            path=str(screenshots_dir / "oauth-code-generated-after.png")
        )

        # 5. Bearer warning collapsed before
        assert await page.is_hidden("#bearer-drawer-content")
        await page.screenshot(
            path=str(screenshots_dir / "bearer-warning-collapsed-before.png")
        )

        # 6. Reveal bearer generator and generate token
        await page.click("#btn-toggle-bearer")
        await page.fill("#bearer-label", "Integration Test Bearer")
        await page.click("#btn-gen-bearer")
        await page.wait_for_selector("#modal-bearer:not(.hidden)", timeout=3000)
        await page.screenshot(
            path=str(screenshots_dir / "bearer-modal-revealed-after.png")
        )

        # Close bearer modal
        await page.click("#btn-modal-close-bearer")

        # 7. Connected client and failure log visible
        await page.screenshot(
            path=str(screenshots_dir / "client-connected-and-failure-log-before.png")
        )

        # 8. Instant Revoke of client
        await page.click(f'button.btn-revoke[data-token-id="{token_rec.token_id}"]')
        await asyncio.sleep(0.5)
        await page.screenshot(path=str(screenshots_dir / "client-revoked-after.png"))

        # Verify XSS script was not executed
        pwn_val = await page.evaluate("() => window.__pwn")
        assert pwn_val is None, "XSS execution detected!"

        # 9. Tablet Viewport (768x1024)
        await page.set_viewport_size({"width": 768, "height": 1024})
        await asyncio.sleep(0.3)
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, (
            f"Tablet overflow: scrollWidth {scroll_w} > innerWidth {inner_w}"
        )
        await page.screenshot(path=str(screenshots_dir / "responsive-tablet.png"))

        # 10. Mobile Viewport (375x667)
        await page.set_viewport_size({"width": 375, "height": 667})
        await asyncio.sleep(0.3)
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, (
            f"Mobile overflow: scrollWidth {scroll_w} > innerWidth {inner_w}"
        )
        await page.screenshot(path=str(screenshots_dir / "responsive-mobile.png"))

        await browser.close()

    print("FAILED REQUESTS:", failed_requests)
    print("CONSOLE ERRORS:", console_errors)
    assert len(console_errors) == 0, f"Found console errors: {console_errors}"
    assert len(failed_requests) == 0, f"Found failed requests: {failed_requests}"
    assert load_time_ms < 3000.0, f"Page load time {load_time_ms}ms exceeded 3000ms threshold"
