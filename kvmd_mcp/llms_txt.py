# ruff: noqa: E501
"""Dash-style API, MCP & Authentication Reference (llms.txt)."""

from __future__ import annotations

from urllib.parse import urlsplit

from kvmd_mcp.scopes import ALL_SCOPES, SCOPE_CATALOG


def generate_llms_txt(origin: str, base_path: str = "") -> str:
    """Generate dynamic Dash-style llms.txt reference customized to public origin and base path."""
    prefix = f"{origin.rstrip('/')}{base_path.rstrip('/')}"
    root_origin = origin.rstrip("/")
    parsed = urlsplit(root_origin)
    tls_host = parsed.hostname or "127.0.0.1"
    tls_port = parsed.port or (443 if parsed.scheme == "https" else 80)
    tls_host_port = f"{tls_host}:{tls_port}"

    scope_rows: list[str] = []
    for slug in ALL_SCOPES:
        spec = SCOPE_CATALOG[slug]
        implies_str = ", ".join(spec.implies) if spec.implies else "None"
        scope_rows.append(
            f"| `{slug}` | {spec.title} | {spec.description} | {implies_str} |"
        )
    scope_table = "\n".join(scope_rows)

    return f"""# PiKVM MCP & Authentication Reference

## For Humans
Provide the URL to this document (`{prefix}/llms.txt`) to your AI assistant or point your MCP client at `{prefix}/mcp` to grant scoped hardware KVM control (video capture, OCR, mouse, keyboard, touch, ATX power, virtual media, GPIO, and KVM switching).

### 3-Domain Authentication Architecture
`kvmd-mcp-thirdparty` isolates credentials across three separate security domains so human administrators, interactive AI assistants, and headless automation scripts cannot escalate privileges across boundaries:

1. **Domain 1 - MCP OAuth 2.0 + PKCE (`mcp_oauth`, Recommended)**: Built-in OAuth 2.0 + PKCE (`S256`) Authorization Server (`{prefix}/.well-known/oauth-protected-resource`, `{root_origin}/.well-known/oauth-authorization-server/extras/mcp`, `{prefix}/oauth/register`, `{prefix}/oauth/authorize`, `{prefix}/oauth/token`, `{prefix}/oauth/revoke`) for interactive MCP clients (OpenAI Codex, Claude Code, Gemini CLI, Cursor). When a client connects to `{prefix}/mcp`, it opens `{prefix}/oauth/authorize` and creates a pending request (`PIKVM-XXXX-XXXX`) in `{root_origin}/extras/mcp/admin/`. The administrator selects the allowed hardware capability checkboxes and clicks **Approve** (or clicks **Approve & Connect Now** directly on `{prefix}/approve`), and the browser automatically redirects back to the client.
2. **Domain 2 - Static API Bearer Token (`api_token`, Fallback)**: Static `Authorization: Bearer pikvm_mcp_pat_<token>` credentials created in `{root_origin}/extras/mcp/admin/` under **Static Bearer Token Generator** for headless or CI clients that do not support interactive OAuth.
3. **Domain 3 - PiKVM Admin Login (`web_login`)**: PiKVM Web UI session / Basic Auth combined with local Unix socket `SO_PEERCRED` verification on `admin.sock`. Required to access `{root_origin}/extras/mcp/admin/`, approve or reject pending OAuth requests, modify the 12 hardware capability scopes, or revoke active sessions.

---

# Part 1 - MCP Server & OAuth Usage (For AI Assistants)

## Endpoint Authentication Matrix

| Endpoint | Access Level | Accepted Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET {prefix}/llms.txt` | Public read | None | Machine-readable MCP & OAuth architecture reference |
| `GET/HEAD {prefix}/.well-known/oauth-protected-resource` | Public read | None | RFC 9728 Protected Resource Metadata |
| `GET/HEAD {root_origin}/.well-known/oauth-authorization-server` | Public read | None | RFC 8414 Authorization Server Metadata (root & subpath) |
| `GET/HEAD {prefix}/.well-known/oauth-authorization-server` | Public read | None | RFC 8414 Authorization Server Metadata |
| `GET/HEAD {prefix}/.well-known/openid-configuration` | Public read | None | OpenID Connect Discovery Metadata |
| `POST {prefix}/oauth/register` | Public write | None | RFC 7591 Dynamic Client Registration |
| `GET/POST {prefix}/oauth/authorize` | Public interactive | User / Admin click-to-approve | OAuth 2.0 + PKCE (`S256`) authorization endpoint |
| `GET {prefix}/oauth/authorize/status/{{req_id}}` | Public read | `poll_token` | Live approval status polling for pending OAuth requests |
| `POST {prefix}/oauth/token` | Public write | PKCE `code_verifier` or `refresh_token` | OAuth 2.0 token exchange (`authorization_code` & `refresh_token`) |
| `POST {prefix}/oauth/revoke` | Public write | Token | RFC 7009 token revocation |
| `POST/GET/DELETE {prefix}/mcp`, `{prefix}/sse` | Auth required (`401` + RFC 9728 headers) | MCP OAuth (`mcp_oauth`) or API Bearer (`api_token`) | Official Model Context Protocol (Streamable HTTP & SSE) |
| `{root_origin}/extras/mcp/admin/*` | Admin auth required (`401`/`403`) | PiKVM Web Login (`web_login`) + `X-KVMD-MCP: 1` | Hardware Capability Matrix, OAuth approval, and live revocation |

## 1. TLS Certificate Trust (Local Tools)
PiKVM appliances use locally generated TLS certificates by default. If your MCP client requires a trusted CA bundle to connect over HTTPS, pull the server certificate chain directly from the TLS handshake using local `openssl` (or Python `ssl`):

```bash
openssl s_client -connect {tls_host_port} -showcerts </dev/null 2>/dev/null \\
  | awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' > /tmp/pikvm-server.crt

export SSL_CERT_FILE=/tmp/pikvm-server.crt
export CURL_CA_BUNDLE=/tmp/pikvm-server.crt
export REQUESTS_CA_BUNDLE=/tmp/pikvm-server.crt
export NODE_EXTRA_CA_CERTS=/tmp/pikvm-server.crt
```

## 2. Native MCP Server (`{prefix}/mcp`, `{prefix}/sse`)
Connect your MCP client directly to `{prefix}/mcp` (Streamable HTTP JSON-RPC 2.0 + Legacy SSE):

- **Authentication:**
  - **Interactive MCP OAuth (`mcp_oauth`, Recommended):** Add `{prefix}/mcp` to your MCP client and run its native OAuth login command (e.g., `codex mcp add pikvm --url {prefix}/mcp` followed by `SSL_CERT_FILE=/tmp/pikvm-server.crt codex mcp login pikvm`). Your client will auto-discover `{prefix}/.well-known/oauth-protected-resource` and `{root_origin}/.well-known/oauth-authorization-server/extras/mcp`, register via Dynamic Client Registration (`POST {prefix}/oauth/register`), and open `{prefix}/oauth/authorize`. Tell the human operator to click **Approve** on the pending connection request in `{root_origin}/extras/mcp/admin/` (or click **Approve & Connect Now** directly on `{prefix}/approve`). Do not manually call `/oauth/device` or custom grant types with `curl`; use your MCP client's built-in OAuth 2.0 + PKCE login flow.
  - **Static Bearer Token (`api_token`, Fallback):** If your MCP client uses static Bearer headers or environment variables, ask the operator to generate a token (`pikvm_mcp_pat_...`) in `{root_origin}/extras/mcp/admin/` and configure `Authorization: Bearer <token>`.
- **Dynamic Tool Discovery (`tools/list`):**
  Always use the official MCP protocol (`initialize` followed by `tools/list`) on `{prefix}/mcp` to discover the active tool schemas and input parameters permitted by your token's granted scopes. Do not hardcode raw HTTP requests against internal PiKVM sockets.

## 3. Canonical 12-Scope Capability Matrix
All 12 hardware capability scopes are checked by default in `{root_origin}/extras/mcp/admin/`. Unchecking a scope removes its tools from `tools/list` and blocks execution at the MCP gateway:

| Scope Slug | Title | Description | Implied Scopes |
| :--- | :--- | :--- | :--- |
{scope_table}

## 4. MCP Tool Catalog Summary (Discovered via `tools/list`)
- **Vision (`vision`)**: `pikvm_screenshot` (captures live JPEG frame, auto-waking the video streamer if idle), `pikvm_video_state`.
- **Screen OCR (`ocr`)**: `pikvm_ocr` (extracts recognized screen text via Tesseract OCR).
- **Mouse (`mouse`)**: `pikvm_mouse_move` (scales pixel `(x, y)` with `(width, height)` to USB HID `[-32768..32767]`, or sends relative `(delta_x, delta_y)`), `pikvm_mouse_click`, `pikvm_mouse_scroll`, `pikvm_mouse_drag`.
- **Keyboard (`keyboard`)**: `pikvm_keyboard_type`, `pikvm_keyboard_key`, `pikvm_keyboard_shortcut` (e.g. `["ControlLeft", "AltLeft", "F2"]`), `pikvm_hid_reset`.
- **Touch (`touch`)**: `pikvm_touch_tap`, `pikvm_touch_long_press`, `pikvm_touch_swipe` (synthesizes USB Absolute Pointer touch gestures with guaranteed button-up release).
- **ATX Power (`atx`)**: `pikvm_atx_state`, `pikvm_atx_power` (`on`, `off`, `off_hard`, `reset_hard`), `pikvm_atx_click` (`power`, `power_long`, `reset`).
- **Virtual Media RO (`msd_ro`)**: `pikvm_msd_state`, `pikvm_msd_select_ro` (enforces `rw=0`), `pikvm_msd_connect`.
- **Virtual Media RWD (`msd_rwd`)**: `pikvm_msd_select_rw`, `pikvm_msd_upload_url` (SSRF-hardened remote image fetch), `pikvm_msd_upload_base64`, `pikvm_msd_remove`, `pikvm_msd_reset`.
- **GPIO (`gpio`)**: `pikvm_gpio_state`, `pikvm_gpio_switch`, `pikvm_gpio_pulse`.
- **KVM Switch (`switch`)**: `pikvm_switch_state`, `pikvm_switch_select_port`, `pikvm_switch_atx`.
- **HID Config (`hid_config`)**: `pikvm_hid_set_params`.
- **System Health (`system`)**: `pikvm_system_info`.

## 5. Operational Invariants & Revocation
- **Virtual Media (MSD):** Disconnect active virtual media (`pikvm_msd_connect` with `connected: false`) before selecting a different image.
- **Scope Denial (`-32003`):** Indicates your token was issued without the required scope checkbox enabled. Ask the operator to enable that scope in `{root_origin}/extras/mcp/admin/` and re-authorize.
- **Instant Revocation (`HTTP 401`, `-32001`):** When an administrator clicks **Revoke** in `{root_origin}/extras/mcp/admin/`, active SSE streams terminate within 1 second, held HID keys/buttons are automatically released via `/hid/reset`, and subsequent calls return `401 Unauthorized`.
"""
