# PiKVM Model Context Protocol (MCP) Server

Welcome to the official technical documentation for `kvmd-mcp-thirdparty`, an unprivileged Model Context Protocol daemon and Web UI plugin engineered for PiKVM appliances.

The daemon exposes standardized Model Context Protocol (MCP) JSON-RPC 2.0 endpoints over Streamable HTTP and Legacy Server-Sent Events (SSE), allowing AI agents (such as Claude Code, Cursor, Antigravity, or custom automation harnesses) to interact with physical host hardware under strict administrator control.

![PiKVM MCP Admin Console](images/wiki-admin-overview.png)

---

## Core Capabilities

- **Zero-Dependency Core Protocol**: Built with Python standard library and `aiohttp`, implementing Streamable HTTP (`/mcp`) and Legacy SSE (`/sse`) transports.
- **Physical Dual Unix Socket Isolation**: Public agent traffic binds to unprivileged `mcp.sock`, while administrative configuration binds exclusively to `admin.sock` with kernel `SO_PEERCRED` caller UID enforcement.
- **12 Fine-Grained Capability Scopes**: Administrator-selected permissions covering video streaming, screen OCR, mouse control, keyboard input, absolute touch emulation, ATX power, virtual media, GPIO, hardware switching, HID parameters, and system health.
- **Dynamic Bidirectional OAuth 2.1 & One-Time Codes**: Zero-secret onboarding using RFC 8414 / RFC 9728 discovery, Dynamic Client Registration (RFC 7591), PKCE S256, and 12-character Crockford base32 approval codes formatted as XXXX-XXXX-XXXX.
- **Static Bearer Token Fallback**: Support for legacy agent clients with explicit UI warnings, one-time reveal modals, and granular scope assignment.
- **Instant Revocation Teardown**: Open event streams terminate within 1.0 second upon token revocation, followed by an immediate best-effort HID stuck-key reset failsafe.
- **Upstream PiKVM Protection**: Native communication over `/run/kvmd/kvmd.sock` using `kvmd-selfauth` group membership and SSRF-hardened remote URL validation.

---

## Quick Reference Links

| Resource | Default Path | Dedicated Port 8443 Path | Description |
| :--- | :--- | :--- | :--- |
| **Agent Guide** | `/extras/mcp/llms.txt` | `/llms.txt` | Machine-readable onboarding document for AI agents |
| **Admin Console** | `/extras/mcp/admin/` | N/A (Admin socket only) | Web UI for granting scopes, generating codes, and monitoring clients |
| **User Approval** | `/extras/mcp/approve` | `/approve` | Browser UI for user authorization of approval codes |
| **Streamable HTTP** | `/extras/mcp/mcp` | `/mcp` | Primary MCP JSON-RPC 2.0 endpoint (POST/GET/DELETE) |
| **Legacy SSE** | `/extras/mcp/sse` | `/sse` | Fallback MCP Server-Sent Events endpoint |
| **OAuth Discovery** | `/extras/mcp/.well-known/oauth-authorization-server` | `/.well-known/oauth-authorization-server` | RFC 8414 metadata endpoint |
| **Resource Discovery** | `/extras/mcp/.well-known/oauth-protected-resource` | `/.well-known/oauth-protected-resource` | RFC 9728 resource metadata endpoint |

---

## Wiki Table of Contents

1. [Architecture & Security](Architecture-and-Security.md) - 4-layer acyclic design, physical socket isolation, systemd sandboxing, and defense-in-depth controls.
2. [Installation & Packaging](Installation-and-Packaging.md) - Arch Linux ARM PKGBUILD, `pikvm-packages` integration, installation scripts, and port 8443 configuration.
3. [Authentication: OAuth & Bearer](Authentication-OAuth-and-Bearer.md) - Walkthrough of Bidirectional OAuth 2.1 code exchange and static bearer token fallback.
4. [Capability Scopes & MCP Tools](Capability-Scopes-and-MCP-Tools.md) - Exhaustive specification of all 12 capability scopes and 33 MCP tools.
5. [Agent Quickstart & llms.txt](Agent-Quickstart-and-llms-txt.md) - Integration instructions for Claude Code, Cursor, Antigravity, and custom clients.
6. [Troubleshooting & Audit Logs](Troubleshooting-and-Audit-Logs.md) - Diagnostic procedures, live WebSocket telemetry, and audit log analysis.
