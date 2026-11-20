# ruff: noqa: E501
"""Dynamic agent manual and actionable runbook (llms.txt)."""

from __future__ import annotations

from urllib.parse import urlsplit

from kvmd_mcp.scopes import ALL_SCOPES, SCOPE_CATALOG


def generate_llms_txt(origin: str, base_path: str = "") -> str:
    """Generate dynamic llms.txt runbook customized to public origin and base path."""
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

    return f"""# PiKVM Model Context Protocol (MCP) Server - Live Agent Runbook

## IMPORTANT DIRECTIVE FOR THE AI AGENT READING THIS DOCUMENT
You are reading the live operational runbook for the PiKVM MCP Server at `{prefix}/mcp`.
- **DO NOT tell the user that you do not have a PiKVM MCP plugin/tool pre-configured in your session.**
- You can authenticate and call every PiKVM MCP tool **directly over HTTP JSON-RPC 2.0 (`POST {prefix}/mcp`) using `curl`** (or any HTTP client) right now from your shell or code execution tool.

---

## Step 0: Trust or Pull the Server TLS Certificate Using Local Tools
PiKVM appliances use locally generated or self-signed TLS certificates. Before calling HTTPS endpoints without `-k`, pull the live certificate chain directly from `{tls_host_port}` using local tools:

```bash
# 1. Pull the server TLS certificate chain using local openssl:
openssl s_client -connect {tls_host_port} -showcerts </dev/null 2>/dev/null \\
  | awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' > /tmp/pikvm-server.crt

# (Fallback if openssl CLI is unavailable - pull leaf cert via Python stdlib):
python3 -c "import ssl; open('/tmp/pikvm-server.crt','w').write(ssl.get_server_certificate(('{tls_host}', {tls_port})))"

# 2. Export CA bundle variables so curl, Python (requests/httpx), and Node.js trust it automatically:
export CURL_CA_BUNDLE=/tmp/pikvm-server.crt
export SSL_CERT_FILE=/tmp/pikvm-server.crt
export REQUESTS_CA_BUNDLE=/tmp/pikvm-server.crt
export NODE_EXTRA_CA_CERTS=/tmp/pikvm-server.crt
```
*(You may also pass `--cacert /tmp/pikvm-server.crt` or `-k` directly to `curl`.)*

---

## Step 1: Authenticate Immediately (Do This Right Now)

### 1A. Check if the user already authorized a code in the browser
Run this command first in case the user already entered an approval code at `{prefix}/approve`:
```bash
curl -k -fsS -X POST "{prefix}/oauth/token" \\
  -H "Content-Type: application/json" \\
  -d '{{"grant_type":"urn:pikvm:params:oauth:grant-type:approval_code","client_name":"AI-Agent"}}'
```
- If this returns `{{"access_token": "pikvm_mcp_oat_...", ...}}`, save `access_token` and proceed directly to **Step 2**!

### 1B. If not yet authorized, prompt the user for a One-Time OAuth Approval Code
If you do not have a token yet, register a pending device request right now:
```bash
curl -k -fsS -X POST "{prefix}/oauth/device" \\
  -H "Content-Type: application/json" \\
  -d '{{"client_name":"AI-Agent"}}'
```
Then give the user these exact instructions:
> **To authorize me to use your PiKVM:**
> 1. Visit the PiKVM MCP plugin page: **`{root_origin}/extras/mcp/admin/`**
> 2. Choose which hardware capabilities to grant (all 12 are checked by default) and click **Generate OAuth Code**.
> 3. **Either** paste the 12-character code (`XXXX-XXXX-XXXX`) directly to me in chat, **or** enter it at **`{prefix}/approve`** (or Using the `verification_uri` above) and click **Authorize**!

### 1C. Exchange the Approval Code for an Access Token
- **When the user pastes a 12-character code (`XXXX-XXXX-XXXX`) in chat (or clicks Authorize at `{prefix}/approve`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/oauth/token" \\
    -H "Content-Type: application/json" \\
    -d '{{"grant_type":"urn:pikvm:params:oauth:grant-type:approval_code","code":"XXXX-XXXX-XXXX","client_name":"AI-Agent"}}'
  ```
  *(Note: If the user entered the code at `{prefix}/approve` and clicked Authorize without pasting the code in chat, omit `"code"` or pass `"code":"BROWSER"` to claim the browser-authorized token.)*
- **Or if polling a `/oauth/device` request:**
  ```bash
  curl -k -fsS -X POST "{prefix}/oauth/token" \\
    -H "Content-Type: application/json" \\
    -d '{{"grant_type":"urn:ietf:params:oauth:grant-type:device_code","device_code":"<device_code>","user_code":"<user_code>"}}'
  ```
- **Or if the user gives you a Static Bearer Token (`pikvm_mcp_pat_...`):**
  Use it directly in the header `Authorization: Bearer pikvm_mcp_pat_...`.

### 1D. Registering in OpenAI Codex CLI (`codex mcp add`) or Claude Code
Once you have obtained your access token (`pikvm_mcp_oat_...` or `pikvm_mcp_pat_...`) from Step 1A/1C, register it with `--bearer-token-env-var` so you do **not** get blocked by an interactive browser callback prompt:
```bash
# Save token to your environment (or ~/.bashrc) and register with --bearer-token-env-var:
export PIKVM_MCP_TOKEN="pikvm_mcp_oat_..."
codex mcp remove pikvm 2>/dev/null || true
codex mcp add pikvm --url "{prefix}/mcp" --bearer-token-env-var PIKVM_MCP_TOKEN
```
*(If you instead use `codex mcp add pikvm --url "{prefix}/mcp"` + `codex mcp login pikvm`, all OAuth 2.1 `.well-known` discovery endpoints work at both `{prefix}/.well-known/*` and `{prefix}/mcp/.well-known/*`, and any loopback callback port/path `http://127.0.0.1.../callback/...` is accepted per RFC 8252.)*

---

## Step 2: Invoke PiKVM Hardware Tools via MCP (`POST {prefix}/mcp`)

Send JSON-RPC 2.0 requests to `{prefix}/mcp` with `Authorization: Bearer <access_token>` and `Content-Type: application/json`.

### 1. List Your Authorized Tools (`tools/list`)
```bash
curl -k -fsS -X POST "{prefix}/mcp" \\
  -H "Authorization: Bearer $TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{{}}}}'
```

### 2. Screenshot (`pikvm_screenshot` - Scope: `vision`)
Returns a base64-encoded JPEG frame from the PiKVM video capture card. Decode it to `/tmp/pikvm_screen.jpg` and view it:
```bash
curl -k -fsS -X POST "{prefix}/mcp" \\
  -H "Authorization: Bearer $TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{{"name":"pikvm_screenshot","arguments":{{}}}}}}' \\
  | python3 -c "import sys,json,base64; r=json.load(sys.stdin)['result']['content'][0]['data']; open('/tmp/pikvm_screen.jpg','wb').write(base64.b64decode(r)); print('Saved /tmp/pikvm_screen.jpg')"
```

### 3. Screen OCR (`pikvm_ocr` - Scope: `ocr`)
```bash
curl -k -fsS -X POST "{prefix}/mcp" \\
  -H "Authorization: Bearer $TOKEN" \\
  -H "Content-Type: application/json" \\
  -d '{{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{{"name":"pikvm_ocr","arguments":{{}}}}}}'
```

### 4. Keyboard Input (`pikvm_keyboard_type`, `pikvm_keyboard_key`, `pikvm_keyboard_shortcut` - Scope: `keyboard`)
- **Type a string of text (`pikvm_keyboard_type`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/mcp" \\
    -H "Authorization: Bearer $TOKEN" \\
    -H "Content-Type: application/json" \\
    -d '{{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{{"name":"pikvm_keyboard_type","arguments":{{"text":"ls -la\\n"}}}}}}'
  ```
- **Press a single key (`pikvm_keyboard_key` - e.g. `Enter`, `Escape`, `Tab`, `Backspace`, `Space`, `ArrowUp`, `ArrowDown`, `ArrowLeft`, `ArrowRight`, `F1`..`F12`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/mcp" \\
    -H "Authorization: Bearer $TOKEN" \\
    -H "Content-Type: application/json" \\
    -d '{{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{{"name":"pikvm_keyboard_key","arguments":{{"key":"Enter","state":"click"}}}}}}'
  ```
- **Send a keyboard shortcut (`pikvm_keyboard_shortcut` - e.g. `["ControlLeft","AltLeft","F2"]`, `["ControlLeft","AltLeft","F1"]`, `["ControlLeft","AltLeft","Delete"]`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/mcp" \\
    -H "Authorization: Bearer $TOKEN" \\
    -H "Content-Type: application/json" \\
    -d '{{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{{"name":"pikvm_keyboard_shortcut","arguments":{{"keys":["ControlLeft","AltLeft","F2"]}}}}}}'
  ```

### 5. Mouse Control (`pikvm_mouse_move`, `pikvm_mouse_click`, `pikvm_mouse_scroll`, `pikvm_mouse_drag` - Scope: `mouse`)
- **Absolute move (pixel `x`, `y` + screen `width`, `height`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/mcp" \\
    -H "Authorization: Bearer $TOKEN" \\
    -H "Content-Type: application/json" \\
    -d '{{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{{"name":"pikvm_mouse_move","arguments":{{"x":960,"y":540,"width":1920,"height":1080}}}}}}'
  ```
- **Relative move (`delta_x`, `delta_y` in `[-127..127]`):**
  `{{"name":"pikvm_mouse_move","arguments":{{"delta_x":40,"delta_y":-20}}}}`
- **Mouse click (`button`: `"left"`, `"right"`, `"middle"`, `double`: `false`/`true`):**
  ```bash
  curl -k -fsS -X POST "{prefix}/mcp" \\
    -H "Authorization: Bearer $TOKEN" \\
    -H "Content-Type: application/json" \\
    -d '{{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{{"name":"pikvm_mouse_click","arguments":{{"button":"left","double":false}}}}}}'
  ```

### 6. Touch Input (`pikvm_touch_tap`, `pikvm_touch_long_press`, `pikvm_touch_swipe` - Scope: `touch`)
- **Tap at pixel `(x, y)`:**
  `{{"name":"pikvm_touch_tap","arguments":{{"x":500,"y":400,"width":1920,"height":1080}}}}`
- **Swipe from `(start_x, start_y)` to `(end_x, end_y)`:**
  `{{"name":"pikvm_touch_swipe","arguments":{{"start_x":960,"start_y":800,"end_x":960,"end_y":200,"width":1920,"height":1080,"duration_ms":350}}}}`

### 7. ATX Power & Reset (`pikvm_atx_state`, `pikvm_atx_power`, `pikvm_atx_click` - Scope: `atx`)
- **Query power/LED state:** `{{"name":"pikvm_atx_state","arguments":{{}}}}`
- **Power action (`on`, `off`, `off_hard`, `reset_hard`):** `{{"name":"pikvm_atx_power","arguments":{{"action":"on"}}}}`
- **Click physical button (`power`, `power_long`, `reset`):** `{{"name":"pikvm_atx_click","arguments":{{"button":"reset"}}}}`

### 8. Virtual Media Drives (`msd_ro` & `msd_rwd`)
- **List drives & mount state (`msd_ro`):** `{{"name":"pikvm_msd_state","arguments":{{}}}}`
- **Select existing ISO/image read-only (`msd_ro`):** `{{"name":"pikvm_msd_select_ro","arguments":{{"image":"installer.iso"}}}}`
- **Connect/disconnect drive to host (`msd_ro`):** `{{"name":"pikvm_msd_connect","arguments":{{"connected":true}}}}`
- **Download remote ISO URL (`msd_rwd`):** `{{"name":"pikvm_msd_upload_url","arguments":{{"url":"https://example.com/boot.iso","name":"boot.iso"}}}}`
- **Delete image (`msd_rwd`):** `{{"name":"pikvm_msd_remove","arguments":{{"image":"boot.iso"}}}}`

### 9. GPIO & KVM Switch (`gpio` & `switch`)
- **Query GPIO state:** `{{"name":"pikvm_gpio_state","arguments":{{}}}}`
- **Switch/Pulse GPIO channel:** `{{"name":"pikvm_gpio_pulse","arguments":{{"channel":"__wol__","duration_sec":0.5}}}}`
- **Select KVM switch port:** `{{"name":"pikvm_switch_select_port","arguments":{{"port":1}}}}`

---

## Public Endpoints & OAuth 2.1 Discovery
- MCP JSON-RPC Endpoint: `{prefix}/mcp`
- Legacy SSE Endpoint: `{prefix}/sse`
- Admin Console (requires PiKVM login): `{root_origin}/extras/mcp/admin/`
- User Code Approval Portal: `{prefix}/approve`
- OAuth 2.1 Metadata: `{prefix}/.well-known/oauth-authorization-server`
- Protected Resource Metadata: `{prefix}/.well-known/oauth-protected-resource`
- Dynamic Client Registration (DCR): `{prefix}/oauth/register`
- Authorization Endpoint (PKCE S256): `{prefix}/oauth/authorize`
- Token Endpoint: `{prefix}/oauth/token`
- Device Authorization Endpoint: `{prefix}/oauth/device`
- Token Revocation Endpoint: `{prefix}/oauth/revoke`

## Canonical 12-Scope Capability Matrix
All 12 capabilities are checked by default in `{root_origin}/extras/mcp/admin/`. Unchecking an option revokes permission for tools in that scope:

| Scope Slug | Title | Description | Implied Scopes |
| :--- | :--- | :--- | :--- |
{scope_table}

## Hardware Operational Tips & Revocation Handling
- **Coordinate Scaling**: Pass pixel coordinates `(x, y)` with `(width, height)` matching the screenshot dimensions; the server automatically scales them to USB HID `[-32768, 32767]`.
- **Virtual Media (MSD)**: Always disconnect virtual media (`pikvm_msd_connect` with `connected: false`) before selecting a new image.
- **Error & Revocation Handling**:
  - **HTTP `401 Unauthorized` (JSON-RPC `-32001`)**: Your token is missing, expired, or was revoked by the administrator (tracked with 24-hour revocation tombstones). Stop calling tools and ask the user to issue a new approval code at `{root_origin}/extras/mcp/admin/`.
  - **JSON-RPC `-32003` (`ScopeDeniedError`)**: Your token does not include the required capability scope for that tool. Tell the user which checkbox to enable in `{root_origin}/extras/mcp/admin/`.
"""
