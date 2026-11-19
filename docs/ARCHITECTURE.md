# PiKVM Model Context Protocol (MCP) Server Architecture

## 1. System Overview & 4-Layer Acyclic Architecture
The `kvmd-mcp-thirdparty` daemon provides an enterprise-grade Model Context Protocol (MCP) interface to PiKVM appliances. It allows AI coding agents and automation tools to inspect and interact with physical machines through video capture, screen OCR, mouse, keyboard, touch, ATX power, virtual media, GPIO, and HDMI switching.

The codebase strictly enforces 4 acyclic architectural layers. Lower layers never import from upper layers:

- **Layer 0 - Foundation (`kvmd_mcp`)**:
  - `config.py`: Immutable runtime configuration (`ServerConfig`).
  - `errors.py`: Strongly typed exception hierarchy inheriting from `McpServerError`.
  - `scopes.py`: Canonical 12-scope registry, validation, and dependency expansion.
  - `logging.py`: Semantic status logging, CRLF/ANSI/BiDi/surrogate sanitization, and secret redaction.
  - `audit.py`: Non-blocking real-time bounded ring buffer `AuditBus`.

- **Layer 1 - Storage & Upstream Client**:
  - `auth_store.py`: Cryptographic token and code storage, PKCE S256 verification, and `kvmd-pst` persistence.
  - `kvmd_client.py`: High-performance async client communicating directly with `/run/kvmd/kvmd.sock` over `SO_PEERCRED`.

- **Layer 2 - Protocol & Endpoints**:
  - `mcp_protocol.py`: MCP JSON-RPC 2.0 protocol and Streamable HTTP transport.
  - `oauth_routes.py`: OAuth 2.1 authorization server, RFC 8414 metadata, and Crockford Base32 code flow.
  - `admin_routes.py`: Hardened administrator REST API and real-time WebSocket state streaming.

- **Layer 3 - Application & Tooling**:
  - `server.py`: Dual-socket process entrypoint managing server lifecycle.
  - `mkconf.py`: Automated nginx configuration generator for port 443 and port 8443.

## 2. Dual Unix Socket Physical Privilege Separation
Security boundaries are physically enforced at the kernel level by hosting services on two distinct Unix domain sockets:

1. **Public MCP & OAuth Plane (`/run/kvmd-mcp/mcp.sock`)**:
   - File mode: `0o666` (accessible by nginx reverse proxy).
   - Serves external agent endpoints: `/.well-known/*`, `/llms.txt`, `/oauth/*`, `/approve`, and `/mcp`.
   - Every request is validated against OAuth tokens or static bearer tokens with cryptographic scope checks.
   - Zero administrative or credential minting endpoints are bound to this socket.

2. **Protected Admin Plane (`/run/kvmd-mcp/admin.sock`)**:
   - File mode: `0o660` (restricted to root and `kvmd-nginx` group).
   - Hardened with Linux kernel `SO_PEERCRED` credential validation (only authorized admin UIDs accepted).
   - Mandatory CSRF protection: requires `X-KVMD-MCP: 1` custom header and validates `Sec-Fetch-Site`.
   - Hosts administrator operations: token generation, token revocation, live audit streaming, and HID emergency reset.

## 3. Unprivileged Daemon Execution
The daemon runs as an unprivileged dedicated system user: `User=kvmd-mcp` and `Group=kvmd-mcp`.
Privilege requirements are satisfied via cooperative group memberships without root privileges:
- **`kvmd` group**: Grants read and write access to `/run/kvmd/kvmd.sock`.
- **`kvmd-selfauth` group**: Enables zero-password authentication with KVMD over `SO_PEERCRED`.
- **`kvmd-pst` group**: Grants write access to `/var/lib/kvmd/pst/data/mcp/tokens.json`, allowing state persistence across reboots on read-only root filesystems.

## 4. Dual-Mount Nginx Architecture
To ensure compatibility with PiKVM standard installations without breaking existing web services, nginx configuration supports two deployment paths:

1. **Integrated Plugin Scope (Port 443)**:
   - Mounts under `/extras/mcp/` path prefix (leaving all PiKVM root routes untouched).
   - Public agent paths (`/extras/mcp/.well-known/*`, `/extras/mcp/llms.txt`, `/extras/mcp/oauth/*`, `/extras/mcp/approve`, `/extras/mcp/mcp`) configure `auth_request off; auth_basic off;`.
   - Admin UI and API (`/extras/mcp/admin/` and `/extras/mcp/api/*`) proxy to `/run/kvmd-mcp/admin.sock` behind PiKVM session authentication.

2. **Dedicated TLS Port (Port 8443)**:
   - Configured via `kvmd-mcp-mkconf` for direct agent access on a separate TLS port.
   - Supports dual-stack IPv4 and IPv6 (`listen 8443 ssl; listen [::]:8443 ssl;`).
   - Uses system TLS certificates from `/etc/kvmd/nginx/ssl/`.

## 5. Bidirectional OAuth 2.1 & Token Lifecycle
Authentication supports both automated agents and interactive administrator delegation:

1. **OAuth 2.1 + PKCE S256**:
   - RFC 7636 PKCE with `code_challenge_method=S256` mandatory.
   - Uses Crockford Base32 human-friendly One-Time Approval Codes (`XXXX-XXXX-XXXX`, omitting `I`, `L`, `O`, `U`).
   - Administrator approves requested scopes interactively via `/extras/mcp/approve`.
   - Tokens are prefixed with `pikvm_mcp_oat_` and tracked with 24-hour revocation tombstones.

2. **Static Bearer Token Fallback**:
   - Administrators can mint non-expiring or custom-TTL tokens for unattended headless agents.
   - Tokens are prefixed with `pikvm_mcp_pat_` and displayed exactly once upon generation.

## 6. Canonical 12-Scope Capability Matrix
Access control is enforced at the MCP tool and resource level across 12 distinct scopes:

| Scope Slug | Title | Description | Default Checked | Implies |
| :--- | :--- | :--- | :--- | :--- |
| `vision` | Video Stream & Screenshots | Capture frame buffer snapshots and video streams | Yes | None |
| `ocr` | Screen OCR | Extract text and coordinates from video frames | Yes | None |
| `mouse` | Mouse Control | Absolute/relative moves, clicks, and wheel scrolls | Yes | None |
| `keyboard` | Keyboard Input | Keystrokes, key combinations, and text typing | Yes | None |
| `touch` | Touch Input | Emulate touch points and gesture events | Yes | None |
| `atx` | Power & Reset (ATX) | Power on, power off, hard reset, and status | Yes | None |
| `msd_ro` | Virtual Media (Read-Only) | Mount and status of read-only virtual drives | Yes | None |
| `msd_rwd` | Virtual Media (Read-Write/DL) | Mount read-write drives and download images | Yes | `msd_ro` |
| `gpio` | GPIO Channels | Inspect and pulse hardware GPIO pins and relays | Yes | None |
| `switch` | HDMI / USB Switches | Switch video sources and USB matrix routes | Yes | None |
| `hid_config` | HID Configuration | Configure keyboard/mouse emulation settings | Yes | None |
| `system` | PiKVM System Health | Uptime, CPU/thermal status, and service health | Yes | None |

## 7. STRIDE Threat Model & Mitigations
- **Spoofing**: Enforce `SO_PEERCRED` on Unix sockets and cryptographic token validation on HTTP/MCP.
- **Tampering**: All inputs validated with safe schemas; log entries sanitized against injection.
- **Repudiation**: Monotonic `AuditBus` ring buffer captures authentication events, token lifecycle, and tool calls.
- **Information Disclosure**: Token values masked in logs (`[REDACTED]`); SSRF protection restricts outbound image downloads.
- **Denial of Service**: Bounded queues drop oldest events for slow subscribers without blocking publishers; rate limiting per IP/token.
- **Elevation of Privilege**: Unprivileged daemon process; capability scopes strictly enforced per tool invocation.
