"use strict";

function getBasePath() {
    // Detect base path from current pathname (e.g. /extras/mcp/approve or /extras/mcp)
    const path = window.location.pathname;
    if (path.startsWith("/extras/mcp")) {
        return "/extras/mcp";
    }
    const match = path.match(/^(.*)\/approve(?:\/.*)?$/);
    return match ? match[1] : "";
}

function formatCode(input) {
    // Upper case, strip non-alphanumeric, replace I/L->1 and O->0
    let clean = input.toUpperCase().replace(/[^0-9A-Z]/g, "");
    clean = clean.replace(/[IL]/g, "1").replace(/O/g, "0");
    if (clean.length > 12) {
        clean = clean.slice(0, 12);
    }

    const parts = [];
    for (let i = 0; i < clean.length; i += 4) {
        parts.push(clean.slice(i, i + 4));
    }
    return parts.join("-");
}

function showStatus(message, isError) {
    const banner = document.getElementById("status-message");
    if (!banner) return;
    banner.textContent = message;
    banner.className = `status-banner ${isError ? "status-error" : "status-success"}`;
}

function hideStatus() {
    const banner = document.getElementById("status-message");
    if (!banner) return;
    banner.textContent = "";
    banner.className = "status-banner status-hidden";
}

document.addEventListener("DOMContentLoaded", () => {
    const basePath = getBasePath();
    const params = new URLSearchParams(window.location.search);

    const reqId = params.get("req_id") || "";
    const pendingId = params.get("pending") || params.get("pending_id") || "";
    const clientName = params.get("client_name") || params.get("client_id") || "AI Coding Agent";
    const redirectUri = params.get("redirect_uri") || "Direct Local Connection";
    const scopes = params.get("scope") || "All Hardware Capabilities";

    // Update UI strictly with textContent to neutralize XSS
    const clientEl = document.getElementById("client-name");
    if (clientEl) clientEl.textContent = clientName;

    const redirectEl = document.getElementById("redirect-uri");
    if (redirectEl) redirectEl.textContent = redirectUri;

    const scopesEl = document.getElementById("requested-scopes");
    if (scopesEl) scopesEl.textContent = scopes;

    const adminLink = document.getElementById("link-admin");
    if (adminLink) adminLink.href = `${basePath}/admin/`;

    const llmsLink = document.getElementById("link-llms");
    if (llmsLink) llmsLink.href = `${basePath}/llms.txt`;

    const codeInput = document.getElementById("approval-code");
    const prefillCode = params.get("approval_code") || params.get("code") || "";
    if (codeInput) {
        if (prefillCode) {
            codeInput.value = formatCode(prefillCode);
        }
        codeInput.addEventListener("input", (e) => {
            const formatted = formatCode(e.target.value);
            e.target.value = formatted;
            hideStatus();
        });
    }

    const form = document.getElementById("approve-form");
    const btnAuthorize = document.getElementById("btn-authorize");

    if (form) {
        form.addEventListener("submit", async (e) => {
            e.preventDefault();
            const rawVal = codeInput ? codeInput.value : "";
            const cleanCode = rawVal.trim();

            if (!cleanCode) {
                showStatus("Please enter the 12-character approval code.", true);
                if (codeInput) codeInput.focus();
                return;
            }

            if (btnAuthorize) btnAuthorize.disabled = true;
            hideStatus();

            try {
                const targetUrl = `${basePath}/oauth/approve`;
                const payload = {
                    approval_code: cleanCode,
                    req_id: reqId,
                    pending_id: pendingId
                };

                const resp = await fetch(targetUrl, {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-KVMD-MCP-Approve": "1"
                    },
                    body: JSON.stringify(payload)
                });

                const data = await resp.json().catch(() => ({}));

                if (!resp.ok || !data.ok) {
                    const errDetail = data.detail || data.error_description || data.error || "Approval code failed or expired.";
                    showStatus(errDetail, true);
                    if (btnAuthorize) btnAuthorize.disabled = false;
                    return;
                }

                if (data.result && data.result.redirect_to) {
                    showStatus("Authorization granted! Redirecting back to agent...", false);
                    setTimeout(() => {
                        window.location.href = data.result.redirect_to;
                    }, 800);
                } else if (data.result && data.result.approved_pending) {
                    showStatus("Device authorization complete! You may close this window.", false);
                    if (codeInput) codeInput.value = "";
                } else {
                    showStatus("Authorization granted successfully.", false);
                }
            } catch (err) {
                showStatus(`Connection error: ${err.message || "Failed to reach server"}`, true);
                if (btnAuthorize) btnAuthorize.disabled = false;
            }
        });
    }
});
