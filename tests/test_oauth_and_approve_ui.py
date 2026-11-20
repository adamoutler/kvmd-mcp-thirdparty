"""Unit and Playwright UI tests for OAuth 2.1 routes, discovery, and Code-Entry Approval UI."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from pathlib import Path
from typing import Any

import pytest
from aiohttp import ClientSession, web
from playwright.async_api import async_playwright

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import UnauthorizedError
from kvmd_mcp.oauth_routes import register_oauth_routes, resolve_public_origin_and_base


@pytest.fixture
async def oauth_test_server(tmp_path: Path) -> Any:
    """Fixture running ephemeral aiohttp test server with oauth routes and share stubs."""
    app = web.Application()
    storage = FileStorageBackend(tmp_path / "tokens.json")
    audit = AuditBus(maxlen=200)
    auth = AuthStore(storage=storage, audit=audit)
    await auth.initialize()
    config = ServerConfig()

    repo_root = Path(__file__).resolve().parent.parent
    web_root = repo_root / "web" / "extras" / "mcp"
    share_stub_dir = repo_root / "tests" / "fixtures" / "pikvm_share_stub"

    # Mount routes and static stubs
    register_oauth_routes(app, auth=auth, audit=audit, config=config, web_root=web_root)
    app.router.add_static("/share/", path=str(share_stub_dir), name="share_static")

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="127.0.0.1", port=0)
    await site.start()

    # Retrieve allocated port
    assert site._server is not None
    sockets = site._server.sockets
    assert sockets is not None and len(sockets) > 0
    port = sockets[0].getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"

    yield {"base_url": base_url, "auth": auth, "audit": audit, "app": app}

    await runner.cleanup()


@pytest.mark.asyncio
async def test_positive_discovery_subpath_and_root(oauth_test_server: dict[str, Any]) -> None:
    """Verify X-MCP-Base-Path subpath vs root renders matching URLs in llms.txt and discovery."""
    base_url = oauth_test_server["base_url"]

    async with ClientSession() as session:
        # Case A: Plugin-scoped subpath (/extras/mcp)
        headers_subpath = {"Host": "pikvm.local", "X-MCP-Base-Path": "/extras/mcp"}
        async with session.get(f"{base_url}/llms.txt", headers=headers_subpath) as resp:
            assert resp.status == 200
            assert resp.content_type == "text/markdown"
            text_sub = await resp.text()
            assert "http://pikvm.local/extras/mcp/oauth/token" in text_sub
            assert "http://pikvm.local/extras/mcp/approve" in text_sub
            assert "—" not in text_sub
            assert "–" not in text_sub

        async with session.get(
            f"{base_url}/.well-known/oauth-authorization-server", headers=headers_subpath
        ) as resp:
            assert resp.status == 200
            meta_sub = await resp.json()
            assert meta_sub["issuer"] == "http://pikvm.local/extras/mcp"
            assert meta_sub["token_endpoint"] == "http://pikvm.local/extras/mcp/oauth/token"
            assert meta_sub["authorization_endpoint"] == "http://pikvm.local/extras/mcp/oauth/authorize"
            assert "S256" in meta_sub["code_challenge_methods_supported"]
            assert len(meta_sub["scopes_supported"]) == 12

        # Case B: Dedicated port root (empty base path)
        headers_root = {"Host": "pikvm.local:8443", "X-MCP-Base-Path": ""}
        async with session.get(f"{base_url}/llms.txt", headers=headers_root) as resp:
            assert resp.status == 200
            text_root = await resp.text()
            assert "http://pikvm.local:8443/oauth/token" in text_root
            assert "http://pikvm.local:8443/approve" in text_root

        async with session.get(
            f"{base_url}/.well-known/oauth-authorization-server", headers=headers_root
        ) as resp:
            assert resp.status == 200
            meta_root = await resp.json()
            assert meta_root["issuer"] == "http://pikvm.local:8443"
            assert meta_root["token_endpoint"] == "http://pikvm.local:8443/oauth/token"


@pytest.mark.asyncio
async def test_positive_pkce_browser_flow_and_headless_token(
    oauth_test_server: dict[str, Any],
) -> None:
    """Verify full PKCE flow, 1-step headless code exchange, and RFC 7009 revocation."""
    base_url = oauth_test_server["base_url"]
    auth: AuthStore = oauth_test_server["auth"]

    async with ClientSession() as session:
        # 1. DCR: Register client
        dcr_payload = {
            "client_name": "Test Runner",
            "redirect_uris": ["http://127.0.0.1:9090/callback"],
        }
        async with session.post(f"{base_url}/oauth/register", json=dcr_payload) as resp:
            assert resp.status == 201
            dcr_data = await resp.json()
            client_id = dcr_data["client_id"]

        # 2. Authorization request with PKCE S256
        verifier = secrets.token_urlsafe(32)
        verifier_hash = hashlib.sha256(verifier.encode("ascii")).digest()
        challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")

        auth_params = {
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9090/callback",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "vision mouse",
            "state": "xyz987",
        }
        async with session.get(
            f"{base_url}/oauth/authorize", params=auth_params, allow_redirects=False
        ) as resp:
            assert resp.status == 302
            location = resp.headers["Location"]
            assert "/approve?" in location
            assert "req_id=" in location
            req_id = location.split("req_id=")[1].split("&")[0]

        # 3. Mint Crockford approval code in Admin Console
        code = auth.mint_approval_code(scopes=["vision", "mouse"], ttl_sec=300)

        # 4. Approve request via /oauth/approve
        approve_payload = {"approval_code": code, "req_id": req_id}
        approve_headers = {"X-KVMD-MCP-Approve": "1", "Sec-Fetch-Site": "same-origin"}
        async with session.post(
            f"{base_url}/oauth/approve", json=approve_payload, headers=approve_headers
        ) as resp:
            assert resp.status == 200
            res = await resp.json()
            assert res["ok"] is True
            redirect_to = res["result"]["redirect_to"]
            assert "code=" in redirect_to
            assert "state=xyz987" in redirect_to
            auth_code = redirect_to.split("code=")[1].split("&")[0]

        # 5. Token exchange via POST /oauth/token
        token_payload = {
            "grant_type": "authorization_code",
            "code": auth_code,
            "code_verifier": verifier,
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:9090/callback",
        }
        async with session.post(f"{base_url}/oauth/token", data=token_payload) as resp:
            assert resp.status == 200
            tok_data = await resp.json()
            access_token = tok_data["access_token"]
            assert access_token.startswith("pikvm_mcp_oat_")

        # 6. Verify token
        rec = auth.verify_token(access_token)
        assert "vision" in rec.scopes

        # 7. Headless 1-step approval_code exchange
        code2 = auth.mint_approval_code(scopes=["system", "atx"], ttl_sec=300)
        headless_payload = {
            "grant_type": "urn:pikvm:params:oauth:grant-type:approval_code",
            "code": code2,
            "client_name": "CLI Headless Worker",
        }
        async with session.post(f"{base_url}/oauth/token", json=headless_payload) as resp:
            assert resp.status == 200
            head_data = await resp.json()
            headless_token = head_data["access_token"]
            assert headless_token.startswith("pikvm_mcp_oat_")

        rec2 = auth.verify_token(headless_token)
        assert rec2.scopes == ("atx", "system")

        # 8. Revoke token via RFC 7009 /oauth/revoke
        async with session.post(f"{base_url}/oauth/revoke", json={"token": access_token}) as resp:
            assert resp.status == 200

        with pytest.raises(UnauthorizedError):
            auth.verify_token(access_token)


@pytest.mark.asyncio
async def test_positive_dash_style_oauth_polling_admin_click_approve_and_refresh_token(
    oauth_test_server: dict[str, Any],
) -> None:
    """Verify Dash-style OAuth 2.0 + PKCE polling, admin approve/deny, and refresh_token."""
    base_url = oauth_test_server["base_url"]
    auth: AuthStore = oauth_test_server["auth"]

    async with ClientSession() as session:
        # 1. Wildcard .well-known GET & HEAD discovery
        for wk_url in (
            f"{base_url}/.well-known/oauth-protected-resource",
            f"{base_url}/.well-known/oauth-protected-resource/extras/mcp/mcp",
            f"{base_url}/.well-known/oauth-authorization-server",
            f"{base_url}/.well-known/oauth-authorization-server/extras/mcp/mcp",
            f"{base_url}/.well-known/openid-configuration",
            f"{base_url}/.well-known/openid-configuration/extras/mcp/mcp",
        ):
            async with session.head(wk_url) as h_resp:
                assert h_resp.status == 200
            async with session.get(wk_url) as g_resp:
                assert g_resp.status == 200
                meta = await g_resp.json()
                assert meta

        # 2. Register client via DCR
        async with session.post(
            f"{base_url}/oauth/register",
            json={"client_name": "Dash Style Codex", "redirect_uris": ["http://127.0.0.1:4321/cb"]},
        ) as reg_resp:
            assert reg_resp.status == 201
            reg_data = await reg_resp.json()
            client_id = reg_data["client_id"]
            assert "refresh_token" in reg_data["grant_types"]

        # 3. Client metadata lookup endpoint (/oauth/clients/{client_id})
        async with session.get(f"{base_url}/oauth/clients/{client_id}") as cl_resp:
            assert cl_resp.status == 200
            cl_data = await cl_resp.json()
            assert cl_data["client_name"] == "Dash Style Codex"

        # 4. Initiate OAuth authorize request
        verifier = secrets.token_urlsafe(32)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        auth_params = {
            "client_id": client_id,
            "redirect_uri": "http://127.0.0.1:4321/cb",
            "response_type": "code",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "scope": "vision keyboard",
            "state": "dash-state-42",
        }
        async with session.get(
            f"{base_url}/oauth/authorize", params=auth_params, allow_redirects=False
        ) as auth_resp:
            assert auth_resp.status == 302
            loc = auth_resp.headers["Location"]
            assert "req_id=" in loc
            assert "poll_token=" in loc
            assert "user_code=PIKVM-" in loc
            req_id = loc.split("req_id=")[1].split("&")[0]
            poll_token = loc.split("poll_token=")[1].split("&")[0]

        # 5. Poll /oauth/authorize/status/{req_id} while pending
        async with session.get(
            f"{base_url}/oauth/authorize/status/{req_id}",
            params={"poll_token": poll_token},
        ) as poll_resp:
            assert poll_resp.status == 200
            poll_data = await poll_resp.json()
            assert poll_data["status"] == "pending"
            assert poll_data["user_code"].startswith("PIKVM-")
            assert poll_data["redirect_url"] is None

        # 6. Admin approves request directly in AuthStore (simulating Admin Console click)
        auth_code = auth.approve_oauth_request(
            req_id, approved_scopes=["vision", "keyboard"], ttl_sec=3600
        )
        assert auth_code.startswith("code_")

        # 7. Next poll returns status="approved" and redirect_url with code + state
        async with session.get(
            f"{base_url}/oauth/authorize/status/{req_id}",
            params={"poll_token": poll_token},
        ) as poll_resp2:
            assert poll_resp2.status == 200
            poll_data2 = await poll_resp2.json()
            assert poll_data2["status"] == "approved"
            assert f"code={auth_code}" in poll_data2["redirect_url"]
            assert "state=dash-state-42" in poll_data2["redirect_url"]

        # 8. Exchange code at /oauth/token using Basic Auth header for client_id
        basic_creds = base64.b64encode(f"{client_id}:".encode("utf-8")).decode("ascii")
        async with session.post(
            f"{base_url}/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": auth_code,
                "code_verifier": verifier,
                "redirect_uri": "http://127.0.0.1:4321/cb",
            },
            headers={"Authorization": f"Basic {basic_creds}"},
        ) as tok_resp:
            assert tok_resp.status == 200
            tok_data = await tok_resp.json()
            access_token = tok_data["access_token"]
            refresh_token = tok_data["refresh_token"]
            assert access_token.startswith("pikvm_mcp_oat_")
            assert refresh_token.startswith("pikvm_mcp_rt_")

        # 9. Rotate token via grant_type=refresh_token
        async with session.post(
            f"{base_url}/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
            },
        ) as ref_resp:
            assert ref_resp.status == 200
            ref_data = await ref_resp.json()
            new_access = ref_data["access_token"]
            new_refresh = ref_data["refresh_token"]
            assert new_access != access_token
            assert new_refresh != refresh_token
            rec = auth.verify_token(new_access)
            assert rec.scopes == ("vision", "keyboard")


@pytest.mark.asyncio
async def test_negative_security_validations(oauth_test_server: dict[str, Any]) -> None:
    """Verify injection blocks on headers, open-redirect defense, CSRF, and 429 rate limit."""
    base_url = oauth_test_server["base_url"]
    auth: AuthStore = oauth_test_server["auth"]

    # 1. Invalid Host header rejected (direct test with CRLF and over HTTP with @ / whitespace)
    from aiohttp.test_utils import make_mocked_request
    mock_crlf_req = make_mocked_request("GET", "/llms.txt", headers={"Host": "evil.com\r\nX: 1"})
    with pytest.raises(web.HTTPBadRequest) as exc_host:
        resolve_public_origin_and_base(mock_crlf_req)
    assert exc_host.value.status == 400

    async with ClientSession() as session:
        # Invalid host over HTTP
        async with session.get(
            f"{base_url}/llms.txt", headers={"Host": "evil.com@attacker"}
        ) as resp:
            assert resp.status == 400

        # 2. Directory traversal in X-MCP-Base-Path rejected
        async with session.get(
            f"{base_url}/llms.txt",
            headers={"Host": "localhost", "X-MCP-Base-Path": "/../../etc"},
        ) as resp:
            assert resp.status == 400

        # 3. Open redirect: /oauth/authorize with unregistered redirect_uri returns 400 (never 302)
        client = auth.register_client("Legit Client", ["http://127.0.0.1:8080/cb"])
        async with session.get(
            f"{base_url}/oauth/authorize",
            params={
                "client_id": client.client_id,
                "redirect_uri": "http://evil.com/callback",
                "response_type": "code",
            },
            allow_redirects=False,
        ) as resp:
            assert resp.status == 400

        # 4. CSRF protection on /oauth/approve: missing header returns 403
        async with session.post(
            f"{base_url}/oauth/approve",
            json={"approval_code": "XXXX-XXXX-XXXX"},
        ) as resp:
            assert resp.status == 403

        # Cross-site fetch returns 403
        async with session.post(
            f"{base_url}/oauth/approve",
            json={"approval_code": "XXXX-XXXX-XXXX"},
            headers={"X-KVMD-MCP-Approve": "1", "Sec-Fetch-Site": "cross-site"},
        ) as resp:
            assert resp.status == 403

        # 5. 6th wrong approval code triggers HTTP 429 Too Many Requests
        for _ in range(5):
            async with session.post(
                f"{base_url}/oauth/approve",
                json={"approval_code": "WRON-GCOD-E123", "req_id": "none"},
                headers={"X-KVMD-MCP-Approve": "1", "Sec-Fetch-Site": "same-origin"},
            ) as resp:
                assert resp.status == 400

        # 6th attempt returns 429
        async with session.post(
            f"{base_url}/oauth/approve",
            json={"approval_code": "WRON-GCOD-E123", "req_id": "none"},
            headers={"X-KVMD-MCP-Approve": "1", "Sec-Fetch-Site": "same-origin"},
        ) as resp:
            assert resp.status == 429
            assert "Retry-After" in resp.headers


@pytest.mark.asyncio
async def test_visual_playwright_responsive_and_xss_proof(
    oauth_test_server: dict[str, Any],
) -> None:
    """Run Playwright Headless Chromium tests and capture required verification screenshots."""
    base_url = oauth_test_server["base_url"]
    auth: AuthStore = oauth_test_server["auth"]

    repo_root = Path(__file__).resolve().parent.parent
    screenshots_dir = repo_root / "docs" / "qa" / "PIKVMMCP-5" / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)

    # Register client and mint real code for interaction test
    client = auth.register_client("Code Verification Client", ["http://127.0.0.1:9090/cb"])
    verifier = secrets.token_urlsafe(32)
    verifier_hash = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(verifier_hash).decode("ascii").rstrip("=")

    req = auth.create_oauth_request(
        client_id=client.client_id,
        redirect_uri="http://127.0.0.1:9090/cb",
        code_challenge=challenge,
        code_challenge_method="S256",
        scopes=["vision", "mouse"],
        state="interact1",
    )
    valid_code = auth.mint_approval_code(scopes=["vision", "mouse"], ttl_sec=300)

    approve_url = (
        f"{base_url}/approve?req_id={req.req_id}&client_name={client.client_name}"
        f"&redirect_uri=http://127.0.0.1:9090/cb&scope=vision+mouse"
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

        # 1. Desktop (1920x1080)
        await page.set_viewport_size({"width": 1920, "height": 1080})
        t0 = time.time()
        await page.goto(approve_url, wait_until="networkidle")
        load_time_ms = (time.time() - t0) * 1000.0

        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w
        await page.screenshot(path=str(screenshots_dir / "responsive-desktop.png"))

        # Form code empty before interaction
        await page.screenshot(path=str(screenshots_dir / "form-code-empty-before.png"))

        # 2. Tablet (768x1024)
        await page.set_viewport_size({"width": 768, "height": 1024})
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w
        await page.screenshot(path=str(screenshots_dir / "responsive-tablet.png"))

        # 3. Mobile (375x667)
        await page.set_viewport_size({"width": 375, "height": 667})
        scroll_w, inner_w = await page.evaluate(eval_dims)
        assert scroll_w <= inner_w
        await page.screenshot(path=str(screenshots_dir / "responsive-mobile.png"))

        # 4. Form Code Entry & Authorization Interaction
        await page.set_viewport_size({"width": 1920, "height": 1080})
        # Type code with lowercase and missing hyphens to test auto-formatting
        clean_raw = valid_code.replace("-", "").lower()
        await page.fill("#approval-code", clean_raw)

        # Confirm auto-formatting inserted hyphens and uppercase
        formatted_val = await page.input_value("#approval-code")
        assert "-" in formatted_val
        assert formatted_val == valid_code

        # Submit form
        await page.click("#btn-authorize")
        await page.wait_for_selector(".status-success", timeout=3000)
        await page.screenshot(path=str(screenshots_dir / "form-code-authorized-after.png"))

        # 5. XSS Defense Verification
        xss_payload = '<img src=x onerror="window.__xss=1">'
        xss_url = f"{base_url}/approve?client_name={xss_payload}&redirect_uri=http://127.0.0.1:8080"
        await page.goto(xss_url, wait_until="networkidle")

        xss_val = await page.evaluate("() => window.__xss")
        assert xss_val is None, "XSS script payload executed!"

        rendered_text = await page.text_content("#client-name")
        assert xss_payload in (rendered_text or "")
        await page.screenshot(path=str(screenshots_dir / "xss-client-name-escaped.png"))

        await browser.close()

    assert len(console_errors) == 0, f"Found console errors: {console_errors}"
    assert len(failed_requests) == 0, f"Found failed requests: {failed_requests}"
    assert load_time_ms < 3000.0, f"Page load time {load_time_ms}ms exceeded 3000ms threshold"
