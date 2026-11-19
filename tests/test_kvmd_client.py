"""Comprehensive unit tests for KvmdClient, pixel-to-HID math, touch gestures, and SSRF guard."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import (
    KvmdUpstreamError,
    SSRFBlockedError,
    ValidationError,
)
from kvmd_mcp.kvmd_client import (
    KvmdClient,
    pixel_to_hid,
    validate_remote_msd_url,
)


class MockKvmdState:
    """Configurable state and request history for mock KVMD server."""

    def __init__(self) -> None:
        self.mouse_absolute: bool = True
        self.requests: list[dict[str, Any]] = []
        self.fail_atx: bool = False
        self.fail_msd: bool = False


@pytest.fixture
def mock_kvmd_state() -> MockKvmdState:
    return MockKvmdState()


@pytest.fixture
async def mock_kvmd_server(mock_kvmd_state: MockKvmdState) -> Any:
    """Create and start an in-memory aiohttp mock KVMD server."""
    app = web.Application()

    async def record_and_respond(request: web.Request) -> web.Response:
        body = await request.read()
        mock_kvmd_state.requests.append(
            {
                "method": request.method,
                "path": request.path,
                "query": dict(request.query),
                "headers": dict(request.headers),
                "body": body,
            }
        )

        path = request.path

        # System & Streamer / OCR
        if path == "/info":
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "version": "3.45",
                        "legacy": request.query.get("legacy"),
                        "fields": request.query.get("fields"),
                    },
                }
            )

        if path == "/streamer":
            return web.json_response({"ok": True, "result": {"streaming": True, "fps": 30}})

        if path == "/streamer/ocr":
            return web.json_response({"ok": True, "result": {"enabled": True, "langs": ["eng"]}})

        if path == "/streamer/snapshot":
            ocr_mode = request.query.get("ocr") == "1"
            if ocr_mode:
                return web.Response(
                    text="Extracted OCR Text Line 1\nExtracted OCR Text Line 2",
                    content_type="text/plain",
                )
            # Return synthetic 1x1 JPEG image bytes
            synthetic_jpeg = (
                b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x01\x00"
                b"H\x00H\x00\x00\xff\xdb\x00C\x00\xff\xd9"
            )
            return web.Response(body=synthetic_jpeg, content_type="image/jpeg")

        # HID Mouse & Keyboard
        if path == "/hid":
            return web.json_response(
                {
                    "ok": True,
                    "result": {
                        "mouse": {
                            "absolute": mock_kvmd_state.mouse_absolute,
                            "type": "usb_abs" if mock_kvmd_state.mouse_absolute else "usb_rel",
                        },
                        "keyboard": {"connected": True},
                    },
                }
            )

        if path == "/hid/keymaps":
            return web.json_response({"ok": True, "result": ["us", "uk", "de", "fr"]})

        if path in (
            "/hid/set_params",
            "/hid/reset",
            "/hid/print",
            "/hid/events/send_key",
            "/hid/events/send_shortcut",
            "/hid/events/send_mouse_button",
            "/hid/events/send_mouse_move",
            "/hid/events/send_mouse_relative",
            "/hid/events/send_mouse_wheel",
        ):
            return web.json_response({"ok": True, "result": None})

        # ATX Power
        if path == "/atx":
            return web.json_response({"ok": True, "result": {"power": True, "led": True}})

        if path in ("/atx/power", "/atx/click"):
            if mock_kvmd_state.fail_atx:
                return web.json_response(
                    {
                        "ok": False,
                        "result": {"error": "AtxTimeoutError", "error_msg": "ATX timeout"},
                    },
                    status=504,
                )
            return web.json_response({"ok": True, "result": None})

        # Virtual Media (MSD)
        if path == "/msd":
            return web.json_response({"ok": True, "result": {"connected": False, "image": None}})

        if path == "/msd/set_params":
            if mock_kvmd_state.fail_msd:
                return web.json_response(
                    {
                        "ok": False,
                        "result": {
                            "error": "MsdConnectedError",
                            "error_msg": "Cannot configure MSD while drive is connected",
                        },
                    },
                    status=409,
                )
            return web.json_response({"ok": True, "result": None})

        if path in ("/msd/set_connected", "/msd/write", "/msd/remove", "/msd/reset"):
            return web.json_response({"ok": True, "result": None})

        if path == "/msd/write_remote":
            ndjson_payload = (
                b'{"ok": true, "result": {"progress": 50}}\n'
                b'{"ok": true, "result": {"progress": 100, "complete": true}}\n'
            )
            return web.Response(body=ndjson_payload, content_type="application/x-ndjson")

        # GPIO & Switch
        if path == "/gpio":
            return web.json_response({"ok": True, "result": {"channels": {"ch1": 1, "ch2": 0}}})

        if path in ("/gpio/switch", "/gpio/pulse"):
            return web.json_response({"ok": True, "result": None})

        if path == "/switch":
            return web.json_response(
                {"ok": True, "result": {"active_port": 1, "ports": [1, 2, 3, 4]}}
            )

        if path in ("/switch/set_active", "/switch/atx/power", "/switch/atx/click"):
            return web.json_response({"ok": True, "result": None})

        return web.json_response(
            {
                "ok": False,
                "result": {"error": "NotFound", "error_msg": f"Path {path} not found"},
            },
            status=404,
        )

    # Register all routes with wildcard handler
    app.router.add_route("*", "/{tail:.*}", record_and_respond)

    server = TestServer(app)
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


@pytest.fixture
def client_factory(mock_kvmd_server: TestServer) -> Any:
    """Fixture providing a factory to create KvmdClient connected to mock server."""
    created_clients: list[KvmdClient] = []

    def _create(
        audit: AuditBus | None = None,
        config: ServerConfig | None = None,
    ) -> KvmdClient:
        cfg = config or ServerConfig()
        bus = audit or AuditBus()
        client = KvmdClient(
            config=cfg,
            audit=bus,
            session_factory=lambda: ClientSession(base_url=f"http://127.0.0.1:{mock_kvmd_server.port}"),
        )
        created_clients.append(client)
        return client

    yield _create

    for c in created_clients:
        if c._session and not c._session.closed:
            asyncio.run(c.close())


# =============================================================================
# 1. POSITIVE TESTS: Exact non-/api routes, snapshot/OCR, pixel math & touch
# =============================================================================


def test_positive_pixel_to_hid_coordinate_math() -> None:
    """Verify linear pixel-to-HID signed 16-bit MouseRange [-32768, 32767] mapping."""
    # Corners on 1920x1080
    assert pixel_to_hid(0, 0, 1920, 1080) == (-32768, -32768)
    assert pixel_to_hid(1919, 1079, 1920, 1080) == (32767, 32767)
    assert pixel_to_hid(1919, 0, 1920, 1080) == (32767, -32768)
    assert pixel_to_hid(0, 1079, 1920, 1080) == (-32768, 32767)

    # 1x1 screen degenerate edge-case
    assert pixel_to_hid(0, 0, 1, 1) == (0, 0)

    # Midpoints
    mid_x, mid_y = pixel_to_hid(960, 540, 1920, 1080)
    assert -100 <= mid_x <= 100
    assert -100 <= mid_y <= 100


@pytest.mark.asyncio
async def test_positive_exact_non_api_routes(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Against an in-memory mock kvmd server, verify exact non-/api paths and parameters."""
    client = client_factory()

    # 1. /info
    info = await client.get_info(fields=["version", "legacy"])
    assert info["ok"] is True
    assert info["result"]["version"] == "3.45"
    assert mock_kvmd_state.requests[-1]["path"] == "/info"
    assert mock_kvmd_state.requests[-1]["query"]["legacy"] == "0"
    assert mock_kvmd_state.requests[-1]["query"]["fields"] == "version,legacy"

    # 2. /streamer & /streamer/ocr
    streamer = await client.get_streamer()
    assert streamer["ok"] is True
    assert mock_kvmd_state.requests[-1]["path"] == "/streamer"

    ocr_st = await client.get_streamer_ocr()
    assert ocr_st["ok"] is True
    assert mock_kvmd_state.requests[-1]["path"] == "/streamer/ocr"

    # 3. /streamer/snapshot (JPEG bytes & OCR mode)
    jpeg_bytes = await client.get_streamer_snapshot(preview=True, preview_quality=75)
    assert isinstance(jpeg_bytes, bytes)
    assert jpeg_bytes.startswith(b"\xff\xd8")
    assert mock_kvmd_state.requests[-1]["path"] == "/streamer/snapshot"
    assert mock_kvmd_state.requests[-1]["query"]["preview"] == "1"
    assert mock_kvmd_state.requests[-1]["query"]["preview_quality"] == "75"

    ocr_text = await client.get_streamer_snapshot(ocr=True, ocr_langs="eng")
    assert isinstance(ocr_text, str)
    assert "Extracted OCR Text" in ocr_text
    assert mock_kvmd_state.requests[-1]["path"] == "/streamer/snapshot"
    assert mock_kvmd_state.requests[-1]["query"]["ocr"] == "1"
    assert mock_kvmd_state.requests[-1]["query"]["ocr_langs"] == "eng"

    # 4. /hid/events/send_mouse_move
    await client.send_mouse_move(to_x=100, to_y=-200)
    assert mock_kvmd_state.requests[-1]["path"] == "/hid/events/send_mouse_move"
    assert mock_kvmd_state.requests[-1]["query"] == {"to_x": "100", "to_y": "-200"}

    # 5. /atx/power
    await client.atx_power(action="on", wait=True)
    assert mock_kvmd_state.requests[-1]["path"] == "/atx/power"
    assert mock_kvmd_state.requests[-1]["query"] == {"action": "on", "wait": "1"}

    # 6. /msd/set_params
    await client.msd_set_params(image="test.iso", cdrom=True, rw=False)
    assert mock_kvmd_state.requests[-1]["path"] == "/msd/set_params"
    assert mock_kvmd_state.requests[-1]["query"] == {"image": "test.iso", "cdrom": "1", "rw": "0"}

    # 7. /gpio/pulse
    await client.gpio_pulse(channel=2, delay=0.5, wait=True)
    assert mock_kvmd_state.requests[-1]["path"] == "/gpio/pulse"
    assert mock_kvmd_state.requests[-1]["query"] == {"channel": "2", "delay": "0.5", "wait": "1"}

    # 8. /switch/set_active
    await client.switch_set_active(port=3)
    assert mock_kvmd_state.requests[-1]["path"] == "/switch/set_active"
    assert mock_kvmd_state.requests[-1]["query"] == {"port": "3"}

    # 9. /hid/print text body capped at 4096
    await client.hid_print(text="echo hello world", keymap="us")
    assert mock_kvmd_state.requests[-1]["path"] == "/hid/print"
    assert mock_kvmd_state.requests[-1]["body"] == b"echo hello world"
    assert mock_kvmd_state.requests[-1]["query"]["keymap"] == "us"

    # 10. /msd/write binary body
    await client.msd_write(image="firmware.bin", data=b"\x00\x01\x02\x03", remove_incomplete=True)
    assert mock_kvmd_state.requests[-1]["path"] == "/msd/write"
    assert mock_kvmd_state.requests[-1]["body"] == b"\x00\x01\x02\x03"
    assert mock_kvmd_state.requests[-1]["query"]["image"] == "firmware.bin"
    assert mock_kvmd_state.requests[-1]["query"]["remove_incomplete"] == "1"

    await client.close()


