"""Async HTTP client for a local LaMetric device."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import struct
from dataclasses import dataclass, field
from typing import Any, Self, cast
from urllib.parse import quote

import aiohttp
import backoff
from aiohttp import hdrs
from aiohttp.helpers import BasicAuth
from yarl import URL

from .const import BrightnessMode, CanvasRenderMode
from .device_apps import App
from .device_configs import ScreensaverConfig, StreamConfig
from .device_notifications import Notification
from .device_states import DeviceState, StreamState
from .exceptions import (
    LaMetricApiError,
    LaMetricAuthenticationError,
    LaMetricConnectionError,
    # NEU: class LaMetricNotFoundError(LaMetricUnsupportedError)
    LaMetricNotFoundError,
    LaMetricUnsupportedError,
)

_LOGGER = logging.getLogger(__name__)

# LMSP packet header: protocol, version, session id, encoding, reserved,
# canvas area count, reserved, x, y, width, height, payload length.
_LMSP_HEADER = struct.Struct("<4sH16sBBBBHHHHH")
_LMSP_SESSION_ID_SIZE = 16
_LMSP_MAX_PAYLOAD = 0xFFFF  # payload length field is an unsigned 16-bit value


def _quote(value: str) -> str:
    """Percent-encode a value so it is safe to use as a single path segment."""
    return quote(value, safe="")


class _LmspProtocol(asyncio.DatagramProtocol):
    """Datagram protocol that logs socket errors and tracks write backpressure.

    ``paused`` is True while the transport's send buffer is above its
    high-water mark (asyncio calls ``pause_writing``/``resume_writing``).
    """

    def __init__(self) -> None:
        self.paused = False

    def error_received(self, exc: Exception) -> None:
        _LOGGER.debug("LMSP socket error: %s", exc)

    def pause_writing(self) -> None:
        self.paused = True

    def resume_writing(self) -> None:
        self.paused = False


@dataclass(slots=True)
class _StreamSession:
    """Everything needed to send frames for one active LMSP stream."""

    session_id: str
    header: bytes
    payload_size: int
    transport: asyncio.DatagramTransport
    protocol: _LmspProtocol


@dataclass
class LaMetricDevice:
    """Client for a single LaMetric device accessed over the local network.

    Args:
        host: Hostname or IP address of the device.
        api_key: Device API key (kept out of ``repr`` to avoid leaking it in logs).
        request_timeout: Total timeout in seconds per HTTP request, including
            reading the response body.
        session: Optional shared ``aiohttp`` session. If omitted, one is created
            lazily and closed by ``close()``.
        ssl_fingerprint: Optional SHA-256 fingerprint (32 bytes) of the device
            certificate. If set, the certificate is pinned. If ``None``, the
            certificate is not verified (devices use self-signed certificates).
    """

    host: str
    api_key: str = field(repr=False)
    request_timeout: float = 3
    session: aiohttp.ClientSession | None = None
    ssl_fingerprint: bytes | None = field(default=None, repr=False)
    _close_session: bool = field(default=False, init=False, repr=False)
    _stream: _StreamSession | None = field(default=None, init=False, repr=False)

    # ------------------------------------------------------------------ #
    # HTTP plumbing
    # ------------------------------------------------------------------ #

    def _get_session(self) -> aiohttp.ClientSession:
        """Return the HTTP session, creating it on first use.

        There is no ``await`` between the check and the assignment, so this is
        atomic with respect to the event loop.
        """
        if self.session is None:
            self.session = aiohttp.ClientSession()
            self._close_session = True

        return self.session

    @property
    def _ssl_param(self) -> aiohttp.Fingerprint | bool:
        if self.ssl_fingerprint is not None:
            return aiohttp.Fingerprint(self.ssl_fingerprint)

        return False

    async def _handle_api_request(
        self,
        uri: str,
        method: str = hdrs.METH_GET,
        data: dict[str, Any] | None = None,
    ) -> Any:
        """Execute an authenticated HTTPS request and return the parsed JSON body.

        Connection errors are retried (up to three tries, exponential backoff)
        for GET requests only. PUT, POST and DELETE are never retried
        automatically, since a timed-out request may already have been executed
        by the device (e.g. a duplicate notification).

        Raises ``LaMetricAuthenticationError`` on 401/403,
        ``LaMetricNotFoundError`` on 404, ``LaMetricUnsupportedError`` on 405,
        ``LaMetricApiError`` on other HTTP errors and
        ``LaMetricConnectionError`` on network failures.
        """
        if method == hdrs.METH_GET:
            return await self._request_with_retry(uri, method, data)

        return await self._request(uri, method, data)

    @backoff.on_exception(
        backoff.expo, LaMetricConnectionError, max_tries=3, logger=_LOGGER
    )
    async def _request_with_retry(
        self, uri: str, method: str, data: dict[str, Any] | None
    ) -> Any:
        return await self._request(uri, method, data)

    async def _request(self, uri: str, method: str, data: dict[str, Any] | None) -> Any:
        """Execute a single request attempt (no retries)."""
        session = self._get_session()
        url = URL.build(scheme="https", host=self.host, port=4343, path=uri)

        try:
            # The timeout covers connecting, headers AND reading the body.
            async with asyncio.timeout(self.request_timeout):
                async with session.request(
                    method,
                    url,
                    auth=BasicAuth("dev", self.api_key),
                    headers={"Accept": "application/json"},
                    json=data,
                    raise_for_status=True,
                    ssl=self._ssl_param,
                ) as response:
                    content_type = response.headers.get("Content-Type", "")

                    if "application/json" not in content_type:
                        raise LaMetricApiError(
                            f"Unexpected content type {content_type!r} from {url} "
                            f"(status {response.status}): {await response.text()}"
                        )

                    return await response.json()

        except TimeoutError as error:
            raise LaMetricConnectionError(f"Request to {url} timed out") from error

        except aiohttp.ClientResponseError as error:
            if error.status in (401, 403):
                raise LaMetricAuthenticationError(
                    f"Authentication failed for {url}: {error.message}"
                ) from error

            if error.status == 404:
                raise LaMetricNotFoundError(
                    f"Not found at {url}: {error.message}"
                ) from error

            if error.status == 405:
                raise LaMetricUnsupportedError(
                    f"Method {method} not allowed at {url}: {error.message}"
                ) from error

            raise LaMetricApiError(
                f"API request to {url} failed with status: "
                f"{error.status} {error.message}"
            ) from error

        except (aiohttp.ClientError, socket.gaierror) as error:
            raise LaMetricConnectionError(
                f"Connection error while connecting to {url}: {error}"
            ) from error

        except ValueError as error:
            raise LaMetricApiError(
                f"Invalid JSON in response from {url}: {error}"
            ) from error

    # ------------------------------------------------------------------ #
    # Device state
    # ------------------------------------------------------------------ #

    @property
    async def state(self) -> DeviceState:
        """Return the current device state."""
        response = await self._handle_api_request(uri="/api/v2/device")

        return DeviceState.from_dict(response)

    @property
    async def installed_apps(self) -> dict[str, App]:
        """Return all installed apps keyed by their app ID."""
        response = await self._handle_api_request(uri="/api/v2/device/apps")

        return {
            package_id: App.from_dict(app_data)
            for package_id, app_data in response.items()
        }

    @property
    async def notifications(self) -> list[Notification]:
        """Return all queued notifications."""
        response = await self._handle_api_request(uri="/api/v2/device/notifications")

        return [
            Notification.from_dict(notification_data) for notification_data in response
        ]

    @property
    async def current_notification(self) -> Notification | None:
        """Return the notification currently shown on the display, or None."""
        response = await self._handle_api_request(
            uri="/api/v2/device/notifications/current"
        )

        if response is None:
            return None

        return Notification.from_dict(response)

    @property
    async def stream_state(self) -> StreamState:
        """Return the current LMSP stream state including canvas size and port."""
        response = await self._handle_api_request(uri="/api/v2/device/stream")

        return StreamState.from_dict(response)

    # ------------------------------------------------------------------ #
    # Settings
    # ------------------------------------------------------------------ #

    async def set_display(
        self,
        on: bool | None = None,
        brightness: int | None = None,
        brightness_mode: BrightnessMode | None = None,
        screensaver_config: ScreensaverConfig | None = None,
    ) -> None:
        """Update display settings. Only provided arguments are sent.

        Raises:
            ValueError: If ``brightness`` is outside 0-100.
        """
        data: dict[str, Any] = {}

        if on is not None:
            data["on"] = on

        if brightness is not None:
            if not 0 <= brightness <= 100:
                raise ValueError(f"brightness must be 0-100, got {brightness}")

            data["brightness"] = brightness

        if brightness_mode is not None:
            data["brightness_mode"] = brightness_mode.value

        if screensaver_config is not None:
            data["screensaver"] = screensaver_config.to_json()

        if not data:
            return

        await self._handle_api_request(
            uri="/api/v2/device/display",
            method=hdrs.METH_PUT,
            data=data,
        )

    async def set_audio(self, volume: int) -> None:
        """Set the device speaker volume (0-100).

        Raises:
            ValueError: If ``volume`` is outside 0-100.
        """
        if not 0 <= volume <= 100:
            raise ValueError(f"volume must be 0-100, got {volume}")

        await self._handle_api_request(
            uri="/api/v2/device/audio",
            method=hdrs.METH_PUT,
            data={"volume": volume},
        )

    async def set_bluetooth(
        self, active: bool | None = None, name: str | None = None
    ) -> None:
        """Update Bluetooth settings. Only provided arguments are sent."""
        data: dict[str, Any] = {}

        if active is not None:
            data["active"] = active

        if name is not None:
            data["name"] = name

        if not data:
            return

        await self._handle_api_request(
            uri="/api/v2/device/bluetooth",
            method=hdrs.METH_PUT,
            data=data,
        )

    # ------------------------------------------------------------------ #
    # Apps
    # ------------------------------------------------------------------ #

    async def get_installed_app(self, app_id: str) -> App:
        """Return a single installed app by its ID.

        Raises:
            LaMetricNotFoundError: If no app with this ID is installed.
        """
        response = await self._handle_api_request(
            uri=f"/api/v2/device/apps/{_quote(app_id)}"
        )

        return App.from_dict(response)

    async def activate_next_app(self) -> None:
        """Switch the display to the next app (never retried automatically)."""
        await self._handle_api_request(
            uri="/api/v2/device/apps/next", method=hdrs.METH_PUT
        )

    async def activate_previous_app(self) -> None:
        """Switch the display to the previous app (never retried automatically)."""
        await self._handle_api_request(
            uri="/api/v2/device/apps/prev", method=hdrs.METH_PUT
        )

    async def activate_widget(self, app_id: str, widget_id: str) -> None:
        """Bring a specific widget to the foreground."""
        await self._handle_api_request(
            uri=(
                f"/api/v2/device/apps/{_quote(app_id)}"
                f"/widgets/{_quote(widget_id)}/activate"
            ),
            method=hdrs.METH_PUT,
        )

    async def activate_action(
        self,
        app_id: str,
        widget_id: str,
        action_id: str,
        action_parameters: dict[str, Any] | None = None,
        visible: bool = True,
    ) -> None:
        """Trigger an action on a widget.

        Args:
            app_id: ID of the app that owns the widget.
            widget_id: ID of the widget.
            action_id: ID of the action to trigger.
            action_parameters: Optional parameters for the action.
            visible: Whether to bring the widget to the foreground
                (sent to the device as ``activate``).
        """
        data: dict[str, Any] = {"id": action_id, "activate": visible}

        if action_parameters is not None:
            data["params"] = action_parameters

        await self._handle_api_request(
            uri=(
                f"/api/v2/device/apps/{_quote(app_id)}"
                f"/widgets/{_quote(widget_id)}/actions"
            ),
            method=hdrs.METH_POST,
            data=data,
        )

    # ------------------------------------------------------------------ #
    # Notifications
    # ------------------------------------------------------------------ #

    async def send_notification(self, notification: Notification) -> str:
        """Queue a notification on the device and return its assigned ID.

        Not retried automatically: a timed-out request may already have been
        processed, and a retry would show the notification twice.
        """
        response = await self._handle_api_request(
            uri="/api/v2/device/notifications",
            method=hdrs.METH_POST,
            data=notification.to_dict(),
        )

        return cast(str, response["success"]["id"])

    async def dismiss_notification(self, notification_id: str) -> None:
        """Remove a queued notification by its ID.

        Raises:
            LaMetricNotFoundError: If the notification does not exist (anymore).
        """
        await self._handle_api_request(
            uri=f"/api/v2/device/notifications/{_quote(notification_id)}",
            method=hdrs.METH_DELETE,
        )

    async def dismiss_current_notification(self) -> None:
        """Dismiss the notification currently shown on the display.

        Does nothing if there is none, or if it expires before it can be
        dismissed.
        """
        if (current_notification := await self.current_notification) is None:
            return

        if current_notification.id is None:
            raise LaMetricApiError(
                f"Current notification has no ID, "
                f"cannot be dismissed: {current_notification}"
            )

        with contextlib.suppress(LaMetricNotFoundError):
            await self.dismiss_notification(current_notification.id)

    async def dismiss_all_notifications(self) -> None:
        """Dismiss all queued notifications in reverse order.

        Notifications that expire in the meantime are skipped.
        """
        notifications = await self.notifications

        for notification in reversed(notifications):
            if notification.id is None:
                continue

            with contextlib.suppress(LaMetricNotFoundError):
                await self.dismiss_notification(notification.id)

    # ------------------------------------------------------------------ #
    # LMSP streaming
    # ------------------------------------------------------------------ #

    async def start_stream(self, stream_config: StreamConfig) -> str | None:
        """Start an LMSP stream and return the session ID, or None on failure.

        Reads the stream parameters from the device once, pre-builds the packet
        header and opens a single UDP endpoint that is reused for all frames
        until ``stop_stream`` (or ``close``) is called.
        """
        response = await self._handle_api_request(
            uri="/api/v2/device/stream/start",
            method=hdrs.METH_PUT,
            data=stream_config.to_dict(),
        )

        data = (response.get("success") or {}).get("data")

        if data is None:
            return None

        try:
            session_id = str(data["session_id"])
            session_bytes = bytes.fromhex(session_id)
        except (KeyError, ValueError) as error:
            raise LaMetricApiError(
                f"Invalid session ID in stream start response: {data!r}"
            ) from error

        if len(session_bytes) != _LMSP_SESSION_ID_SIZE:
            raise LaMetricApiError(
                f"Session ID must be {_LMSP_SESSION_ID_SIZE} bytes, "
                f"got {len(session_bytes)}: {session_id}"
            )

        stream_state = await self.stream_state

        canvas_area = (
            stream_state.canvas.triangle
            if stream_config.render_mode == CanvasRenderMode.TRIANGLE
            else stream_state.canvas.pixel
        )

        width = canvas_area.size.width
        height = canvas_area.size.height
        payload_size = width * height * 3

        if payload_size > _LMSP_MAX_PAYLOAD:
            raise LaMetricUnsupportedError(
                f"Canvas {width}x{height} needs {payload_size} bytes per frame, "
                f"more than the LMSP limit of {_LMSP_MAX_PAYLOAD}"
            )

        header = _LMSP_HEADER.pack(
            stream_state.protocol.encode().ljust(4, b"\x00")[:4],
            int(str(stream_state.version.major)),
            session_bytes,
            0x00,  # content encoding: RAW
            0x00,  # reserved
            1,  # canvas area count
            0x00,  # reserved
            0,  # canvas area x
            0,  # canvas area y
            width,
            height,
            payload_size,
        )

        await self._close_stream()

        try:
            # remote_addr resolves the host once (non-blocking) and connects the
            # UDP socket, so sendto() needs no address per frame.
            (
                transport,
                protocol,
            ) = await asyncio.get_running_loop().create_datagram_endpoint(
                _LmspProtocol,
                remote_addr=(self.host, stream_state.port),
            )
        except OSError as error:
            raise LaMetricConnectionError(
                f"Could not open UDP stream to {self.host}:{stream_state.port}: {error}"
            ) from error

        self._stream = _StreamSession(
            session_id=session_id.lower(),
            header=header,
            payload_size=payload_size,
            transport=transport,
            protocol=protocol,
        )

        return session_id

    async def stop_stream(self) -> None:
        """Stop the active LMSP stream and return the device to normal operation.

        The local UDP endpoint is closed even if the request to the device fails.
        """
        try:
            await self._handle_api_request(
                uri="/api/v2/device/stream/stop",
                method=hdrs.METH_PUT,
            )
        finally:
            await self._close_stream()

    async def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.transport.close()
            self._stream = None

    async def send_stream_data(self, session_id: str, rgb888_data: bytes) -> None:
        """Send a single LMSP UDP frame to the device.

        Uses the header and UDP endpoint prepared by ``start_stream``, so no
        network lookups, sockets or struct packing happen per frame. If the
        send buffer is full (the network cannot keep up), the frame is
        dropped, which is the right behavior for a live stream.

        Args:
            session_id: Hex session ID returned by ``start_stream``.
            rgb888_data: Raw pixel data in RGB888 format (R, G, B per pixel),
                covering the full canvas (``width * height * 3`` bytes).

        Raises:
            LaMetricApiError: If no stream is active.
            LaMetricConnectionError: If the UDP endpoint is closed.
            ValueError: If the session ID or the frame size does not match.
        """
        stream = self._stream

        if stream is None:
            raise LaMetricApiError("No active stream, call start_stream() first")

        if session_id.lower() != stream.session_id:
            raise ValueError(
                f"Session ID {session_id} does not match active stream "
                f"{stream.session_id}"
            )

        if len(rgb888_data) != stream.payload_size:
            raise ValueError(
                f"Frame must be {stream.payload_size} bytes (width * height * 3), "
                f"got {len(rgb888_data)}"
            )

        transport = stream.transport

        if transport.is_closing():
            raise LaMetricConnectionError("UDP stream endpoint is closed")

        if stream.protocol.paused:
            _LOGGER.debug("Send buffer full, dropping frame")
            return

        transport.sendto(stream.header + rgb888_data)

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    async def close(self) -> None:
        """Close the UDP stream endpoint and, if owned, the HTTP session."""
        await self._close_stream()

        if self._close_session and self.session is not None:
            await self.session.close()
            self.session = None
            self._close_session = False

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_exc_info: object) -> None:
        await self.close()
