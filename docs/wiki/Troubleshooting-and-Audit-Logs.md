# Troubleshooting and Audit Logs

This guide covers diagnostic procedures, real-time telemetry inspection, and audit log analysis for operators managing `kvmd-mcp-thirdparty`.

![Active Clients and Failure Audit Log](images/wiki-live-clients-and-audit.png)

---

## Real-Time Administrative Telemetry

The PiKVM MCP Admin Console (`https://<pikvm>/extras/mcp/admin/`) establishes a secure WebSocket connection over the admin socket (`/extras/mcp/admin/api/ws/status`) to receive live telemetry updates without polling:

### Monitored Client Metrics
- **Client Label**: Descriptive name of the connected agent.
- **Token Type**: OAuth 2.1 (`pikvm_mcp_oat_...`) vs Static Bearer (`pikvm_mcp_bat_...`).
- **Granted Scopes**: Active capability scopes assigned to the client.
- **Last Seen**: ISO 8601 timestamp of the most recent tool execution or HTTP request.
- **Call Count**: Total number of successfully dispatched MCP tool calls.
- **Denied Count**: Total number of rejected tool calls due to scope denial.
- **Action**: Red **Revoke** button for instant token termination and stream teardown.

---

## Ring-Buffered Audit Log (`AuditBus`)

The daemon maintains an in-memory, ring-buffered audit log (`maxlen=200`) tracking security and operational events. Events are broadcast in real time to connected admin consoles.

### Audit Event Categories

| Category | Severity | Description |
| :--- | :--- | :--- |
| `AUTH_SUCCESS` | `INFO` | Successful Bearer token issuance or code exchange |
| `AUTH_FAILURE` | `WARNING` | Missing, malformed, or invalid Bearer token presented |
| `TOKEN_REVOKED` | `WARNING` | Client token revoked by administrator |
| `SCOPE_DENIED` | `WARNING` | Agent attempted to call a tool outside its granted scopes |
| `TOOL_CALL` | `INFO` | Successful dispatch of an MCP tool |
| `KVMD_ERROR` | `ERROR` | Upstream PiKVM hardware socket communication error |
| `SECURITY_BLOCK` | `ERROR` | SSRF attempt or forbidden URL blocked |
| `HID_FAILSAFE_RESET` | `INFO` | Hardware stuck-key reset signal sent to upstream HID |

### Filtering Logs in the Admin Console
Operators can filter audit log entries using the filter dropdown:
- **All Events**: Complete chronological audit stream.
- **Auth Rejections**: Only `AUTH_FAILURE` and unauthorized attempts.
- **Scope Denials**: Gaps where an agent requested tools not permitted by its token.
- **KVMD Errors**: Upstream daemon communication or streamer hardware failures.

---

## Host Operating System Diagnostics

When troubleshooting from the PiKVM Linux console or SSH session:

### 1. Check Service Status

```bash
systemctl status kvmd-mcp
```
Verify the service is `active (running)` and inspect the process PID.

### 2. View Service Journal Logs

```bash
# View last 100 log lines with full detail
journalctl -u kvmd-mcp -n 100 --no-pager

# Follow logs in real time
journalctl -u kvmd-mcp -f
```

### 3. Check Unix Domain Sockets

Verify both sockets are bound with permissions `srw-rw----` and group `kvmd-nginx`:

```bash
ls -la /run/kvmd-mcp/
```
Expected output:
```
srw-rw---- 1 kvmd-mcp kvmd-nginx 0 Nov 19 14:00 admin.sock
srw-rw---- 1 kvmd-mcp kvmd-nginx 0 Nov 19 14:00 mcp.sock
```

### 4. Verify Upstream Hardware Socket
Verify the native PiKVM hardware socket exists and is responsive:

```bash
ls -la /run/kvmd/kvmd.sock
```

Test socket connectivity as the `kvmd-mcp` user:
```bash
sudo -u kvmd-mcp curl -s --unix-socket /run/kvmd/kvmd.sock http://localhost/info
```
A valid JSON response confirming platform and streamer state indicates healthy upstream communication.

---

## Common Issues & Resolutions

### 1. "Agent receives HTTP 403 Forbidden on /mcp"
- **Cause**: The agent sent an `Origin` header that does not match the PiKVM host or loopback address (DNS rebinding defense).
- **Resolution**: Ensure the client connects directly to the PiKVM hostname or IP, or configure the client not to emit cross-origin `Origin` headers for non-browser automation.

### 2. "Tool call returns -32003 Scope Denied"
- **Cause**: The agent attempted to use a tool (e.g. `pikvm_atx_power`) that requires a capability scope (`atx`) not checked when the token was generated.
- **Resolution**: Check the "Power & Reset (ATX)" box in the Admin Console and generate a new approval code.

### 3. "Port 8443 does not respond"
- **Cause**: Nginx configuration snippet has not been generated or Nginx was not reloaded.
- **Resolution**: Run `sudo kvmd-mcp-mkconf --output /run/kvmd-mcp/mcp-server.http.conf --port 8443` and `systemctl reload kvmd-nginx`.
