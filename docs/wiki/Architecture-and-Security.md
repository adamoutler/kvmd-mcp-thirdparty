# Architecture and Security Specification

The `kvmd-mcp-thirdparty` daemon is engineered with defense-in-depth principles to provide physical hardware control to AI agents without exposing system credentials, administrative interfaces, or root privileges.

---

## 4-Layer Acyclic Architecture

The software architecture strictly enforces unidirectional downward dependencies across 4 isolated layers:

```mermaid
flowchart TD
    subgraph L3["Layer 3: Presentation, Sockets & Packaging"]
        Server["kvmd_mcp.server (Dual Sockets)"]
        Mkconf["kvmd_mcp.mkconf (Port 8443 Config)"]
        AdminUI["web/extras/mcp/admin (Admin SPA)"]
        ApproveUI["web/extras/mcp/approve (Approval UI)"]
    end

    subgraph L2["Layer 2: Protocol Handlers & Web Routes"]
        McpEngine["kvmd_mcp.mcp_protocol (HTTP & SSE)"]
        OAuthRoutes["kvmd_mcp.oauth_routes (RFC 8414 & DCR)"]
        AdminRoutes["kvmd_mcp.admin_routes (SO_PEERCRED API)"]
        LlmsTxt["kvmd_mcp.llms_txt (Agent Docs)"]
        ToolRegistry["kvmd_mcp.tools (33 Tool Handlers)"]
    end

    subgraph L1["Layer 1: Core Domain & Upstream Clients"]
        AuthStore["kvmd_mcp.auth_store (Tokens & Codes)"]
        KvmdClient["kvmd_mcp.kvmd_client (SSRF Guard & Socket)"]
    end

    subgraph L0["Layer 0: Scaffolding, Configuration & Audit"]
        Config["kvmd_mcp.config (Frozen ServerConfig)"]
        Errors["kvmd_mcp.errors (Typed Hierarchy)"]
        Scopes["kvmd_mcp.scopes (12 Scope Catalog)"]
        Logging["kvmd_mcp.logging (Sanitized Logging)"]
        Audit["kvmd_mcp.audit (Ring-Buffered AuditBus)"]
    end

    L3 --> L2
    L2 --> L1
    L1 --> L0
```

### Architectural Layer Responsibilities
- **Layer 3 (Presentation & Packaging)**: Binds the two physical Unix domain sockets, configures optional TLS port 8443 via Nginx, and serves the static HTML/CSS/JS user interfaces.
- **Layer 2 (Protocol Handlers & Web Routes)**: Implements Streamable HTTP (`/mcp`) and Legacy SSE (`/sse`) transports, validates Origin headers against DNS rebinding, handles OAuth 2.1 authorization flows, and executes tool calls against granted scopes.
- **Layer 1 (Core Domain & Upstream Clients)**: Manages SHA-256 hashed token records, Crockford base32 approval codes, rate limiting buckets, and the async Unix-socket client communicating with upstream `/run/kvmd/kvmd.sock`.
- **Layer 0 (Foundation & Audit)**: Houses immutable configuration dataclasses, the typed exception hierarchy, capability scope definitions, log sanitization filters, and the non-blocking ring-buffered `AuditBus`.

---

## Physical Dual Unix Socket Isolation

Rather than relying on application-level routing filters, the daemon creates two physically separated Unix domain sockets in `/run/kvmd-mcp/`:

```mermaid
flowchart LR
    subgraph External["External Network Requests"]
        ClientAgent["AI Agent (Bearer Token)"]
        AdminBrowser["Operator Browser (PiKVM Login)"]
    end

    subgraph NginxProxy["Nginx Reverse Proxy"]
        NginxPort443["Port 443 (/extras/mcp)"]
        NginxPort8443["Port 8443 (/mcp)"]
    end

    subgraph Sockets["Daemon Sockets (/run/kvmd-mcp/)"]
        McpSock["mcp.sock (Mode 0660, kvmd-nginx)"]
        AdminSock["admin.sock (Mode 0660, kvmd-nginx)"]
    end

    subgraph Daemons["Hardware Daemons"]
        McpDaemon["kvmd-mcp Daemon"]
        KvmdSock["/run/kvmd/kvmd.sock (PiKVM Hardware)"]
    end

    ClientAgent -->|HTTPS| NginxPort443
    ClientAgent -->|HTTPS| NginxPort8443
    AdminBrowser -->|HTTPS Basic Auth| NginxPort443

    NginxPort443 -->|Public MCP & OAuth| McpSock
    NginxPort8443 -->|Public MCP & OAuth| McpSock
    NginxPort443 -->|Admin Proxy auth_request| AdminSock

    McpSock --> McpDaemon
    AdminSock --> McpDaemon
    McpDaemon -->|SO_PEERCRED kvmd-selfauth| KvmdSock
```

