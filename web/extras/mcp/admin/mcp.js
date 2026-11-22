"use strict";

// PiKVM MCP Admin Console Client Logic

let __status = {
  scopes_catalog: [],
  ocr_available: true,
  active_codes: [],
  pending_requests: [],
  tokens: [],
  audit_events: []
};

let __auditBuffer = [];
let __activeFilter = "all";
let __isLogPaused = false;
let __ws = null;
let __codeTimerInterval = null;
let __lastCreatedTokenId = null;

function escapeHtml(text) {
  if (text === null || text === undefined) return "";
  return String(text)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function getApiPrefix() {
  const path = window.location.pathname;
  if (path.includes("/extras/mcp/admin")) {
    return "/extras/mcp/admin/api";
  }
  if (path.includes("/admin")) {
    return "/admin/api";
  }
  return "/api";
}

async function apiRequest(method, endpoint, body = null) {
  const prefix = getApiPrefix();
  const url = `${prefix}${endpoint}`;
  const headers = {
    "X-KVMD-MCP": "1"
  };
  if (body !== null) {
    headers["Content-Type"] = "application/json";
  }
  const opts = {
    method,
    headers
  };
  if (body !== null) {
    opts.body = JSON.stringify(body);
  }

  const resp = await fetch(url, opts);
  if (!resp.ok) {
    const errData = await resp.json().catch(() => ({ error: `HTTP ${resp.status}` }));
    throw new Error(errData.error || `HTTP ${resp.status}`);
  }
  return await resp.json();
}

function getSelectedScopes() {
  const checkboxes = document.querySelectorAll('input[name="scopes"]:checked');
  const scopes = [];
  checkboxes.forEach((cb) => {
    scopes.push(cb.value);
  });
  return scopes;
}

function updateMatrixCoupledRules(changedScope, isChecked) {
  const msdRoCb = document.getElementById("scope-msd_ro");
  const msdRwdCb = document.getElementById("scope-msd_rwd");

  if (changedScope === "msd_rwd" && isChecked && msdRoCb) {
    msdRoCb.checked = true;
  } else if (changedScope === "msd_ro" && !isChecked && msdRwdCb) {
    msdRwdCb.checked = false;
  }
}

function updateMatrixState() {
  const selected = getSelectedScopes();
  const badge = document.querySelector("#section-matrix .badge-scope");
  if (badge) {
    badge.textContent = `${selected.length} / 12 SELECTED`;
  }

  const btnGenCode = document.getElementById("btn-gen-code");
  const btnGenBearer = document.getElementById("btn-gen-bearer");
  const disabled = selected.length === 0;

  if (btnGenCode) btnGenCode.disabled = disabled;
  if (btnGenBearer) btnGenBearer.disabled = disabled;
}

function renderPendingRequests(requests) {
  const section = document.getElementById("section-pending");
  const container = document.getElementById("pending-requests-list");
  const badge = document.getElementById("pending-badge");
  if (!section || !container) return;

  renderFloatingOAuthPopups(requests);

  if (!requests || requests.length === 0) {
    if (badge) {
      badge.textContent = "DASH OAUTH 2.0 + PKCE";
      badge.className = "badge badge-recommended";
    }
    container.innerHTML =
      '<div class="text-muted text-center empty-log-msg">No pending OAuth connection requests. Start login from your MCP client (e.g. <code>codex mcp login pikvm</code>) to approve it in 1 click.</div>';
    return;
  }

  if (badge) {
    badge.textContent = `${requests.length} ACTION REQUIRED`;
    badge.className = "badge badge-danger";
  }

  let html = `
    <table class="data-table">
      <thead>
        <tr>
          <th>Client &amp; Request Code</th>
          <th>Requested Scopes</th>
          <th>Source</th>
          <th>Actions</th>
        </tr>
      </thead>
      <tbody>
  `;

  requests.forEach((req) => {
    const scopesList = (req.requested_scopes || []).join(", ");
    html += `
      <tr>
        <td><strong>${escapeHtml(req.client_name)}</strong></td>
        <td><span class="badge badge-scope">${escapeHtml(scopesList)}</span></td>
        <td><code>${escapeHtml(req.remote_ip || "OAuth 2.0 PKCE")}</code></td>
        <td>
          <button type="button" class="btn btn-secondary btn-small btn-load-scopes" data-scopes="${escapeHtml(scopesList)}">Load Requested Scopes</button>
          <button type="button" class="btn btn-primary btn-small btn-approve-request" data-id="${escapeHtml(req.pending_id)}">&#10004; Approve</button>
          <button type="button" class="btn btn-danger btn-small btn-reject-request" data-id="${escapeHtml(req.pending_id)}">&#10008; Disapprove</button>
        </td>
      </tr>
    `;
  });

  html += "</tbody></table>";
  container.innerHTML = html;

  // Bind pending actions
  container.querySelectorAll(".btn-load-scopes").forEach((btn) => {
    btn.addEventListener("click", () => {
      const raw = btn.getAttribute("data-scopes") || "";
      const scopes = raw.split(",").map((s) => s.trim());
      document.querySelectorAll('input[name="scopes"]').forEach((cb) => {
        cb.checked = scopes.includes(cb.value);
      });
      updateMatrixState();
    });
  });

  container.querySelectorAll(".btn-approve-request").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pendingId = btn.getAttribute("data-id");
      btn.disabled = true;
      btn.textContent = "Approving...";
      try {
        const scopes = getSelectedScopes();
        await apiRequest("POST", `/requests/${pendingId}/approve`, { scopes });
        loadStatus();
      } catch (err) {
        alert(`Approve failed: ${err.message}`);
        btn.disabled = false;
        btn.textContent = "✔ Approve";
      }
    });
  });

  container.querySelectorAll(".btn-reject-request").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pendingId = btn.getAttribute("data-id");
      btn.disabled = true;
      btn.textContent = "Disapproving...";
      try {
        await apiRequest("POST", `/requests/${pendingId}/reject`, {});
        loadStatus();
      } catch (err) {
        alert(`Reject failed: ${err.message}`);
        btn.disabled = false;
        btn.textContent = "✘ Disapprove";
      }
    });
  });
}

