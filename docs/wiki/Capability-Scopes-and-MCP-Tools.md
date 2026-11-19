# Capability Scopes and MCP Tools Specification

The `kvmd-mcp-thirdparty` daemon implements a fine-grained capability scope model. Tools are exposed to an AI agent if and only if the agent's access token includes the corresponding capability scope.

![12-Scope Capability Matrix](images/wiki-scope-matrix.png)

---

## The 12 Canonical Capability Scopes

| Scope Slug | Title | Description | Implies | Default Checked |
| :--- | :--- | :--- | :--- | :--- |
| `vision` | Video Stream & Screenshots | Capture frame buffer snapshots and inspect video stream state | None | Yes |
| `ocr` | Screen OCR | Extract optical character text and bounding boxes from current frame | None | Yes |
| `mouse` | Mouse Control | Absolute mouse movements, button clicks, drags, and wheel scrolls | None | Yes |
| `keyboard` | Keyboard Input | Keystroke scancodes, key combinations, and text typing sequences | None | Yes |
| `touch` | Touch Input | Emulate single and multi-touch gestures and coordinate events | None | Yes |
| `atx` | Power & Reset (ATX) | Control ATX power button, reset button, and read hardware state | None | Yes |
| `msd_ro` | Virtual Media (Read-Only) | Mount and inspect read-only virtual CD-ROM and USB flash drives | None | Yes |
| `msd_rwd` | Virtual Media (Read-Write / Download) | Mount read-write images, upload disk images, and download from URLs | `msd_ro` | Yes |
| `gpio` | GPIO Channels | Inspect and trigger configured GPIO pins and relays | None | Yes |
| `switch` | HDMI / USB Switches | Select active HDMI video inputs and USB matrix routes | None | Yes |
| `hid_config` | HID Configuration | Configure keyboard and mouse emulation parameters and jiggler | None | Yes |
| `system` | PiKVM System Health | Inspect host metrics, version, temperature, and daemon state | None | Yes |

---

## Complete Catalog of 33 MCP Tools

### 1. Vision Tools (Scope: `vision`)

- **`pikvm_screenshot`**
  - **Required Scope**: `vision`
  - **Description**: Capture a single frame buffer snapshot from the PiKVM video stream. Returns image data as base64 JPEG.
  - **Parameters**:
    - `format` (string, optional, enum: `["jpeg"]`): Output image format.
- **`pikvm_video_state`**
  - **Required Scope**: `vision`
  - **Description**: Inspect current video streamer state, resolution, frame rate, and signal presence.
  - **Parameters**: None.

### 2. Screen OCR Tools (Scope: `ocr`)

- **`pikvm_ocr`**
  - **Required Scope**: `ocr`
  - **Description**: Extract visible text and bounding box coordinates from the current screen frame buffer using Tesseract OCR.
  - **Parameters**: None.

### 3. Mouse Tools (Scope: `mouse`)

- **`pikvm_mouse_move`**
  - **Required Scope**: `mouse`
  - **Description**: Move mouse cursor to coordinates. Supports absolute pixel coordinates `(x, y)` scaled via `(width, height)` or relative offsets `(to_x, to_y)`.
  - **Parameters**:
    - `x` (integer, optional): Target X pixel coordinate.
    - `y` (integer, optional): Target Y pixel coordinate.
    - `width` (integer, optional): Screen width in pixels for coordinate mapping.
    - `height` (integer, optional): Screen height in pixels for coordinate mapping.
    - `to_x` (integer, optional): Relative delta X coordinate.
    - `to_y` (integer, optional): Relative delta Y coordinate.
- **`pikvm_mouse_click`**
  - **Required Scope**: `mouse`
  - **Description**: Click or double-click a mouse button at the current cursor position.
  - **Parameters**:
    - `button` (string, enum: `["left", "right", "middle", "up", "down"]`): Mouse button to click.
    - `double` (boolean, optional): Perform a double click if true.
- **`pikvm_mouse_scroll`**
  - **Required Scope**: `mouse`
  - **Description**: Send vertical or horizontal mouse wheel scroll increments.
  - **Parameters**:
    - `delta_y` (integer, optional): Vertical scroll amount (positive=up, negative=down).
    - `delta_x` (integer, optional): Horizontal scroll amount (positive=right, negative=left).
- **`pikvm_mouse_drag`**
  - **Required Scope**: `mouse`
  - **Description**: Perform a drag-and-drop gesture from start to end pixel coordinates with left mouse button held.
  - **Parameters**:
    - `start_x` (integer): Starting X pixel coordinate.
    - `start_y` (integer): Starting Y pixel coordinate.
    - `end_x` (integer): Ending X pixel coordinate.
    - `end_y` (integer): Ending Y pixel coordinate.
    - `width` (integer): Screen width in pixels.
    - `height` (integer): Screen height in pixels.
    - `steps` (integer, optional): Intermediate interpolation steps (default 5).

