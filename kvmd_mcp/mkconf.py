"""IPv6-safe nginx port 8443 configuration generator for kvmd-mcp."""

from __future__ import annotations

import argparse
import socket
import sys
from pathlib import Path


def is_ipv6_supported() -> bool:
    """Check if IPv6 is supported and active in the kernel."""
    if not getattr(socket, "has_ipv6", False):
        return False
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        try:
            sock.bind(("::1", 0))
            return True
        finally:
            sock.close()
    except OSError:
        return False


def generate_nginx_conf(
    port: int = 8443,
    ipv6: bool = True,
    disabled: bool = False,
    mcp_sock_path: str = "/run/kvmd-mcp/mcp.sock",
) -> str:
    """Generate nginx server configuration block for dedicated MCP HTTPS port."""
    if disabled:
        return "# PiKVM MCP dedicated HTTPS port is disabled\n"

    ipv6_line = f"    listen [::]:{port} ssl;\n" if ipv6 else ""

    locations = [
        "/",
        "/.well-known/",
        "/llms.txt",
        "/oauth/",
        "/approve",
        "/mcp",
    ]

    loc_blocks: list[str] = []
    for loc in locations:
        loc_blocks.append(
            f"    location {loc} {{\n"
            f"        proxy_pass http://unix:{mcp_sock_path}:;\n"
            "        proxy_set_header Host $http_host;\n"
            "        proxy_set_header X-Forwarded-Proto $scheme;\n"
            "        proxy_set_header X-Forwarded-For $remote_addr;\n"
            '        proxy_set_header X-MCP-Base-Path "";\n'
            '        proxy_set_header Cookie "";\n'
            "        client_max_body_size 4m;\n"
            "        include /etc/kvmd/nginx/loc-nobuffering.conf;\n"
            "        proxy_read_timeout 3600s;\n"
            "    }"
        )

    loc_text = "\n\n".join(loc_blocks)

    return (
        f"server {{\n"
        f"    listen 0.0.0.0:{port} ssl;\n"
        f"{ipv6_line}"
        "    http2 on;\n"
        "    include /etc/kvmd/nginx/ssl.conf;\n\n"
        f"{loc_text}\n"
        "}\n"
    )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI arguments for kvmd-mcp-mkconf."""
    parser = argparse.ArgumentParser(
        prog="kvmd-mcp-mkconf",
        description="Generate IPv6-safe nginx configuration for PiKVM MCP dedicated port",
    )
    parser.add_argument(
        "--output",
        "-o",
        required=True,
        help="Target output configuration path (e.g. /run/kvmd-mcp/mcp-server.http.conf)",
    )
    parser.add_argument(
        "--port",
        "-p",
        type=int,
        default=8443,
        help="Dedicated HTTPS port (default: 8443)",
    )
    parser.add_argument(
        "--disable",
        action="store_true",
        help="Disable dedicated HTTPS port configuration",
    )
    parser.add_argument(
        "--force-ipv6",
        action="store_true",
        help="Force IPv6 listen directive regardless of bind check",
    )
    parser.add_argument(
        "--no-ipv6",
        action="store_true",
        help="Omit IPv6 listen directive regardless of bind check",
    )
    parser.add_argument(
        "--mcp-unix",
        default="/run/kvmd-mcp/mcp.sock",
        help="Path to mcp.sock Unix domain socket",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    """CLI entrypoint for kvmd-mcp-mkconf."""
    args = parse_args(argv)

    if args.no_ipv6:
        ipv6 = False
    elif args.force_ipv6:
        ipv6 = True
    else:
        ipv6 = is_ipv6_supported()

    content = generate_nginx_conf(
        port=args.port,
        ipv6=ipv6,
        disabled=args.disable,
        mcp_sock_path=args.mcp_unix,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(content, encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