### Socket Boundary Guarantees
1. **Public MCP Socket (`mcp.sock`)**:
   - Mode `0o660`, owned by user `kvmd-mcp` and group `kvmd-nginx`.
   - Mounts public discovery endpoints (`/.well-known/*`), `llms.txt`, OAuth 2.1 endpoints (`/oauth/*`), the user approval UI (`/approve`), and the MCP protocol engine (`/mcp`, `/sse`, `/messages`).
   - Administrative routes (`/admin/*`, token minting, revocation, audit logs) are structurally absent from the router on this socket. An agent exploiting routing bugs or path traversal cannot reach admin functions over `mcp.sock`.
2. **Hardened Admin Socket (`admin.sock`)**:
   - Mode `0o660`, owned by user `kvmd-mcp` and group `kvmd-nginx`.
   - Accessible only through Nginx proxying protected by PiKVM core authentication (`auth_request /auth_check;`).
   - The daemon inspects caller process credentials via kernel `SO_PEERCRED` socket options to verify the connecting client UID matches `root`, `kvmd`, or `kvmd-nginx`.
   - Requires custom header `X-KVMD-MCP: 1` on all administrative state mutations to eliminate Cross-Site Request Forgery (CSRF).

---

## Storage & Read-Only Root Filesystem Security

PiKVM hardware appliances run on Arch Linux ARM with a read-only root filesystem (`/`) to prevent SD card corruption during sudden power loss.

- **Token Persistence**: Stored in `/var/lib/kvmd-mcp/tokens.json`, mapped through systemd `StateDirectory=kvmd-mcp` or the persistent partition managed by `kvmd-pst`.
- **Zero Cleartext Tokens**: Access tokens are generated with 256 bits of cryptographically secure entropy (`secrets.token_urlsafe(32)`) prefixed with `pikvm_mcp_oat_` (OAuth) or `pikvm_mcp_pat_` (Static Bearer). The daemon computes the SHA-256 digest of the token upon issuance and stores only the hex digest. Raw tokens never touch disk storage.
- **Ephemeral Codes**: One-Time Approval Codes are stored purely in mutable memory with a strict 300-second time-to-live (TTL) and are destroyed immediately upon exchange or expiration.

---

## Upstream SSRF Guard for Virtual Media

Virtual Media allows remote ISO or disk image downloads via the `pikvm_msd_upload_url` tool. To protect the internal network, `validate_remote_msd_url` performs strict multi-step validation:

1. **Protocol Check**: Only `http://` and `https://` schemes are permitted. Schemes like `file://`, `gopher://`, or `ftp://` are rejected.
2. **Credential Blocking**: URLs containing embedded userinfo (`http://user:pass@host/`) are unconditionally rejected.
3. **DNS Resolution & IP Analysis**: The hostname is resolved to all associated IPv4 and IPv6 addresses. Every resolved address is evaluated against:
   - Loopback (`127.0.0.0/8`, `::1`)
   - Private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`)
   - Link-local addresses (`169.254.0.0/16`, `fe80::/10`)
   - Multicast (`224.0.0.0/4`, `ff00::/8`)
   - Unique Local IPv6 Addresses (`fc00::/7`)
   - IPv4-mapped IPv6 addresses (`::ffff:127.0.0.1`, `::ffff:192.168.1.1`)
   - Reserved, unspecified, and carrier-grade NAT blocks.
4. **Security Audit**: Any rejected URL triggers an immediate `SECURITY_BLOCK` audit entry on the `AuditBus`.

---

## HID Stuck-Key Failsafe Reset

When an AI agent controls keyboard and mouse inputs, connection loss or token revocation while a key or mouse button is held down could leave the target computer in an unusable state (e.g. held Shift, Alt, or Ctrl key).

- **Automated Failsafe**: Whenever an active token is revoked by an administrator or an active SSE stream terminates abruptly, the daemon executes `reset_hid_failsafe()`.
- **Action**: Issues a best-effort `POST /hid/reset` request to `/run/kvmd/kvmd.sock`, releasing all active keyboard key scancodes and resetting mouse button states.
- **Audit Trace**: Publishes an `HID_FAILSAFE_RESET` event to the `AuditBus` with execution timestamp and success status.

---

## Systemd Process Sandboxing

The daemon service unit (`kvmd-mcp.service`) runs under strict systemd security sandboxing directives:

| Directive | Configured Value | Security Purpose |
| :--- | :--- | :--- |
| `User` | `kvmd-mcp` | Dedicated unprivileged system user |
| `Group` | `kvmd-nginx` | Socket group access with Nginx |
| `SupplementaryGroups` | `kvmd kvmd-selfauth kvmd-pst` | Hardware socket and persistence access |
| `NoNewPrivileges` | `yes` | Prevents privilege escalation via setuid binaries |
| `ProtectSystem` | `strict` | Mounts entire filesystem read-only |
| `ProtectHome` | `yes` | Denies access to `/home`, `/root`, and `/run/user` |
| `PrivateTmp` | `yes` | Isolates `/tmp` inside a private mount namespace |
| `CapabilityBoundingSet` | (empty) | Drops all Linux kernel capabilities |
| `RuntimeDirectory` | `kvmd-mcp` (0750) | Creates `/run/kvmd-mcp/` with restricted access |
| `StateDirectory` | `kvmd-mcp` (0700) | Creates `/var/lib/kvmd-mcp/` restricted to daemon UID |