function renderFloatingOAuthPopups(requests) {
  let popupContainer = document.getElementById("oauth-popup-container");
  if (!popupContainer) {
    popupContainer = document.createElement("div");
    popupContainer.id = "oauth-popup-container";
    popupContainer.className = "oauth-popup-container";
    popupContainer.setAttribute("role", "region");
    popupContainer.setAttribute("aria-label", "OAuth Approval Notifications");
    document.body.appendChild(popupContainer);
  }

  popupContainer.innerHTML = "";
  if (!Array.isArray(requests) || requests.length === 0) {
    popupContainer.classList.add("hidden");
    return;
  }

  popupContainer.classList.remove("hidden");
  requests.forEach((req) => {
    const card = document.createElement("div");
    card.className = "oauth-popup-card";

    const rem = Math.max(0, Math.ceil((req.expires_at || 0) - Date.now() / 1000));
    const m = Math.floor(rem / 60);
    const s = rem % 60;
    const remStr = m > 0 ? `${m}m ${s}s` : `${s}s`;

    card.innerHTML = `
      <div class="oauth-popup-header">
        <strong>&#128272; Incoming OAuth Connection</strong>
        <span class="oauth-popup-timer">${escapeHtml(remStr)}</span>
      </div>
      <div class="oauth-popup-body">
        <div class="oauth-popup-row">Client: <strong>${escapeHtml(req.client_name)}</strong></div>
        <div class="oauth-popup-meta">Uses selected capability matrix (${getSelectedScopes().length} / 12 scopes)</div>
      </div>
      <div class="oauth-popup-actions">
        <button type="button" class="btn btn-primary btn-small popup-approve" data-id="${escapeHtml(req.pending_id)}">&#10004; Approve</button>
        <button type="button" class="btn btn-danger btn-small popup-deny" data-id="${escapeHtml(req.pending_id)}">&#10008; Disapprove</button>
      </div>
    `;
    popupContainer.appendChild(card);
  });

  popupContainer.querySelectorAll(".popup-approve").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pendingId = btn.getAttribute("data-id");
      btn.disabled = true;
      btn.textContent = "Approving...";
      try {
        const scopes = getSelectedScopes();
        await apiRequest("POST", `/requests/${pendingId}/approve`, { scopes });
        loadStatus();
      } catch (err) {
        alert(`Approve failed: ${err.message}`);
        btn.disabled = false;
      }
    });
  });

  popupContainer.querySelectorAll(".popup-deny").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const pendingId = btn.getAttribute("data-id");
      btn.disabled = true;
      btn.textContent = "Disapproving...";
      try {
        await apiRequest("POST", `/requests/${pendingId}/reject`, {});
        loadStatus();
      } catch (err) {
        alert(`Disapprove failed: ${err.message}`);
        btn.disabled = false;
      }
    });
  });
}

