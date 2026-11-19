"""Typed exception hierarchy for kvmd-mcp."""

from __future__ import annotations

from typing import Iterable


class McpServerError(Exception):
    """Base exception for all kvmd-mcp server errors."""


class UnauthorizedError(McpServerError):
    """Raised when authentication fails or token is invalid/revoked."""

    def __init__(self, reason: str, revoked_at: str | None = None) -> None:
        self.reason = reason
        self.revoked_at = revoked_at
        msg = f"Unauthorized: {reason}"
        if revoked_at is not None:
            msg += f" (revoked at {revoked_at})"
        super().__init__(msg)


class ScopeDeniedError(McpServerError):
    """Raised when client lacks the required capability scope."""

    def __init__(
        self, required_scope: str, granted_scopes: tuple[str, ...] | Iterable[str]
    ) -> None:
        self.required_scope = required_scope
        self.granted_scopes = tuple(granted_scopes)
        super().__init__(
            f"Scope '{required_scope}' denied. Granted: {self.granted_scopes}"
        )


class RateLimitedError(McpServerError):
    """Raised when rate limit is exceeded."""

    def __init__(self, retry_after_sec: int) -> None:
        self.retry_after_sec = retry_after_sec
        super().__init__(f"Rate limited. Retry after {retry_after_sec} seconds")


class SSRFBlockedError(McpServerError):
    """Raised when a URL targets a forbidden private/internal network."""

    def __init__(self, url: str, reason: str) -> None:
        self.url = url
        self.reason = reason
        super().__init__(f"SSRF blocked for {url}: {reason}")


class ValidationError(McpServerError):
    """Raised when parameter or input validation fails."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(f"Validation error on {field}: {message}")


class KvmdUpstreamError(McpServerError):
    """Raised when upstream KVMD daemon returns an error."""

    def __init__(self, status: int, error_type: str, message: str) -> None:
        self.status = status
        self.error_type = error_type
        self.message = message
        super().__init__(f"Kvmd upstream error ({status} {error_type}): {message}")
