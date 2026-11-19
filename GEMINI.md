# GEMINI Manifest: kvmd-mcp-thirdparty

## Module Overview
`kvmd-mcp-thirdparty` is a secure Model Context Protocol (MCP) server daemon for PiKVM devices. It bridges AI agents to PiKVM hardware automation primitives (video capture, screen OCR, mouse, keyboard, ATX power, virtual media, GPIO, and HDMI switching) over a privilege-separated dual Unix socket architecture.

## 4-Layer Acyclic Architecture
1. **Layer 0 - Foundation (`kvmd_mcp`)**:
   - `kvmd_mcp.config`: Server configuration dataclasses and defaults (`ServerConfig`).
   - `kvmd_mcp.errors`: Typed exception hierarchy (`McpServerError` base).
   - `kvmd_mcp.scopes`: Capability catalog, expansion, and validation (`ALL_SCOPES`).
   - `kvmd_mcp.logging`: Semantic emoji formatter and log-injection sanitizer.
   - `kvmd_mcp.audit`: Real-time bounded in-memory audit event bus (`AuditBus`).
2. **Layer 1 - Data & Upstream Client**:
   - `kvmd_mcp.auth_store`: Cryptographic token and approval code storage with `kvmd-pst` persistence.
   - `kvmd_mcp.kvmd_client`: Upstream client connecting to `/run/kvmd/kvmd.sock` using `SO_PEERCRED`.
3. **Layer 2 - Protocol & HTTP/WebSocket Routes**:
   - `kvmd_mcp.mcp_protocol`: JSON-RPC 2.0 and Streamable HTTP MCP handlers.
   - `kvmd_mcp.oauth_routes`: RFC 8414, RFC 7636 PKCE S256, and One-Time Approval Code routes.
   - `kvmd_mcp.admin_routes`: Admin control plane, live audit streaming, and token management.
4. **Layer 3 - Process Orchestration & Configuration**:
   - `kvmd_mcp.server`: Process entrypoint binding public and admin Unix sockets.
   - `kvmd_mcp.mkconf`: Nginx configuration generator supporting port 443 and port 8443.

## Canonical 12-Scope Capability Registry
All capabilities are gated through the 12-scope registry:
1. `vision`: Access live MJPEG/WebRTC video streams and capture frame buffer snapshots.
2. `ocr`: Extract text and bounding boxes from current screen video frames.
3. `mouse`: Send mouse movements, clicks, wheel scrolls, and absolute positioning.
4. `keyboard`: Send single keystrokes, key combinations, and text typing sequences.
5. `touch`: Emulate single and multi-touch gestures and coordinate events.
6. `atx`: Control ATX power button, reset button, and read hardware power state.
7. `msd_ro`: Mount and view status of read-only virtual CD-ROM/flash drives.
8. `msd_rwd`: Mount read-write virtual flash drives and download disk images from URLs (implies `msd_ro`).
9. `gpio`: Inspect and trigger configured GPIO pins and relays.
10. `switch`: Select active HDMI video inputs and USB matrix routes.
11. `hid_config`: Read and modify keyboard/mouse HID emulation settings and layouts.
12. `system`: Inspect system health, temperature, uptime, and daemon status.

## Dependencies & Environmental Boundary
- **Runtime Dependencies**: `python>=3.12` (`python>=3.14,<3.15` on PiKVM Arch Linux ARM), `aiohttp>=3.9`, `Pillow>=10.0`.
- **System Privileges**: Runs unprivileged as `User=kvmd-mcp` belonging to groups `kvmd`, `kvmd-selfauth`, and `kvmd-pst`.
- **Packaging**: PEP 517 setuptools build with `tests*` and `docs*` strictly excluded from wheel packages.

## Behavioral Contracts & Rules of Engagement
- **Fail-Safe Invariant**: All input is untrusted. Network input is strictly bound and validated.
- **Log Sanitization**: Every log line is filtered to single-line ASCII/UTF-8 with CRLF, ANSI CSI/OSC, BiDi controls, and lone surrogates neutralized.
- **Credential Protection**: Secrets (`pikvm_mcp_oat_*`, `pikvm_mcp_pat_*`, `Bearer`, `X-KVMD-Passwd`, `code_verifier`) are masked to `[REDACTED]` prior to logging or storage.
- **Non-Blocking Audit**: The `AuditBus` ring buffer drops oldest entries for slow subscribers without blocking active publishers.