### 4. Keyboard Tools (Scope: `keyboard`)

- **`pikvm_keyboard_type`**
  - **Required Scope**: `keyboard`
  - **Description**: Type a string of text sequentially using the upstream keyboard scancode engine.
  - **Parameters**:
    - `text` (string): Text string to type.
    - `delay_ms` (integer, optional): Delay between keystrokes in milliseconds.
- **`pikvm_keyboard_key`**
  - **Required Scope**: `keyboard`
  - **Description**: Press, release, or tap an individual keyboard key by name.
  - **Parameters**:
    - `key` (string): Key name (e.g. `Enter`, `Escape`, `Backspace`, `Tab`, `Space`, `F1`..`F12`).
    - `state` (string, enum: `["click", "press", "release"]`): Keystroke operation.
- **`pikvm_keyboard_shortcut`**
  - **Required Scope**: `keyboard`
  - **Description**: Send a key combination shortcut (e.g. `Control_L+Alt_L+Delete`).
  - **Parameters**:
    - `keys` (array of strings): Keys pressed simultaneously and released in reverse order.
- **`pikvm_hid_reset`**
  - **Required Scope**: `keyboard`
  - **Description**: Reset all active keyboard scancodes and release held keys immediately.
  - **Parameters**: None.

### 5. Touch Input Tools (Scope: `touch`)

- **`pikvm_touch_tap`**
  - **Required Scope**: `touch`
  - **Description**: Synthesize a touch tap at pixel coordinates on touchscreens configured with USB Absolute Pointer.
  - **Parameters**:
    - `x` (integer): Target X pixel coordinate.
    - `y` (integer): Target Y pixel coordinate.
    - `width` (integer): Display width in pixels.
    - `height` (integer): Display height in pixels.
- **`pikvm_touch_long_press`**
  - **Required Scope**: `touch`
  - **Description**: Synthesize a touch-and-hold gesture at pixel coordinates for a specified duration.
  - **Parameters**:
    - `x` (integer): Target X pixel coordinate.
    - `y` (integer): Target Y pixel coordinate.
    - `width` (integer): Display width in pixels.
    - `height` (integer): Display height in pixels.
    - `duration_sec` (number, optional): Press hold duration in seconds (default 1.0).
- **`pikvm_touch_swipe`**
  - **Required Scope**: `touch`
  - **Description**: Synthesize a touch swipe gesture from starting coordinates to ending coordinates.
  - **Parameters**:
    - `start_x` (integer): Start X pixel coordinate.
    - `start_y` (integer): Start Y pixel coordinate.
    - `end_x` (integer): End X pixel coordinate.
    - `end_y` (integer): End Y pixel coordinate.
    - `width` (integer): Display width in pixels.
    - `height` (integer): Display height in pixels.
    - `steps` (integer, optional): Intermediate interpolation steps (default 10).
    - `duration_sec` (number, optional): Total swipe duration in seconds (default 0.3).

### 6. ATX Power Tools (Scope: `atx`)

- **`pikvm_atx_state`**
  - **Required Scope**: `atx`
  - **Description**: Inspect physical host ATX power status and front panel LED state.
  - **Parameters**: None.
- **`pikvm_atx_power`**
  - **Required Scope**: `atx`
  - **Description**: Perform an ATX power operation.
  - **Parameters**:
    - `action` (string, enum: `["on", "off", "off_hard", "reset_hard"]`): Power operation.
    - `wait` (boolean, optional): Wait for state transition before returning.
- **`pikvm_atx_click`**
  - **Required Scope**: `atx`
  - **Description**: Press an ATX front panel button.
  - **Parameters**:
    - `button` (string, enum: `["power", "power_long", "reset"]`): Front panel button.
    - `wait` (boolean, optional): Wait for button release.

### 7. Virtual Media Read-Only Tools (Scope: `msd_ro`)

- **`pikvm_msd_state`**
  - **Required Scope**: `msd_ro`
  - **Description**: Inspect Virtual Media drive status, connected media, and read-only flags.
  - **Parameters**: None.
- **`pikvm_msd_select_ro`**
  - **Required Scope**: `msd_ro`
  - **Description**: Mount a virtual media image strictly in read-only mode (`rw=0` hard-forced).
  - **Parameters**:
    - `image` (string): Image name on the PiKVM storage partition.
- **`pikvm_msd_connect`**
  - **Required Scope**: `msd_ro`
  - **Description**: Connect or disconnect the virtual drive from the target host USB bus.
  - **Parameters**:
    - `connected` (boolean): USB attachment state.

### 8. Virtual Media Read-Write & Download Tools (Scope: `msd_rwd`)

