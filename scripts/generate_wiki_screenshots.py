#!/usr/bin/env python3
"""Generate crisp UI screenshots for the PiKVM MCP Project Wiki and QA proof packet."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Any

from aiohttp import web
from playwright.async_api import async_playwright

from kvmd_mcp.admin_routes import create_admin_app
from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.oauth_routes import register_oauth_routes


class DummyKvmdClient(KvmdClient):
    """Mock KvmdClient for UI capture."""

    def __init__(self, config: ServerConfig, audit: AuditBus) -> None:
        super().__init__(config=config, audit=audit)

    async def get_streamer_ocr(self) -> dict[str, Any]:
        return {"ok": True, "result": {"available": True}}

    async def reset_hid_failsafe(self) -> bool:
        return True


async def main() -> None:
    repo_root = Path(__file__).resolve().parent.parent
    wiki_images_dir = repo_root / "docs" / "wiki" / "images"
    qa_screenshots_dir = repo_root / "docs" / "qa" / "PIKVMMCP-9" / "screenshots"

    wiki_images_dir.mkdir(parents=True, exist_ok=True)
    qa_screenshots_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory() as tmp_dir:
        tmp_path = Path(tmp_dir)
        storage = FileStorageBackend(tmp_path / "tokens.json")
        audit = AuditBus(maxlen=200)
        auth = AuthStore(storage=storage, audit=audit)
        await auth.initialize()
        config = ServerConfig()
        kvmd = DummyKvmdClient(config=config, audit=audit)

        admin_web_root = repo_root / "web" / "extras" / "mcp" / "admin"
        oauth_web_root = repo_root / "web" / "extras" / "mcp"
        share_stub_dir = repo_root / "tests" / "fixtures" / "pikvm_share_stub"

        # 1. Admin App Setup
        admin_app = create_admin_app(
            auth=auth, kvmd=kvmd, audit=audit, config=config, web_root=admin_web_root
        )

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

        admin_app.router.add_get("/share/js/bb.js", handle_bb_js)
        admin_app.router.add_get("/share/svg/select-arrow-normal.svg", handle_svg_stub)
        admin_app.router.add_static(
            "/share/", path=str(share_stub_dir), name="share_static_admin"
        )

        admin_runner = web.AppRunner(admin_app)
        await admin_runner.setup()
        admin_site = web.TCPSite(admin_runner, host="127.0.0.1", port=0)
        await admin_site.start()
        assert admin_site._server is not None
        admin_sockets = getattr(admin_site._server, "sockets", None)
        assert admin_sockets and len(admin_sockets) > 0
        admin_port: int = admin_sockets[0].getsockname()[1]
        admin_url = f"http://127.0.0.1:{admin_port}/"

        # 2. OAuth & Approve App Setup
        oauth_app = web.Application()
        register_oauth_routes(
            oauth_app, auth=auth, audit=audit, config=config, web_root=oauth_web_root
        )
        oauth_app.router.add_get("/share/js/bb.js", handle_bb_js)
        oauth_app.router.add_static(
            "/share/", path=str(share_stub_dir), name="share_static_oauth"
        )

        oauth_runner = web.AppRunner(oauth_app)
        await oauth_runner.setup()
        oauth_site = web.TCPSite(oauth_runner, host="127.0.0.1", port=0)
        await oauth_site.start()
        assert oauth_site._server is not None
        oauth_sockets = getattr(oauth_site._server, "sockets", None)
        assert oauth_sockets and len(oauth_sockets) > 0
        oauth_port: int = oauth_sockets[0].getsockname()[1]
        oauth_base_url = f"http://127.0.0.1:{oauth_port}"

        # Seed data for visual fidelity
        _ = await auth.mint_bearer_token(
            label="Anthropic Claude Code",
            scopes=["vision", "ocr", "mouse", "keyboard", "atx"],
            ttl_sec=86400,
        )
        token_hash1 = list(auth._tokens.keys())[0]
        tok1 = auth._tokens[token_hash1]
        tok1.last_seen_at = "2026-11-19T14:45:10"
        tok1.call_count = 58
        tok1.denied_count = 0

        _ = await auth.mint_bearer_token(
            label="Cursor IDE Assistant",
            scopes=["vision", "system"],
            ttl_sec=86400,
        )
        token_hash2 = list(auth._tokens.keys())[1]
        tok2 = auth._tokens[token_hash2]
        tok2.last_seen_at = "2026-11-19T14:46:00"
        tok2.call_count = 14
        tok2.denied_count = 1

        audit.publish(
            severity="info",
            category="AUTH_SUCCESS",
            message="Bearer token issued for Anthropic Claude Code",
            client_label="Anthropic Claude Code",
        )
        audit.publish(
            severity="info",
            category="TOOL_CALL",
            message="Tool 'pikvm_screenshot' executed by Anthropic Claude Code",
            client_label="Anthropic Claude Code",
            detail={"tool": "pikvm_screenshot", "duration_ms": 42.5},
        )
        audit.publish(
            severity="warning",
            category="SCOPE_DENIED",
            message="Scope 'atx' denied for tool 'pikvm_atx_power'",
            client_label="Cursor IDE Assistant",
            detail={"denied_scope": "atx", "granted_scopes": ["vision", "system"]},
        )

        sample_code = auth.mint_approval_code(
            scopes=["vision", "ocr", "mouse", "keyboard", "atx"],
            ttl_sec=300,
        )

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()

            # --- Admin Console Desktop (1920x1080) ---
            await page.set_viewport_size({"width": 1920, "height": 1080})
            await page.goto(admin_url, wait_until="networkidle")

            # 1. wiki-admin-overview.png & responsive-desktop.png
            admin_overview_path = wiki_images_dir / "wiki-admin-overview.png"
            await page.screenshot(path=str(admin_overview_path))
            await page.screenshot(path=str(qa_screenshots_dir / "responsive-desktop.png"))

            # 2. wiki-scope-matrix.png
            scopes_el = await page.query_selector("#section-scopes")
            if scopes_el:
                await scopes_el.screenshot(path=str(wiki_images_dir / "wiki-scope-matrix.png"))
            else:
                await page.screenshot(path=str(wiki_images_dir / "wiki-scope-matrix.png"))

            # 3. wiki-oauth-code.png
            await page.click("#btn-gen-code")
            await page.wait_for_selector("#oauth-code-display:not(.hidden)", timeout=3000)
            code_el = await page.query_selector("#section-oauth-generator")
            if code_el:
                await code_el.screenshot(path=str(wiki_images_dir / "wiki-oauth-code.png"))
            else:
                await page.screenshot(path=str(wiki_images_dir / "wiki-oauth-code.png"))

            # 4. wiki-bearer-modal.png
            await page.click("#btn-toggle-bearer")
            await page.fill("#bearer-label", "Automation Worker (Headless)")
            await page.click("#btn-gen-bearer")
            await page.wait_for_selector("#modal-bearer:not(.hidden)", timeout=3000)
            await page.screenshot(path=str(wiki_images_dir / "wiki-bearer-modal.png"))
            await page.click("#btn-modal-close-bearer")

            # 5. wiki-live-clients-and-audit.png
            clients_sec = await page.query_selector("#section-clients")
            if clients_sec:
                await page.evaluate("el => el.scrollIntoView()", clients_sec)
                await asyncio.sleep(0.3)
            await page.screenshot(path=str(wiki_images_dir / "wiki-live-clients-and-audit.png"))

            # --- Responsive Tablet (768x1024) ---
            await page.set_viewport_size({"width": 768, "height": 1024})
            await page.goto(admin_url, wait_until="networkidle")
            await page.screenshot(path=str(qa_screenshots_dir / "responsive-tablet.png"))

            # --- Responsive Mobile (375x667) ---
            await page.set_viewport_size({"width": 375, "height": 667})
            await page.goto(admin_url, wait_until="networkidle")
            await page.screenshot(path=str(qa_screenshots_dir / "responsive-mobile.png"))

            # --- Approve Page (1920x1080) ---
            await page.set_viewport_size({"width": 1920, "height": 1080})
            approve_url = (
                f"{oauth_base_url}/approve?client_name=Claude%20Code"
                f"&redirect_uri=http://127.0.0.1:8080/callback"
            )
            await page.goto(approve_url, wait_until="networkidle")
            # Fill code for display
            clean_code = sample_code.replace("-", "")
            await page.fill("#approval-code", clean_code)
            await page.screenshot(path=str(wiki_images_dir / "wiki-approve-page.png"))

            await browser.close()

        await admin_runner.cleanup()
        await oauth_runner.cleanup()

    # Copy all 6 wiki images to qa_screenshots_dir
    for img_name in [
        "wiki-admin-overview.png",
        "wiki-scope-matrix.png",
        "wiki-oauth-code.png",
        "wiki-approve-page.png",
        "wiki-bearer-modal.png",
        "wiki-live-clients-and-audit.png",
    ]:
        src = wiki_images_dir / img_name
        dst = qa_screenshots_dir / img_name
        shutil.copyfile(src, dst)

    print(f"Screenshots successfully generated into {wiki_images_dir} and {qa_screenshots_dir}")


if __name__ == "__main__":
    asyncio.run(main())
