"""Dynamic agent manual and system capability guide (llms.txt)."""

from __future__ import annotations

from kvmd_mcp.scopes import ALL_SCOPES, SCOPE_CATALOG


def generate_llms_txt(origin: str, base_path: str = "") -> str:
    """Generate dynamic llms.txt documentation customized to public origin and base path."""
    prefix = f"{origin.rstrip('/')}{base_path.rstrip('/')}"

    scope_rows: list[str] = []
    for slug in ALL_SCOPES:
        spec = SCOPE_CATALOG[slug]
        implies_str = ", ".join(spec.implies) if spec.implies else "None"
        scope_rows.append(
            f"| `{slug}` | {spec.title} | {spec.description} | {implies_str} |"
        )
    scope_table = "\n".join(scope_rows)

    return f"""# PiKVM Model Context Protocol (MCP) Server

## System Overview
The PiKVM Model Context Protocol (MCP) daemon provides an interface for AI agents
to interact with physical computer hardware through PiKVM appliances. Supported
operations include real-time video streaming, screen OCR, mouse input, keyboard input,
touch emulation, ATX power switching, virtual media (MSD), GPIO control, and
HDMI video switching.

## Public Endpoints & Discovery
- MCP Protocol Endpoint: `{prefix}/mcp`
- OAuth 2.1 Metadata: `{prefix}/.well-known/oauth-authorization-server`
- Protected Resource Metadata: `{prefix}/.well-known/oauth-protected-resource`
- Client Registration (DCR): `{prefix}/oauth/register`
- Authorization Endpoint: `{prefix}/oauth/authorize`
- Token Endpoint: `{prefix}/oauth/token`
- One-Time Code Approval UI: `{prefix}/approve`
- Agent Device Request Endpoint: `{prefix}/oauth/device`
- Token Revocation Endpoint: `{prefix}/oauth/revoke`

## Transport Security (TLS)
PiKVM appliances typically use self-signed TLS certificates out of the box.
Agents connecting over HTTPS must trust the PiKVM root certificate
(downloadable at `https://<pikvm-host>/ca.crt`) or provide the CA certificate in
their HTTP client configuration.

## Authentication Methods

### Flow 1: OAuth 2.1 + PKCE S256 (Interactive Agent)
1. Register client via `POST {prefix}/oauth/register` with `client_name` and
   loopback `redirect_uris`.
2. Direct user to `{prefix}/oauth/authorize` with parameters
   `client_id=...&response_type=code&code_challenge=...&code_challenge_method=S256`.
3. The user enters their Crockford Base32 One-Time Approval Code (`XXXX-XXXX-XXXX`)
   at `{prefix}/approve`.
4. Exchange issued authorization code for access token via `POST {prefix}/oauth/token`
   with `code_verifier`.

### Flow 2: Headless Code Exchange & Device Flow
- **Direct 1-Step Exchange**: If the human operator hands an approval code directly
  to the agent, exchange it in one step:
  `POST {prefix}/oauth/token` with
  `grant_type=urn:pikvm:params:oauth:grant-type:approval_code&code=XXXX-XXXX-XXXX`.
- **Device Request Flow**: Agent registers a pending login via
  `POST {prefix}/oauth/device`, displays the verification URL to the human operator,
  and polls `POST {prefix}/oauth/token` with
  `grant_type=urn:ietf:params:oauth:grant-type:device_code`.

### Flow 3: Static Bearer Token
Administrators can mint long-lived or non-expiring Personal Access Tokens
(`pikvm_mcp_pat_...`) in the Admin Console. Provide via HTTP header:
`Authorization: Bearer pikvm_mcp_pat_<token>`

## Canonical 12-Scope Capability Registry
All operations are strictly gated by capability scopes:

| Scope Slug | Title | Description | Implied Scopes |
| :--- | :--- | :--- | :--- |
{scope_table}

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
"""
