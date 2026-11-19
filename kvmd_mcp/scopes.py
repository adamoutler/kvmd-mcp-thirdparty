"""Capability scope catalog, validation, and expansion for kvmd-mcp."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from kvmd_mcp.errors import ValidationError


@dataclass(frozen=True)
class ScopeSpec:
    """Specification of an MCP capability scope."""

    slug: str
    title: str
    description: str
    default_checked: bool = True
    implies: tuple[str, ...] = ()


ALL_SCOPES: tuple[str, ...] = (
    "vision",
    "ocr",
    "mouse",
    "keyboard",
    "touch",
    "atx",
    "msd_ro",
    "msd_rwd",
    "gpio",
    "switch",
    "hid_config",
    "system",
)

DEFAULT_SCOPES: tuple[str, ...] = ALL_SCOPES

SCOPE_CATALOG: dict[str, ScopeSpec] = {
    "vision": ScopeSpec(
        slug="vision",
        title="Video Stream & Screenshots",
        description="Access live MJPEG/WebRTC video streams and capture frame buffer snapshots",
        default_checked=True,
    ),
    "ocr": ScopeSpec(
        slug="ocr",
        title="Screen OCR",
        description="Extract text and bounding boxes from current screen video frames",
        default_checked=True,
    ),
    "mouse": ScopeSpec(
        slug="mouse",
        title="Mouse Control",
        description="Send mouse movements, clicks, wheel scrolls, and absolute positioning",
        default_checked=True,
    ),
    "keyboard": ScopeSpec(
        slug="keyboard",
        title="Keyboard Input",
        description="Send single keystrokes, key combinations, and text typing sequences",
        default_checked=True,
    ),
    "touch": ScopeSpec(
        slug="touch",
        title="Touch Input",
        description="Emulate single and multi-touch gestures and coordinate events",
        default_checked=True,
    ),
    "atx": ScopeSpec(
        slug="atx",
        title="Power & Reset (ATX)",
        description="Control ATX power button, reset button, and read hardware power state",
        default_checked=True,
    ),
    "msd_ro": ScopeSpec(
        slug="msd_ro",
        title="Virtual Media (Read-Only)",
        description="Mount and view status of read-only virtual CD-ROM/flash drives",
        default_checked=True,
    ),
    "msd_rwd": ScopeSpec(
        slug="msd_rwd",
        title="Virtual Media (Read-Write / Download)",
        description="Mount read-write virtual flash drives and download disk images from URLs",
        default_checked=True,
        implies=("msd_ro",),
    ),
    "gpio": ScopeSpec(
        slug="gpio",
        title="GPIO Channels",
        description="Inspect and trigger configured GPIO pins and relays",
        default_checked=True,
    ),
    "switch": ScopeSpec(
        slug="switch",
        title="HDMI / USB Switches",
        description="Select active HDMI video inputs and USB matrix routes",
        default_checked=True,
    ),
    "hid_config": ScopeSpec(
        slug="hid_config",
        title="HID Configuration",
        description="Read and modify keyboard/mouse HID emulation settings and layouts",
        default_checked=True,
    ),
    "system": ScopeSpec(
        slug="system",
        title="PiKVM System Health",
        description="Inspect system health, temperature, uptime, and daemon status",
        default_checked=True,
    ),
}


def expand_scopes(scopes: Iterable[str]) -> frozenset[str]:
    """Expand scopes including implied dependencies (e.g. msd_rwd implies msd_ro)."""
    expanded: set[str] = set()
    for s in scopes:
        expanded.add(s)
        spec = SCOPE_CATALOG.get(s)
        if spec is not None and spec.implies:
            expanded.update(spec.implies)
        elif s == "msd_rwd":
            expanded.add("msd_ro")
    return frozenset(expanded)


def validate_scopes(scopes: Iterable[str]) -> tuple[str, ...]:
    """Validate scopes against ALL_SCOPES.

    Raises ValidationError if scopes is empty or contains an unknown scope.
    Returns the validated scopes ordered canonically according to ALL_SCOPES.
    """
    scope_list = list(scopes)
    if not scope_list:
        raise ValidationError("scopes", "Scope list cannot be empty")

    requested_set: set[str] = set()
    for s in scope_list:
        if s not in SCOPE_CATALOG:
            raise ValidationError("scopes", f"Unknown scope: '{s}'")
        requested_set.add(s)

    # Return ordered canonically according to ALL_SCOPES
    return tuple(s for s in ALL_SCOPES if s in requested_set)