function renderTokensTable(tokens) {
  const tbody = document.getElementById("tokens-tbody");
  if (!tbody) return;

  if (!tokens || tokens.length === 0) {
    tbody.innerHTML = `
      <tr id="tokens-empty">
        <td colspan="7" class="text-center text-muted">No active tokens or connected agents.</td>
      </tr>
    `;
    return;
  }

  let html = "";
  tokens.forEach((t) => {
    let statusPill = "";
    if (t.active_tool) {
      statusPill = `<span class="badge-status status-running">&#9889; RUNNING: ${escapeHtml(t.active_tool)}</span>`;
    } else if (t.last_seen_at) {
      statusPill = '<span class="badge-status status-connected">&#9679; CONNECTED</span>';
    } else {
      statusPill = '<span class="badge-status status-idle">&#9675; IDLE</span>';
    }

    const scopesCount = t.scopes ? t.scopes.length : 0;
    const scopesTitle = t.scopes ? t.scopes.join(", ") : "";
    const lastSeen = t.last_seen_at ? t.last_seen_at.replace("T", " ").slice(0, 19) : "Never";
    const ipStr = t.last_ip ? ` (${escapeHtml(t.last_ip)})` : "";

    html += `
      <tr data-token-id="${escapeHtml(t.token_id)}">
        <td>
          <strong>${escapeHtml(t.label || t.client_id)}</strong>
          <div class="text-muted text-mono token-prefix-sub">${escapeHtml(t.token_prefix || t.token_id)}</div>
        </td>
        <td><span class="badge badge-scope">${escapeHtml((t.kind || "oauth").toUpperCase())}</span></td>
        <td>${statusPill}</td>
        <td><span class="badge badge-scope" title="${escapeHtml(scopesTitle)}">${scopesCount} / 12</span></td>
        <td>calls: ${t.call_count || 0} / denies: ${t.denied_count || 0}</td>
        <td>${escapeHtml(lastSeen)}${ipStr}</td>
        <td>
          <button type="button" class="btn btn-danger btn-small btn-revoke" data-token-id="${escapeHtml(t.token_id)}">Revoke</button>
        </td>
      </tr>
    `;
  });

  tbody.innerHTML = html;

  tbody.querySelectorAll(".btn-revoke").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tokenId = btn.getAttribute("data-token-id");
      if (!tokenId) return;
      try {
        await apiRequest("POST", `/tokens/${tokenId}/revoke`, { force_hid_reset: true });
        loadStatus();
      } catch (err) {
        alert(`Revoke failed: ${err.message}`);
      }
    });
  });
}

function renderAuditLog() {
  const container = document.getElementById("log-entries");
  if (!container) return;

  const filtered = __auditBuffer.filter((ev) => {
    if (__activeFilter === "failures") {
      const sev = (ev.severity || "").toLowerCase();
      return sev === "warn" || sev === "warning" || sev === "error" || sev === "critical";
    }
    if (__activeFilter === "auth") {
      const cat = (ev.category || "").toUpperCase();
      return cat.includes("AUTH") || cat.includes("REJECT") || cat.includes("DENIED");
    }
    if (__activeFilter === "scope") {
      const cat = (ev.category || "").toUpperCase();
      const msg = (ev.message || "").toUpperCase();
      return cat.includes("SCOPE") || msg.includes("SCOPE");
    }
    if (__activeFilter === "kvmd") {
      const cat = (ev.category || "").toUpperCase();
      return cat.includes("KVMD") || cat.includes("FAILSAFE") || cat.includes("HID");
    }
    return true;
  });

  if (filtered.length === 0) {
    container.innerHTML = '<div class="text-muted text-center empty-log-msg">No audit log entries.</div>';
    return;
  }

  let html = "";
  filtered.forEach((ev) => {
    const sev = (ev.severity || "info").toLowerCase();
    let badgeClass = "log-info";
    if (sev === "warn" || sev === "warning") badgeClass = "log-warning";
    if (sev === "error" || sev === "critical") badgeClass = "log-error";

    const ts = ev.iso_utc ? ev.iso_utc.slice(11, 19) : "";
    const clientStr = ev.client_label ? ` [${escapeHtml(ev.client_label)}]` : "";

    html += `
      <div class="log-entry">
        <span class="log-ts">${escapeHtml(ts)}</span>
        <span class="log-badge ${badgeClass}">${escapeHtml((ev.severity || "INFO").toUpperCase())}</span>
        <strong class="log-meta">${escapeHtml(ev.category || "AUDIT")}</strong>
        <span class="log-msg">${escapeHtml(ev.message)}${clientStr}</span>
      </div>
    `;
  });

  container.innerHTML = html;
  if (!__isLogPaused) {
    container.scrollTop = container.scrollHeight;
  }
}

