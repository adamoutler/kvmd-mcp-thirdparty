"""12-scope MCP tool registry and dispatcher for PiKVM operations."""

from __future__ import annotations

import base64
import io
import json
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable

from PIL import Image

from kvmd_mcp.errors import ValidationError
from kvmd_mcp.kvmd_client import KvmdClient, pixel_to_hid
from kvmd_mcp.scopes import ALL_SCOPES, expand_scopes


@dataclass(frozen=True)
class ToolSpec:
    """Specification of an MCP tool, its required scope, schema, and handler."""

    name: str
    required_scope: str
    description: str
    input_schema: dict[str, Any]
    is_hid: bool
    handler: Callable[[KvmdClient, dict[str, Any]], Awaitable[Any]]


# =============================================================================
# Tool Handlers
# =============================================================================

# --- Vision ---


async def _handle_screenshot(kvmd: KvmdClient, args: dict[str, Any]) -> list[dict[str, Any]]:
    preview = args.get("preview", False)
    quality = args.get("quality")
    max_width = args.get("max_width")
    max_height = args.get("max_height")

    jpeg_bytes = await kvmd.get_streamer_snapshot(
        preview=preview,
        preview_quality=quality,
        preview_max_width=max_width,
        preview_max_height=max_height,
    )

    if not isinstance(jpeg_bytes, bytes):
        jpeg_bytes = b""

    width = 1920
    height = 1080
    if jpeg_bytes:
        try:
            with Image.open(io.BytesIO(jpeg_bytes)) as img:
                width, height = img.size
        except Exception:
            pass

    b64_data = base64.b64encode(jpeg_bytes).decode("ascii")
    metadata = json.dumps({"width": width, "height": height, "online": True, "format": "jpeg"})

    return [
        {"type": "image", "data": b64_data, "mimeType": "image/jpeg"},
        {"type": "text", "text": metadata},
    ]


