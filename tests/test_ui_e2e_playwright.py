"""Annotated Playwright Multi-Actor Visual Journey Test Suite for PiKVM MCP.

Captures all 10 mandatory visual proof screenshots across Desktop (1920x1080),
Tablet (768x1024), and Mobile (375x667) viewports into docs/qa/PIKVMMCP-10/screenshots/.
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from pathlib import Path
from typing import Any, AsyncGenerator

import pytest
from aiohttp import web
from playwright.async_api import async_playwright

from kvmd_mcp.admin_routes import create_admin_app
from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.oauth_routes import register_oauth_routes


class PlaywrightMockKvmd(KvmdClient):
    """Mock KVMD client providing streamer and OCR status for Playwright tests."""

    async def get_streamer_ocr(self) -> dict[str, Any]:
        return {"ok": True, "result": {"available": True}}

    async def reset_hid_failsafe(self) -> bool:
        return True


@pytest.fixture
async def ui_e2e_server(
    tmp_path: Path,
) -> AsyncGenerator[dict[str, Any], None]:
    """Runs a unified test server mounting Admin Console, Approve UI, and share stubs."""
    repo_root = Path(__file__).resolve().parent.parent
    web_root = repo_root / "web" / "extras" / "mcp"
    share_stub_dir = repo_root / "tests" / "fixtures" / "pikvm_share_stub"

    storage = FileStorageBackend(tmp_path / "tokens.json")
    audit = AuditBus(maxlen=200)
    auth = AuthStore(storage=storage, audit=audit)
    await auth.initialize()
    config = ServerConfig()
    kvmd = PlaywrightMockKvmd(config=config, audit=audit)

    # 1. Build admin app
    admin_web_root = web_root / "admin"
    admin_app = create_admin_app(
        auth=auth,
        kvmd=kvmd,
        audit=audit,
        config=config,
        web_root=admin_web_root,
    )

    # 2. Build public app with OAuth & Approval routes
    public_app = web.Application()
    register_oauth_routes(
        public_app,
        auth=auth,
        audit=audit,
        config=config,
        web_root=web_root,
    )

    # 3. Mount share static stubs on both apps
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

    for a, name_pfx in ((admin_app, "admin"), (public_app, "public")):
        a.router.add_get("/share/js/bb.js", handle_bb_js)
        a.router.add_get("/share/svg/select-arrow-normal.svg", handle_svg_stub)
        a.router.add_static("/share/", path=str(share_stub_dir), name=f"{name_pfx}_share_static")

    # Start admin server
    admin_runner = web.AppRunner(admin_app)
    await admin_runner.setup()
    admin_site = web.TCPSite(admin_runner, host="127.0.0.1", port=0)
    await admin_site.start()
    assert admin_site._server and admin_site._server.sockets
    admin_port = admin_site._server.sockets[0].getsockname()[1]
    admin_base_url = f"http://127.0.0.1:{admin_port}"

    # Start public server
    public_runner = web.AppRunner(public_app)
    await public_runner.setup()
    public_site = web.TCPSite(public_runner, host="127.0.0.1", port=0)
    await public_site.start()
    assert public_site._server and public_site._server.sockets
    public_port = public_site._server.sockets[0].getsockname()[1]
    public_base_url = f"http://127.0.0.1:{public_port}"

    yield {
        "admin_base_url": admin_base_url,
        "public_base_url": public_base_url,
        "auth": auth,
        "audit": audit,
        "repo_root": repo_root,
    }

    await admin_runner.cleanup()
    await public_runner.cleanup()


@pytest.mark.asyncio
async def test_ui_e2e_playwright_multi_actor_journey(
    ui_e2e_server: dict[str, Any],
) -> None:
    """Execute complete multi-actor UI journey and capture all 10 annotated screenshots."""
    admin_base_url = ui_e2e_server["admin_base_url"]
    public_base_url = ui_e2e_server["public_base_url"]
    auth: AuthStore = ui_e2e_server["auth"]
    audit: AuditBus = ui_e2e_server["audit"]
    repo_root: Path = ui_e2e_server["repo_root"]

    screenshots_dir = repo_root / "docs" / "qa" / "PIKVMMCP-10" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    # Register client and create pending OAuth request for the approval portal
    import base64
    import secrets

    client = auth.register_client("Claude Desktop Agent", ["http://127.0.0.1:8080/cb"])
    verifier = secrets.token_urlsafe(32)
    verifier_hash = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")
    req = auth.create_oauth_request(
        client_id=client.client_id,
        redirect_uri="http://127.0.0.1:8080/cb",
        code_challenge=challenge,
        code_challenge_method="S256",
        scopes=["atx", "touch"],
        state="playwright-state",
    )

    console_errors: list[str] = []
    page_errors: list[str] = []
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
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on(
            "response",
            lambda resp: (
                failed_requests.append(f"{resp.status} {resp.url}")
                if resp.status >= 400
                else None
            ),
        )

        admin_url = f"{admin_base_url}/"

        # ---------------------------------------------------------------------
        # 1. Responsive Viewports on Approval Portal (/approve)
        # ---------------------------------------------------------------------
        approve_url = (
            f"{public_base_url}/approve?req_id={req.req_id}&client_name=Claude+Desktop+Agent"
            f"&requested_scopes=atx,touch&redirect_uri=http://127.0.0.1:8080/cb"
        )

        # 1a. Desktop (1920x1080)
        await page.set_viewport_size({"width": 1920, "height": 1080})
        t0 = time.time()
        await page.goto(approve_url, wait_until="networkidle")
        load_time_ms = (time.time() - t0) * 1000.0
        assert load_time_ms < 3000.0, f"Page load too slow: {load_time_ms}ms"

        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, f"Desktop overflow: {scroll_w} > {inner_w}"
        # Screenshot 1: responsive-desktop.png
        await page.screenshot(path=str(screenshots_dir / "responsive-desktop.png"))

        # 1b. Tablet (768x1024)
        await page.set_viewport_size({"width": 768, "height": 1024})
        await asyncio.sleep(0.2)
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, f"Tablet overflow: {scroll_w} > {inner_w}"
        # Screenshot 2: responsive-tablet.png
        await page.screenshot(path=str(screenshots_dir / "responsive-tablet.png"))

        # 1c. Mobile (375x667)
        await page.set_viewport_size({"width": 375, "height": 667})
        await asyncio.sleep(0.2)
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w, f"Mobile overflow: {scroll_w} > {inner_w}"
        # Screenshot 3: responsive-mobile.png
        await page.screenshot(path=str(screenshots_dir / "responsive-mobile.png"))

        # ---------------------------------------------------------------------
        # 2. Desktop Viewport (1920x1080): Admin Landing (12 Scopes Checked)
        # ---------------------------------------------------------------------
        await page.set_viewport_size({"width": 1920, "height": 1080})
        await page.goto(admin_url, wait_until="networkidle")
        # Screenshot 4: 01-admin-landing-12scopes-before.png
        await page.screenshot(
            path=str(screenshots_dir / "01-admin-landing-12scopes-before.png")
        )

        # ---------------------------------------------------------------------
        # 3. Admin: Select Custom Scopes (ATX & Touch) and Generate Approval Code
        # ---------------------------------------------------------------------
        await page.click("#btn-unselect-all")
        await page.check("#scope-atx")
        await page.check("#scope-touch")
        if await page.is_hidden("#code-drawer-content"):
            await page.click("#btn-toggle-code-drawer")
        await page.click("#btn-gen-code")
        await page.wait_for_selector("#oauth-code-display:not(.hidden)", timeout=3000)

        # Retrieve generated code
        code_text = (await page.inner_text("#oauth-code-value")).strip()
        assert len(code_text.replace("-", "")) == 12
        await page.locator("#section-oauth").scroll_into_view_if_needed()

        # Screenshot 5: 02-admin-custom-scopes-and-code-generated.png
        await page.screenshot(
            path=str(screenshots_dir / "02-admin-custom-scopes-and-code-generated.png")
        )
        await page.screenshot(
            path=str(screenshots_dir / "02-admin-scope-atx-touch-after.png")
        )

        # ---------------------------------------------------------------------
        # 4. Public Approval Flow: Code Validation & Authorization
        # ---------------------------------------------------------------------
        await page.goto(approve_url, wait_until="networkidle")
        # Trigger client-side validation guard to capture interactive validation state
        await page.click("#btn-authorize")
        await page.wait_for_selector("#status-message:not(.status-hidden)", timeout=3000)

        # Screenshot 6: 03-public-approve-code-before.png
        await page.screenshot(
            path=str(screenshots_dir / "03-public-approve-code-before.png")
        )

        # Fill approval code
        await page.fill("#approval-code", code_text.replace("-", "").lower())
        formatted_val = await page.input_value("#approval-code")
        assert "-" in formatted_val

        # Submit approval
        await page.click("#btn-authorize")
        await page.wait_for_selector(".status-success", timeout=3000)

        # Screenshot 7: 04-public-approve-authorized-after.png
        await page.screenshot(
            path=str(screenshots_dir / "04-public-approve-authorized-after.png")
        )

        # Now simulate connected agent activity: mint token & record denied call
        token_str = await auth.mint_bearer_token(
            label="Claude Desktop Agent",
            scopes=["atx", "touch"],
        )
        token_rec = auth.verify_token(token_str)
        token_rec.call_count = 14
        token_rec.denied_count = 1
        token_rec.last_seen_at = "2026-11-19T14:30:00"

        audit.publish(
            severity="warning",
            category="SCOPE_DENIED",
            message="Scope 'keyboard' denied for Claude Desktop Agent",
            client_label="Claude Desktop Agent",
            detail={"scope": "keyboard"},
        )

        # ---------------------------------------------------------------------
        # 5. Return to Admin: Live Connected Clients & Failure Logs
        # ---------------------------------------------------------------------
        await page.goto(admin_url, wait_until="networkidle")
        await page.wait_for_selector(
            f'button.btn-revoke[data-token-id="{token_rec.token_id}"]', timeout=3000
        )
        await page.locator("#section-clients").scroll_into_view_if_needed()
        # Screenshot 8: 05-admin-live-client-and-failure-log.png
        await page.screenshot(
            path=str(screenshots_dir / "05-admin-live-client-and-failure-log.png")
        )

        # ---------------------------------------------------------------------
        # 6. Admin: Bearer Warning Drawer & Modal
        # ---------------------------------------------------------------------
        await page.locator("#section-bearer").scroll_into_view_if_needed()
        await page.click("#btn-toggle-bearer")
        await page.fill("#bearer-label", "Production Backup Key")
        await page.click("#btn-gen-bearer")
        await page.wait_for_selector("#modal-bearer:not(.hidden)", timeout=3000)

        # Screenshot 9: 06-admin-bearer-warning-and-modal.png
        await page.screenshot(
            path=str(screenshots_dir / "06-admin-bearer-warning-and-modal.png")
        )
        await page.click("#btn-modal-close-bearer")

        # ---------------------------------------------------------------------
        # 7. Admin: One-Click Revocation & Lockout
        # ---------------------------------------------------------------------
        await page.locator("#section-clients").scroll_into_view_if_needed()
        await page.click(f'button.btn-revoke[data-token-id="{token_rec.token_id}"]')
        await asyncio.sleep(0.5)

        # Screenshot 10: 07-admin-revoked-lockout-after.png
        await page.screenshot(
            path=str(screenshots_dir / "07-admin-revoked-lockout-after.png")
        )

        await browser.close()

    # Invariants Verification
    assert console_errors == [], f"Unexpected console errors: {console_errors}"
    assert page_errors == [], f"Unexpected unhandled page errors: {page_errors}"

    # Verify all 10 screenshots exist and have distinct SHA-256 hashes
    required_pngs = [
        "responsive-desktop.png",
        "responsive-tablet.png",
        "responsive-mobile.png",
        "01-admin-landing-12scopes-before.png",
        "02-admin-custom-scopes-and-code-generated.png",
        "03-public-approve-code-before.png",
        "04-public-approve-authorized-after.png",
        "05-admin-live-client-and-failure-log.png",
        "06-admin-bearer-warning-and-modal.png",
        "07-admin-revoked-lockout-after.png",
    ]

    hashes: dict[str, str] = {}
    for name in required_pngs:
        p = screenshots_dir / name
        assert p.is_file(), f"Missing required screenshot: {name}"
        sha = hashlib.sha256(p.read_bytes()).hexdigest()
        assert sha not in hashes.values(), (
            f"Duplicate screenshot hash detected for {name}! Visual proof must be distinct."
        )
        hashes[name] = sha