async function loadStatus() {
  try {
    const data = await apiRequest("GET", "/status");
    __status = data.result || data;

    // Check OCR availability note
    const ocrNote = document.getElementById("ocr-status-note");
    if (ocrNote) {
      if (__status.ocr_available === false) {
        ocrNote.classList.remove("hidden");
      } else {
        ocrNote.classList.add("hidden");
      }
    }

    renderPendingRequests(__status.pending_requests);
    renderTokensTable(__status.tokens);

    if (__status.audit_events && __status.audit_events.length > 0) {
      __auditBuffer = [...__status.audit_events];
      renderAuditLog();
    }
  } catch (err) {
    console.error("Failed to load admin status:", err);
  }
}

function setupWebSocket() {
  const wsIndicator = document.getElementById("ws-indicator");
  const prefix = getApiPrefix();
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  const wsUrl = `${proto}//${window.location.host}${prefix}/ws`;

  try {
    __ws = new WebSocket(wsUrl);

    __ws.onopen = () => {
      if (wsIndicator) {
        wsIndicator.textContent = "● LIVE WS";
        wsIndicator.className = "ws-badge ws-online";
      }
    };

    __ws.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "snapshot" && msg.data) {
          __status = msg.data;
          renderPendingRequests(__status.pending_requests);
          renderTokensTable(__status.tokens);
          if (__status.audit_events) {
            __auditBuffer = [...__status.audit_events];
            renderAuditLog();
          }
        } else if (msg.type === "audit" && msg.data) {
          __auditBuffer.push(msg.data);
          if (__auditBuffer.length > 500) {
            __auditBuffer.shift();
          }
          renderAuditLog();
          // Periodically reload tokens if an auth/session event happened
          const cat = (msg.data.category || "").toUpperCase();
          if (
            cat.includes("AUTH") ||
            cat.includes("OAUTH") ||
            cat.includes("PENDING") ||
            cat.includes("REQUEST") ||
            cat.includes("TOKEN") ||
            cat.includes("REVOKE") ||
            cat.includes("APPROVED") ||
            cat.includes("REJECT")
          ) {
            loadStatus();
          }
        }
      } catch (err) {
        console.error("WS message parse error:", err);
      }
    };

    __ws.onclose = () => {
      if (wsIndicator) {
        wsIndicator.textContent = "○ WS RECONNECTING...";
        wsIndicator.className = "ws-badge ws-offline";
      }
      setTimeout(setupWebSocket, 3000);
    };

    __ws.onerror = () => {
      if (__ws) __ws.close();
    };
  } catch (err) {
    console.error("WS connection error:", err);
    if (wsIndicator) {
      wsIndicator.textContent = "○ WS OFFLINE";
      wsIndicator.className = "ws-badge ws-offline";
    }
  }
}

function startCodeCountdown(ttlSec) {
  if (__codeTimerInterval) clearInterval(__codeTimerInterval);

  let remaining = ttlSec;
  const timerEl = document.getElementById("oauth-code-timer");

  const updateDisplay = () => {
    if (!timerEl) return;
    if (remaining <= 0) {
      timerEl.textContent = "Code expired";
      clearInterval(__codeTimerInterval);
      return;
    }
    const mins = Math.floor(remaining / 60);
    const secs = remaining % 60;
    timerEl.textContent = `Expires in ${mins}m ${secs < 10 ? "0" : ""}${secs}s`;
    remaining -= 1;
  };

  updateDisplay();
  __codeTimerInterval = setInterval(updateDisplay, 1000);
}

