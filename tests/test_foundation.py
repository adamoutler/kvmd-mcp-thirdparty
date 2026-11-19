"""Unit tests for Layer-0 foundation contracts, logging, scopes, and AuditBus."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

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
    redact_secrets,
    sanitize_log_message,
)
from kvmd_mcp.scopes import (
    ALL_SCOPES,
    DEFAULT_SCOPES,
    SCOPE_CATALOG,
    expand_scopes,
    validate_scopes,
)


def test_positive_canonical_scopes_and_expansion() -> None:
    """Verify ALL_SCOPES has 12 default-checked scopes and canonical expansion."""
    assert len(ALL_SCOPES) == 12
    assert DEFAULT_SCOPES == ALL_SCOPES

    # Verify all 12 scopes are default_checked in catalog
    for slug in ALL_SCOPES:
        assert slug in SCOPE_CATALOG
        spec = SCOPE_CATALOG[slug]
        assert spec.default_checked is True
        assert spec.slug == slug
        assert len(spec.title) > 0
        assert len(spec.description) > 0

    # Verify msd_rwd implies msd_ro
    assert SCOPE_CATALOG["msd_rwd"].implies == ("msd_ro",)
    assert expand_scopes(["msd_rwd"]) == frozenset({"msd_ro", "msd_rwd"})

    # Verify canonical ordering
    assert validate_scopes(["atx", "vision"]) == ("vision", "atx")
    assert validate_scopes(["system", "vision", "mouse"]) == ("vision", "mouse", "system")


def test_positive_architecture_and_gemini_docs() -> None:
    """Verify docs/ARCHITECTURE.md and GEMINI.md exist and document 4 layers and 12 scopes."""
    repo_root = Path(__file__).resolve().parent.parent
    arch_doc = repo_root / "docs" / "ARCHITECTURE.md"
    gemini_doc = repo_root / "GEMINI.md"

    assert arch_doc.is_file(), f"Missing {arch_doc}"
    assert gemini_doc.is_file(), f"Missing {gemini_doc}"

    arch_text = arch_doc.read_text(encoding="utf-8")
    gemini_text = gemini_doc.read_text(encoding="utf-8")

    # Verify no em-dash or en-dash in docs
    assert "—" not in arch_text, "Found em-dash in ARCHITECTURE.md"
    assert "–" not in arch_text, "Found en-dash in ARCHITECTURE.md"
    assert "—" not in gemini_text, "Found em-dash in GEMINI.md"
    assert "–" not in gemini_text, "Found en-dash in GEMINI.md"

    # Verify all 4 layers documented in both files
    for layer in ["Layer 0", "Layer 1", "Layer 2", "Layer 3"]:
        assert layer in arch_text
        assert layer in gemini_text

    # Verify all 12 scopes documented in both files
    for scope in ALL_SCOPES:
        assert scope in arch_text
        assert scope in gemini_text


def test_negative_invalid_scopes() -> None:
    """Verify validate_scopes raises ValidationError on empty or unknown scopes."""
    with pytest.raises(ValidationError) as exc1:
        validate_scopes([])
    assert exc1.value.field == "scopes"

    with pytest.raises(ValidationError) as exc2:
        validate_scopes(["root_shell"])
    assert exc2.value.field == "scopes"
    assert "root_shell" in exc2.value.message


def test_negative_log_injection_and_token_redaction() -> None:
    """Verify logging neutralizes CRLF, ANSI, surrogates and scrubs credentials."""
    # CRLF neutralization
    raw_forged = "\r\n👍 forged line"
    neutralized = sanitize_log_message(raw_forged)
    assert "\r" not in neutralized
    assert "\n" not in neutralized
    assert "\\r\\n👍 forged line" == neutralized

    # ANSI sequence neutralization
    raw_ansi = "\x1b[31mCritical Alert\x1b[0m"
    clean_ansi = sanitize_log_message(raw_ansi)
    assert "\x1b" not in clean_ansi
    assert clean_ansi == "Critical Alert"

    # Lone surrogate neutralization
    raw_surrogate = "Prefix \ud800 Suffix"
    clean_surrogate = sanitize_log_message(raw_surrogate)
    assert "\ud800" not in clean_surrogate
    assert "" in clean_surrogate

    # Token and secret scrubbing
    token_str = "Authorization: Bearer abc and token pikvm_mcp_oat_secret123"
    sanitized_tokens = sanitize_log_message(token_str)
    assert "secret123" not in sanitized_tokens
    assert "abc" not in sanitized_tokens
    assert "[REDACTED]" in sanitized_tokens

    # Verify direct redact_secrets helper
    assert "secret123" not in redact_secrets("pikvm_mcp_oat_secret123")
    assert "[REDACTED]" in redact_secrets("pikvm_mcp_oat_secret123")
    assert "abc" not in redact_secrets("Authorization: Bearer abc")
    assert "[REDACTED]" in redact_secrets("Authorization: Bearer abc")


def test_semantic_formatter() -> None:
    """Verify SemanticFormatter handles prefixes and formatting correctly."""
    import logging

    formatter = SemanticFormatter()
    rec_info = logging.LogRecord("test", logging.INFO, "test.py", 10, "Hello info", (), None)
    rec_warn = logging.LogRecord("test", logging.WARNING, "test.py", 11, "Watch out", (), None)
    rec_err = logging.LogRecord("test", logging.ERROR, "test.py", 12, "Failure", (), None)

    out_info = formatter.format(rec_info)
    out_warn = formatter.format(rec_warn)
    out_err = formatter.format(rec_err)

    assert out_info.startswith("👍")
    assert out_warn.startswith("⛔")
    assert out_err.startswith("❌")


def test_boundary_audit_bus_ring_buffer() -> None:
    """Verify publishing 600 events into AuditBus(500) retains the newest 500 monotonic IDs."""
    bus = AuditBus(maxlen=500)

    # Publish 600 events
    for i in range(1, 601):
        sev = "warn" if i % 2 == 0 else "info"
        bus.publish(
            severity=sev,
            category="test",
            message=f"Event number {i}",
            client_label="agent-1",
        )

    recent = bus.recent(limit=1000)
    assert len(recent) == 500
    assert recent[0]["id"] == 101
    assert recent[-1]["id"] == 600

    # Verify failures_only filter
    failures = bus.recent(limit=1000, failures_only=True)
    assert len(failures) == 250
    for f in failures:
        assert f["severity"] in {"warn", "error"}

    # Verify clear
    bus.clear()
    assert len(bus.recent()) == 0


@pytest.mark.asyncio
async def test_boundary_slow_subscriber_non_blocking() -> None:
    """Verify AuditBus never blocks publish when a subscriber queue is full."""
    bus = AuditBus(maxlen=500)

    received: list[AuditEvent] = []

    async def run_subscriber() -> None:
        async for event in bus.subscribe():
            received.append(event)
            # Simulate very slow processing: read at most 5 and wait
            if len(received) >= 5:
                await asyncio.sleep(10.0)

    sub_task = asyncio.create_task(run_subscriber())
    # Allow subscriber to attach
    await asyncio.sleep(0.01)

    # Publish 400 events rapidly (subscriber queue maxsize is 256)
    # This must NOT block or raise QueueFull
    for i in range(1, 401):
        bus.publish(severity="info", category="load", message=f"message {i}")

    # Subscriber queue held up to 256 dropped oldest, didn't block
    await asyncio.sleep(0.05)
    sub_task.cancel()
    try:
        await sub_task
    except asyncio.CancelledError:
        pass

    assert len(received) >= 5
    recent = bus.recent(limit=500)
    assert len(recent) == 400
    assert recent[-1]["id"] == 400


def test_server_config_and_errors() -> None:
    """Verify ServerConfig defaults, frozen invariants, and error hierarchy."""
    cfg = ServerConfig()
    assert cfg.mcp_unix == "/run/kvmd-mcp/mcp.sock"
    assert cfg.admin_unix == "/run/kvmd-mcp/admin.sock"
    assert cfg.kvmd_unix == "/run/kvmd/kvmd.sock"
    assert cfg.pst_unix == "/run/kvmd/pst.sock"
    assert cfg.state_dir == "/var/lib/kvmd/pst/data/mcp"
    assert cfg.dedicated_port == 8443
    assert cfg.enable_dedicated_port is True
    assert cfg.allow_private_msd_urls is False
    assert 0 in cfg.allowed_admin_uids
    assert default_allowed_admin_uids() == cfg.allowed_admin_uids

    # Frozen check
    with pytest.raises(Exception):
        cfg.dedicated_port = 9000  # type: ignore[misc]

    # Error hierarchy checks
    errs = [
        UnauthorizedError("invalid token", "2026-11-19T00:00:00Z"),
        ScopeDeniedError("vision", ("mouse",)),
        RateLimitedError(60),
        SSRFBlockedError("http://192.168.1.1", "private network"),
        ValidationError("url", "malformed"),
        KvmdUpstreamError(502, "UPSTREAM_DOWN", "kvmd.sock unreachable"),
    ]
    for e in errs:
        assert isinstance(e, McpServerError)
        assert len(str(e)) > 0


def test_pikvm_share_fixture_stubs() -> None:
    """Verify all PiKVM /share/ asset stubs exist for downstream UI testing."""
    fixture_dir = Path(__file__).resolve().parent / "fixtures" / "pikvm_share_stub"
    assert fixture_dir.is_dir()

    # CSS stubs
    for name in ["vars.css", "main.css", "start.css", "window.css", "modal.css", "user.css"]:
        css_file = fixture_dir / "css" / name
        assert css_file.is_file(), f"Missing {css_file}"
        assert css_file.stat().st_size > 0

    # JS stubs
    for name in ["vars.js", "tools.js", "wm.js"]:
        js_file = fixture_dir / "js" / name
        assert js_file.is_file(), f"Missing {js_file}"
        assert js_file.stat().st_size > 0

    # SVG stub
    svg_file = fixture_dir / "svg" / "warning.svg"
    assert svg_file.is_file()
    assert svg_file.stat().st_size > 0