- **`pikvm_msd_upload_url`**
  - **Required Scope**: `msd_rwd`
  - **Description**: Download a remote ISO or disk image to PiKVM storage. Guarded by strict SSRF validation.
  - **Parameters**:
    - `url` (string): Remote HTTP or HTTPS image URL.
    - `name` (string, optional): Target filename on storage.
- **`pikvm_msd_upload_base64`**
  - **Required Scope**: `msd_rwd`
  - **Description**: Upload disk image content encoded as base64.
  - **Parameters**:
    - `name` (string): Image filename.
    - `data` (string): Base64 encoded payload.
- **`pikvm_msd_select_rw`**
  - **Required Scope**: `msd_rwd`
  - **Description**: Mount a virtual media image in read-write mode.
  - **Parameters**:
    - `image` (string): Image filename.
- **`pikvm_msd_remove`**
  - **Required Scope**: `msd_rwd`
  - **Description**: Delete a virtual media image from PiKVM storage.
  - **Parameters**:
    - `image` (string): Image filename to delete.
- **`pikvm_msd_reset`**
  - **Required Scope**: `msd_rwd`
  - **Description**: Reset Virtual Media drive subsystem.
  - **Parameters**: None.

### 9. GPIO Tools (Scope: `gpio`)

- **`pikvm_gpio_state`**
  - **Required Scope**: `gpio`
  - **Description**: Inspect the status of configured GPIO input and output channels.
  - **Parameters**: None.
- **`pikvm_gpio_switch`**
  - **Required Scope**: `gpio`
  - **Description**: Set state on a configured GPIO output channel.
  - **Parameters**:
    - `channel` (string): GPIO channel identifier.
    - `state` (boolean): Target pin state.
- **`pikvm_gpio_pulse`**
  - **Required Scope**: `gpio`
  - **Description**: Send a pulse signal of specified duration to a GPIO output channel.
  - **Parameters**:
    - `channel` (string): GPIO channel identifier.
    - `delay_ms` (integer, optional): Pulse duration in milliseconds.

### 10. Switch Tools (Scope: `switch`)

- **`pikvm_switch_state`**
  - **Required Scope**: `switch`
  - **Description**: Inspect video input and USB matrix switch routes.
  - **Parameters**: None.
- **`pikvm_switch_select_port`**
  - **Required Scope**: `switch`
  - **Description**: Switch active input port on an attached video or USB switch matrix.
  - **Parameters**:
    - `port` (integer): Port index to activate.
- **`pikvm_switch_atx`**
  - **Required Scope**: `switch`
  - **Description**: Trigger ATX power action on a multi-port switch target.
  - **Parameters**:
    - `port` (integer): Port index.
    - `action` (string, enum: `["on", "off", "off_hard", "reset_hard"]`): Power operation.

### 11. HID Configuration Tools (Scope: `hid_config`)

- **`pikvm_hid_set_params`**
  - **Required Scope**: `hid_config`
  - **Description**: Configure mouse, keyboard, and periodic mouse jiggler emulation parameters.
  - **Parameters**:
    - `mouse_output` (boolean, optional): Enable mouse output.
    - `keyboard_output` (boolean, optional): Enable keyboard output.
    - `jiggler` (boolean, optional): Enable periodic mouse jiggler.

### 12. System Health Tools (Scope: `system`)

- **`pikvm_system_info`**
  - **Required Scope**: `system`
  - **Description**: Read PiKVM host health, platform version, CPU temperature, and daemon status.
  - **Parameters**:
    - `fields` (array of strings, optional): Specific metric fields to retrieve.

---

## Special Hardware Invariants

### 1. Pixel to Signed 16-Bit HID Coordinate Mapping
PiKVM emulates a USB Absolute Pointer conforming to the USB HID specification. HID coordinates are 16-bit signed integers ranging from `-32768` to `+32767`.

The daemon scales pixel coordinates `(x, y)` relative to screen dimensions `(width, height)`:

```python
def pixel_to_hid(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    # Linear interpolation from [0 .. width-1] to [-32768 .. 32767]
    hid_x = int(round((x / (width - 1)) * 65535.0 - 32768.0))
    hid_y = int(round((y / (height - 1)) * 65535.0 - 32768.0))
    # Clamped bounds protection
    clamped_x = max(-32768, min(32767, hid_x))
    clamped_y = max(-32768, min(32767, hid_y))
    return (clamped_x, clamped_y)
```

### 2. Touch Synthesis Cancellation Safety
Touch gestures (`touch_tap`, `touch_long_press`, `touch_swipe`) verify that upstream PiKVM has `mouse.absolute = true`. Furthermore, the gesture execution sequence:
1. Send mouse button down (`left`)
2. Send interpolated coordinate moves
3. Send mouse button up (`left`)

is strictly wrapped in a `try ... finally` block. If the calling coroutine is cancelled via `asyncio.CancelledError` mid-swipe, the button release executes unconditionally to prevent sticky touches.
