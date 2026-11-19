"""Sanitized semantic logging and secret redaction for kvmd-mcp."""

from __future__ import annotations

import logging
import re
import sys
from typing import TextIO

# ANSI CSI/OSC escape sequence regex
ANSI_REGEX: re.Pattern[str] = re.compile(
    r"\x1b\[[0-9;]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[PX^_].*?\x1b\\"
)

# Bidirectional control character regex (RLO, LRO, PDF, etc.)
BIDI_REGEX: re.Pattern[str] = re.compile(r"[\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]")

# Lone surrogate character regex
SURROGATE_REGEX: re.Pattern[str] = re.compile(r"[\ud800-\udfff]")

# Credential and token redaction patterns
TOKEN_PATTERN: re.Pattern[str] = re.compile(r"pikvm_mcp_(?:oat|pat)_[A-Za-z0-9_-]+")
BEARER_PATTERN: re.Pattern[str] = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
KVMD_PASSWD_PATTERN: re.Pattern[str] = re.compile(r"X-KVMD-Passwd:\s*\S+", re.IGNORECASE)
CODE_VERIFIER_PATTERN: re.Pattern[str] = re.compile(r"code_verifier=\S+", re.IGNORECASE)


def redact_secrets(text: str) -> str:
    """Scrub sensitive credentials, tokens, and authorization headers."""
    text = TOKEN_PATTERN.sub("[REDACTED]", text)
    text = BEARER_PATTERN.sub("Bearer [REDACTED]", text)
    text = KVMD_PASSWD_PATTERN.sub("X-KVMD-Passwd: [REDACTED]", text)
    text = CODE_VERIFIER_PATTERN.sub("code_verifier=[REDACTED]", text)
    return text


def sanitize_log_message(text: str) -> str:
    """Neutralize log injection (CRLF, ANSI, BiDi, lone surrogates) and redact secrets."""
    # Redact credentials first
    text = redact_secrets(text)
    # Neutralize lone surrogates
    text = SURROGATE_REGEX.sub("\ufffd", text)
    # Strip ANSI escape sequences
    text = ANSI_REGEX.sub("", text)
    # Strip BiDi control characters
    text = BIDI_REGEX.sub("", text)
    # Escape raw line-breaks and tabs to prevent log forging
    text = text.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    return text


class SemanticFormatter(logging.Formatter):
    """Semantic log formatter emitting single-line entries with status emojis."""

    PREFIX_MAP: dict[int, str] = {
        logging.DEBUG: "👍",
        logging.INFO: "👍",
        logging.WARNING: "⛔",
        logging.ERROR: "❌",
        logging.CRITICAL: "❌",
    }

    def get_prefix(self, levelno: int) -> str:
        """Return semantic emoji prefix for log level."""
        return self.PREFIX_MAP.get(levelno, "👍")

    def format(self, record: logging.LogRecord) -> str:
        """Format and sanitize record into a single log line."""
        prefix = self.get_prefix(record.levelno)
        raw_msg = record.getMessage()
        sanitized_msg = sanitize_log_message(raw_msg)
        return f"{prefix} [{record.levelname}] {record.name}: {sanitized_msg}"


# Alias for compatibility with external references
SemanticLogFormatter = SemanticFormatter


def setup_logging(level: int = logging.INFO, stream: TextIO | None = None) -> logging.Handler:
    """Configure root logger with SemanticFormatter."""
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(SemanticFormatter())
    root_logger = logging.getLogger()
    root_logger.setLevel(level)
    # Avoid duplicate handlers
    root_logger.handlers = [handler]
    return handler