function initEventBindings() {
  // 1. llms.txt copy
  const llmsInput = document.getElementById("llms-url-input");
  const btnCopyLlms = document.getElementById("btn-copy-llms");
  const linkOpenLlms = document.getElementById("link-open-llms");

  const fullLlmsUrl = `${window.location.origin}/extras/mcp/llms.txt`;
  if (llmsInput) llmsInput.value = fullLlmsUrl;
  if (linkOpenLlms) linkOpenLlms.href = fullLlmsUrl;

  if (btnCopyLlms) {
    btnCopyLlms.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(fullLlmsUrl);
        btnCopyLlms.textContent = "Copied!";
        setTimeout(() => {
          btnCopyLlms.textContent = "Copy URL";
        }, 1500);
      } catch {
        if (llmsInput) {
          llmsInput.select();
          document.execCommand("copy");
        }
      }
    });
  }

  // 2. Capability Matrix Checkboxes
  const checkboxes = document.querySelectorAll('input[name="scopes"]');
  checkboxes.forEach((cb) => {
    cb.addEventListener("change", (e) => {
      updateMatrixCoupledRules(e.target.value, e.target.checked);
      updateMatrixState();
    });
  });

  const btnSelectAll = document.getElementById("btn-select-all");
  if (btnSelectAll) {
    btnSelectAll.addEventListener("click", () => {
      checkboxes.forEach((cb) => {
        cb.checked = true;
      });
      updateMatrixState();
    });
  }

  const btnUnselectAll = document.getElementById("btn-unselect-all");
  if (btnUnselectAll) {
    btnUnselectAll.addEventListener("click", () => {
      checkboxes.forEach((cb) => {
        cb.checked = false;
      });
      updateMatrixState();
    });
  }

  const btnPresetRo = document.getElementById("btn-preset-ro");
  if (btnPresetRo) {
    btnPresetRo.addEventListener("click", () => {
      checkboxes.forEach((cb) => {
        cb.checked = ["vision", "ocr", "system"].includes(cb.value);
      });
      updateMatrixState();
    });
  }

  // 3. Touch Info Popover Modal
  const btnTouchInfo = document.getElementById("btn-touch-info");
  const modalTouchInfo = document.getElementById("modal-touch-info");
  const btnCloseTouchInfo = document.getElementById("btn-close-touch-info");

  if (btnTouchInfo && modalTouchInfo) {
    btnTouchInfo.addEventListener("click", (e) => {
      e.preventDefault();
      e.stopPropagation();
      modalTouchInfo.classList.remove("hidden");
    });
  }
  if (btnCloseTouchInfo && modalTouchInfo) {
    btnCloseTouchInfo.addEventListener("click", () => {
      modalTouchInfo.classList.add("hidden");
    });
  }

  // 4. Headless One-Time OAuth Code Generation & Drawer Toggle
  const btnToggleCodeDrawer = document.getElementById("btn-toggle-code-drawer");
  const codeDrawerContent = document.getElementById("code-drawer-content");
  if (btnToggleCodeDrawer && codeDrawerContent) {
    btnToggleCodeDrawer.addEventListener("click", () => {
      const isHidden = codeDrawerContent.classList.contains("hidden");
      if (isHidden) {
        codeDrawerContent.classList.remove("hidden");
        btnToggleCodeDrawer.textContent = "Hide Code Generator ↑";
      } else {
        codeDrawerContent.classList.add("hidden");
        btnToggleCodeDrawer.textContent = "Show Code Generator ↓";
      }
    });
  }

  const btnGenCode = document.getElementById("btn-gen-code");
  const codeDisplay = document.getElementById("oauth-code-display");
  const codeValue = document.getElementById("oauth-code-value");
  const btnCopyCode = document.getElementById("btn-copy-code");
  const linkApprovePortal = document.getElementById("link-approve-portal");

  if (btnGenCode) {
    btnGenCode.addEventListener("click", async () => {
      const scopes = getSelectedScopes();
      const ttlSelect = document.getElementById("code-ttl");
      const labelInput = document.getElementById("code-label");
      const ttlSec = ttlSelect ? parseInt(ttlSelect.value, 10) : 86400;
      const label = labelInput ? labelInput.value.trim() : "";

      btnGenCode.disabled = true;
      try {
        const resp = await apiRequest("POST", "/codes/generate", {
          scopes,
          ttl_sec: ttlSec,
          label
        });
        const res = resp.result || resp;
        const code = res.code;

        if (codeValue) codeValue.textContent = code;
        if (codeDisplay) codeDisplay.classList.remove("hidden");
        if (linkApprovePortal) {
          linkApprovePortal.href = `/extras/mcp/approve?approval_code=${encodeURIComponent(code)}`;
        }

        startCodeCountdown(ttlSec);
        loadStatus();
      } catch (err) {
        alert(`Failed to generate OAuth code: ${err.message}`);
      } finally {
        btnGenCode.disabled = false;
      }
    });
  }

  if (btnCopyCode) {
    btnCopyCode.addEventListener("click", async () => {
      const code = codeValue ? codeValue.textContent : "";
      if (!code) return;
      try {
        await navigator.clipboard.writeText(code);
        btnCopyCode.textContent = "Copied!";
        setTimeout(() => {
          btnCopyCode.textContent = "Copy Code";
        }, 1500);
      } catch {
        alert(`Code: ${code}`);
      }
    });
  }

  // 5. Bearer Auth Drawer Toggle & Generator
  const btnToggleBearer = document.getElementById("btn-toggle-bearer");
  const bearerDrawer = document.getElementById("bearer-drawer-content");
  const btnGenBearer = document.getElementById("btn-gen-bearer");
  const modalBearer = document.getElementById("modal-bearer");
  const bearerTokenVal = document.getElementById("bearer-token-val");
  const bearerJsonConfig = document.getElementById("bearer-json-config");
  const btnCopyBearer = document.getElementById("btn-copy-bearer");
  const btnCopyBearerJson = document.getElementById("btn-copy-bearer-json");
  const btnModalCloseBearer = document.getElementById("btn-modal-close-bearer");
  const btnModalRevokeBearer = document.getElementById("btn-modal-revoke-bearer");

  if (btnToggleBearer && bearerDrawer) {
    btnToggleBearer.addEventListener("click", () => {
      const isHidden = bearerDrawer.classList.contains("hidden");
      if (isHidden) {
        bearerDrawer.classList.remove("hidden");
        btnToggleBearer.textContent = "Hide Bearer Token Generator ↑";
      } else {
        bearerDrawer.classList.add("hidden");
        btnToggleBearer.textContent = "Show Bearer Token Generator ↓";
      }
    });
  }

  if (btnGenBearer) {
    btnGenBearer.addEventListener("click", async () => {
      const labelInput = document.getElementById("bearer-label");
      const ttlSelect = document.getElementById("bearer-ttl");
      const label = labelInput ? labelInput.value.trim() : "";

      if (!label) {
        alert("Client Label is required (1-64 characters).");
        if (labelInput) labelInput.focus();
        return;
      }

      const scopes = getSelectedScopes();
      const ttlSec = ttlSelect ? parseInt(ttlSelect.value, 10) : 86400;

      btnGenBearer.disabled = true;
      try {
        const resp = await apiRequest("POST", "/tokens/bearer", {
          label,
          scopes,
          ttl_sec: ttlSec
        });
        const res = resp.result || resp;
        const rawToken = res.token;

        __lastCreatedTokenId = res.token_id || rawToken.slice(0, 12);

        if (bearerTokenVal) {
          bearerTokenVal.textContent = `Authorization: Bearer ${rawToken}`;
        }

        const jsonSnippet = {
          mcpServers: {
            pikvm: {
              command: "npx",
              args: ["-y", "mcp-remote", `${window.location.origin}/mcp`],
              headers: {
                Authorization: `Bearer ${rawToken}`
              }
            }
          }
        };

        if (bearerJsonConfig) {
          bearerJsonConfig.textContent = JSON.stringify(jsonSnippet, null, 2);
        }

        if (modalBearer) modalBearer.classList.remove("hidden");
        loadStatus();
      } catch (err) {
        alert(`Failed to generate Bearer token: ${err.message}`);
      } finally {
        btnGenBearer.disabled = false;
      }
    });
  }

  if (btnCopyBearer) {
    btnCopyBearer.addEventListener("click", async () => {
      const text = bearerTokenVal ? bearerTokenVal.textContent : "";
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        btnCopyBearer.textContent = "Copied!";
        setTimeout(() => {
          btnCopyBearer.textContent = "Copy Header";
        }, 1500);
      } catch {
        alert(text);
      }
    });
  }

  if (btnCopyBearerJson) {
    btnCopyBearerJson.addEventListener("click", async () => {
      const text = bearerJsonConfig ? bearerJsonConfig.textContent : "";
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        btnCopyBearerJson.textContent = "Copied!";
        setTimeout(() => {
          btnCopyBearerJson.textContent = "Copy JSON";
        }, 1500);
      } catch {
        alert(text);
      }
    });
  }

  if (btnModalCloseBearer && modalBearer) {
    btnModalCloseBearer.addEventListener("click", () => {
      modalBearer.classList.add("hidden");
    });
  }

  if (btnModalRevokeBearer && modalBearer) {
    btnModalRevokeBearer.addEventListener("click", async () => {
      if (__lastCreatedTokenId) {
        try {
          await apiRequest("POST", `/tokens/${__lastCreatedTokenId}/revoke`, { force_hid_reset: true });
        } catch {
          // Best effort
        }
      }
      modalBearer.classList.add("hidden");
      loadStatus();
    });
  }

  // 6. Emergency Revoke All Modal
  const btnRevokeAll = document.getElementById("btn-revoke-all");
  const modalRevokeAll = document.getElementById("modal-revoke-all");
  const btnConfirmRevokeAll = document.getElementById("btn-confirm-revoke-all");
  const btnCancelRevokeAll = document.getElementById("btn-cancel-revoke-all");

  if (btnRevokeAll && modalRevokeAll) {
    btnRevokeAll.addEventListener("click", () => {
      modalRevokeAll.classList.remove("hidden");
    });
  }
  if (btnCancelRevokeAll && modalRevokeAll) {
    btnCancelRevokeAll.addEventListener("click", () => {
      modalRevokeAll.classList.add("hidden");
    });
  }
  if (btnConfirmRevokeAll && modalRevokeAll) {
    btnConfirmRevokeAll.addEventListener("click", async () => {
      try {
        await apiRequest("POST", "/tokens/revoke_all", { confirmed: true });
        modalRevokeAll.classList.add("hidden");
        loadStatus();
      } catch (err) {
        alert(`Emergency revoke failed: ${err.message}`);
      }
    });
  }

  // 7. Audit Log Filters and Controls
  const pills = [
    { id: "pill-all", filter: "all" },
    { id: "pill-failures", filter: "failures" },
    { id: "pill-auth", filter: "auth" },
    { id: "pill-scope", filter: "scope" },
    { id: "pill-kvmd", filter: "kvmd" }
  ];

  pills.forEach((p) => {
    const el = document.getElementById(p.id);
    if (el) {
      el.addEventListener("click", () => {
        pills.forEach((o) => {
          const oEl = document.getElementById(o.id);
          if (oEl) oEl.classList.remove("pill-active");
        });
        el.classList.add("pill-active");
        __activeFilter = p.filter;
        renderAuditLog();
      });
    }
  });

  const btnPauseLog = document.getElementById("btn-pause-log");
  if (btnPauseLog) {
    btnPauseLog.addEventListener("click", () => {
      __isLogPaused = !__isLogPaused;
      btnPauseLog.textContent = __isLogPaused ? "Resume" : "Pause";
      btnPauseLog.className = __isLogPaused ? "btn btn-warning btn-small" : "btn btn-secondary btn-small";
    });
  }

  const btnExportLog = document.getElementById("btn-export-log");
  if (btnExportLog) {
    btnExportLog.addEventListener("click", () => {
      const dataStr = "data:text/json;charset=utf-8," + encodeURIComponent(JSON.stringify(__auditBuffer, null, 2));
      const downloadAnchor = document.createElement("a");
      downloadAnchor.setAttribute("href", dataStr);
      downloadAnchor.setAttribute("download", `pikvm-mcp-audit-${new Date().toISOString().slice(0, 10)}.json`);
      document.body.appendChild(downloadAnchor);
      downloadAnchor.click();
      downloadAnchor.remove();
    });
  }

  const btnClearLog = document.getElementById("btn-clear-log");
  if (btnClearLog) {
    btnClearLog.addEventListener("click", async () => {
      try {
        await apiRequest("POST", "/audit/clear", {});
        __auditBuffer = [];
        renderAuditLog();
      } catch (err) {
        alert(`Clear log failed: ${err.message}`);
      }
    });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  initEventBindings();
  updateMatrixState();
  loadStatus();
  setupWebSocket();
});