@pytest.mark.asyncio
async def test_positive_touch_swipe_interpolation(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify touch_swipe sends interpolated moves bracketed by left button press and release."""
    client = client_factory()
    mock_kvmd_state.requests.clear()

    # Swipe from (100, 100) to (500, 500) on 1000x1000 with 4 steps and 80ms duration
    await client.touch_swipe(
        start_x=100,
        start_y=100,
        end_x=500,
        end_y=500,
        width=1000,
        height=1000,
        duration_ms=80,
        steps=4,
    )

    req_paths = [r["path"] for r in mock_kvmd_state.requests]

    # Pre-check GET /hid
    assert req_paths[0] == "/hid"

    # Initial move to start position
    assert req_paths[1] == "/hid/events/send_mouse_move"

    # Left button down
    assert req_paths[2] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[2]["query"] == {"button": "left", "state": "1"}

    # 4 interpolated moves
    move_requests = [
        r for r in mock_kvmd_state.requests[3:-1] if r["path"] == "/hid/events/send_mouse_move"
    ]
    assert len(move_requests) == 4

    # Final left button up in finally block
    assert req_paths[-1] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[-1]["query"] == {"button": "left", "state": "0"}

    await client.close()


@pytest.mark.asyncio
async def test_positive_touch_tap_and_long_press(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify touch_tap and touch_long_press bracket left button down and up."""
    client = client_factory()
    mock_kvmd_state.requests.clear()

    # Tap
    await client.touch_tap(x=200, y=300, width=1920, height=1080, hold_ms=100)
    assert mock_kvmd_state.requests[0]["path"] == "/hid"
    assert mock_kvmd_state.requests[1]["path"] == "/hid/events/send_mouse_move"
    assert mock_kvmd_state.requests[2]["path"] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[2]["query"] == {"button": "left", "state": "1"}
    assert mock_kvmd_state.requests[3]["path"] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[3]["query"] == {"button": "left", "state": "0"}

    mock_kvmd_state.requests.clear()

    # Long press
    await client.touch_long_press(x=500, y=600, width=1920, height=1080, hold_ms=100)
    assert mock_kvmd_state.requests[0]["path"] == "/hid"
    assert mock_kvmd_state.requests[1]["path"] == "/hid/events/send_mouse_move"
    assert mock_kvmd_state.requests[2]["path"] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[2]["query"] == {"button": "left", "state": "1"}
    assert mock_kvmd_state.requests[3]["path"] == "/hid/events/send_mouse_button"
    assert mock_kvmd_state.requests[3]["query"] == {"button": "left", "state": "0"}

    await client.close()


# =============================================================================
# 2. NEGATIVE / SECURITY TESTS: SSRF blocking, relative mouse, msd_ro guard
# =============================================================================


@pytest.mark.asyncio
async def test_negative_ssrf_blocking_suite() -> None:
    """Verify validate_remote_msd_url blocks SSRF attack vectors and publishes SECURITY_BLOCK."""
    audit = AuditBus()

    # Test cases: (URL, mock_dns_resolver_return, expected_reason_keyword)
    blocked_cases: list[tuple[str, list[str] | None, str]] = [
        ("file:///etc/passwd", None, "scheme"),
        ("ftp://example.com/test.iso", None, "scheme"),
        ("http://user:password@example.com/test.iso", None, "credentials"),
        ("http://127.0.0.1/iso", None, "Loopback"),
        ("http://127.0.0.2:8080/image.iso", None, "Loopback"),
        ("http://169.254.169.254/latest/meta-data/", None, "forbidden"),
        ("http://[::1]/iso", None, "Loopback"),
        ("http://[::ffff:127.0.0.1]/test.iso", None, "Loopback"),
        ("http://[::ffff:169.254.169.254]/meta", None, "forbidden"),
        ("http://[fc00::1]/test.iso", None, "forbidden"),
        ("http://[fd12:3456:789a::1]/test.iso", None, "forbidden"),
        ("http://internal.company.corp/disk.iso", ["192.168.1.1"], "forbidden"),
        ("http://dns-loopback.example.org/test.iso", ["127.0.0.1"], "Loopback"),
    ]

    for url, resolved_addrs, keyword in blocked_cases:
        resolver = (lambda h: resolved_addrs) if resolved_addrs is not None else None
        with pytest.raises(SSRFBlockedError) as exc_info:
            await validate_remote_msd_url(
                url, allow_private=False, resolver=resolver, audit=audit
            )
        assert keyword.lower() in str(exc_info.value).lower(), (
            f"Failed keyword '{keyword}' in {exc_info.value}"
        )

    # Verify audit bus received SECURITY_BLOCK entries for all blocked attempts
    security_events = audit.recent(limit=100, category="SECURITY_BLOCK")
    assert len(security_events) == len(blocked_cases)
    for ev in security_events:
        assert ev["severity"] == "error"
        assert ev["category"] == "SECURITY_BLOCK"


@pytest.mark.asyncio
async def test_negative_relative_mouse_touch_reject(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify touch gestures fail fast with HidModeMismatchError when mouse is not absolute."""
    mock_kvmd_state.mouse_absolute = False
    client = client_factory()

    with pytest.raises(KvmdUpstreamError) as exc_tap:
        await client.touch_tap(100, 100, 1920, 1080)
    assert exc_tap.value.status == 409
    assert exc_tap.value.error_type == "HidModeMismatchError"
    assert "absolute" in exc_tap.value.message

    with pytest.raises(KvmdUpstreamError) as exc_swipe:
        await client.touch_swipe(100, 100, 200, 200, 1920, 1080)
    assert exc_swipe.value.status == 409
    assert exc_swipe.value.error_type == "HidModeMismatchError"

    await client.close()


@pytest.mark.asyncio
async def test_negative_msd_ro_guard_unconditionally_sends_rw_zero(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify msd_select_ro unconditionally passes rw=0 and never rw=1."""
    client = client_factory()
    mock_kvmd_state.requests.clear()

    await client.msd_select_ro(image="read_only_disk.iso", cdrom=True)
    assert len(mock_kvmd_state.requests) == 1
    assert mock_kvmd_state.requests[0]["path"] == "/msd/set_params"
    assert mock_kvmd_state.requests[0]["query"]["image"] == "read_only_disk.iso"
    assert mock_kvmd_state.requests[0]["query"]["rw"] == "0"
    assert mock_kvmd_state.requests[0]["query"]["cdrom"] == "1"

    await client.close()


def test_negative_validations_and_coordinate_bounds() -> None:
    """Verify parameter validations on ATX actions, click buttons, text lengths, and coordinates."""
    # pixel_to_hid bounds
    with pytest.raises(ValidationError) as exc1:
        pixel_to_hid(-1, 0, 1920, 1080)
    assert exc1.value.field == "x"

    with pytest.raises(ValidationError) as exc2:
        pixel_to_hid(1920, 0, 1920, 1080)
    assert exc2.value.field == "x"

    with pytest.raises(ValidationError) as exc3:
        pixel_to_hid(0, 1080, 1920, 1080)
    assert exc3.value.field == "y"

    with pytest.raises(ValidationError) as exc4:
        pixel_to_hid(0, 0, 0, 1080)
    assert exc4.value.field == "dimensions"


@pytest.mark.asyncio
async def test_negative_client_param_validations(client_factory: Any) -> None:
    """Verify invalid ATX parameters and oversized hid_print payloads raise ValidationError."""
    client = client_factory()

    # Invalid ATX power action
    with pytest.raises(ValidationError) as exc_atx_act:
        await client.atx_power("destroy")
    assert exc_atx_act.value.field == "action"

    # Invalid ATX click button
    with pytest.raises(ValidationError) as exc_atx_btn:
        await client.atx_click("eject")
    assert exc_atx_btn.value.field == "button"

    # hid_print > 4096 characters
    oversized = "A" * 4097
    with pytest.raises(ValidationError) as exc_print:
        await client.hid_print(text=oversized)
    assert exc_print.value.field == "text"
    assert "4096" in exc_print.value.message

    await client.close()


# =============================================================================
# 3. BOUNDARY TESTS: CancelledError button release, 409 error mapping, failsafe
# =============================================================================


@pytest.mark.asyncio
async def test_boundary_touch_swipe_cancelled_error_button_up_guarantee(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify cancelling touch_swipe guarantees left button release via finally block."""
    client = client_factory()
    mock_kvmd_state.requests.clear()

    # Launch a longer swipe task
    swipe_task = asyncio.create_task(
        client.touch_swipe(
            start_x=100,
            start_y=100,
            end_x=900,
            end_y=900,
            width=1000,
            height=1000,
            duration_ms=1000,
            steps=20,
        )
    )

    # Allow task to start and press left button
    await asyncio.sleep(0.05)
    assert any(
        r["path"] == "/hid/events/send_mouse_button" and r["query"].get("state") == "1"
        for r in mock_kvmd_state.requests
    )

    # Cancel task mid-flight
    swipe_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await swipe_task

    # Verify that left button release was executed in finally block despite cancellation
    button_releases = [
        r
        for r in mock_kvmd_state.requests
        if r["path"] == "/hid/events/send_mouse_button" and r["query"].get("state") == "0"
    ]
    assert len(button_releases) >= 1
    assert button_releases[-1]["query"] == {"button": "left", "state": "0"}

    await client.close()


@pytest.mark.asyncio
async def test_boundary_upstream_409_msd_connected_error_mapping(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify kvmd 409 MsdConnectedError translates to KvmdUpstreamError and logs to AuditBus."""
    audit = AuditBus()
    client = client_factory(audit=audit)
    mock_kvmd_state.fail_msd = True

    with pytest.raises(KvmdUpstreamError) as exc_info:
        await client.msd_set_params(image="locked.iso")

    assert exc_info.value.status == 409
    assert exc_info.value.error_type == "MsdConnectedError"
    assert "Cannot configure MSD while drive is connected" in exc_info.value.message

    # Verify AuditBus recorded the upstream error
    events = audit.recent(limit=10, category="KVMD_ERROR")
    assert len(events) == 1
    assert events[0]["severity"] == "error"
    assert events[0]["detail"]["status"] == 409
    assert events[0]["detail"]["error"] == "MsdConnectedError"

    await client.close()


@pytest.mark.asyncio
async def test_boundary_reset_hid_failsafe_unreachable_and_successful(
    client_factory: Any,
) -> None:
    """Verify reset_hid_failsafe returns False when unreachable and True when healthy."""
    audit = AuditBus()

    # 1. Unreachable socket / server
    bad_client = KvmdClient(
        config=ServerConfig(kvmd_unix="/tmp/nonexistent_kvmd_socket_test.sock"),
        audit=audit,
        session_factory=lambda: ClientSession(base_url="http://127.0.0.1:1"),  # Nothing listening
    )
    result_fail = await bad_client.reset_hid_failsafe()
    assert result_fail is False
    await bad_client.close()

    events_fail = audit.recent(limit=10, category="HID_FAILSAFE_RESET")
    assert len(events_fail) == 1
    assert events_fail[0]["severity"] == "warning"
    assert events_fail[0]["detail"]["success"] is False

    # 2. Healthy mock server
    audit.clear()
    good_client = client_factory(audit=audit)
    result_ok = await good_client.reset_hid_failsafe()
    assert result_ok is True
    await good_client.close()

    events_ok = audit.recent(limit=10, category="HID_FAILSAFE_RESET")
    assert len(events_ok) == 1
    assert events_ok[0]["severity"] == "info"
    assert events_ok[0]["detail"]["success"] is True


@pytest.mark.asyncio
async def test_boundary_msd_write_remote_ndjson_and_allow_private(
    client_factory: Any, mock_kvmd_state: MockKvmdState
) -> None:
    """Verify msd_write_remote parses ndjson stream and allow_private permits local destinations."""
    audit = AuditBus()
    # Configure with allow_private_msd_urls=True
    cfg = ServerConfig(allow_private_msd_urls=True)
    client = client_factory(audit=audit, config=cfg)

    # Calling with a private URL (192.168.1.50) is allowed because allow_private=True
    res = await client.msd_write_remote(
        url="http://192.168.1.50/iso/ubuntu.iso", image="ubuntu.iso"
    )
    assert isinstance(res, list)
    assert len(res) == 2
    assert res[0]["result"]["progress"] == 50
    assert res[1]["result"]["complete"] is True

    assert mock_kvmd_state.requests[-1]["path"] == "/msd/write_remote"
    assert mock_kvmd_state.requests[-1]["query"]["url"] == "http://192.168.1.50/iso/ubuntu.iso"

    await client.close()
