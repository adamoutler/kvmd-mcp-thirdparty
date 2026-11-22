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

function revealCallbackUrl(redirectUrl) {
    const box = document.getElementById("callback-copy-box");
    const input = document.getElementById("callback-url-input");
    const btn = document.getElementById("btn-copy-callback");
    if (!box || !input) return;
    input.value = redirectUrl;
    box.classList.remove("status-hidden");
    if (btn) {
        btn.onclick = async () => {
            try {
                await navigator.clipboard.writeText(redirectUrl);
                btn.textContent = "Copied!";
            } catch {
                input.select();
                document.execCommand("copy");
                btn.textContent = "Copied!";
            }
        };
    }
}

document.addEventListener("DOMContentLoaded", () => {
    const basePath = getBasePath();
    const params = new URLSearchParams(window.location.search);

    const reqId = params.get("req_id") || "";
    const pollToken = params.get("poll_token") || "";
    const userCode = params.get("user_code") || "";
    const pendingId = params.get("pending") || params.get("pending_id") || "";
    const clientId = params.get("client_id") || "";
    const clientName = params.get("client_name") || clientId || "AI Coding Agent";
    const redirectUri = params.get("redirect_uri") || "Direct Local Connection";
    const scopes = params.get("scope") || params.get("requested_scopes") || "All Hardware Capabilities";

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

    const userCodeCard = document.getElementById("user-code-card");
    const userCodeDisplay = document.getElementById("user-code-display");
    const liveWaitText = document.getElementById("live-wait-text");

    if (userCode && userCodeCard && userCodeDisplay) {
        userCodeDisplay.textContent = userCode;
        userCodeCard.classList.remove("status-hidden");
    }

    // Dash-style live status polling + optional 1-click admin approval when reqId is present
    let pollInterval = null;

    function handleApprovedRedirect(targetRedirect) {
        if (pollInterval) {
            clearInterval(pollInterval);
            pollInterval = null;
        }
        if (liveWaitText) {
            liveWaitText.textContent = "Approved! Redirecting back to client...";
        }
        showStatus("Authorization granted! Redirecting back to agent...", false);
        revealCallbackUrl(targetRedirect);
        setTimeout(() => {
            window.location.href = targetRedirect;
        }, 700);
    }

    if (reqId) {
        // 1. Start polling /oauth/authorize/status/{req_id} every 1.5s (only if pollToken or userCode came from live flow)
        const statusUrl = `${basePath}/oauth/authorize/status/${encodeURIComponent(reqId)}${pollToken ? `?poll_token=${encodeURIComponent(pollToken)}` : ""}`;
        const pollOnce = async () => {
            try {
                const resp = await fetch(statusUrl, { cache: "no-store" });
                if (!resp.ok) return;
                const data = await resp.json();
                if (data.user_code && userCodeCard && userCodeDisplay) {
                    userCodeDisplay.textContent = data.user_code;
                    userCodeCard.classList.remove("status-hidden");
                }
                if (data.status === "approved" && data.redirect_url) {
                    handleApprovedRedirect(data.redirect_url);
                } else if (data.status === "denied") {
                    if (pollInterval) clearInterval(pollInterval);
                    if (liveWaitText) liveWaitText.textContent = "Connection request disapproved.";
                    showStatus("Connection request was disapproved by the administrator.", true);
                    if (data.redirect_url) {
                        setTimeout(() => {
                            window.location.href = data.redirect_url;
                        }, 1500);
                    }
                } else if (data.status === "expired") {
                    if (pollInterval) clearInterval(pollInterval);
                    if (liveWaitText) liveWaitText.textContent = "Authorization request expired.";
                    showStatus("Authorization request expired. Please restart login from your agent.", true);
                }
            } catch {
                // Ignore transient poll errors
            }
        };

        if (pollToken || userCode) {
            pollOnce();
            pollInterval = setInterval(pollOnce, 1500);

            // 2. Check if current browser already has an active PiKVM Admin session for 1-click Approve
            const adminApiPrefix = `${basePath}/admin/api`;
            fetch(`${adminApiPrefix}/status`, { cache: "no-store" })
                .then((r) => (r.ok ? r.json() : null))
                .then((adminData) => {
                    if (!adminData || !adminData.ok) return;
                    const directBox = document.getElementById("admin-direct-box");
                    const btnDirectApprove = document.getElementById("btn-direct-approve");
                    const btnDirectDeny = document.getElementById("btn-direct-deny");
                    if (!directBox) return;
                    directBox.classList.remove("status-hidden");

                    if (btnDirectApprove) {
                        btnDirectApprove.addEventListener("click", async () => {
                            btnDirectApprove.disabled = true;
                            try {
                                const res = await fetch(`${adminApiPrefix}/requests/${encodeURIComponent(reqId)}/approve`, {
                                    method: "POST",
                                    headers: {
                                        "Content-Type": "application/json",
                                        "X-KVMD-MCP": "1"
                                    },
                                    body: JSON.stringify({})
                                });
                                const json = await res.json().catch(() => ({}));
                                if (res.ok && json.ok && json.result && json.result.redirect_url) {
                                    handleApprovedRedirect(json.result.redirect_url);
                                } else {
                                    pollOnce();
                                }
                            } catch (err) {
                                showStatus(`Direct approve error: ${err.message}`, true);
                                btnDirectApprove.disabled = false;
                            }
                        });
                    }

                    if (btnDirectDeny) {
                        btnDirectDeny.addEventListener("click", async () => {
                            btnDirectDeny.disabled = true;
                            try {
                                await fetch(`${adminApiPrefix}/requests/${encodeURIComponent(reqId)}/reject`, {
                                    method: "POST",
                                    headers: {
                                        "Content-Type": "application/json",
                                        "X-KVMD-MCP": "1"
                                    },
                                    body: JSON.stringify({})
                                });
                                pollOnce();
                            } catch {
                                btnDirectDeny.disabled = false;
                            }
                        });
                    }
                })
                .catch(() => {});
        }
    }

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
    const btnToggleManualCode = document.getElementById("btn-toggle-manual-code");

    if (btnToggleManualCode && form) {
        if ((userCode || pollToken) && !prefillCode) {
            form.classList.add("status-hidden");
        } else {
            btnToggleManualCode.classList.add("status-hidden");
        }
        btnToggleManualCode.addEventListener("click", () => {
            const isHidden = form.classList.contains("status-hidden");
            if (isHidden) {
                form.classList.remove("status-hidden");
                btnToggleManualCode.textContent = "Hide 12-Character One-Time Code ↑";
            } else {
                form.classList.add("status-hidden");
                btnToggleManualCode.textContent = "Have a 12-Character One-Time Code? ↓";
            }
        });
    }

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
                    handleApprovedRedirect(data.result.redirect_to);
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
