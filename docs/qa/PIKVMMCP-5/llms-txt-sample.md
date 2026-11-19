# PiKVM Model Context Protocol (MCP) Server

## System Overview
The PiKVM Model Context Protocol (MCP) daemon provides an interface for AI agents
to interact with physical computer hardware through PiKVM appliances. Supported
operations include real-time video streaming, screen OCR, mouse input, keyboard input,
touch emulation, ATX power switching, virtual media (MSD), GPIO control, and
HDMI video switching.

## Public Endpoints & Discovery
- MCP Protocol Endpoint: `https://pikvm.example.com:8443/extras/mcp/mcp`
- OAuth 2.1 Metadata: `https://pikvm.example.com:8443/extras/mcp/.well-known/oauth-authorization-server`
- Protected Resource Metadata: `https://pikvm.example.com:8443/extras/mcp/.well-known/oauth-protected-resource`
- Client Registration (DCR): `https://pikvm.example.com:8443/extras/mcp/oauth/register`
- Authorization Endpoint: `https://pikvm.example.com:8443/extras/mcp/oauth/authorize`
- Token Endpoint: `https://pikvm.example.com:8443/extras/mcp/oauth/token`
- One-Time Code Approval UI: `https://pikvm.example.com:8443/extras/mcp/approve`
- Agent Device Request Endpoint: `https://pikvm.example.com:8443/extras/mcp/oauth/device`
- Token Revocation Endpoint: `https://pikvm.example.com:8443/extras/mcp/oauth/revoke`

## Transport Security (TLS)
PiKVM appliances typically use self-signed TLS certificates out of the box.
Agents connecting over HTTPS must trust the PiKVM root certificate
(downloadable at `https://<pikvm-host>/ca.crt`) or provide the CA certificate in
their HTTP client configuration.

## Authentication Methods

### Flow 1: OAuth 2.1 + PKCE S256 (Interactive Agent)
1. Register client via `POST https://pikvm.example.com:8443/extras/mcp/oauth/register` with `client_name` and
   loopback `redirect_uris`.
2. Direct user to `https://pikvm.example.com:8443/extras/mcp/oauth/authorize` with parameters
   `client_id=...&response_type=code&code_challenge=...&code_challenge_method=S256`.
3. The user enters their Crockford Base32 One-Time Approval Code (`XXXX-XXXX-XXXX`)
   at `https://pikvm.example.com:8443/extras/mcp/approve`.
4. Exchange issued authorization code for access token via `POST https://pikvm.example.com:8443/extras/mcp/oauth/token`
   with `code_verifier`.

### Flow 2: Headless Code Exchange & Device Flow
- **Direct 1-Step Exchange**: If the human operator hands an approval code directly
  to the agent, exchange it in one step:
  `POST https://pikvm.example.com:8443/extras/mcp/oauth/token` with
  `grant_type=urn:pikvm:params:oauth:grant-type:approval_code&code=XXXX-XXXX-XXXX`.
- **Device Request Flow**: Agent registers a pending login via
  `POST https://pikvm.example.com:8443/extras/mcp/oauth/device`, displays the verification URL to the human operator,
  and polls `POST https://pikvm.example.com:8443/extras/mcp/oauth/token` with
  `grant_type=urn:ietf:params:oauth:grant-type:device_code`.

### Flow 3: Static Bearer Token
Administrators can mint long-lived or non-expiring Personal Access Tokens
(`pikvm_mcp_pat_...`) in the Admin Console. Provide via HTTP header:
`Authorization: Bearer pikvm_mcp_pat_<token>`

## Canonical 12-Scope Capability Registry
All operations are strictly gated by capability scopes:

| Scope Slug | Title | Description | Implied Scopes |
| :--- | :--- | :--- | :--- |
| `vision` | Video Stream & Screenshots | Access live MJPEG/WebRTC video streams and capture frame buffer snapshots | None |
| `ocr` | Screen OCR | Extract text and bounding boxes from current screen video frames | None |
| `mouse` | Mouse Control | Send mouse movements, clicks, wheel scrolls, and absolute positioning | None |
| `keyboard` | Keyboard Input | Send single keystrokes, key combinations, and text typing sequences | None |
| `touch` | Touch Input | Emulate single and multi-touch gestures and coordinate events | None |
| `atx` | Power & Reset (ATX) | Control ATX power button, reset button, and read hardware power state | None |
| `msd_ro` | Virtual Media (Read-Only) | Mount and view status of read-only virtual CD-ROM/flash drives | None |
| `msd_rwd` | Virtual Media (Read-Write / Download) | Mount read-write virtual flash drives and download disk images from URLs | msd_ro |
| `gpio` | GPIO Channels | Inspect and trigger configured GPIO pins and relays | None |
| `switch` | HDMI / USB Switches | Select active HDMI video inputs and USB matrix routes | None |
| `hid_config` | HID Configuration | Read and modify keyboard/mouse HID emulation settings and layouts | None |
| `system` | PiKVM System Health | Inspect system health, temperature, uptime, and daemon status | None |

## Hardware Operational Invariants
- **Coordinate Scaling**: Mouse and touch coordinates must be scaled from screen
  pixel dimensions `[0..width-1, 0..height-1]` to the hardware HID range
  `[-32768, 32767]`.
- **Keyboard & BIOS Navigation**: Keyboard input uses standard USB HID keycodes.
  Always release modifier keys cleanly. When navigating BIOS/UEFI menus, insert small
  delays (50-100ms) between keystrokes to ensure host processing.
- **Virtual Media (MSD)**: Always disconnect existing virtual media images before
  mounting a new image or changing drive parameters.
- **Error & Revocation Handling**: HTTP `401 Unauthorized` indicates missing,
  expired, or revoked tokens (tracked with 24-hour revocation tombstones).
  `ScopeDeniedError` indicates the token lacks permission for the requested tool;
  prompt the user or request wider scopes.
