"""Async Unix socket kvmd hardware client, pixel-to-HID math, and SSRF guards."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
from typing import Any, Callable, Iterable, cast
from urllib.parse import urlparse

import aiohttp

from kvmd_mcp.audit import AuditBus
from kvmd_mcp.config import ServerConfig
from kvmd_mcp.errors import KvmdUpstreamError, SSRFBlockedError, ValidationError

logger = logging.getLogger(__name__)

# Valid ATX power actions and click buttons
ATX_POWER_ACTIONS: frozenset[str] = frozenset({"on", "off", "off_hard", "reset_hard"})
ATX_CLICK_BUTTONS: frozenset[str] = frozenset({"power", "power_long", "reset"})


def pixel_to_hid(x: int, y: int, width: int, height: int) -> tuple[int, int]:
    """Map screen pixel coordinates to PiKVM signed 16-bit MouseRange [-32768, 32767].

    Validates bounds: width >= 1, height >= 1, 0 <= x < width, 0 <= y < height.
    Raises ValidationError if out of bounds.
    """
    if width < 1 or height < 1:
        raise ValidationError("dimensions", f"Width ({width}) and height ({height}) must be >= 1")
    if not (0 <= x < width):
        raise ValidationError("x", f"x coordinate {x} is out of bounds [0, {width})")
    if not (0 <= y < height):
        raise ValidationError("y", f"y coordinate {y} is out of bounds [0, {height})")

    if width == 1:
        to_x = 0
    else:
        to_x = round((x / (width - 1)) * 65535) - 32768

    if height == 1:
        to_y = 0
    else:
        to_y = round((y / (height - 1)) * 65535) - 32768

    # Clamp to signed 16-bit boundaries
    to_x = max(-32768, min(32767, to_x))
    to_y = max(-32768, min(32767, to_y))
    return to_x, to_y


def _is_forbidden_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> tuple[bool, str]:
    """Inspect IP against SSRF private/internal network definitions."""
    if ip.is_loopback:
        return True, "Loopback address forbidden"
    if ip.is_private:
        return True, "Private network address forbidden"
    if ip.is_link_local:
        return True, "Link-local address forbidden"
    if ip.is_multicast:
        return True, "Multicast address forbidden"
    if ip.is_reserved:
        return True, "Reserved address forbidden"
    if ip.is_unspecified:
        return True, "Unspecified address forbidden"
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in ipaddress.ip_network("fc00::/7"):
            return True, "IPv6 Unique Local Address (fc00::/7) forbidden"
        if ip.ipv4_mapped is not None:
            forbidden, reason = _is_forbidden_ip(ip.ipv4_mapped)
            if forbidden:
                return True, f"IPv4-mapped {reason.lower()}"
    return False, ""


async def validate_remote_msd_url(
    url: str,
    allow_private: bool = False,
    resolver: Any = None,
    audit: AuditBus | None = None,
) -> str:
    """Validate remote MSD image URL against SSRF and credential leaks.

    Only http and https schemes are permitted. Hostnames resolving to loopback,
    private, link-local, multicast, reserved, unspecified, or IPv6 ULA (fc00::/7)
    addresses are blocked with SSRFBlockedError unless allow_private is True.
    """
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        reason = f"Forbidden URL scheme '{parsed.scheme}' (only http and https allowed)"
        if audit is not None:
            audit.publish(
                severity="error",
                category="SECURITY_BLOCK",
                message=f"SSRF block: {reason}",
                detail={"url": url, "reason": reason},
            )
        raise SSRFBlockedError(url, reason)

    if not parsed.hostname:
        reason = "Missing hostname in URL"
        if audit is not None:
            audit.publish(
                severity="error",
                category="SECURITY_BLOCK",
                message=f"SSRF block: {reason}",
                detail={"url": url, "reason": reason},
            )
        raise SSRFBlockedError(url, reason)

    if parsed.username is not None or parsed.password is not None:
        reason = "Embedded user credentials forbidden in remote MSD URL"
        if audit is not None:
            audit.publish(
                severity="error",
                category="SECURITY_BLOCK",
                message=f"SSRF block: {reason}",
                detail={"url": url, "reason": reason},
            )
        raise SSRFBlockedError(url, reason)

    if allow_private:
        return url

    hostname = parsed.hostname.strip("[]")
    resolved_ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []

    # First check if hostname is already a literal IP address
    try:
        resolved_ips.append(ipaddress.ip_address(hostname))
    except ValueError:
        # Hostname is a domain name, resolve via resolver or getaddrinfo
        if resolver is not None:
            res = resolver(hostname)
            if asyncio.iscoroutine(res):
                res = await res
            for r in res:
                resolved_ips.append(ipaddress.ip_address(r))
        else:
            loop = asyncio.get_running_loop()
            try:
                addr_info = await loop.getaddrinfo(hostname, None)
            except Exception as exc:
                reason = f"DNS resolution failed for {hostname}: {exc}"
                if audit is not None:
                    audit.publish(
                        severity="error",
                        category="SECURITY_BLOCK",
                        message=f"SSRF block: {reason}",
                        detail={"url": url, "reason": reason},
                    )
                raise SSRFBlockedError(url, reason) from exc

            for entry in addr_info:
                sockaddr = entry[4]
                resolved_ips.append(ipaddress.ip_address(sockaddr[0]))

    if not resolved_ips:
        reason = f"No IP addresses resolved for hostname '{hostname}'"
        if audit is not None:
            audit.publish(
                severity="error",
                category="SECURITY_BLOCK",
                message=f"SSRF block: {reason}",
                detail={"url": url, "reason": reason},
            )
        raise SSRFBlockedError(url, reason)

    for ip in resolved_ips:
        forbidden, reason = _is_forbidden_ip(ip)
        if forbidden:
            block_msg = f"Host resolves to forbidden address {ip}: {reason}"
            if audit is not None:
                audit.publish(
                    severity="error",
                    category="SECURITY_BLOCK",
                    message=f"SSRF block: {block_msg}",
                    detail={"url": url, "ip": str(ip), "reason": reason},
                )
            raise SSRFBlockedError(url, block_msg)

    return url


class KvmdClient:
    """Async client communicating directly over /run/kvmd/kvmd.sock without /api prefix."""

    def __init__(
        self,
        config: ServerConfig,
        audit: AuditBus,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
    ) -> None:
        self.config = config
        self.audit = audit
        self._session_factory = session_factory
        self._session: aiohttp.ClientSession | None = None
        self._owns_session = False

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is not None and not self._session.closed:
            return self._session
        if self._session_factory is not None:
            self._session = self._session_factory()
            self._owns_session = False
        else:
            connector = aiohttp.UnixConnector(path=self.config.kvmd_unix)
            self._session = aiohttp.ClientSession(base_url="http://localhost", connector=connector)
            self._owns_session = True
        return self._session

    async def __aenter__(self) -> KvmdClient:
        await self._get_session()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: Any,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        """Close client session if open."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def _make_url(self, session: aiohttp.ClientSession, path: str) -> str:
        # If session has base_url configured (e.g. TestClient or UnixConnector default)
        if getattr(session, "_base_url", None) is not None:
            return path
        return f"http://localhost{path}"

    def _handle_error_payload(self, status: int, payload: dict[str, Any], path: str) -> None:
        result = payload.get("result", {}) if isinstance(payload.get("result"), dict) else {}
        error_type = result.get("error", "KvmdError")
        error_msg = result.get("error_msg", str(payload))
        self.audit.publish(
            severity="error",
            category="KVMD_ERROR",
            message=f"KVMD upstream error ({status} {error_type}): {error_msg}",
            detail={
                "status": status,
                "error": error_type,
                "error_msg": error_msg,
                "path": path,
            },
        )
        raise KvmdUpstreamError(status=status, error_type=error_type, message=error_msg)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        session = await self._get_session()
        url = self._make_url(session, path)

        clean_params: dict[str, str] = {}
        if params:
            for k, v in params.items():
                if v is not None:
                    if isinstance(v, bool):
                        clean_params[k] = "1" if v else "0"
                    else:
                        clean_params[k] = str(v)

        try:
            async with session.request(
                method=method,
                url=url,
                params=clean_params if clean_params else None,
                data=data,
                headers=headers,
            ) as resp:
                status = resp.status
                content_type = resp.headers.get("Content-Type", "")

                # Handle ndjson stream (used by /msd/write_remote)
                if "application/x-ndjson" in content_type:
                    ndjson_results: list[dict[str, Any]] = []
                    async for raw_line in resp.content:
                        line = raw_line.decode("utf-8").strip()
                        if not line:
                            continue
                        try:
                            item = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(item, dict) and not item.get("ok", True):
                            self._handle_error_payload(status, item, path)
                        ndjson_results.append(item)
                    return ndjson_results

                # Handle JSON endpoints
                if (
                    "application/json" in content_type
                    or not content_type
                    or path != "/streamer/snapshot"
                ):
                    try:
                        body_json = await resp.json()
                    except Exception:
                        body_json = None

                    if body_json is not None and isinstance(body_json, dict):
                        if not body_json.get("ok", True) or status >= 400:
                            self._handle_error_payload(status, body_json, path)
                        return body_json

                if status >= 400:
                    text = await resp.text()
                    self._handle_error_payload(
                        status,
                        {"ok": False, "result": {"error": "HttpError", "error_msg": text}},
                        path,
                    )

                if "image/" in content_type or "octet-stream" in content_type:
                    return await resp.read()
                if "text/" in content_type:
                    return await resp.text()

                return await resp.read()

        except KvmdUpstreamError:
            raise
        except Exception as exc:
            msg = f"Transport error connecting to {path}: {exc}"
            self.audit.publish(
                severity="error",
                category="KVMD_ERROR",
                message=msg,
                detail={"path": path, "error": str(exc)},
            )
            raise KvmdUpstreamError(
                status=502, error_type="KvmdTransportError", message=msg
            ) from exc

    # =========================================================================
    # System & Streamer / OCR
    # =========================================================================

    async def get_info(
        self, fields: str | Iterable[str] | None = None
    ) -> dict[str, Any]:
        """Fetch system info via GET /info?legacy=0."""
        params: dict[str, Any] = {"legacy": 0}
        if fields:
            if isinstance(fields, str):
                params["fields"] = fields
            else:
                params["fields"] = ",".join(fields)
        res = await self._request("GET", "/info", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def get_streamer(self) -> dict[str, Any]:
        """Fetch video streamer status via GET /streamer."""
        res = await self._request("GET", "/streamer")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def get_streamer_ocr(self) -> dict[str, Any]:
        """Fetch OCR service status via GET /streamer/ocr."""
        res = await self._request("GET", "/streamer/ocr")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def get_streamer_snapshot(
        self,
        preview: bool | int | None = None,
        preview_max_width: int | None = None,
        preview_max_height: int | None = None,
        preview_quality: int | None = None,
        ocr: bool | int | None = None,
        ocr_langs: str | None = None,
        ocr_left: int | None = None,
        ocr_top: int | None = None,
        ocr_right: int | None = None,
        ocr_bottom: int | None = None,
    ) -> bytes | str | dict[str, Any]:
        """Fetch video frame snapshot (JPEG bytes or OCR text) via GET /streamer/snapshot."""
        params: dict[str, Any] = {}
        if preview is not None:
            params["preview"] = preview
        if preview_max_width is not None:
            params["preview_max_width"] = preview_max_width
        if preview_max_height is not None:
            params["preview_max_height"] = preview_max_height
        if preview_quality is not None:
            params["preview_quality"] = preview_quality
        if ocr is not None:
            params["ocr"] = 1 if ocr else 0
        if ocr_langs is not None:
            params["ocr_langs"] = ocr_langs
        if ocr_left is not None:
            params["ocr_left"] = ocr_left
        if ocr_top is not None:
            params["ocr_top"] = ocr_top
        if ocr_right is not None:
            params["ocr_right"] = ocr_right
        if ocr_bottom is not None:
            params["ocr_bottom"] = ocr_bottom

        try:
            res = await self._request("GET", "/streamer/snapshot", params=params)
            return cast(bytes | str | dict[str, Any], res)
        except KvmdUpstreamError as exc:
            if exc.status != 503:
                raise
            session = await self._get_session()
            ws_url = self._make_url(session, "/ws?stream=1")
            try:
                async with asyncio.timeout(4.0):
                    async with session.ws_connect(ws_url):
                        for _ in range(10):
                            await asyncio.sleep(0.35)
                            try:
                                res = await self._request(
                                    "GET", "/streamer/snapshot", params=params
                                )
                                return cast(bytes | str | dict[str, Any], res)
                            except KvmdUpstreamError as retry_exc:
                                if retry_exc.status != 503:
                                    raise
            except KvmdUpstreamError:
                raise
            except Exception:
                pass
            raise

    streamer_snapshot = get_streamer_snapshot

    # =========================================================================
    # HID Mouse & Keyboard
    # =========================================================================

    async def get_hid(self) -> dict[str, Any]:
        """Fetch HID status via GET /hid."""
        res = await self._request("GET", "/hid")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def get_hid_keymaps(self) -> dict[str, Any]:
        """Fetch available keymaps via GET /hid/keymaps."""
        res = await self._request("GET", "/hid/keymaps")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def hid_set_params(
        self,
        keyboard_output: bool | None = None,
        mouse_output: bool | None = None,
        jiggler: bool | None = None,
    ) -> dict[str, Any]:
        """Configure HID parameters via POST /hid/set_params."""
        params: dict[str, Any] = {}
        if keyboard_output is not None:
            params["keyboard_output"] = keyboard_output
        if mouse_output is not None:
            params["mouse_output"] = mouse_output
        if jiggler is not None:
            params["jiggler"] = jiggler
        res = await self._request("POST", "/hid/set_params", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def hid_reset(self) -> dict[str, Any]:
        """Reset HID keyboard and mouse states via POST /hid/reset."""
        res = await self._request("POST", "/hid/reset")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def hid_print(
        self,
        text: str,
        limit: int | None = None,
        keymap: str | None = None,
        slow: bool | None = None,
        delay: int | float | None = None,
    ) -> dict[str, Any]:
        """Type arbitrary text via POST /hid/print. Capped at 4096 characters."""
        if len(text) > 4096:
            raise ValidationError("text", f"Text length ({len(text)}) exceeds maximum 4096 chars")
        params: dict[str, Any] = {}
        if limit is not None:
            params["limit"] = limit
        if keymap is not None:
            params["keymap"] = keymap
        if slow is not None:
            params["slow"] = slow
        if delay is not None:
            params["delay"] = delay

        res = await self._request(
            "POST",
            "/hid/print",
            params=params,
            data=text.encode("utf-8"),
            headers={"Content-Type": "text/plain; charset=utf-8"},
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_key(
        self,
        key: str,
        state: bool | int | None = None,
        finish: bool | int | None = None,
    ) -> dict[str, Any]:
        """Send single keystroke event via POST /hid/events/send_key."""
        params: dict[str, Any] = {"key": key}
        if state is not None:
            params["state"] = state
        if finish is not None:
            params["finish"] = finish
        res = await self._request("POST", "/hid/events/send_key", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_shortcut(self, keys: str | Iterable[str]) -> dict[str, Any]:
        """Send key combination shortcut via POST /hid/events/send_shortcut."""
        keys_str = keys if isinstance(keys, str) else ",".join(keys)
        res = await self._request(
            "POST", "/hid/events/send_shortcut", params={"keys": keys_str}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_mouse_button(
        self, button: str, state: bool | int | None = None
    ) -> dict[str, Any]:
        """Send mouse button event via POST /hid/events/send_mouse_button."""
        params: dict[str, Any] = {"button": button}
        if state is not None:
            params["state"] = state
        res = await self._request("POST", "/hid/events/send_mouse_button", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_mouse_move(self, to_x: int, to_y: int) -> dict[str, Any]:
        """Send absolute mouse movement via POST /hid/events/send_mouse_move."""
        res = await self._request(
            "POST", "/hid/events/send_mouse_move", params={"to_x": to_x, "to_y": to_y}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_mouse_relative(self, delta_x: int, delta_y: int) -> dict[str, Any]:
        """Send relative mouse movement via POST /hid/events/send_mouse_relative."""
        res = await self._request(
            "POST",
            "/hid/events/send_mouse_relative",
            params={"delta_x": delta_x, "delta_y": delta_y},
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def send_mouse_wheel(self, delta_x: int = 0, delta_y: int = 0) -> dict[str, Any]:
        """Send mouse wheel movement via POST /hid/events/send_mouse_wheel."""
        res = await self._request(
            "POST",
            "/hid/events/send_mouse_wheel",
            params={"delta_x": delta_x, "delta_y": delta_y},
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    # =========================================================================
    # Touch Tap / Long Press / Swipe Synthesizers
    # =========================================================================

    async def _check_mouse_absolute(self) -> None:
        hid_data = await self.get_hid()
        res = hid_data.get("result", hid_data) if isinstance(hid_data, dict) else {}
        mouse_info = res.get("mouse", {}) if isinstance(res, dict) else {}
        if not (isinstance(mouse_info, dict) and mouse_info.get("absolute") is True):
            raise KvmdUpstreamError(
                status=409,
                error_type="HidModeMismatchError",
                message="Touch requires absolute USB HID mouse mode (mouse.absolute=true)",
            )

    async def touch_tap(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        hold_ms: int = 100,
    ) -> None:
        """Synthesize touch tap at pixel coordinates, validating absolute mouse mode."""
        await self._check_mouse_absolute()
        clamped_hold = max(100, min(5000, hold_ms))
        to_x, to_y = pixel_to_hid(x, y, width, height)

        await self.send_mouse_move(to_x, to_y)
        try:
            await self.send_mouse_button("left", state=True)
            await asyncio.sleep(clamped_hold / 1000.0)
        finally:
            try:
                await asyncio.shield(self.send_mouse_button("left", state=False))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def touch_long_press(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
        hold_ms: int = 600,
    ) -> None:
        """Synthesize touch long press at pixel coordinates with clamped hold_ms (100..5000)."""
        await self._check_mouse_absolute()
        clamped_hold = max(100, min(5000, hold_ms))
        to_x, to_y = pixel_to_hid(x, y, width, height)

        await self.send_mouse_move(to_x, to_y)
        try:
            await self.send_mouse_button("left", state=True)
            await asyncio.sleep(clamped_hold / 1000.0)
        finally:
            try:
                await asyncio.shield(self.send_mouse_button("left", state=False))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def touch_swipe(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        width: int,
        height: int,
        duration_ms: int = 300,
        steps: int = 12,
    ) -> None:
        """Synthesize multi-step swipe gesture with guaranteed button release in finally block."""
        await self._check_mouse_absolute()
        clamped_duration = max(80, min(3000, duration_ms))
        clamped_steps = max(2, min(40, steps))

        start_hid_x, start_hid_y = pixel_to_hid(start_x, start_y, width, height)
        end_hid_x, end_hid_y = pixel_to_hid(end_x, end_y, width, height)

        step_delay = (clamped_duration / 1000.0) / clamped_steps

        await self.send_mouse_move(start_hid_x, start_hid_y)
        try:
            await self.send_mouse_button("left", state=True)
            for i in range(1, clamped_steps + 1):
                frac = i / clamped_steps
                interp_x = round(start_hid_x + frac * (end_hid_x - start_hid_x))
                interp_y = round(start_hid_y + frac * (end_hid_y - start_hid_y))
                await asyncio.sleep(step_delay)
                await self.send_mouse_move(interp_x, interp_y)
        finally:
            try:
                await asyncio.shield(self.send_mouse_button("left", state=False))
            except asyncio.CancelledError:
                raise
            except Exception:
                pass

    async def reset_hid_failsafe(self) -> bool:
        """Best-effort reset of HID keyboard and mouse states. Never raises."""
        try:
            await self.hid_reset()
            self.audit.publish(
                severity="info",
                category="HID_FAILSAFE_RESET",
                message="HID failsafe reset executed successfully",
                detail={"success": True},
            )
            return True
        except Exception as exc:
            self.audit.publish(
                severity="warning",
                category="HID_FAILSAFE_RESET",
                message=f"HID failsafe reset failed: {exc}",
                detail={"success": False, "error": str(exc)},
            )
            return False

    # =========================================================================
    # ATX Power Control
    # =========================================================================

    async def get_atx(self) -> dict[str, Any]:
        """Fetch ATX power status via GET /atx."""
        res = await self._request("GET", "/atx")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def atx_power(self, action: str, wait: bool | int | None = None) -> dict[str, Any]:
        """Trigger ATX power action via POST /atx/power."""
        if action not in ATX_POWER_ACTIONS:
            raise ValidationError(
                "action", f"Invalid ATX power action '{action}'. Must be one of {ATX_POWER_ACTIONS}"
            )
        params: dict[str, Any] = {"action": action}
        if wait is not None:
            params["wait"] = wait
        res = await self._request("POST", "/atx/power", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def atx_click(self, button: str, wait: bool | int | None = None) -> dict[str, Any]:
        """Trigger ATX button click via POST /atx/click."""
        if button not in ATX_CLICK_BUTTONS:
            raise ValidationError(
                "button", f"Invalid ATX click button '{button}'. Must be one of {ATX_CLICK_BUTTONS}"
            )
        params: dict[str, Any] = {"button": button}
        if wait is not None:
            params["wait"] = wait
        res = await self._request("POST", "/atx/click", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    # =========================================================================
    # Virtual Media (MSD)
    # =========================================================================

    async def get_msd(self) -> dict[str, Any]:
        """Fetch virtual media status via GET /msd."""
        res = await self._request("GET", "/msd")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def msd_set_params(
        self,
        image: str | None = None,
        cdrom: bool | int | None = None,
        rw: bool | int | None = None,
    ) -> dict[str, Any]:
        """Configure virtual media parameters via POST /msd/set_params."""
        params: dict[str, Any] = {}
        if image is not None:
            params["image"] = image
        if cdrom is not None:
            params["cdrom"] = cdrom
        if rw is not None:
            params["rw"] = rw
        res = await self._request("POST", "/msd/set_params", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def msd_select_ro(self, image: str, cdrom: bool | None = None) -> dict[str, Any]:
        """Select image in read-only mode, unconditionally passing rw=0."""
        return await self.msd_set_params(image=image, cdrom=cdrom, rw=0)

    async def msd_set_connected(self, connected: bool | int) -> dict[str, Any]:
        """Connect or disconnect virtual media drive via POST /msd/set_connected."""
        res = await self._request(
            "POST", "/msd/set_connected", params={"connected": connected}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def msd_write(
        self,
        image: str,
        data: bytes,
        prefix: str | None = None,
        remove_incomplete: bool | int = True,
    ) -> dict[str, Any]:
        """Upload raw disk image bytes via POST /msd/write."""
        params: dict[str, Any] = {
            "image": image,
            "remove_incomplete": 1 if remove_incomplete else 0,
        }
        if prefix is not None:
            params["prefix"] = prefix

        res = await self._request(
            "POST",
            "/msd/write",
            params=params,
            data=data,
            headers={
                "Content-Type": "application/octet-stream",
                "Content-Length": str(len(data)),
            },
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def msd_write_remote(
        self,
        url: str,
        image: str | None = None,
        prefix: str | None = None,
        timeout: int | float | None = None,
    ) -> list[dict[str, Any]] | dict[str, Any]:
        """Download remote image to virtual media drive via POST /msd/write_remote."""
        # SSRF validation check before dispatching to upstream daemon
        await validate_remote_msd_url(
            url, allow_private=self.config.allow_private_msd_urls, audit=self.audit
        )
        params: dict[str, Any] = {"url": url}
        if image is not None:
            params["image"] = image
        if prefix is not None:
            params["prefix"] = prefix
        if timeout is not None:
            params["timeout"] = timeout

        res = await self._request("POST", "/msd/write_remote", params=params)
        return cast(list[dict[str, Any]] | dict[str, Any], res)

    async def msd_remove(self, image: str) -> dict[str, Any]:
        """Remove disk image from storage via POST /msd/remove."""
        res = await self._request("POST", "/msd/remove", params={"image": image})
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def msd_reset(self) -> dict[str, Any]:
        """Reset virtual media subsystem via POST /msd/reset."""
        res = await self._request("POST", "/msd/reset")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    # =========================================================================
    # GPIO & Switch
    # =========================================================================

    async def get_gpio(self) -> dict[str, Any]:
        """Fetch GPIO channel status via GET /gpio."""
        res = await self._request("GET", "/gpio")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def gpio_switch(
        self, channel: str | int, state: bool | int, wait: bool | int | None = None
    ) -> dict[str, Any]:
        """Switch GPIO state via POST /gpio/switch."""
        params: dict[str, Any] = {"channel": channel, "state": state}
        if wait is not None:
            params["wait"] = wait
        res = await self._request("POST", "/gpio/switch", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def gpio_pulse(
        self,
        channel: str | int,
        delay: float | int | None = None,
        wait: bool | int | None = None,
    ) -> dict[str, Any]:
        """Send pulse to GPIO channel via POST /gpio/pulse."""
        params: dict[str, Any] = {"channel": channel}
        if delay is not None:
            params["delay"] = delay
        if wait is not None:
            params["wait"] = wait
        res = await self._request("POST", "/gpio/pulse", params=params)
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def get_switch(self) -> dict[str, Any]:
        """Fetch switch status via GET /switch."""
        res = await self._request("GET", "/switch")
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def switch_set_active(self, port: str | int) -> dict[str, Any]:
        """Set active switch port via POST /switch/set_active."""
        res = await self._request(
            "POST", "/switch/set_active", params={"port": port}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def switch_atx_power(self, port: str | int, action: str) -> dict[str, Any]:
        """Trigger ATX power through switch port via POST /switch/atx/power."""
        res = await self._request(
            "POST", "/switch/atx/power", params={"port": port, "action": action}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}

    async def switch_atx_click(self, port: str | int, button: str) -> dict[str, Any]:
        """Trigger ATX click through switch port via POST /switch/atx/click."""
        res = await self._request(
            "POST", "/switch/atx/click", params={"port": port, "button": button}
        )
        return res if isinstance(res, dict) else {"ok": True, "result": res}
