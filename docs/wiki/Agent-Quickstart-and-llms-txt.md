# Agent Quickstart and llms.txt Guide

This guide describes how AI agents discover, authenticate with, and invoke tools on PiKVM appliances using `llms.txt` and Model Context Protocol endpoints.

---

## The Agent Guide (`llms.txt`)

Every PiKVM running `kvmd-mcp-thirdparty` serves a dynamic system document at:
- **Default Path**: `https://<pikvm>/extras/mcp/llms.txt`
- **Dedicated Port 8443 Path**: `https://<pikvm>:8443/llms.txt`

The document adheres to the standard `llms.txt` specification, providing agents with complete operational instructions, endpoint URLs, available tools, scope lists, and error protocols.

### Pulling the Server TLS Certificate with Local Tools

PiKVM appliances use locally generated TLS certificates. Agents and developer workstations can pull the server certificate chain directly from the TLS handshake using `openssl` (or Python's `ssl` standard library) and configure local HTTP/MCP runtimes to trust it:

```bash
# Pull the server certificate chain via openssl s_client:
openssl s_client -connect <pikvm-host>:443 -showcerts </dev/null 2>/dev/null \
  | awk '/-----BEGIN CERTIFICATE-----/,/-----END CERTIFICATE-----/' > /tmp/pikvm-server.crt

# Fallback using Python stdlib ssl module:
python3 -c "import ssl; open('/tmp/pikvm-server.crt','w').write(ssl.get_server_certificate(('<pikvm-host>', 443)))"

# Export CA trust environment variables for curl, Python, and Node.js MCP clients:
export CURL_CA_BUNDLE=/tmp/pikvm-server.crt
export SSL_CERT_FILE=/tmp/pikvm-server.crt
export REQUESTS_CA_BUNDLE=/tmp/pikvm-server.crt
export NODE_EXTRA_CA_CERTS=/tmp/pikvm-server.crt
```

### Agent Onboarding Workflow

```mermaid
flowchart TD
    Start["Agent connects to PiKVM"] --> ReadDocs["Read https://<pikvm>/extras/mcp/llms.txt"]
    ReadDocs --> CheckAuth{"Access Token Present?"}

    CheckAuth -- Yes --> CallTool["Invoke Tool (POST /mcp)"]
    CheckAuth -- No --> Register["Read OAuth Discovery & Register"]

    Register --> RequestCode["Prompt User for One-Time Code"]
    RequestCode --> Exchange["POST /oauth/token (Exchange Code)"]
    Exchange --> CallTool

    CallTool --> Result{"Response Status"}
    Result -- 200 OK --> Success["Parse Tool Output"]
    Result -- 401 (-32001) --> ReAuth["Token Revoked: Request New Code"]
    Result -- 200 (-32003) --> ScopeDenied["Scope Denied: Prompt User to Grant Scope"]
```

---

## Client Integration Examples

### 1. Claude Desktop (`claude_desktop_config.json`)
Add the PiKVM server to your Claude Desktop configuration file (`~/.config/Claude/claude_desktop_config.json` on Linux or `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "pikvm": {
      "url": "https://pikvm.local/extras/mcp/mcp",
      "headers": {
        "Authorization": "Bearer pikvm_mcp_pat_your_static_token_here"
      }
    }
  }
}
```

### 2. Cursor IDE / Antigravity
In your IDE settings or MCP configuration file:
- **Server Name**: `pikvm`
- **Transport Type**: `HTTP` or `SSE`
- **Server URL**: `https://pikvm.local/extras/mcp/mcp`
- **Headers**:
  - `Authorization`: `Bearer pikvm_mcp_oat_your_token_here`

### 3. Custom Python Client (Streamable HTTP)

```python
import httpx
import json

BASE_URL = "https://pikvm.local/extras/mcp/mcp"
TOKEN = "pikvm_mcp_oat_your_token_here"

headers = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

# 1. Initialize MCP Session
init_payload = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "Python Automation Client", "version": "1.0"},
    },
}

with httpx.Client(verify=True) as client:
    resp = client.post(BASE_URL, json=init_payload, headers=headers)
    session_id = resp.headers.get("Mcp-Session-Id")
    if session_id:
        headers["Mcp-Session-Id"] = session_id

    # 2. Capture Screenshot
    tool_payload = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {
            "name": "pikvm_screenshot",
            "arguments": {"format": "jpeg"},
        },
    }
    tool_resp = client.post(BASE_URL, json=tool_payload, headers=headers)
    print("Screenshot Result:", tool_resp.json())
```

---

## Error Handling Protocols for AI Agents

The daemon maps security violations to standardized JSON-RPC 2.0 error responses. Automated agents must inspect these error codes and follow these protocols:

### 1. Token Missing or Revoked (`HTTP 401`, Code `-32001`)

When a token is absent, malformed, expired, or revoked by an administrator, the server responds with:
- **HTTP Status**: `401 Unauthorized`
- **Header**: `WWW-Authenticate: Bearer realm="kvmd-mcp", error="invalid_token", error_description="Token revoked at <timestamp>", resource_metadata="..."`
- **JSON-RPC Body**:
  ```json
  {
    "jsonrpc": "2.0",
    "id": 1,
    "error": {
      "code": -32001,
      "message": "Access token was revoked by the PiKVM administrator at 2026-11-19T14:45:10Z. Ask the user to issue a new approval code."
    }
  }
  ```

**Agent Protocol**:
Do not retry the failed request in a loop. Halt execution, notify the user that access was revoked, and request a fresh one-time approval code from `/extras/mcp/admin/`.

### 2. Scope Denied (`HTTP 200`, Code `-32003`)

When an agent invokes a tool that requires a capability scope not granted to its access token, the server denies the call:
- **HTTP Status**: `200 OK`
- **JSON-RPC Body**:
  ```json
  {
    "jsonrpc": "2.0",
    "id": 2,
    "error": {
      "code": -32003,
      "message": "Scope 'atx' denied for tool 'pikvm_atx_power'. Granted scopes: ['vision', 'mouse', 'keyboard']",
      "data": {
        "required_scope": "atx",
        "granted_scopes": ["vision", "mouse", "keyboard"]
      }
    }
  }
  ```

**Agent Protocol**:
Inform the operator: "The requested operation requires the 'atx' (Power & Reset) scope. Please enable the 'Power & Reset (ATX)' checkbox in the PiKVM Admin Console and reissue the approval code."
