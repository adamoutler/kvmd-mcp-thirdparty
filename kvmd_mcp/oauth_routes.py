"""OAuth 2.1 authorization server, discovery, and approval routes."""

from __future__ import annotations

import re
import time
from pathlib import Path

from aiohttp import web

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import (
    RateLimitedError,
    UnauthorizedError,
    ValidationError,
)
from kvmd_mcp.llms_txt import generate_llms_txt
from kvmd_mcp.scopes import ALL_SCOPES

# Header validation patterns
HOST_RE = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?(?:\.[a-zA-Z0-9](?:[a-zA-Z0-9\-]{0,61}[a-zA-Z0-9])?)*|(?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?$"
)
BASE_PATH_RE = re.compile(r"^$|^(?:/[a-zA-Z0-9._-]+)+$")


def resolve_public_origin_and_base(request: web.Request) -> tuple[str, str]:
    """Validate Host, X-Forwarded-Proto, and X-MCP-Base-Path headers.

    Returns (origin, base_path).
    """
    raw_host = request.headers.get("Host", "").strip()
    if not raw_host or not HOST_RE.match(raw_host) or "@" in raw_host or "," in raw_host:
        raise web.HTTPBadRequest(text="Invalid Host header")

    # X-Forwarded-Proto validation
    proto = request.headers.get("X-Forwarded-Proto")
    if proto is not None:
        proto = proto.strip().lower()
        if proto not in {"http", "https"}:
            raise web.HTTPBadRequest(text="Invalid X-Forwarded-Proto header")
        scheme = proto
    else:
        scheme = request.scheme or "http"

    # X-MCP-Base-Path validation
    raw_base = request.headers.get("X-MCP-Base-Path", "").strip()
    if raw_base:
        if (
            len(raw_base) > 128
            or not BASE_PATH_RE.match(raw_base)
            or ".." in raw_base
            or "//" in raw_base
            or any(c in raw_base for c in "%?#\r\n")
        ):
            raise web.HTTPBadRequest(text="Invalid X-MCP-Base-Path header")
        base_path = raw_base.rstrip("/")
    else:
        base_path = ""

    origin = f"{scheme}://{raw_host}"
    return origin, base_path


