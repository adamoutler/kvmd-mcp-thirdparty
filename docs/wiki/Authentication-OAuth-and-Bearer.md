# Authentication: OAuth 2.1 and Static Bearer Tokens

The `kvmd-mcp-thirdparty` daemon implements two authentication mechanisms:
1. **Bidirectional OAuth 2.1 with One-Time Code Approval (Recommended)**
2. **Static Bearer Token Fallback (Not Recommended, for Legacy Clients)**

---

## Method 1: Bidirectional OAuth 2.1 (Recommended)

Bidirectional OAuth 2.1 allows AI agents to onboard dynamically without requiring operators to manually copy long-lived cryptographic secrets into agent configuration files.

```mermaid
sequenceDiagram
    autonumber
    participant Agent as "AI Agent"
    participant Discovery as "RFC 8414 Discovery"
    participant Admin as "PiKVM Operator"
    participant AdminUI as "Admin Console (/admin/)"
    participant ApproveUI as "Approve UI (/approve)"
    participant McpServer as "kvmd-mcp Daemon"

    Agent->>Discovery: GET /.well-known/oauth-authorization-server
    Discovery-->>Agent: Metadata (token_endpoint, grant_types)
    Agent->>McpServer: POST /oauth/register (Dynamic Client Registration)
    McpServer-->>Agent: client_id

    Admin->>AdminUI: Select Capability Scopes
    Admin->>AdminUI: Click "Generate Approval Code"
    AdminUI->>McpServer: POST /admin/api/approval-code
    McpServer-->>AdminUI: 12-char code (e.g. 9S5P-KTBB-G7SG)
    AdminUI-->>Admin: Display One-Time Code (300s TTL)

    alt Path A: Browser Authorization
        Admin->>ApproveUI: Navigate to /extras/mcp/approve
        Admin->>ApproveUI: Enter Code & Click "Authorize"
        ApproveUI->>McpServer: POST /oauth/approve
        McpServer-->>Agent: Authorization Code via redirect_uri
        Agent->>McpServer: POST /oauth/token (code + PKCE verifier)
    else Path B: Headless Chat Exchange
        Admin-->>Agent: Paste Code into Agent Chat Window
        Agent->>McpServer: POST /oauth/token (grant_type: approval_code)
    end

    McpServer-->>Agent: Access Token (pikvm_mcp_oat_...)
```

### Step 1: Interactive Click-to-Approve (Dash-Style PKCE Flow)
When an MCP client (such as OpenAI Codex, Gemini CLI, Claude Code, or Cursor) initiates an OAuth 2.0 + PKCE connection to `https://<pikvm>/extras/mcp/mcp`:
1. The client automatically discovers `/.well-known/oauth-protected-resource` and `/.well-known/oauth-authorization-server`, registers via `/oauth/register`, and opens `https://<pikvm>/extras/mcp/oauth/authorize` in the browser.
2. The request appears immediately in the Admin Console (`https://<pikvm>/extras/mcp/admin/`) under **Pending Agent Access Requests** with a request code (`PIKVM-XXXX-XXXX`).
3. The administrator selects the desired hardware capability checkboxes and clicks **Approve** (or clicks **Approve & Connect Now** directly on the `/extras/mcp/approve` page if already logged into PiKVM).
4. The `/extras/mcp/approve` page automatically detects approval via live 1.5-second polling (`/oauth/authorize/status/{req_id}`) and redirects back to the client's callback URL (plus displays a copyable Callback URL box for `--no-browser` CLI sessions).

### Step 2: One-Time Approval Code (Alternative / Headless Flow)
1. Open the PiKVM MCP Admin Console at `https://<pikvm>/extras/mcp/admin/`.
2. Select the specific capability scopes required by the agent (e.g. `vision`, `mouse`, `keyboard`, `atx`).
3. Click **Generate OAuth Code**.
4. The system produces a 12-character Crockford base32 code formatted as XXXX-XXXX-XXXX (e.g. 9S5P-KTBB-G7SG) with a 300-second expiration:

![One-Time Approval Code](images/wiki-oauth-code.png)

### Step 3: Code Authorization

#### Path A: Browser Authorization Flow
If using a one-time approval code at the approval portal:
1. Navigate to `https://<pikvm>/extras/mcp/approve`.
2. Enter or paste the 12-character code.
3. Review the requested client name and granted scopes.
4. Click **Authorize**. The browser redirects back to the agent with the authorization code.

![User Approval UI](images/wiki-approve-page.png)

#### Path B: Headless Token Exchange Flow
If the agent is running in a headless environment without browser redirect access:
1. Provide the 12-character code directly to the agent.
2. The agent exchanges the code at `/extras/mcp/oauth/token` using grant type `urn:pikvm:params:oauth:grant-type:approval_code` to receive a scoped `pikvm_mcp_oat_...` access token.

---

## Method 2: Static Bearer Token Fallback (Not Recommended)

Static bearer tokens are long-lived shared secrets intended only for desktop AI clients that do not yet support OAuth 2.1 code exchange or dynamic client registration.

### Security Warning
Static tokens present security risks:
- They do not expire automatically unless a TTL is set.
- If committed to source control or exposed in logs, they grant ongoing physical hardware access until manually revoked.

### Minting a Static Bearer Token
1. In the Admin Console, scroll down to the **Static Bearer Token Fallback** section.
2. Click **Show Generator** to expand the drawer.
3. Review the warning notification.
4. Select the desired scopes and enter a descriptive client label (e.g. "Workstation Desktop Client").
5. Click **Generate Static Bearer Token**.
6. The token is revealed in a modal dialog:

![Static Bearer Warning and Reveal Modal](images/wiki-bearer-modal.png)

7. **Copy the token immediately**. The server hashes the token using SHA-256 before storage and cannot display the cleartext secret again.

### Client Configuration (`mcpServers`)
Configure the token in your client configuration file (e.g. `claude_desktop_config.json` or Cursor settings):

```json
{
  "mcpServers": {
    "pikvm": {
      "url": "https://pikvm.local/extras/mcp/mcp",
      "headers": {
        "Authorization": "Bearer pikvm_mcp_pat_7g8h9i0j..."
      }
    }
  }
}
```

---

## Real-Time Revocation & Stream Teardown

Administrators retain unconditional authority to terminate access immediately:

1. In the Admin Console, locate the client in the **Active Connected Clients** table.
2. Click the red **Revoke** button next to the client record.
3. The server performs the following actions within 1.0 second:
   - Deletes the token record from active storage.
   - Publishes a `TOKEN_REVOKED` event to the `AuditBus`.
   - Closes any active Streamable HTTP or Legacy SSE streams associated with the token.
   - Executes `reset_hid_failsafe()` to release any held keyboard keys or mouse buttons.
   - Subsequent requests with the revoked token receive HTTP 401 with JSON-RPC error code `-32001` indicating revocation timestamp.
