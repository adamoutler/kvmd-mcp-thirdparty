# PiKVM Model Context Protocol (MCP) Server (`kvmd-mcp-thirdparty`)

A hardened, unprivileged Model Context Protocol (MCP) daemon and Web UI plugin for PiKVM appliances. This daemon allows AI agents and automation harnesses to securely interact with physical computer hardware through standardized Model Context Protocol JSON-RPC and SSE transports.

## Architecture & Security Model

The daemon implements a 4-layer acyclic architecture with strict privilege separation and defense in depth:

```
+--------------------------------------------------------------------------+
| Layer 3: Presentation, Dual Sockets & Packaging                          |
| - kvmd_mcp.server (mcp.sock & admin.sock)                                |
| - kvmd_mcp.mkconf (IPv6-safe dedicated port 8443 generator)               |
| - web/extras/mcp/admin (PiKVM Admin Console SPA)                         |
| - web/extras/mcp/approve (Code-Entry One-Time Approval UI)               |
+--------------------------------------------------------------------------+
                                     |
+--------------------------------------------------------------------------+
| Layer 2: Protocol Handlers & Web Routes                                  |
| - kvmd_mcp.mcp_protocol (Streamable HTTP, SSE, tools/call dispatch)      |
| - kvmd_mcp.oauth_routes (RFC 8414/9728 discovery, DCR, PKCE S256)        |
| - kvmd_mcp.admin_routes (SO_PEERCRED + CSRF Unix domain admin API)       |
| - kvmd_mcp.llms_txt (Dynamic system capability guide)                    |
| - kvmd_mcp.tools (12 canonical tool handlers)                            |
+--------------------------------------------------------------------------+
                                     |
+--------------------------------------------------------------------------+
| Layer 1: Core Domain & Upstream Clients                                  |
| - kvmd_mcp.auth_store (SHA-256 tokens, Crockford codes, rate limiter)    |
| - kvmd_mcp.kvmd_client (SSRF-hardened upstream PiKVM client)             |
+--------------------------------------------------------------------------+
                                     |
+--------------------------------------------------------------------------+
| Layer 0: Scaffolding, Configuration & Foundation                         |
| - kvmd_mcp.config (Frozen ServerConfig)                                  |
| - kvmd_mcp.errors (Typed error hierarchy)                                |
| - kvmd_mcp.scopes (12 canonical capability scopes)                       |
| - kvmd_mcp.logging (Sanitized semantic logging)                          |
| - kvmd_mcp.audit (Ring-buffered non-blocking AuditBus)                   |
+--------------------------------------------------------------------------+
```

### Physical Dual Unix-Domain Socket Isolation

The daemon binds two physically separated Unix domain sockets in `/run/kvmd-mcp/` (mode `0o660`, group `kvmd-nginx`):

1. **`mcp.sock` (Public MCP & OAuth Socket)**:
   - Mounts public discovery (`/.well-known/oauth-authorization-server`, `/.well-known/oauth-protected-resource`).
   - Mounts `llms.txt` system documentation.
   - Mounts OAuth 2.1 routes (`/oauth/register`, `/oauth/authorize`, `/oauth/token`, `/oauth/device`, `/oauth/revoke`).
   - Mounts One-Time Code Entry Approval UI (`/approve`).
   - Mounts Model Context Protocol endpoints (`/mcp`, `/sse`, `/messages`).
   - Serves content-negotiated root `/` (browser requests receive the Approval UI; MCP clients receive Streamable HTTP).
   - **Security Invariant**: Admin routes (`/status`, `/tokens/bearer`, `/audit/logs`, etc.) are structurally absent from `mcp.sock`.

2. **`admin.sock` (Hardened Local Admin Socket)**:
   - Accessible only to authorized local administrative processes (PiKVM Web UI).
   - Enforces kernel-level `SO_PEERCRED` caller UID verification (`root`, `kvmd`, `kvmd-nginx`).
   - Enforces `X-KVMD-MCP: 1` custom header verification to eliminate cross-site request forgery.
   - Hosts administrative REST and WebSocket endpoints for token management, audit log streaming, and live connection status.

### Nginx Integration & Dedicated Port 8443

- **Port 443 (`nginx.ctx-server.conf`)**:
  - Zero root `/` locations on port 443 to preserve existing PiKVM Web UI routing.
  - Every plugin location begins with `/extras/mcp`.
  - Administrative routes (`/extras/mcp/admin/`) require standard PiKVM login via `auth_request /auth_check;`.
  - Public routes (`/extras/mcp/mcp`, `/extras/mcp/oauth/`, `/extras/mcp/approve`, `/extras/mcp/llms.txt`, etc.) strip Basic Authentication (`auth_request off; auth_basic off;`).
- **Dedicated Port 8443 (`nginx.ctx-http.conf` + `kvmd-mcp-mkconf`)**:
  - Provides a dedicated clean URL space (`https://<pikvm>:8443/mcp`) for AI agents.
  - Generates IPv6-safe configuration (`listen 0.0.0.0:8443 ssl;` and conditionally `listen [::]:8443 ssl;` only if IPv6 is active in the running kernel).

### Systemd Sandboxing

The daemon runs under an unprivileged dedicated service user (`kvmd-mcp`) with strict systemd security directives:
- `User=kvmd-mcp`
- `Group=kvmd-nginx`
- `SupplementaryGroups=kvmd kvmd-selfauth kvmd-pst`
- `NoNewPrivileges=yes`
- `ProtectSystem=strict`
- `PrivateTmp=yes`
- `CapabilityBoundingSet=`
- `StateDirectory=kvmd-mcp` (mode `0700`)
- `RuntimeDirectory=kvmd-mcp` (mode `0750`)

## Canonical 12-Scope Capability Registry

All MCP operations and upstream hardware calls are strictly gated by fine-grained capability scopes:

| Scope | Description | Implies |
| :--- | :--- | :--- |
| `vision` | Real-time video frame streaming and snapshot capture | None |
| `ocr` | Server-side OCR text extraction from display | `vision` |
| `mouse` | Mouse movement, clicks, scrolling, and absolute coordinates | None |
| `keyboard` | Keystroke sending, key down/up, text typing | None |
| `touch` | Absolute touch emulation, gestures, taps, swipes | None |
| `atx` | ATX hardware power control (power on, reset, power off) | None |
| `msd_ro` | Read-only virtual media mounting | None |
| `msd_rwd` | Read-write virtual media mounting and drive control | `msd_ro` |
| `gpio` | Low-level GPIO pin reading and pulse control | None |
| `switch` | Video input source switching (HDMI switch matrix) | None |
| `hid_config` | Keyboard/mouse hardware reset and HID state overrides | `mouse`, `keyboard`, `touch` |
| `system` | Host OS metrics, uptime, thermal sensors, and logs | None |

## Installation & Deployment

### Arch Linux ARM (PKGBUILD)

```bash
makepkg -sri
```

### Manual Installation Script

```bash
sudo ./install.sh
```

### Verification & Testing

```bash
# Run full unit and integration test suite
uv run pytest -v

# Run strict code quality and type checks
make check

# Build standard wheel package
uv build --wheel
```
