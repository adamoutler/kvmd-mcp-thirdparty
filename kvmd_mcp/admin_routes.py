"""Hardened Admin Socket API (SO_PEERCRED + CSRF), Real-Time WebSocket, & Admin Console."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import socket
import struct
import time
from pathlib import Path
from typing import Any

from aiohttp import WSMsgType, web
from aiohttp.typedefs import Handler, Middleware

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import ValidationError
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.scopes import ALL_SCOPES, SCOPE_CATALOG, expand_scopes, validate_scopes

logger = logging.getLogger("kvmd_mcp.admin")


def _get_default_web_root() -> Path:
    """Return default web root directory for admin console UI."""
    return Path(__file__).resolve().parent.parent / "web" / "extras" / "mcp" / "admin"


class AdminService:
    """Service encapsulating admin API logic, caching, and WebSocket telemetry."""

    def __init__(
        self,
        auth: AuthStore,
        kvmd: KvmdClient,
        audit: AuditBus,
        config: ServerConfig,
        web_root: Path | None = None,
    ) -> None:
        self.auth = auth
        self.kvmd = kvmd
        self.audit = audit
        self.config = config
        self.web_root = web_root or _get_default_web_root()
        self._ocr_cache_val: bool = False
        self._ocr_cache_expires: float = 0.0
        self._ocr_lock = asyncio.Lock()

    async def get_ocr_availability(self) -> bool:
        """Query streamer OCR availability cached for 30s, gracefully returning False on error."""
        now = time.time()
        if now < self._ocr_cache_expires:
            return self._ocr_cache_val

        async with self._ocr_lock:
            # Double-check inside lock
            if time.time() < self._ocr_cache_expires:
                return self._ocr_cache_val

            try:
                ocr_resp = await self.kvmd.get_streamer_ocr()
                is_available = bool(
                    isinstance(ocr_resp, dict) and ocr_resp.get("ok", True)
                )
            except Exception as exc:
                logger.debug("Streamer OCR query failed or offline: %s", exc)
                is_available = False

            self._ocr_cache_val = is_available
            self._ocr_cache_expires = time.time() + 30.0
            return is_available

    async def build_status_snapshot(self) -> dict[str, Any]:
        """Build status snapshot containing scopes, OCR, codes, requests, tokens, and audit."""
        now = time.time()
        scopes_catalog = [
            {
                "slug": s.slug,
                "title": s.title,
                "description": s.description,
                "default_checked": s.default_checked,
                "implies": list(s.implies),
            }
            for s in SCOPE_CATALOG.values()
        ]

        active_codes = [
            {
                "scopes": list(c.scopes),
                "ttl_sec": c.ttl_sec,
                "label": c.label,
                "created_at": c.created_at,
                "expires_at": c.expires_at,
            }
            for c in getattr(self.auth, "_approval_codes", {}).values()
            if now < c.expires_at
        ]

        pending_requests = [
            {
                "pending_id": r.req_id,
                "user_code": r.user_code,
                "client_name": f"{r.client_name} ({r.user_code})" if r.user_code else r.client_name,
                "requested_scopes": list(r.requested_scopes),
                "note": f"OAuth 2.0 PKCE ({r.redirect_uri})",
                "remote_ip": r.remote_ip or "OAuth 2.0 PKCE",
                "created_at": r.created_at,
                "expires_at": r.expires_at,
                "status": r.status,
                "approved_scopes": [],
            }
            for r in getattr(self.auth, "_oauth_requests", {}).values()
            if r.status == "pending" and now < r.expires_at
        ] + [
            {
                "pending_id": r.pending_id,
                "user_code": r.pending_id,
                "client_name": r.client_name,
                "requested_scopes": list(r.requested_scopes),
                "note": r.note,
                "remote_ip": r.remote_ip,
                "created_at": r.created_at,
                "expires_at": r.expires_at,
                "status": r.status,
                "approved_scopes": list(r.approved_scopes),
            }
            for r in getattr(self.auth, "_pending_requests", {}).values()
            if r.status == "pending" and now < r.expires_at
        ]

        tokens = self.auth.get_token_summaries()
        audit_events = self.audit.recent(limit=100)
        ocr_available = await self.get_ocr_availability()

        return {
            "scopes_catalog": scopes_catalog,
            "ocr_available": ocr_available,
            "active_codes": active_codes,
            "pending_requests": pending_requests,
            "tokens": tokens,
            "audit_events": audit_events,
        }


def _create_security_middleware(
    config: ServerConfig,
) -> Middleware:
    """Create aiohttp middleware enforcing SO_PEERCRED, CSRF, and security response headers."""

    @web.middleware
    async def security_middleware(
        request: web.Request,
        handler: Handler,
    ) -> web.StreamResponse:
        # 1. SO_PEERCRED inspection on AF_UNIX sockets
        transport = request.transport
        if transport is not None:
            sock = transport.get_extra_info("socket")
            if (
                sock is not None
                and getattr(sock, "family", None) == socket.AF_UNIX
                and hasattr(socket, "SO_PEERCRED")
            ):
                try:
                    creds = sock.getsockopt(
                        socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")
                    )
                    _pid, uid, _gid = struct.unpack("3i", creds)
                    if uid not in config.allowed_admin_uids:
                        logger.warning(
                            "Rejected Unix socket connection from unauthorized UID=%d",
                            uid,
                        )
                        return web.json_response(
                            {
                                "ok": False,
                                "error": f"Forbidden: unauthorized local socket peer UID {uid}.",
                            },
                            status=403,
                        )
                except OSError:
                    pass

        # 2. CSRF & Content-Type check on state-changing requests
        if request.method in ("POST", "DELETE", "PUT", "PATCH"):
            # Require X-KVMD-MCP: 1 header
            if request.headers.get("X-KVMD-MCP") != "1":
                return web.json_response(
                    {
                        "ok": False,
                        "error": "Forbidden: missing X-KVMD-MCP CSRF protection header.",
                    },
                    status=403,
                )

            # Require Content-Type: application/json
            ctype = request.headers.get("Content-Type", "").lower()
            if not ctype.startswith("application/json"):
                return web.json_response(
                    {
                        "ok": False,
                        "error": "Unsupported Media Type: Content-Type must be application/json.",
                    },
                    status=415,
                )

            # Check Sec-Fetch-Site
            sec_fetch_site = request.headers.get("Sec-Fetch-Site", "").lower()
            if sec_fetch_site and sec_fetch_site not in ("same-origin", "none"):
                return web.json_response(
                    {"ok": False, "error": "Forbidden: cross-site request blocked."},
                    status=403,
                )

        # 3. Process request and attach security response headers
        resp = await handler(request)
        resp.headers.setdefault("X-Frame-Options", "DENY")
        csp_policy = (
            "default-src 'self'; style-src 'self'; script-src 'self'; "
            "img-src 'self' data:; connect-src 'self' ws: wss:; frame-ancestors 'none'"
        )
        resp.headers.setdefault("Content-Security-Policy", csp_policy)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        return resp

    return security_middleware


def register_admin_routes(
    app: web.Application,
    auth: AuthStore,
    kvmd: KvmdClient,
    audit: AuditBus,
    config: ServerConfig,
    web_root: Path | None = None,
) -> None:
    """Register all hardened admin REST, WebSocket telemetry, and UI routes."""
    service = AdminService(auth, kvmd, audit, config, web_root)
    active_ws: set[web.WebSocketResponse] = set()

    async def _close_all_ws(_app: web.Application) -> None:
        for ws_conn in list(active_ws):
            if not ws_conn.closed:
                await ws_conn.close()
        active_ws.clear()

    app.on_shutdown.append(_close_all_ws)

    # -------------------------------------------------------------------------
    # REST Endpoints
    # -------------------------------------------------------------------------

    async def handle_status(_request: web.Request) -> web.Response:
        snapshot = await service.build_status_snapshot()
        return web.json_response({"ok": True, "result": snapshot, **snapshot})

    async def handle_generate_code(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "Invalid JSON body"}, status=400
            )

        raw_scopes = body.get("scopes", ALL_SCOPES)
        try:
            valid_scopes = validate_scopes(expand_scopes(raw_scopes))
        except ValidationError as exc:
            return web.json_response(
                {"ok": False, "error": f"Invalid scopes: {exc}"}, status=400
            )

        ttl_sec = int(body.get("ttl_sec", config.approval_code_ttl_sec))
        if ttl_sec < 1:
            return web.json_response(
                {"ok": False, "error": "ttl_sec must be positive"}, status=400
            )

        label = str(body.get("label", "")).strip()[:64]
        code = service.auth.mint_approval_code(
            scopes=valid_scopes, ttl_sec=ttl_sec, label=label
        )

        service.audit.publish(
            severity="info",
            category="CODE_GENERATED",
            message=f"Approval code generated with {len(valid_scopes)} scopes",
            client_label=label,
            detail={"scopes": list(valid_scopes), "ttl_sec": ttl_sec},
        )

        return web.json_response(
            {
                "ok": True,
                "result": {
                    "code": code,
                    "expires_in": ttl_sec,
                    "scopes": list(valid_scopes),
                },
            }
        )

    async def handle_generate_bearer(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "Invalid JSON body"}, status=400
            )

        raw_label = body.get("label")
        if not raw_label or not isinstance(raw_label, str):
            return web.json_response(
                {"ok": False, "error": "Label is required (1-64 characters)"},
                status=400,
            )

        label = raw_label.strip()
        if not (1 <= len(label) <= 64):
            return web.json_response(
                {"ok": False, "error": "Label must be between 1 and 64 characters"},
                status=400,
            )

        raw_scopes = body.get("scopes", ALL_SCOPES)
        try:
            valid_scopes = validate_scopes(expand_scopes(raw_scopes))
        except ValidationError as exc:
            return web.json_response(
                {"ok": False, "error": f"Invalid scopes: {exc}"}, status=400
            )

        ttl_sec = int(body.get("ttl_sec", config.default_token_ttl_sec))
        if ttl_sec < 0:
            return web.json_response(
                {"ok": False, "error": "ttl_sec cannot be negative"}, status=400
            )

        raw_token = await service.auth.mint_bearer_token(
            label=label,
            scopes=valid_scopes,
            ttl_sec=ttl_sec,
        )
        token_hash = hashlib.sha256(raw_token.encode("ascii")).hexdigest()
        token_id = token_hash[:12]

        service.audit.publish(
            severity="info",
            category="BEARER_CREATED",
            message=f"Static bearer token created for '{label}'",
            client_label=label,
            detail={"scopes": list(valid_scopes), "ttl_sec": ttl_sec},
        )

        return web.json_response(
            {
                "ok": True,
                "result": {
                    "token": raw_token,
                    "token_id": token_id,
                    "label": label,
                    "scopes": list(valid_scopes),
                    "expires_in": ttl_sec,
                },
            }
        )

    async def handle_approve_request(request: web.Request) -> web.Response:
        pending_id = request.match_info.get("pending_id", "")
        body: dict[str, Any] = {}
        if request.can_read_body:
            try:
                body = await request.json()
            except Exception:
                pass

        # 1. Check OAuth 2.0 PKCE requests first (Dash parity)
        oauth_req = getattr(service.auth, "_oauth_requests", {}).get(pending_id)
        if (
            oauth_req is not None
            and oauth_req.status == "pending"
            and time.time() < oauth_req.expires_at
        ):
            raw_scopes = body.get("scopes")
            if raw_scopes is not None:
                try:
                    valid_scopes = validate_scopes(expand_scopes(raw_scopes))
                except ValidationError as exc:
                    return web.json_response(
                        {"ok": False, "error": f"Invalid scopes: {exc}"}, status=400
                    )
            else:
                valid_scopes = oauth_req.requested_scopes

            ttl_sec = int(body.get("ttl_sec", 86400))
            auth_code = service.auth.approve_oauth_request(
                pending_id, approved_scopes=valid_scopes, ttl_sec=ttl_sec
            )
            service.audit.publish(
                severity="info",
                category="REQUEST_APPROVED",
                message=(
                    f"OAuth request {oauth_req.user_code} approved "
                    f"for '{oauth_req.client_name}'"
                ),
                client_label=oauth_req.client_name,
                detail={
                    "pending_id": pending_id,
                    "user_code": oauth_req.user_code,
                    "scopes": list(valid_scopes),
                },
            )
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "pending_id": pending_id,
                        "approved": True,
                        "code": auth_code,
                        "redirect_url": oauth_req.redirect_url,
                    },
                }
            )

        # 2. Check agent-initiated device requests
        req_record = getattr(service.auth, "_pending_requests", {}).get(pending_id)
        if (
            req_record is None
            or req_record.status != "pending"
            or time.time() >= req_record.expires_at
        ):
            return web.json_response(
                {"ok": False, "error": "Pending request not found or expired"},
                status=404,
            )

        raw_scopes = body.get("scopes")
        if raw_scopes is not None:
            try:
                valid_scopes = validate_scopes(expand_scopes(raw_scopes))
            except ValidationError as exc:
                return web.json_response(
                    {"ok": False, "error": f"Invalid scopes: {exc}"}, status=400
                )
        else:
            valid_scopes = req_record.requested_scopes

        ttl_sec = int(body.get("ttl_sec", 86400))
        approved = await service.auth.approve_pending_request(
            pending_id=pending_id,
            scopes=valid_scopes,
            ttl_sec=ttl_sec,
        )
        if not approved:
            return web.json_response(
                {"ok": False, "error": "Failed to approve pending request"},
                status=400,
            )

        service.audit.publish(
            severity="info",
            category="REQUEST_APPROVED",
            message=f"Pending request approved for '{req_record.client_name}'",
            client_label=req_record.client_name,
            detail={"pending_id": pending_id, "scopes": list(valid_scopes)},
        )

        return web.json_response(
            {"ok": True, "result": {"pending_id": pending_id, "approved": True}}
        )

    async def handle_reject_request(request: web.Request) -> web.Response:
        pending_id = request.match_info.get("pending_id", "")

        # 1. Check OAuth 2.0 PKCE requests first (Dash parity)
        oauth_req = getattr(service.auth, "_oauth_requests", {}).get(pending_id)
        if (
            oauth_req is not None
            and oauth_req.status == "pending"
            and time.time() < oauth_req.expires_at
        ):
            service.auth.deny_oauth_request(pending_id)
            service.audit.publish(
                severity="warning",
                category="REQUEST_REJECTED",
                message=(
                    f"OAuth request {oauth_req.user_code} rejected "
                    f"for '{oauth_req.client_name}'"
                ),
                client_label=oauth_req.client_name,
                detail={"pending_id": pending_id, "user_code": oauth_req.user_code},
            )
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "pending_id": pending_id,
                        "rejected": True,
                        "redirect_url": oauth_req.redirect_url,
                    },
                }
            )

        req_record = getattr(service.auth, "_pending_requests", {}).get(pending_id)
        if (
            req_record is None
            or req_record.status != "pending"
            or time.time() >= req_record.expires_at
        ):
            return web.json_response(
                {"ok": False, "error": "Pending request not found or expired"},
                status=404,
            )

        req_record.status = "rejected"
        service.audit.publish(
            severity="warning",
            category="REQUEST_REJECTED",
            message=f"Pending request rejected for '{req_record.client_name}'",
            client_label=req_record.client_name,
            detail={"pending_id": pending_id},
        )

        return web.json_response(
            {"ok": True, "result": {"pending_id": pending_id, "rejected": True}}
        )

    async def handle_revoke_token(request: web.Request) -> web.Response:
        token_id = request.match_info.get("token_id", "")
        force_hid_reset = False
        if request.can_read_body:
            try:
                body = await request.json()
                force_hid_reset = bool(body.get("force_hid_reset", False))
            except Exception:
                pass

        # Identify if target token had recent HID or HID scopes
        target_rec = None
        for rec in getattr(service.auth, "_tokens", {}).values():
            if rec.token_id == token_id:
                target_rec = rec
                break

        had_recent_hid = False
        if target_rec is not None:
            if target_rec.last_hid_call_ts > 0 and (
                time.time() - target_rec.last_hid_call_ts < 300
            ):
                had_recent_hid = True
            elif any(s in target_rec.scopes for s in ("mouse", "keyboard", "touch")):
                had_recent_hid = True

        revoked = await service.auth.revoke_token(token_id)

        hid_reset = False
        if had_recent_hid or force_hid_reset:
            hid_reset = await service.kvmd.reset_hid_failsafe()

        return web.json_response(
            {"ok": True, "result": {"revoked": revoked, "hid_reset": hid_reset}}
        )

    async def handle_revoke_all(request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"ok": False, "error": "Invalid JSON body"}, status=400
            )

        if body.get("confirmed") is not True:
            return web.json_response(
                {
                    "ok": False,
                    "error": "Confirmation required: body must contain 'confirmed': true",
                },
                status=400,
            )

        revoked_count = await service.auth.revoke_all()
        hid_reset = await service.kvmd.reset_hid_failsafe()

        return web.json_response(
            {
                "ok": True,
                "result": {"revoked_count": revoked_count, "hid_reset": hid_reset},
            }
        )

    async def handle_clear_audit(_request: web.Request) -> web.Response:
        service.audit.clear()
        return web.json_response({"ok": True, "result": {"cleared": True}})

    # -------------------------------------------------------------------------
    # Real-Time WebSocket Telemetry
    # -------------------------------------------------------------------------

    async def handle_ws(request: web.Request) -> web.StreamResponse:
        # Origin vs Host validation when Origin header is present
        origin = request.headers.get("Origin")
        if origin:
            origin_host = origin.split("://")[-1].rstrip("/")
            req_host = request.headers.get("Host", "").strip()
            if req_host and origin_host != req_host:
                logger.warning(
                    "WebSocket rejected: Origin '%s' does not match Host '%s'",
                    origin,
                    req_host,
                )
                return web.Response(text="Forbidden: Origin mismatch", status=403)

        ws = web.WebSocketResponse(heartbeat=15.0)
        await ws.prepare(request)
        active_ws.add(ws)

        # Send initial snapshot
        snapshot = await service.build_status_snapshot()
        await ws.send_json({"type": "snapshot", "data": snapshot})

        # Subscriber queue for live audit events
        queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=256)
        service.audit._subscribers.add(queue)

        async def push_live_events() -> None:
            try:
                while not ws.closed:
                    event = await queue.get()
                    if ws.closed:
                        break
                    await ws.send_json(
                        {
                            "type": "audit",
                            "data": event.to_dict()
                            if hasattr(event, "to_dict")
                            else event,
                        }
                    )
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug("WS push error: %s", exc)

        push_task = asyncio.create_task(push_live_events())

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    if msg.data == "ping":
                        await ws.send_str("pong")
                    elif msg.data == "refresh":
                        snap = await service.build_status_snapshot()
                        await ws.send_json({"type": "snapshot", "data": snap})
                elif msg.type in (WSMsgType.CLOSE, WSMsgType.ERROR):
                    break
        finally:
            push_task.cancel()
            service.audit._subscribers.discard(queue)
            active_ws.discard(ws)
            if not ws.closed:
                await ws.close()

        return ws

    # -------------------------------------------------------------------------
    # Static UI File Serving
    # -------------------------------------------------------------------------

    async def handle_index(_request: web.Request) -> web.StreamResponse:
        index_file = service.web_root / "index.html"
        if not index_file.is_file():
            return web.Response(text="Admin UI index.html not found", status=404)
        return web.FileResponse(
            index_file,
            headers={
                "Cache-Control": "no-cache",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": (
                    "default-src 'self'; style-src 'self'; script-src 'self'; "
                    "img-src 'self' data:; connect-src 'self' ws: wss:; frame-ancestors 'none'"
                ),
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def handle_css(_request: web.Request) -> web.StreamResponse:
        css_file = service.web_root / "mcp.css"
        if not css_file.is_file():
            return web.Response(text="/* mcp.css not found */", status=404)
        return web.FileResponse(
            css_file,
            headers={
                "Content-Type": "text/css; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def handle_js(_request: web.Request) -> web.StreamResponse:
        js_file = service.web_root / "mcp.js"
        if not js_file.is_file():
            return web.Response(text="// mcp.js not found", status=404)
        return web.FileResponse(
            js_file,
            headers={
                "Content-Type": "application/javascript; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def handle_svg(_request: web.Request) -> web.StreamResponse:
        svg_file = service.web_root / "mcp.svg"
        if not svg_file.is_file():
            return web.Response(text="<svg></svg>", status=404)
        return web.FileResponse(
            svg_file,
            headers={
                "Content-Type": "image/svg+xml; charset=utf-8",
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
            },
        )

    # Register routes on both root and /api/ paths, as well as /admin and /extras/mcp/admin
    endpoints = [
        # REST Status
        ("GET", "/status", handle_status),
        ("GET", "/api/status", handle_status),
        # Codes & Tokens
        ("POST", "/codes/generate", handle_generate_code),
        ("POST", "/api/codes/generate", handle_generate_code),
        ("POST", "/tokens/bearer", handle_generate_bearer),
        ("POST", "/api/tokens/bearer", handle_generate_bearer),
        # Requests Approve & Reject
        ("POST", "/requests/{pending_id}/approve", handle_approve_request),
        ("POST", "/api/requests/{pending_id}/approve", handle_approve_request),
        ("POST", "/requests/{pending_id}/reject", handle_reject_request),
        ("POST", "/api/requests/{pending_id}/reject", handle_reject_request),
        # Tokens Revoke & Revoke All
        ("POST", "/tokens/{token_id}/revoke", handle_revoke_token),
        ("POST", "/api/tokens/{token_id}/revoke", handle_revoke_token),
        ("POST", "/tokens/revoke_all", handle_revoke_all),
        ("POST", "/api/tokens/revoke_all", handle_revoke_all),
        # Audit Clear
        ("POST", "/audit/clear", handle_clear_audit),
        ("POST", "/api/audit/clear", handle_clear_audit),
        # Real-Time WebSocket
        ("GET", "/ws", handle_ws),
        ("GET", "/api/ws", handle_ws),
        # Static UI - Root
        ("GET", "/", handle_index),
        ("GET", "/index.html", handle_index),
        ("GET", "/mcp.css", handle_css),
        ("GET", "/mcp.js", handle_js),
        ("GET", "/mcp.svg", handle_svg),
        # Static UI - /admin/
        ("GET", "/admin", handle_index),
        ("GET", "/admin/", handle_index),
        ("GET", "/admin/index.html", handle_index),
        ("GET", "/admin/mcp.css", handle_css),
        ("GET", "/admin/mcp.js", handle_js),
        ("GET", "/admin/mcp.svg", handle_svg),
        # Static UI - /extras/mcp/admin/
        ("GET", "/extras/mcp/admin", handle_index),
        ("GET", "/extras/mcp/admin/", handle_index),
        ("GET", "/extras/mcp/admin/index.html", handle_index),
        ("GET", "/extras/mcp/admin/mcp.css", handle_css),
        ("GET", "/extras/mcp/admin/mcp.js", handle_js),
        ("GET", "/extras/mcp/admin/mcp.svg", handle_svg),
    ]

    for method, path, handler_fn in endpoints:
        app.router.add_route(method, path, handler_fn)
        if not path.startswith("/admin") and not path.startswith("/extras"):
            for prefix in ("/admin", "/extras/mcp/admin"):
                prefixed = f"{prefix}{path}" if path != "/" else f"{prefix}/"
                if not any(
                    r.get_info().get("path") == prefixed and r.method == method
                    for r in app.router.routes()
                ):
                    app.router.add_route(method, prefixed, handler_fn)


def create_admin_app(
    auth: AuthStore,
    kvmd: KvmdClient,
    audit: AuditBus,
    config: ServerConfig,
    web_root: Path | None = None,
) -> web.Application:
    """Create a fully configured aiohttp admin Application with security middleware."""
    middleware = _create_security_middleware(config)
    app = web.Application(middlewares=[middleware])
    register_admin_routes(app, auth, kvmd, audit, config, web_root)
    return app
