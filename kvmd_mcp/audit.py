"""Real-time non-blocking audit bus for kvmd-mcp."""

from __future__ import annotations

import asyncio
import html
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, AsyncIterator


def sanitize_audit_text(text: str) -> str:
    """Sanitize string fields against CRLF log injection and HTML/XSS control characters."""
    if not text:
        return text
    # Replace CRLF with space
    neutralized = text.replace("\r", " ").replace("\n", " ").replace("\t", " ")
    # HTML escape <, >, & (quote=False avoids double-escaping ' and " in JS UI)
    return html.escape(neutralized, quote=False)


@dataclass(frozen=True)
class AuditEvent:
    """Immutable audit event record."""

    id: int
    ts: float
    iso_utc: str
    severity: str
    category: str
    message: str
    client_label: str = ""
    token_id: str = ""
    remote_ip: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Convert event to plain dictionary."""
        return asdict(self)

    def as_dict(self) -> dict[str, Any]:
        """Alias for to_dict."""
        return asdict(self)


class AuditBus:
    """In-memory ring buffer audit event bus with non-blocking async pub/sub."""

    def __init__(self, maxlen: int = 500) -> None:
        self._maxlen = maxlen
        self._buffer: deque[AuditEvent] = deque(maxlen=maxlen)
        self._counter: int = 0
        self._subscribers: set[asyncio.Queue[AuditEvent]] = set()

    def publish(
        self,
        severity: str,
        category: str,
        message: str,
        client_label: str = "",
        token_id: str = "",
        remote_ip: str = "",
        detail: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Publish a sanitized event into the ring buffer and broadcast to subscribers."""
        self._counter += 1
        now_ts = time.time()
        iso_str = datetime.now(timezone.utc).isoformat()

        event = AuditEvent(
            id=self._counter,
            ts=now_ts,
            iso_utc=iso_str,
            severity=sanitize_audit_text(severity),
            category=sanitize_audit_text(category),
            message=sanitize_audit_text(message),
            client_label=sanitize_audit_text(client_label),
            token_id=sanitize_audit_text(token_id),
            remote_ip=sanitize_audit_text(remote_ip),
            detail=dict(detail) if detail else {},
        )
        self._buffer.append(event)

        # Broadcast non-blocking to all subscriber queues
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except (asyncio.QueueEmpty, ValueError):
                    pass
            try:
                queue.put_nowait(event)
            except (asyncio.QueueFull, ValueError):
                pass

        return event

    def recent(
        self,
        limit: int = 100,
        category: str | None = None,
        failures_only: bool = False,
    ) -> list[dict[str, Any]]:
        """Return matching recent events from the ring buffer."""
        matching: list[dict[str, Any]] = []
        for event in self._buffer:
            if category is not None and event.category != category:
                continue
            if failures_only and event.severity.lower() not in {
                "warn",
                "warning",
                "error",
                "critical",
            }:
                continue
            matching.append(event.to_dict())

        if limit > 0 and len(matching) > limit:
            return matching[-limit:]
        return matching

    def clear(self) -> None:
        """Clear the ring buffer."""
        self._buffer.clear()

    async def subscribe(self) -> AsyncIterator[AuditEvent]:
        """Subscribe to live events via a bounded queue that never blocks publishers."""
        queue: asyncio.Queue[AuditEvent] = asyncio.Queue(maxsize=256)
        self._subscribers.add(queue)
        try:
            while True:
                event = await queue.get()
                yield event
        finally:
            self._subscribers.discard(queue)
