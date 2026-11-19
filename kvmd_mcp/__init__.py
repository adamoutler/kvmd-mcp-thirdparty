"""PiKVM Model Context Protocol (MCP) Server package."""

from __future__ import annotations

from kvmd_mcp.audit import AuditBus, AuditEvent
from kvmd_mcp.config import ServerConfig, default_allowed_admin_uids
from kvmd_mcp.errors import (
    KvmdUpstreamError,
    McpServerError,
    RateLimitedError,
    ScopeDeniedError,
    SSRFBlockedError,
    UnauthorizedError,
    ValidationError,
)
from kvmd_mcp.logging import (
    SemanticFormatter,
    SemanticLogFormatter,
    redact_secrets,
    sanitize_log_message,
    setup_logging,
)
from kvmd_mcp.scopes import (
    ALL_SCOPES,
    DEFAULT_SCOPES,
    SCOPE_CATALOG,
    ScopeSpec,
    expand_scopes,
    validate_scopes,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "ServerConfig",
    "default_allowed_admin_uids",
    "McpServerError",
    "UnauthorizedError",
    "ScopeDeniedError",
    "RateLimitedError",
    "SSRFBlockedError",
    "ValidationError",
    "KvmdUpstreamError",
    "ScopeSpec",
    "ALL_SCOPES",
    "DEFAULT_SCOPES",
    "SCOPE_CATALOG",
    "expand_scopes",
    "validate_scopes",
    "SemanticFormatter",
    "SemanticLogFormatter",
    "redact_secrets",
    "sanitize_log_message",
    "setup_logging",
    "AuditEvent",
    "AuditBus",
]