async def _handle_video_state(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.get_streamer()


# --- OCR ---


async def _handle_ocr(kvmd: KvmdClient, args: dict[str, Any]) -> list[dict[str, Any]]:
    langs = args.get("langs", "eng")
    left = args.get("left")
    top = args.get("top")
    right = args.get("right")
    bottom = args.get("bottom")

    res = await kvmd.get_streamer_snapshot(
        ocr=True,
        ocr_langs=langs,
        ocr_left=left,
        ocr_top=top,
        ocr_right=right,
        ocr_bottom=bottom,
    )
    text = res if isinstance(res, str) else str(res)
    return [{"type": "text", "text": text}]


# --- Mouse ---


async def _handle_mouse_move(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    if "x" in args and "y" in args:
        x = int(args["x"])
        y = int(args["y"])
        width = int(args.get("width", 1920))
        height = int(args.get("height", 1080))
        to_x, to_y = pixel_to_hid(x, y, width, height)
        return await kvmd.send_mouse_move(to_x, to_y)

    delta_x = int(args.get("delta_x", 0))
    delta_y = int(args.get("delta_y", 0))
    if not (-127 <= delta_x <= 127):
        raise ValidationError("delta_x", f"Relative delta_x {delta_x} out of range [-127, 127]")
    if not (-127 <= delta_y <= 127):
        raise ValidationError("delta_y", f"Relative delta_y {delta_y} out of range [-127, 127]")
    return await kvmd.send_mouse_relative(delta_x, delta_y)


async def _handle_mouse_click(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    button = str(args.get("button", "left"))
    state = args.get("state")
    return await kvmd.send_mouse_button(button=button, state=state)


async def _handle_mouse_scroll(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    delta_x = int(args.get("delta_x", 0))
    delta_y = int(args.get("delta_y", 0))
    return await kvmd.send_mouse_wheel(delta_x=delta_x, delta_y=delta_y)


async def _handle_mouse_drag(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    start_x = int(args["start_x"])
    start_y = int(args["start_y"])
    end_x = int(args["end_x"])
    end_y = int(args["end_y"])
    width = int(args.get("width", 1920))
    height = int(args.get("height", 1080))
    duration_ms = int(args.get("duration_ms", 300))
    steps = int(args.get("steps", 12))

    await kvmd.touch_swipe(
        start_x=start_x,
        start_y=start_y,
        end_x=end_x,
        end_y=end_y,
        width=width,
        height=height,
        duration_ms=duration_ms,
        steps=steps,
    )
    return {"ok": True, "result": "drag_completed"}


# --- Keyboard ---


async def _handle_keyboard_type(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    text = str(args.get("text", ""))
    keymap = args.get("keymap")
    slow = args.get("slow", False)
    return await kvmd.hid_print(text=text, keymap=keymap, slow=slow)


async def _handle_keyboard_key(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    key = str(args.get("key", ""))
    state = args.get("state")
    return await kvmd.send_key(key=key, state=state)


async def _handle_keyboard_shortcut(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    keys = args.get("keys", [])
    if isinstance(keys, str):
        keys = [keys]
    return await kvmd.send_shortcut(keys=keys)


async def _handle_hid_reset(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.hid_reset()


# --- Touch ---


async def _handle_touch_tap(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    x = int(args["x"])
    y = int(args["y"])
    width = int(args.get("width", 1920))
    height = int(args.get("height", 1080))
    hold_ms = int(args.get("hold_ms", 100))
    await kvmd.touch_tap(x=x, y=y, width=width, height=height, hold_ms=hold_ms)
    return {"ok": True, "result": "tap_completed"}


async def _handle_touch_long_press(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    x = int(args["x"])
    y = int(args["y"])
    width = int(args.get("width", 1920))
    height = int(args.get("height", 1080))
    hold_ms = int(args.get("hold_ms", 600))
    await kvmd.touch_long_press(x=x, y=y, width=width, height=height, hold_ms=hold_ms)
    return {"ok": True, "result": "long_press_completed"}


async def _handle_touch_swipe(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    start_x = int(args["start_x"])
    start_y = int(args["start_y"])
    end_x = int(args["end_x"])
    end_y = int(args["end_y"])
    width = int(args.get("width", 1920))
    height = int(args.get("height", 1080))
    duration_ms = int(args.get("duration_ms", 300))
    steps = int(args.get("steps", 12))
    await kvmd.touch_swipe(
        start_x=start_x,
        start_y=start_y,
        end_x=end_x,
        end_y=end_y,
        width=width,
        height=height,
        duration_ms=duration_ms,
        steps=steps,
    )
    return {"ok": True, "result": "swipe_completed"}


# --- ATX ---


async def _handle_atx_state(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.get_atx()


async def _handle_atx_power(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    action = str(args.get("action", ""))
    wait = args.get("wait", False)
    return await kvmd.atx_power(action=action, wait=wait)


async def _handle_atx_click(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    button = str(args.get("button", "power"))
    wait = args.get("wait", False)
    return await kvmd.atx_click(button=button, wait=wait)


# --- MSD RO ---


async def _handle_msd_state(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.get_msd()


async def _handle_msd_select_ro(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    image = str(args.get("image", ""))
    cdrom = args.get("cdrom", True)
    return await kvmd.msd_select_ro(image=image, cdrom=cdrom)


async def _handle_msd_connect(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    connected = bool(args.get("connected", True))
    return await kvmd.msd_set_connected(connected=connected)


# --- MSD RWD ---


async def _handle_msd_upload_url(kvmd: KvmdClient, args: dict[str, Any]) -> Any:
    url = str(args.get("url", ""))
    image = args.get("image")
    prefix = args.get("prefix")
    timeout = args.get("timeout")
    return await kvmd.msd_write_remote(url=url, image=image, prefix=prefix, timeout=timeout)


async def _handle_msd_upload_base64(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    image = str(args.get("image", ""))
    b64_data = str(args.get("data", ""))
    prefix = args.get("prefix")

    try:
        raw_bytes = base64.b64decode(b64_data)
    except Exception as exc:
        raise ValidationError("data", f"Invalid base64 encoding: {exc}") from exc

    if len(raw_bytes) > 16 * 1024 * 1024:
        raise ValidationError(
            "data", f"Base64 image size ({len(raw_bytes)} bytes) exceeds 16 MiB limit"
        )

    return await kvmd.msd_write(image=image, data=raw_bytes, prefix=prefix)


async def _handle_msd_select_rw(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    image = str(args.get("image", ""))
    cdrom = args.get("cdrom", False)
    return await kvmd.msd_set_params(image=image, cdrom=cdrom, rw=1)


async def _handle_msd_remove(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    image = str(args.get("image", ""))
    return await kvmd.msd_remove(image=image)


async def _handle_msd_reset(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.msd_reset()


# --- GPIO ---


async def _handle_gpio_state(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.get_gpio()


async def _handle_gpio_switch(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    channel = args.get("channel", "")
    state = args.get("state", False)
    wait = args.get("wait", False)
    return await kvmd.gpio_switch(channel=channel, state=state, wait=wait)


async def _handle_gpio_pulse(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    channel = args.get("channel", "")
    delay = args.get("delay", 0.5)
    wait = args.get("wait", False)
    return await kvmd.gpio_pulse(channel=channel, delay=delay, wait=wait)


# --- Switch ---


async def _handle_switch_state(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.get_switch()


async def _handle_switch_select_port(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    port = args.get("port", "")
    return await kvmd.switch_set_active(port=port)


async def _handle_switch_atx(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    port = args.get("port", "")
    action = args.get("action")
    button = args.get("button")
    if action is not None:
        return await kvmd.switch_atx_power(port=port, action=action)
    if button is not None:
        return await kvmd.switch_atx_click(port=port, button=button)
    raise ValidationError("action", "Either 'action' or 'button' must be specified for switch ATX")


# --- HID Config ---


async def _handle_hid_set_params(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    return await kvmd.hid_set_params(
        mouse_output=args.get("mouse_output"),
        keyboard_output=args.get("keyboard_output"),
        jiggler=args.get("jiggler"),
    )


# --- System ---


async def _handle_system_info(kvmd: KvmdClient, args: dict[str, Any]) -> dict[str, Any]:
    fields = args.get("fields")
    return await kvmd.get_info(fields=fields)


# =============================================================================
# Tool Registry Map
# =============================================================================

TOOL_REGISTRY: dict[str, ToolSpec] = {
    # Vision
    "pikvm_screenshot": ToolSpec(
        name="pikvm_screenshot",
        required_scope="vision",
        description="Capture live video screen snapshot as JPEG image and dimensions metadata",
        input_schema={
            "type": "object",
            "properties": {
                "preview": {"type": "boolean", "description": "Request lower quality preview"},
                "quality": {"type": "integer", "description": "JPEG quality 1-100"},
                "max_width": {"type": "integer", "description": "Max image width in pixels"},
                "max_height": {"type": "integer", "description": "Max image height in pixels"},
            },
        },
        is_hid=False,
        handler=_handle_screenshot,
    ),
    "pikvm_video_state": ToolSpec(
        name="pikvm_video_state",
        required_scope="vision",
        description="Read live video streamer status, resolution, and frame rate",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_video_state,
    ),
    # OCR
    "pikvm_ocr": ToolSpec(
        name="pikvm_ocr",
        required_scope="ocr",
        description="Perform Optical Character Recognition on the screen or cropped region",
        input_schema={
            "type": "object",
            "properties": {
                "langs": {"type": "string", "description": "OCR languages (e.g. 'eng')"},
                "left": {"type": "integer", "description": "Crop left pixel boundary"},
                "top": {"type": "integer", "description": "Crop top pixel boundary"},
                "right": {"type": "integer", "description": "Crop right pixel boundary"},
                "bottom": {"type": "integer", "description": "Crop bottom pixel boundary"},
            },
        },
        is_hid=False,
        handler=_handle_ocr,
    ),
    # Mouse
    "pikvm_mouse_move": ToolSpec(
        name="pikvm_mouse_move",
        required_scope="mouse",
        description="Move mouse to absolute pixel coordinates or send relative delta offsets",
        input_schema={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Target pixel X coordinate"},
                "y": {"type": "integer", "description": "Target pixel Y coordinate"},
                "width": {"type": "integer", "description": "Screen width in pixels (def 1920)"},
                "height": {"type": "integer", "description": "Screen height in pixels (def 1080)"},
                "delta_x": {"type": "integer", "description": "Relative delta X [-127..127]"},
                "delta_y": {"type": "integer", "description": "Relative delta Y [-127..127]"},
            },
        },
        is_hid=True,
        handler=_handle_mouse_move,
    ),
    "pikvm_mouse_click": ToolSpec(
        name="pikvm_mouse_click",
        required_scope="mouse",
        description="Click, press, or release a mouse button",
        input_schema={
            "type": "object",
            "properties": {
                "button": {
                    "type": "string",
                    "enum": ["left", "right", "middle", "up", "down"],
                    "description": "Mouse button",
                },
                "state": {
                    "type": "boolean",
                    "description": "True for button press, False for release, omit for click",
                },
            },
            "required": ["button"],
        },
        is_hid=True,
        handler=_handle_mouse_click,
    ),
    "pikvm_mouse_scroll": ToolSpec(
        name="pikvm_mouse_scroll",
        required_scope="mouse",
        description="Scroll mouse wheel horizontally or vertically",
        input_schema={
            "type": "object",
            "properties": {
                "delta_x": {"type": "integer", "description": "Horizontal scroll amount"},
                "delta_y": {"type": "integer", "description": "Vertical scroll amount"},
            },
        },
        is_hid=True,
        handler=_handle_mouse_scroll,
    ),
    "pikvm_mouse_drag": ToolSpec(
        name="pikvm_mouse_drag",
        required_scope="mouse",
        description="Perform a mouse drag operation from start to end pixel coordinates",
        input_schema={
            "type": "object",
            "properties": {
                "start_x": {"type": "integer", "description": "Starting pixel X coordinate"},
                "start_y": {"type": "integer", "description": "Starting pixel Y coordinate"},
                "end_x": {"type": "integer", "description": "Ending pixel X coordinate"},
                "end_y": {"type": "integer", "description": "Ending pixel Y coordinate"},
                "width": {"type": "integer", "description": "Screen width in pixels"},
                "height": {"type": "integer", "description": "Screen height in pixels"},
                "duration_ms": {"type": "integer", "description": "Duration in ms (80-3000)"},
                "steps": {"type": "integer", "description": "Interpolation steps (2-40)"},
            },
            "required": ["start_x", "start_y", "end_x", "end_y"],
        },
        is_hid=True,
        handler=_handle_mouse_drag,
    ),
    # Keyboard
    "pikvm_keyboard_type": ToolSpec(
        name="pikvm_keyboard_type",
        required_scope="keyboard",
        description="Type text string via simulated USB keyboard (max 4096 characters)",
        input_schema={
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Text to type"},
                "keymap": {"type": "string", "description": "Target keymap (e.g. 'us')"},
                "slow": {"type": "boolean", "description": "Type with small delay between keys"},
            },
            "required": ["text"],
        },
        is_hid=True,
        handler=_handle_keyboard_type,
    ),
    "pikvm_keyboard_key": ToolSpec(
        name="pikvm_keyboard_key",
        required_scope="keyboard",
        description="Send single key press or release event",
        input_schema={
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Key name or USB HID keycode"},
                "state": {
                    "type": "boolean",
                    "description": "True for down, False for up, omit for stroke",
                },
            },
            "required": ["key"],
        },
        is_hid=True,
        handler=_handle_keyboard_key,
    ),
    "pikvm_keyboard_shortcut": ToolSpec(
        name="pikvm_keyboard_shortcut",
        required_scope="keyboard",
        description="Send multi-key shortcut sequence (e.g. ['Control_L', 'Alt_L', 'Delete'])",
        input_schema={
            "type": "object",
            "properties": {
                "keys": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of key names to press and release in combination",
                }
            },
            "required": ["keys"],
        },
        is_hid=True,
        handler=_handle_keyboard_shortcut,
    ),
    "pikvm_hid_reset": ToolSpec(
        name="pikvm_hid_reset",
        required_scope="keyboard",
        description="Reset keyboard and mouse states to release any stuck keys or buttons",
        input_schema={"type": "object", "properties": {}},
        is_hid=True,
        handler=_handle_hid_reset,
    ),
    # Touch
    "pikvm_touch_tap": ToolSpec(
        name="pikvm_touch_tap",
        required_scope="touch",
        description="Synthesize touch tap at pixel coordinates (requires absolute mouse mode)",
        input_schema={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Touch X pixel coordinate"},
                "y": {"type": "integer", "description": "Touch Y pixel coordinate"},
                "width": {"type": "integer", "description": "Screen width in pixels"},
                "height": {"type": "integer", "description": "Screen height in pixels"},
                "hold_ms": {"type": "integer", "description": "Tap duration in ms (100-5000)"},
            },
            "required": ["x", "y"],
        },
        is_hid=True,
        handler=_handle_touch_tap,
    ),
    "pikvm_touch_long_press": ToolSpec(
        name="pikvm_touch_long_press",
        required_scope="touch",
        description="Synthesize touch long press at pixel coordinates",
        input_schema={
            "type": "object",
            "properties": {
                "x": {"type": "integer", "description": "Touch X pixel coordinate"},
                "y": {"type": "integer", "description": "Touch Y pixel coordinate"},
                "width": {"type": "integer", "description": "Screen width in pixels"},
                "height": {"type": "integer", "description": "Screen height in pixels"},
                "hold_ms": {"type": "integer", "description": "Hold duration in ms (100-5000)"},
            },
            "required": ["x", "y"],
        },
        is_hid=True,
        handler=_handle_touch_long_press,
    ),
    "pikvm_touch_swipe": ToolSpec(
        name="pikvm_touch_swipe",
        required_scope="touch",
        description="Synthesize multi-step swipe gesture across screen coordinates",
        input_schema={
            "type": "object",
            "properties": {
                "start_x": {"type": "integer", "description": "Swipe start X coordinate"},
                "start_y": {"type": "integer", "description": "Swipe start Y coordinate"},
                "end_x": {"type": "integer", "description": "Swipe end X coordinate"},
                "end_y": {"type": "integer", "description": "Swipe end Y coordinate"},
                "width": {"type": "integer", "description": "Screen width in pixels"},
                "height": {"type": "integer", "description": "Screen height in pixels"},
                "duration_ms": {"type": "integer", "description": "Swipe duration in ms"},
                "steps": {"type": "integer", "description": "Interpolation steps (2-40)"},
            },
            "required": ["start_x", "start_y", "end_x", "end_y"],
        },
        is_hid=True,
        handler=_handle_touch_swipe,
    ),
    # ATX
    "pikvm_atx_state": ToolSpec(
        name="pikvm_atx_state",
        required_scope="atx",
        description="Inspect ATX power status and LED state",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_atx_state,
    ),
    "pikvm_atx_power": ToolSpec(
        name="pikvm_atx_power",
        required_scope="atx",
        description="Control ATX power state (on, off, off_hard, reset_hard)",
        input_schema={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["on", "off", "off_hard", "reset_hard"],
                    "description": "ATX power operation",
                },
                "wait": {"type": "boolean", "description": "Wait for state transition"},
            },
            "required": ["action"],
        },
        is_hid=False,
        handler=_handle_atx_power,
    ),
    "pikvm_atx_click": ToolSpec(
        name="pikvm_atx_click",
        required_scope="atx",
        description="Press ATX front panel button (power, power_long, reset)",
        input_schema={
            "type": "object",
            "properties": {
                "button": {
                    "type": "string",
                    "enum": ["power", "power_long", "reset"],
                    "description": "ATX button to press",
                },
                "wait": {"type": "boolean", "description": "Wait for button release"},
            },
            "required": ["button"],
        },
        is_hid=False,
        handler=_handle_atx_click,
    ),
    # MSD RO
    "pikvm_msd_state": ToolSpec(
        name="pikvm_msd_state",
        required_scope="msd_ro",
        description="Inspect virtual media (MSD) drive status and mounted image",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_msd_state,
    ),
    "pikvm_msd_select_ro": ToolSpec(
        name="pikvm_msd_select_ro",
        required_scope="msd_ro",
        description="Select and mount a virtual media image in read-only mode",
        input_schema={
            "type": "object",
            "properties": {
                "image": {"type": "string", "description": "Name of image file"},
                "cdrom": {"type": "boolean", "description": "Emulate CD-ROM (default True)"},
            },
            "required": ["image"],
        },
        is_hid=False,
        handler=_handle_msd_select_ro,
    ),
    "pikvm_msd_connect": ToolSpec(
        name="pikvm_msd_connect",
        required_scope="msd_ro",
        description="Connect or disconnect virtual media drive from target machine",
        input_schema={
            "type": "object",
            "properties": {
                "connected": {"type": "boolean", "description": "True to connect, False to eject"}
            },
            "required": ["connected"],
        },
        is_hid=False,
        handler=_handle_msd_connect,
    ),
    # MSD RWD
    "pikvm_msd_upload_url": ToolSpec(
        name="pikvm_msd_upload_url",
        required_scope="msd_rwd",
        description="Download remote disk image from HTTP/HTTPS URL with SSRF protection",
        input_schema={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Remote HTTP or HTTPS URL"},
                "image": {"type": "string", "description": "Target image filename"},
                "prefix": {"type": "string", "description": "Storage prefix path"},
                "timeout": {"type": "integer", "description": "Download timeout in seconds"},
            },
            "required": ["url"],
        },
        is_hid=False,
        handler=_handle_msd_upload_url,
    ),
    "pikvm_msd_upload_base64": ToolSpec(
        name="pikvm_msd_upload_base64",
        required_scope="msd_rwd",
        description="Upload base64 encoded disk image bytes directly (max 16 MiB)",
        input_schema={
            "type": "object",
            "properties": {
                "image": {"type": "string", "description": "Target image filename"},
                "data": {"type": "string", "description": "Base64 encoded binary image bytes"},
                "prefix": {"type": "string", "description": "Storage prefix path"},
            },
            "required": ["image", "data"],
        },
        is_hid=False,
        handler=_handle_msd_upload_base64,
    ),
    "pikvm_msd_select_rw": ToolSpec(
        name="pikvm_msd_select_rw",
        required_scope="msd_rwd",
        description="Select and mount a virtual media image in read-write flash drive mode",
        input_schema={
            "type": "object",
            "properties": {
                "image": {"type": "string", "description": "Name of image file"},
                "cdrom": {"type": "boolean", "description": "Emulate CD-ROM (default False)"},
            },
            "required": ["image"],
        },
        is_hid=False,
        handler=_handle_msd_select_rw,
    ),
    "pikvm_msd_remove": ToolSpec(
        name="pikvm_msd_remove",
        required_scope="msd_rwd",
        description="Delete a disk image from PiKVM storage",
        input_schema={
            "type": "object",
            "properties": {
                "image": {"type": "string", "description": "Name of image file to remove"}
            },
            "required": ["image"],
        },
        is_hid=False,
        handler=_handle_msd_remove,
    ),
    "pikvm_msd_reset": ToolSpec(
        name="pikvm_msd_reset",
        required_scope="msd_rwd",
        description="Reset virtual media subsystem",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_msd_reset,
    ),
    # GPIO
    "pikvm_gpio_state": ToolSpec(
        name="pikvm_gpio_state",
        required_scope="gpio",
        description="Read state of configured GPIO channels and relays",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_gpio_state,
    ),
    "pikvm_gpio_switch": ToolSpec(
        name="pikvm_gpio_switch",
        required_scope="gpio",
        description="Set GPIO channel state (high or low)",
        input_schema={
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "GPIO channel name or number"},
                "state": {"type": "boolean", "description": "Channel state (True/False)"},
                "wait": {"type": "boolean", "description": "Wait for state confirmation"},
            },
            "required": ["channel", "state"],
        },
        is_hid=False,
        handler=_handle_gpio_switch,
    ),
    "pikvm_gpio_pulse": ToolSpec(
        name="pikvm_gpio_pulse",
        required_scope="gpio",
        description="Send timed pulse to GPIO channel",
        input_schema={
            "type": "object",
            "properties": {
                "channel": {"type": "string", "description": "GPIO channel name or number"},
                "delay": {"type": "number", "description": "Pulse duration in seconds (def 0.5)"},
                "wait": {"type": "boolean", "description": "Wait for pulse completion"},
            },
            "required": ["channel"],
        },
        is_hid=False,
        handler=_handle_gpio_pulse,
    ),
    # Switch
    "pikvm_switch_state": ToolSpec(
        name="pikvm_switch_state",
        required_scope="switch",
        description="Inspect video/USB switch status and active ports",
        input_schema={"type": "object", "properties": {}},
        is_hid=False,
        handler=_handle_switch_state,
    ),
    "pikvm_switch_select_port": ToolSpec(
        name="pikvm_switch_select_port",
        required_scope="switch",
        description="Switch active HDMI video and USB input port",
        input_schema={
            "type": "object",
            "properties": {"port": {"type": "string", "description": "Target port identifier"}},
            "required": ["port"],
        },
        is_hid=False,
        handler=_handle_switch_select_port,
    ),
    "pikvm_switch_atx": ToolSpec(
        name="pikvm_switch_atx",
        required_scope="switch",
        description="Trigger ATX power or click on specific switch port",
        input_schema={
            "type": "object",
            "properties": {
                "port": {"type": "string", "description": "Target switch port"},
                "action": {
                    "type": "string",
                    "enum": ["on", "off", "off_hard", "reset_hard"],
                    "description": "Power action",
                },
                "button": {
                    "type": "string",
                    "enum": ["power", "power_long", "reset"],
                    "description": "Click button",
                },
            },
            "required": ["port"],
        },
        is_hid=False,
        handler=_handle_switch_atx,
    ),
    # HID Config
    "pikvm_hid_set_params": ToolSpec(
        name="pikvm_hid_set_params",
        required_scope="hid_config",
        description="Configure keyboard, mouse, and mouse jiggler emulation parameters",
        input_schema={
            "type": "object",
            "properties": {
                "mouse_output": {"type": "boolean", "description": "Enable mouse output"},
                "keyboard_output": {"type": "boolean", "description": "Enable keyboard output"},
                "jiggler": {"type": "boolean", "description": "Enable periodic mouse jiggler"},
            },
        },
        is_hid=False,
        handler=_handle_hid_set_params,
    ),
    # System
    "pikvm_system_info": ToolSpec(
        name="pikvm_system_info",
        required_scope="system",
        description="Read PiKVM system health, version, temperature, and daemon state",
        input_schema={
            "type": "object",
            "properties": {
                "fields": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of info fields to retrieve",
                }
            },
        },
        is_hid=False,
        handler=_handle_system_info,
    ),
}


def get_tools_for_scopes(granted_scopes: Iterable[str]) -> list[ToolSpec]:
    """Return tools available to the given granted scopes (expanding implied scopes)."""
    expanded = expand_scopes(granted_scopes)
    return [t for t in TOOL_REGISTRY.values() if t.required_scope in expanded]


def get_all_tools() -> list[ToolSpec]:
    """Return all registered tools across all 12 scopes."""
    return list(TOOL_REGISTRY.values())


# Validation check: Ensure every scope in ALL_SCOPES has at least one registered tool
for _s in ALL_SCOPES:
    assert any(
        t.required_scope == _s for t in TOOL_REGISTRY.values()
    ), f"Scope {_s} missing in TOOL_REGISTRY"