def register_oauth_routes(
    app: web.Application,
    auth: AuthStore,
    audit: AuditBus,
    config: ServerConfig,
    web_root: Path | None = None,
) -> None:
    """Register public discovery, OAuth 2.1, and Code-Entry Approval routes."""
    root_dir = web_root or (Path(__file__).resolve().parent.parent / "web" / "extras" / "mcp")
    browser_approved_tokens: dict[str, tuple[str, tuple[str, ...], int, float]] = {}
    agent_redeemed_codes: dict[str, tuple[str, tuple[str, ...], int, float]] = {}
    latest_browser_token: list[tuple[str, float]] = []

    def _normalize_code(raw: str) -> str:
        clean = "".join(ch for ch in raw.upper() if ch.isalnum())
        return clean.replace("I", "1").replace("L", "1").replace("O", "0")

    def _format_code(raw: str) -> str:
        norm = _normalize_code(raw)[:12]
        return "-".join(norm[i : i + 4] for i in range(0, len(norm), 4))

    # -------------------------------------------------------------------------
    # Discovery: /.well-known and /llms.txt
    # -------------------------------------------------------------------------

    async def handle_llms_txt(request: web.Request) -> web.Response:
        origin, base_path = resolve_public_origin_and_base(request)
        content = generate_llms_txt(origin, base_path)
        return web.Response(
            text=content,
            content_type="text/markdown",
            charset="utf-8",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            },
        )

    async def handle_oauth_authorization_server(request: web.Request) -> web.Response:
        origin, base_path = resolve_public_origin_and_base(request)
        prefix = f"{origin}{base_path}"
        data = {
            "issuer": prefix,
            "authorization_endpoint": f"{prefix}/oauth/authorize",
            "token_endpoint": f"{prefix}/oauth/token",
            "registration_endpoint": f"{prefix}/oauth/register",
            "revocation_endpoint": f"{prefix}/oauth/revoke",
            "device_authorization_endpoint": f"{prefix}/oauth/device",
            "response_types_supported": ["code"],
            "grant_types_supported": [
                "authorization_code",
                "urn:ietf:params:oauth:grant-type:device_code",
                "urn:pikvm:params:oauth:grant-type:approval_code",
            ],
            "code_challenge_methods_supported": ["S256"],
            "scopes_supported": list(ALL_SCOPES),
            "token_endpoint_auth_methods_supported": ["none"],
        }
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    async def handle_oauth_protected_resource(request: web.Request) -> web.Response:
        origin, base_path = resolve_public_origin_and_base(request)
        prefix = f"{origin}{base_path}"
        data = {
            "resource": prefix,
            "authorization_servers": [prefix],
            "scopes_supported": list(ALL_SCOPES),
        }
        return web.json_response(data, headers={"Cache-Control": "no-store"})

    # -------------------------------------------------------------------------
    # OAuth 2.1 Dynamic Client Registration (RFC 7591)
    # -------------------------------------------------------------------------

    async def handle_oauth_register(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"error": "invalid_request", "error_description": "JSON body required"},
                status=400,
            )

        client_name = str(body.get("client_name", "")).strip()
        redirect_uris = body.get("redirect_uris", [])
        if not isinstance(redirect_uris, list):
            return web.json_response(
                {
                    "error": "invalid_redirect_uri",
                    "error_description": "redirect_uris must be a list",
                },
                status=400,
            )

        try:
            client = auth.register_client(client_name, [str(u) for u in redirect_uris])
        except ValidationError as e:
            return web.json_response(
                {"error": "invalid_redirect_uri", "error_description": e.message},
                status=400,
            )

        return web.json_response(
            {
                "client_id": client.client_id,
                "client_name": client.client_name,
                "redirect_uris": list(client.redirect_uris),
                "token_endpoint_auth_method": "none",
            },
            status=201,
        )

    # -------------------------------------------------------------------------
    # OAuth 2.1 Authorization & Code Approval UI
    # -------------------------------------------------------------------------

    async def handle_oauth_authorize(request: web.Request) -> web.Response:
        origin, base_path = resolve_public_origin_and_base(request)
        q = request.query

        client_id = q.get("client_id", "").strip()
        redirect_uri = q.get("redirect_uri", "").strip()
        response_type = q.get("response_type", "").strip()
        code_challenge = q.get("code_challenge", "").strip()
        code_challenge_method = q.get("code_challenge_method", "").strip()
        scopes = [s for s in q.get("scope", "").split() if s]
        state = q.get("state", "").strip()

        # Direct 400 Bad Request if client or redirect_uri invalid (never open-redirect!)
        client = auth.get_client(client_id)
        if client is None:
            return web.json_response(
                {"error": "unauthorized_client", "error_description": "Unknown client_id"},
                status=400,
            )

        if not redirect_uri or redirect_uri not in client.redirect_uris:
            return web.json_response(
                {"error": "invalid_request", "error_description": "Unregistered redirect_uri"},
                status=400,
            )

        if response_type != "code":
            return web.json_response(
                {
                    "error": "unsupported_response_type",
                    "error_description": "response_type must be code",
                },
                status=400,
            )

        try:
            req = auth.create_oauth_request(
                client_id=client_id,
                redirect_uri=redirect_uri,
                code_challenge=code_challenge,
                code_challenge_method=code_challenge_method,
                scopes=scopes or ALL_SCOPES,
                state=state,
            )
        except ValidationError as e:
            return web.json_response(
                {"error": "invalid_request", "error_description": e.message},
                status=400,
            )

        audit.publish(
            severity="info",
            category="OAUTH_PENDING",
            message=f"OAuth authorization requested by client {client.client_name}",
            client_label=client.client_name,
            detail={"req_id": req.req_id, "scopes": list(req.requested_scopes)},
        )

        # Redirect user to approval page
        redirect_url = (
            f"{base_path}/approve?req_id={req.req_id}&client_name={client.client_name}"
            f"&redirect_uri={redirect_uri}&scope={'+'.join(req.requested_scopes)}"
        )
        raise web.HTTPFound(redirect_url)

    async def handle_serve_approve_html(request: web.Request) -> web.Response:
        index_file = root_dir / "approve" / "index.html"
        if not index_file.is_file():
            raise web.HTTPNotFound(text="Approval page not found")

        content = index_file.read_text(encoding="utf-8")
        raw_qcode = request.query.get("approval_code") or request.query.get("code") or ""
        formatted_qcode = _format_code(raw_qcode)
        if formatted_qcode:
            content = content.replace(
                'placeholder="XXXX-XXXX-XXXX"',
                f'placeholder="XXXX-XXXX-XXXX" value="{formatted_qcode}"',
            )
        headers = {
            "Content-Security-Policy": (
                "default-src 'self'; style-src 'self'; script-src 'self'; "
                "img-src 'self' data:; frame-ancestors 'none'; form-action 'self'"
            ),
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        }
        return web.Response(
            text=content, content_type="text/html", charset="utf-8", headers=headers
        )

    async def handle_oauth_approve(request: web.Request) -> web.Response:
        # Verify CSRF header and Sec-Fetch-Site
        csrf_header = request.headers.get("X-KVMD-MCP-Approve")
        if csrf_header != "1":
            return web.json_response({"ok": False, "error": "Missing CSRF header"}, status=403)

        fetch_site = request.headers.get("Sec-Fetch-Site", "")
        if fetch_site == "cross-site":
            return web.json_response(
                {"ok": False, "error": "Cross-site request blocked"}, status=403
            )

        try:
            body = await request.json()
        except Exception:
            return web.json_response({"ok": False, "error": "JSON body required"}, status=400)

        approval_code = str(body.get("approval_code", "")).strip()
        req_id = str(body.get("req_id", "")).strip()
        pending_id = str(body.get("pending_id", "")).strip()
        remote_ip = request.remote or "127.0.0.1"

        now = time.time()
        norm_code = _normalize_code(approval_code)
        already_minted_token: str | None = None

        try:
            scopes, ttl_sec, _ = auth.redeem_approval_code_scopes(approval_code, remote_ip)
        except RateLimitedError as e:
            return web.json_response(
                {
                    "ok": False,
                    "error": "rate_limited",
                    "detail": f"Rate limited. Retry after {e.retry_after_sec}s",
                },
                status=429,
                headers={"Retry-After": str(e.retry_after_sec)},
            )
        except UnauthorizedError:
            if norm_code and norm_code in agent_redeemed_codes:
                tok, r_scopes, r_ttl, exp = agent_redeemed_codes[norm_code]
                if now < exp:
                    scopes = r_scopes
                    ttl_sec = r_ttl
                    already_minted_token = tok
                else:
                    return web.json_response(
                        {"ok": False, "error": "Invalid or expired approval code"}, status=400
                    )
            elif norm_code and norm_code in browser_approved_tokens:
                tok, b_scopes, b_ttl, exp = browser_approved_tokens[norm_code]
                if now < exp:
                    scopes = b_scopes
                    ttl_sec = b_ttl
                    already_minted_token = tok
                else:
                    return web.json_response(
                        {"ok": False, "error": "Invalid or expired approval code"}, status=400
                    )
            else:
                return web.json_response(
                    {"ok": False, "error": "Invalid or expired approval code"}, status=400
                )

        # Case 1: OAuth authorization code request
        if req_id:
            req = auth.get_oauth_request(req_id)
            if req is None:
                return web.json_response(
                    {"ok": False, "error": "Authorization request expired or invalid"},
                    status=400,
                )

            auth_code = auth.approve_oauth_request(
                req_id, approved_scopes=scopes, ttl_sec=ttl_sec
            )
            redirect_to = f"{req.redirect_uri}?code={auth_code}"
            if req.state:
                redirect_to += f"&state={req.state}"
            return web.json_response({"ok": True, "result": {"redirect_to": redirect_to}})

        # Case 2: Agent device request
        if pending_id:
            approved = await auth.approve_pending_request(
                pending_id, scopes=scopes, ttl_sec=ttl_sec
            )
            if not approved:
                return web.json_response(
                    {"ok": False, "error": "Pending request not found or expired"},
                    status=400,
                )
            return web.json_response({"ok": True, "result": {"approved_pending": pending_id}})

        # Case 3: Direct Browser Code Approval (/extras/mcp or /extras/mcp/approve)
        approved_pending_ids: list[str] = []
        for pid, preq in list(getattr(auth, "_pending_requests", {}).items()):
            if getattr(preq, "status", "") == "pending" and now < getattr(preq, "expires_at", 0):
                ok = await auth.approve_pending_request(pid, scopes=scopes, ttl_sec=ttl_sec)
                if ok:
                    approved_pending_ids.append(pid)

        if already_minted_token is not None:
            direct_token = already_minted_token
        else:
            direct_token = await auth.mint_bearer_token(
                label="Browser-Authorized Agent",
                scopes=list(scopes),
                ttl_sec=ttl_sec,
            )
        browser_approved_tokens[norm_code] = (direct_token, scopes, ttl_sec, now + 300.0)
        latest_browser_token.clear()
        latest_browser_token.append((direct_token, now + 300.0))

        return web.json_response(
            {
                "ok": True,
                "result": {
                    "approved_direct": True,
                    "approved_pending": approved_pending_ids[0] if approved_pending_ids else None,
                    "scopes": list(scopes),
                },
            }
        )

    # -------------------------------------------------------------------------
    # Agent Device Authorization Flow
    # -------------------------------------------------------------------------

    async def handle_oauth_device(request: web.Request) -> web.Response:
        origin, base_path = resolve_public_origin_and_base(request)
        remote_ip = request.remote or "127.0.0.1"

        try:
            if request.content_type == "application/json":
                body = await request.json()
            else:
                body = dict(await request.post())
        except Exception:
            body = {}

        client_name = str(body.get("client_name", "AI Agent")).strip()
        raw_scopes = body.get("scope") or body.get("requested_scopes") or ""
        scopes = [s for s in str(raw_scopes).split() if s] if raw_scopes else ALL_SCOPES
        note = str(body.get("note", "")).strip()

        pending_id, poll_token = auth.create_pending_request(
            client_name=client_name,
            requested_scopes=scopes,
            note=note,
            remote_ip=remote_ip,
        )

        verification_uri = f"{origin}{base_path}/approve?pending={pending_id}"
        return web.json_response({
            "device_code": poll_token,
            "user_code": pending_id,
            "verification_uri": verification_uri,
            "verification_uri_complete": verification_uri,
            "expires_in": 300,
            "interval": 3,
        })

    # -------------------------------------------------------------------------
    # OAuth 2.1 Token Exchange (RFC 6749 / PKCE / Headless / Device)
    # -------------------------------------------------------------------------

    async def handle_oauth_token(request: web.Request) -> web.Response:
        remote_ip = request.remote or "127.0.0.1"

        try:
            if request.content_type == "application/json":
                body = await request.json()
            else:
                body = dict(await request.post())
        except Exception:
            return web.json_response({"error": "invalid_request"}, status=400)

        grant_type = str(body.get("grant_type", "")).strip()
        headers = {"Cache-Control": "no-store", "Pragma": "no-cache"}

        # 1. Authorization Code with PKCE S256
        if grant_type == "authorization_code":
            code = str(body.get("code", "")).strip()
            code_verifier = str(body.get("code_verifier", "")).strip()
            client_id = str(body.get("client_id", "")).strip()
            redirect_uri = str(body.get("redirect_uri", "")).strip()

            try:
                access_token = await auth.exchange_oauth_code(
                    code=code,
                    code_verifier=code_verifier,
                    client_id=client_id,
                    redirect_uri=redirect_uri,
                )
            except UnauthorizedError as e:
                return web.json_response(
                    {
                        "error": e.reason,
                        "error_description": "Failed to exchange authorization code",
                    },
                    status=400,
                    headers=headers,
                )

            token_rec = auth.verify_token(access_token)
            expires_in = (
                int(token_rec.expires_at - time.time())
                if token_rec.expires_at > 0
                else 86400
            )
            return web.json_response(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": expires_in,
                    "scope": " ".join(token_rec.scopes),
                },
                headers=headers,
            )

        # 2. 1-Step Headless Approval Code Exchange (or Claiming Browser-Authorized Code)
        if grant_type == "urn:pikvm:params:oauth:grant-type:approval_code":
            code = str(body.get("code", "")).strip()
            client_name = str(body.get("client_name", "Headless Agent")).strip()
            now = time.time()
            norm_code = _normalize_code(code) if code else ""

            claimed_token: str | None = None
            if norm_code and norm_code in browser_approved_tokens:
                tok, _b_scopes, _b_ttl, exp = browser_approved_tokens[norm_code]
                if now < exp:
                    claimed_token = tok
            elif norm_code and norm_code in agent_redeemed_codes:
                tok, _r_scopes, _r_ttl, exp = agent_redeemed_codes[norm_code]
                if now < exp:
                    claimed_token = tok
            elif (not norm_code or norm_code == "BROWSER") and latest_browser_token:
                tok, exp = latest_browser_token.pop(0)
                if now < exp:
                    claimed_token = tok

            if claimed_token is not None:
                access_token = claimed_token
            else:
                try:
                    access_token = await auth.redeem_approval_code(
                        raw_code=code,
                        remote_ip=remote_ip,
                        client_name=client_name,
                    )
                except RateLimitedError as e:
                    return web.json_response(
                        {
                            "error": "rate_limited",
                            "error_description": (
                                f"Rate limited. Retry after {e.retry_after_sec}s"
                            ),
                        },
                        status=429,
                        headers={"Retry-After": str(e.retry_after_sec), **headers},
                    )
                except UnauthorizedError:
                    return web.json_response(
                        {
                            "error": "invalid_grant",
                            "error_description": "Invalid or expired approval code",
                        },
                        status=400,
                        headers=headers,
                    )

            token_rec = auth.verify_token(access_token)
            expires_in = (
                int(token_rec.expires_at - time.time())
                if token_rec.expires_at > 0
                else 86400
            )
            if norm_code:
                agent_redeemed_codes[norm_code] = (
                    access_token,
                    token_rec.scopes,
                    expires_in,
                    now + 300.0,
                )
            return web.json_response(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": expires_in,
                    "scope": " ".join(token_rec.scopes),
                },
                headers=headers,
            )

        # 3. Device Code Polling
        if grant_type == "urn:ietf:params:oauth:grant-type:device_code":
            device_code = str(body.get("device_code", "")).strip()
            user_code = str(body.get("user_code", "")).strip()

            try:
                result = auth.poll_pending_request(user_code, device_code)
            except UnauthorizedError:
                return web.json_response(
                    {
                        "error": "invalid_grant",
                        "error_description": (
                            "Pending device request expired or invalid"
                        ),
                    },
                    status=400,
                    headers=headers,
                )

            if result.get("status") == "pending":
                return web.json_response(
                    {
                        "error": "authorization_pending",
                        "error_description": "Authorization pending",
                    },
                    status=400,
                    headers=headers,
                )

            access_token = result["token"]
            return web.json_response(
                {
                    "access_token": access_token,
                    "token_type": "Bearer",
                    "expires_in": 86400,
                    "scope": " ".join(result.get("scopes", ())),
                },
                headers=headers,
            )

        return web.json_response({"error": "unsupported_grant_type"}, status=400, headers=headers)

    # -------------------------------------------------------------------------
    # Token Revocation (RFC 7009)
    # -------------------------------------------------------------------------

    async def handle_oauth_revoke(request: web.Request) -> web.Response:
        try:
            if request.content_type == "application/json":
                body = await request.json()
            else:
                body = dict(await request.post())
        except Exception:
            body = {}

        token = str(body.get("token", "")).strip()
        if token:
            await auth.revoke_by_raw_token(token)

        # RFC 7009: always returns 200 OK without disclosing whether token existed
        return web.json_response({}, status=200)

    # -------------------------------------------------------------------------
    async def handle_serve_approve_css(request: web.Request) -> web.Response:
        css_file = root_dir / "approve" / "approve.css"
        if not css_file.is_file():
            raise web.HTTPNotFound(text="approve.css not found")
        return web.Response(
            text=css_file.read_text(encoding="utf-8"),
            content_type="text/css",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    async def handle_serve_approve_js(request: web.Request) -> web.Response:
        js_file = root_dir / "approve" / "approve.js"
        if not js_file.is_file():
            raise web.HTTPNotFound(text="approve.js not found")
        return web.Response(
            text=js_file.read_text(encoding="utf-8"),
            content_type="application/javascript",
            charset="utf-8",
            headers={"Cache-Control": "no-store"},
        )

    # Route Attachments
    # -------------------------------------------------------------------------

    # Discovery routes
    app.router.add_get("/llms.txt", handle_llms_txt)
    app.router.add_get("/.well-known/oauth-authorization-server", handle_oauth_authorization_server)
    app.router.add_get("/.well-known/openid-configuration", handle_oauth_authorization_server)
    app.router.add_get("/.well-known/oauth-protected-resource", handle_oauth_protected_resource)

    # OAuth API routes
    app.router.add_post("/oauth/register", handle_oauth_register)
    app.router.add_get("/oauth/authorize", handle_oauth_authorize)
    app.router.add_post("/oauth/approve", handle_oauth_approve)
    app.router.add_post("/oauth/device", handle_oauth_device)
    app.router.add_post("/oauth/token", handle_oauth_token)
    app.router.add_post("/oauth/revoke", handle_oauth_revoke)

    # Approval UI page and assets
    app.router.add_get("/approve", handle_serve_approve_html)
    app.router.add_get("/approve/", handle_serve_approve_html)
    app.router.add_get("/approve/approve.css", handle_serve_approve_css)
    app.router.add_get("/approve.css", handle_serve_approve_css)
    app.router.add_get("/approve/approve.js", handle_serve_approve_js)
    app.router.add_get("/approve.js", handle_serve_approve_js)
