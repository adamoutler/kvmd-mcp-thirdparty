"""Dual-socket server entrypoint for the PiKVM Model Context Protocol (MCP) daemon."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
from pathlib import Path

from aiohttp import web

from kvmd_mcp.admin_routes import create_admin_app
from kvmd_mcp.audit import AuditBus
from kvmd_mcp.auth_store import AuthStore, FileStorageBackend, PstStorageBackend, StorageBackend
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.kvmd_client import KvmdClient
from kvmd_mcp.logging import setup_logging
from kvmd_mcp.mcp_protocol import McpProtocolHandler, register_mcp_routes
from kvmd_mcp.oauth_routes import register_oauth_routes

logger = logging.getLogger("kvmd_mcp.server")


def _resolve_mcp_web_root(web_root: Path | None) -> Path:
    default_root = Path(__file__).resolve().parent.parent / "web" / "extras" / "mcp"
    if web_root is None:
        return default_root
    if (web_root / "extras" / "mcp").is_dir():
        return web_root / "extras" / "mcp"
    return web_root


def _resolve_admin_web_root(web_root: Path | None) -> Path | None:
    if web_root is None:
        return None
    if (web_root / "extras" / "mcp" / "admin").is_dir():
        return web_root / "extras" / "mcp" / "admin"
    if (web_root / "admin").is_dir():
        return web_root / "admin"
    return web_root


def build_public_app(
    auth: AuthStore,
    kvmd: KvmdClient,
    audit: AuditBus,
    config: ServerConfig,
    web_root: Path | None = None,
) -> tuple[web.Application, McpProtocolHandler]:
    """Build the public MCP aiohttp Application for mcp.sock."""
    app = web.Application()
    effective_web_root = _resolve_mcp_web_root(web_root)

    # 1. Register public discovery, OAuth 2.1 routes, and approve static assets
    register_oauth_routes(
        app, auth=auth, audit=audit, config=config, web_root=effective_web_root
    )

    # 2. Register MCP JSON-RPC and SSE streaming protocol endpoints
    mcp_handler = register_mcp_routes(app, auth=auth, kvmd=kvmd, audit=audit, config=config)

    # Register subpath aliases for /extras/mcp
    app.router.add_post("/extras/mcp/mcp", mcp_handler.handle_mcp_post)
    app.router.add_get("/extras/mcp/mcp", mcp_handler.handle_mcp_get)
    app.router.add_delete("/extras/mcp/mcp", mcp_handler.handle_mcp_delete)
    app.router.add_get("/extras/mcp/sse", mcp_handler.handle_sse_get)
    app.router.add_post("/extras/mcp/messages", mcp_handler.handle_messages_post)

    # 3. Content-negotiated root handler (GET Accept: text/html serves Approve UI; else MCP)
    async def handle_content_negotiated_root(request: web.Request) -> web.StreamResponse:
        if request.method == "GET":
            accept = request.headers.get("Accept", "")
            if "text/html" in accept and "text/event-stream" not in accept:
                approve_file = effective_web_root / "approve" / "index.html"
                if approve_file.is_file():
                    content = approve_file.read_text(encoding="utf-8")
                    headers = {
                        "Content-Security-Policy": (
                            "default-src 'none'; style-src 'self'; script-src 'self'; "
                            "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none';"
                        ),
                        "X-Content-Type-Options": "nosniff",
                        "Cache-Control": "no-store",
                    }
                    return web.Response(
                        text=content,
                        content_type="text/html",
                        charset="utf-8",
                        headers=headers,
                    )
                return web.Response(text="PiKVM MCP Server", content_type="text/plain")
            return await mcp_handler.handle_mcp_get(request)
        elif request.method == "POST":
            return await mcp_handler.handle_mcp_post(request)
        elif request.method == "DELETE":
            return await mcp_handler.handle_mcp_delete(request)
        return web.Response(status=405, text="Method Not Allowed")

    for path in ("/", "/extras/mcp", "/extras/mcp/"):
        app.router.add_route("GET", path, handle_content_negotiated_root)
        app.router.add_route("POST", path, handle_content_negotiated_root)
        app.router.add_route("DELETE", path, handle_content_negotiated_root)

    # 4. Register /extras/mcp and /mcp route aliases for stripped/unstripped requests
    base_routes = list(app.router.routes())
    for alias_prefix in ("/extras/mcp", "/mcp", "/extras/mcp/mcp"):
        for route in base_routes:
            info = route.get_info()
            route_path = info.get("path") or info.get("formatter")
            if isinstance(route_path, str) and not route_path.startswith(alias_prefix):
                alias_path = f"{alias_prefix}{route_path}"
                is_dup = any(
                    (r.get_info().get("path") or r.get_info().get("formatter")) == alias_path
                    and r.method == route.method
                    for r in app.router.routes()
                )
                if not is_dup:
                    app.router.add_route(route.method, alias_path, route.handler)

    return app, mcp_handler


def build_admin_app(
    auth: AuthStore,
    kvmd: KvmdClient,
    audit: AuditBus,
    config: ServerConfig,
    web_root: Path | None = None,
) -> web.Application:
    """Build the hardened admin aiohttp Application for admin.sock."""
    return create_admin_app(
        auth, kvmd, audit, config, web_root=_resolve_admin_web_root(web_root)
    )


def _init_storage_backend(config: ServerConfig) -> StorageBackend:
    """Initialize persistent storage backend (pst socket if exists, else FileStorageBackend)."""
    pst_path = Path(config.pst_unix)
    if pst_path.exists():
        try:
            return PstStorageBackend(pst_unix=config.pst_unix)
        except Exception as e:
            logger.warning("Failed to initialize PstStorageBackend: %s. Using file backend.", e)

    state_dir = Path(config.state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    tokens_file = state_dir / "tokens.json"
    return FileStorageBackend(tokens_file)


def _chmod_socket(sock_path: Path) -> None:
    """Set 0o660 permissions on created Unix domain socket."""
    try:
        os.chmod(str(sock_path), 0o660)
    except OSError as e:
        logger.warning("Could not set 0o660 on socket %s: %s", sock_path, e)

    # Attempt to set group ownership to kvmd-nginx if available
    try:
        import grp
        gid = grp.getgrnam("kvmd-nginx").gr_gid
        os.chown(str(sock_path), -1, gid)
    except (KeyError, PermissionError, OSError):
        pass


class DualSocketServer:
    """Dual Unix-domain socket server orchestrator for public and admin applications."""

    def __init__(
        self,
        config: ServerConfig,
        web_root: Path | None = None,
    ) -> None:
        self.config = config
        self.web_root = web_root
        self.audit = AuditBus(maxlen=500)
        self.storage = _init_storage_backend(config)
        self.auth = AuthStore(config=config, audit=self.audit, storage=self.storage)
        self.kvmd = KvmdClient(config=config, audit=self.audit)

        self.public_app, self.mcp_handler = build_public_app(
            auth=self.auth,
            kvmd=self.kvmd,
            audit=self.audit,
            config=config,
            web_root=web_root,
        )
        self.admin_app = build_admin_app(
            auth=self.auth,
            kvmd=self.kvmd,
            audit=self.audit,
            config=config,
            web_root=web_root,
        )

        self._public_runner: web.AppRunner | None = None
        self._admin_runner: web.AppRunner | None = None
        self._public_site: web.UnixSite | None = None
        self._admin_site: web.UnixSite | None = None

    async def start(self) -> None:
        """Start both public and admin Unix domain socket listeners."""
        mcp_sock = Path(self.config.mcp_unix)
        admin_sock = Path(self.config.admin_unix)

        mcp_sock.parent.mkdir(parents=True, exist_ok=True)
        admin_sock.parent.mkdir(parents=True, exist_ok=True)

        if mcp_sock.exists():
            mcp_sock.unlink()
        if admin_sock.exists():
            admin_sock.unlink()

        # Initialize persistent AuthStore before starting socket listeners
        await self.auth.initialize()

        # 1. Public App Runner
        self._public_runner = web.AppRunner(self.public_app)
        await self._public_runner.setup()
        self._public_site = web.UnixSite(self._public_runner, str(mcp_sock))
        await self._public_site.start()
        _chmod_socket(mcp_sock)
        logger.info("Public MCP socket listening at %s (0o660)", mcp_sock)

        # 2. Admin App Runner
        self._admin_runner = web.AppRunner(self.admin_app)
        await self._admin_runner.setup()
        self._admin_site = web.UnixSite(self._admin_runner, str(admin_sock))
        await self._admin_site.start()
        _chmod_socket(admin_sock)
        logger.info("Admin socket listening at %s (0o660)", admin_sock)

    async def stop(self) -> None:
        """Gracefully stop listeners, close handlers, and remove socket files."""
        logger.info("Shutting down DualSocketServer...")
        if self._public_runner is not None:
            await self._public_runner.cleanup()
        if self._admin_runner is not None:
            await self._admin_runner.cleanup()

        await self.mcp_handler.close()
        await self.kvmd.close()

        mcp_sock = Path(self.config.mcp_unix)
        admin_sock = Path(self.config.admin_unix)
        if mcp_sock.exists():
            try:
                mcp_sock.unlink()
            except OSError:
                pass
        if admin_sock.exists():
            try:
                admin_sock.unlink()
            except OSError:
                pass
        logger.info("DualSocketServer stopped cleanly.")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for kvmd-mcp daemon."""
    parser = argparse.ArgumentParser(
        prog="kvmd-mcp",
        description="PiKVM Model Context Protocol (MCP) dual-socket daemon",
    )
    parser.add_argument(
        "--mcp-unix",
        default="/run/kvmd-mcp/mcp.sock",
        help="Path to public MCP Unix domain socket",
    )
    parser.add_argument(
        "--admin-unix",
        default="/run/kvmd-mcp/admin.sock",
        help="Path to admin Unix domain socket",
    )
    parser.add_argument(
        "--kvmd-unix",
        default="/run/kvmd/kvmd.sock",
        help="Path to upstream KVMD Unix domain socket",
    )
    parser.add_argument(
        "--pst-unix",
        default="/run/kvmd/pst.sock",
        help="Path to upstream KVMD persistent storage Unix domain socket",
    )
    parser.add_argument(
        "--state-dir",
        default="/var/lib/kvmd-mcp",
        help="Directory for local token and persistent state storage",
    )
    parser.add_argument(
        "--web-root",
        default=None,
        help="Custom root directory for web static assets",
    )
    parser.add_argument(
        "--dedicated-port",
        type=int,
        default=8443,
        help="Dedicated HTTPS port for MCP agents",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    return parser.parse_args(argv)


async def _run_async(args: argparse.Namespace) -> None:
    """Run server daemon main loop with signal handling."""
    config = ServerConfig(
        mcp_unix=args.mcp_unix,
        admin_unix=args.admin_unix,
        kvmd_unix=args.kvmd_unix,
        pst_unix=args.pst_unix,
        state_dir=args.state_dir,
        dedicated_port=args.dedicated_port,
    )
    web_root = Path(args.web_root) if args.web_root else None
    server = DualSocketServer(config=config, web_root=web_root)
    await server.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except (NotImplementedError, RuntimeError):
            pass

    try:
        await stop_event.wait()
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for kvmd-mcp daemon."""
    args = parse_args(argv)
    setup_logging(level=logging.DEBUG if args.debug else logging.INFO)
    try:
        asyncio.run(_run_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
