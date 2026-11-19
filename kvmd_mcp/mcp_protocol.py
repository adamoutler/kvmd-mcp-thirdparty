"""Zero-dependency Model Context Protocol (MCP) Streamable HTTP and Legacy SSE engine."""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from aiohttp import web

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, TokenRecord
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import UnauthorizedError
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.scopes import expand_scopes
from kvmd_mcp.tools import TOOL_REGISTRY, get_tools_for_scopes

logger = logging.getLogger(__name__)

MCP_PROTOCOL_VERSION = "2025-03-26"
SERVER_INFO = {"name": "kvmd-mcp", "version": "0.1.0"}


@dataclass
class ActiveStream:
    """Active live SSE stream handle."""

    session_id: str
    token_id: str
    response: web.StreamResponse
    queue: asyncio.Queue[bytes | None]


class McpProtocolHandler:
    """Handles MCP Streamable HTTP and Legacy SSE protocols with scope enforcement."""

    def __init__(
        self,
        auth: AuthStore,
        kvmd: KvmdClient,
        audit: AuditBus,
        config: ServerConfig,
    ) -> None:
        self.auth = auth
        self.kvmd = kvmd
        self.audit = audit
        self.config = config
        self._active_streams: dict[str, ActiveStream] = {}
        self._sessions: dict[str, str] = {}  # session_id -> token_id
        self._revocation_task: asyncio.Task[None] | None = None
        self._running = False

    async def start(self) -> None:
        """Start background revocation watcher."""
        if self._revocation_task is None or self._revocation_task.done():
            self._running = True
            self._revocation_task = asyncio.create_task(self._watch_revocations())

    async def close(self) -> None:
        """Stop background tasks and close all open streams."""
        self._running = False
        if self._revocation_task and not self._revocation_task.done():
            self._revocation_task.cancel()
            try:
                await self._revocation_task
            except asyncio.CancelledError:
                pass
            self._revocation_task = None

        for stream in list(self._active_streams.values()):
            try:
                await stream.queue.put(None)
            except Exception:
                pass
        self._active_streams.clear()

    async def on_startup(self, app: web.Application) -> None:
        await self.start()

    async def on_cleanup(self, app: web.Application) -> None:
        await self.close()

    # =========================================================================
    # Request Validation & Authentication
    # =========================================================================

    def _validate_origin(self, request: web.Request) -> bool:
        """Block cross-origin requests to prevent DNS rebinding attacks."""
        origin = request.headers.get("Origin")
        if not origin:
            return True

        try:
            parsed = urlparse(origin)
            if parsed.scheme.lower() not in ("http", "https"):
                return False

            origin_host = (parsed.hostname or "").lower()
            host_header = request.host.split(":")[0].lower()

            if origin_host == host_header:
                return True
            if origin_host in ("localhost", "127.0.0.1", "::1"):
                return True
            return False
        except Exception:
            return False

    def _authenticate(
        self, request: web.Request, req_id: Any = None
    ) -> tuple[TokenRecord | None, web.Response | None]:
        """Authenticate request, enforcing Bearer token and rejecting Basic auth."""
        scheme = request.scheme
        host = request.host
        resource_meta = f"{scheme}://{host}/.well-known/oauth-protected-resource"

        auth_header = request.headers.get("Authorization", "").strip()

        # Reject Basic auth explicitly with 401 Bearer challenge
        if auth_header.lower().startswith("basic "):
            body = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32001,
                    "message": "Basic auth forbidden on MCP endpoints. Bearer token required.",
                },
            }
            return None, web.json_response(
                body,
                status=401,
                headers={
                    "WWW-Authenticate": (
                        f'Bearer realm="kvmd-mcp", resource_metadata="{resource_meta}"'
                    )
                },
            )

        if not auth_header.startswith("Bearer "):
            body = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {
                    "code": -32001,
                    "message": (
                        f"Missing Bearer token. Read {scheme}://{host}/llms.txt and "
                        f"request an approval code at {scheme}://{host}/extras/mcp/admin/."
                    ),
                },
            }
            return None, web.json_response(
                body,
                status=401,
                headers={
                    "WWW-Authenticate": (
                        f'Bearer realm="kvmd-mcp", resource_metadata="{resource_meta}"'
                    )
                },
            )

        raw_token = auth_header[7:].strip()
        remote_ip = request.remote or ""

        try:
            token = self.auth.verify_token(raw_token, remote_ip)
            return token, None
        except UnauthorizedError as exc:
            if exc.reason == "revoked":
                revoked_at = exc.revoked_at or "previously"
                body = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32001,
                        "message": (
                            "Access token was revoked by the PiKVM administrator at "
                            f"{revoked_at}. Ask the user to issue a new approval code."
                        ),
                    },
                }
                headers = {
                    "WWW-Authenticate": (
                        'Bearer realm="kvmd-mcp", error="invalid_token", '
                        f'error_description="Token revoked at {revoked_at}", '
                        f'resource_metadata="{resource_meta}"'
                    )
                }
            else:
                body = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32001,
                        "message": (
                            f"Unauthorized: {exc.reason}. Read {scheme}://{host}/llms.txt "
                            "and request an approval code."
                        ),
                    },
                }
                headers = {
                    "WWW-Authenticate": (
                        f'Bearer realm="kvmd-mcp", error="invalid_token", '
                        f'error_description="{exc.reason}", '
                        f'resource_metadata="{resource_meta}"'
                    )
                }
            return None, web.json_response(body, status=401, headers=headers)

    # =========================================================================
    # JSON-RPC Dispatcher
    # =========================================================================

    async def _dispatch_rpc(
        self,
        request: web.Request,
        payload: dict[str, Any],
        token: TokenRecord,
    ) -> tuple[dict[str, Any] | None, int]:
        """Dispatch a single JSON-RPC 2.0 request or notification."""
        req_id = payload.get("id")
        method = payload.get("method")
        params = payload.get("params", {})
        if not isinstance(params, dict):
            params = {}

        remote_ip = request.remote or ""

        # Notifications without id
        if method == "notifications/initialized":
            return None, 202

        if method == "initialize":
            session_id = secrets.token_hex(16)
            self._sessions[session_id] = token.token_id
            self.audit.publish(
                severity="info",
                category="CLIENT_CONNECTED",
                message=f"Client connected: {token.label}",
                token_id=token.token_id,
                client_label=token.label,
                remote_ip=remote_ip,
                detail={"token_id": token.token_id, "scopes": list(token.scopes)},
            )
            result = {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": True}},
                "serverInfo": SERVER_INFO,
            }
            return {"jsonrpc": "2.0", "id": req_id, "result": result}, 200

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}, 200

        if method == "tools/list":
            tools = get_tools_for_scopes(token.scopes)
            tools_list = [
                {
                    "name": t.name,
                    "description": t.description,
                    "inputSchema": t.input_schema,
                }
                for t in tools
            ]
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tools_list}}, 200

        if method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                arguments = {}

            if tool_name not in TOOL_REGISTRY:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Tool '{tool_name}' not found"},
                }, 200

            tool = TOOL_REGISTRY[tool_name]
            expanded = expand_scopes(token.scopes)

            # Per-call scope enforcement
            if tool.required_scope not in expanded:
                token.denied_count += 1
                self.audit.publish(
                    severity="warn",
                    category="SCOPE_DENIED",
                    message=f"Scope '{tool.required_scope}' denied for tool '{tool_name}'",
                    token_id=token.token_id,
                    client_label=token.label,
                    remote_ip=remote_ip,
                    detail={
                        "tool": tool_name,
                        "required_scope": tool.required_scope,
                        "granted_scopes": list(token.scopes),
                    },
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {
                        "code": -32003,
                        "message": (
                            f"Scope '{tool.required_scope}' denied for tool '{tool_name}'. "
                            f"Granted scopes: {list(token.scopes)}"
                        ),
                        "data": {
                            "required_scope": tool.required_scope,
                            "granted_scopes": list(token.scopes),
                        },
                    },
                }, 200

            # Execute tool under active_tool tracking
            self.auth.record_tool_call(token.token_id, tool_name, tool.required_scope)
            token.call_count += 1
            token.active_tool = tool_name
            try:
                raw_result = await tool.handler(self.kvmd, arguments)

                # Format content blocks
                content_blocks: list[dict[str, Any]]
                if isinstance(raw_result, list) and all(
                    isinstance(x, dict) and "type" in x for x in raw_result
                ):
                    content_blocks = raw_result
                elif isinstance(raw_result, str):
                    content_blocks = [{"type": "text", "text": raw_result}]
                elif isinstance(raw_result, (dict, int, float, bool)):
                    content_blocks = [{"type": "text", "text": json.dumps(raw_result)}]
                else:
                    content_blocks = [{"type": "text", "text": str(raw_result)}]

                self.audit.publish(
                    severity="info",
                    category="TOOL_EXECUTION",
                    message=f"Tool executed: {tool_name}",
                    token_id=token.token_id,
                    client_label=token.label,
                    remote_ip=remote_ip,
                    detail={"tool": tool_name, "is_hid": tool.is_hid},
                )
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {"content": content_blocks, "isError": False},
                }, 200

            except Exception as exc:
                logger.warning("Tool %s execution failed: %s", tool_name, exc)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }, 200
            finally:
                token.active_tool = ""

        # Method not found
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method '{method}' not found"},
        }, 200

    # =========================================================================
    # HTTP Route Handlers
    # =========================================================================

    async def handle_mcp_post(self, request: web.Request) -> web.Response:
        """Streamable HTTP POST /mcp endpoint for JSON-RPC operations."""
        if not self._validate_origin(request):
            return web.Response(status=403, text="Origin forbidden")

        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )

        req_id = body.get("id") if isinstance(body, dict) else None
        token, auth_err = self._authenticate(request, req_id=req_id)
        if auth_err is not None:
            return auth_err
        assert token is not None

        response_body, status_code = await self._dispatch_rpc(request, body, token)
        if response_body is None:
            return web.Response(status=status_code)

        headers: dict[str, str] = {}
        session_id = request.headers.get("Mcp-Session-Id") or secrets.token_hex(16)
        headers["Mcp-Session-Id"] = session_id

        return web.json_response(response_body, status=status_code, headers=headers)

    async def handle_mcp_get(self, request: web.Request) -> web.StreamResponse:
        """Streamable HTTP GET /mcp SSE streaming endpoint."""
        return await self._handle_sse_stream(request)

    async def handle_mcp_delete(self, request: web.Request) -> web.Response:
        """Streamable HTTP DELETE /mcp session teardown."""
        session_id = request.headers.get("Mcp-Session-Id")
        if session_id and session_id in self._active_streams:
            stream = self._active_streams.pop(session_id)
            await stream.queue.put(None)
        return web.Response(status=200, text="Session closed")

    async def handle_sse_get(self, request: web.Request) -> web.StreamResponse:
        """Legacy SSE GET /sse endpoint."""
        return await self._handle_sse_stream(request, is_legacy=True)

    async def handle_messages_post(self, request: web.Request) -> web.Response:
        """Legacy SSE POST /messages endpoint."""
        if not self._validate_origin(request):
            return web.Response(status=403, text="Origin forbidden")

        try:
            body = await request.json()
        except Exception:
            return web.json_response(
                {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}},
                status=400,
            )

        req_id = body.get("id") if isinstance(body, dict) else None
        token, auth_err = self._authenticate(request, req_id=req_id)
        if auth_err is not None:
            return auth_err
        assert token is not None

        response_body, status_code = await self._dispatch_rpc(request, body, token)
        if response_body is None:
            return web.Response(status=status_code)

        session_id = request.query.get("session_id")
        if session_id and session_id in self._active_streams:
            stream = self._active_streams[session_id]
            data_bytes = f"event: message\ndata: {json.dumps(response_body)}\n\n".encode("utf-8")
            await stream.queue.put(data_bytes)

        return web.json_response(response_body, status=status_code)

    async def _handle_sse_stream(
        self, request: web.Request, is_legacy: bool = False
    ) -> web.StreamResponse:
        """Common SSE stream handler for both Streamable HTTP and Legacy SSE."""
        if not self._validate_origin(request):
            return web.Response(status=403, text="Origin forbidden")

        token, auth_err = self._authenticate(request)
        if auth_err is not None:
            return auth_err
        assert token is not None

        session_id = request.headers.get("Mcp-Session-Id") or secrets.token_hex(16)

        resp = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": "text/event-stream",
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "Mcp-Session-Id": session_id,
            },
        )
        await resp.prepare(request)

        queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        active_stream = ActiveStream(
            session_id=session_id,
            token_id=token.token_id,
            response=resp,
            queue=queue,
        )
        self._active_streams[session_id] = active_stream

        try:
            if is_legacy:
                init_msg = f"event: endpoint\ndata: /messages?session_id={session_id}\n\n".encode(
                    "utf-8"
                )
                await resp.write(init_msg)

            while self._running:
                data = await queue.get()
                if data is None:
                    # Termination sentinel
                    break
                await resp.write(data)
        finally:
            self._active_streams.pop(session_id, None)

        return resp

    # =========================================================================
    # Revocation Watcher
    # =========================================================================

    async def _watch_revocations(self) -> None:
        """Background task monitoring AuditBus for token revocations and closing streams."""
        try:
            async for event in self.audit.subscribe():
                if not self._running:
                    break
                if event.category in ("TOKEN_REVOKED", "REVOKE_ALL"):
                    revoked_tid = event.token_id
                    revoked_at = event.detail.get("revoked_at", event.iso_utc)
                    payload = json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/auth/revoked",
                            "params": {"reason": "token_revoked", "revoked_at": revoked_at},
                        }
                    )
                    sse_bytes = f"event: message\ndata: {payload}\n\n".encode("utf-8")

                    for sid, stream in list(self._active_streams.items()):
                        if event.category == "REVOKE_ALL" or stream.token_id == revoked_tid:
                            try:
                                await stream.response.write(sse_bytes)
                            except Exception:
                                pass
                            await stream.queue.put(None)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.error("Error in revocation watcher: %s", exc)


def register_mcp_routes(
    app: web.Application,
    auth: AuthStore,
    kvmd: KvmdClient,
    audit: AuditBus,
    config: ServerConfig,
) -> McpProtocolHandler:
    """Register all MCP protocol routes onto the aiohttp Application."""
    handler = McpProtocolHandler(auth=auth, kvmd=kvmd, audit=audit, config=config)

    app.router.add_post("/mcp", handler.handle_mcp_post)
    app.router.add_get("/mcp", handler.handle_mcp_get)
    app.router.add_delete("/mcp", handler.handle_mcp_delete)
    app.router.add_get("/sse", handler.handle_sse_get)
    app.router.add_post("/messages", handler.handle_messages_post)

    app.on_startup.append(handler.on_startup)
    app.on_cleanup.append(handler.on_cleanup)

    return handler
