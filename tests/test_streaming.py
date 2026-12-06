"""Tests for LMSP streaming."""

from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable
from typing import Any

import pytest
from pytest import MonkeyPatch

from lametric.const import CanvasFillType, CanvasPostProcessType, CanvasRenderMode
from lametric.device import LaMetricDevice
from lametric.device_configs import CanvasPostProcess, StreamConfig
from lametric.exceptions import LaMetricApiError

SESSION_ID = "a2891aa891ab4f8e8a1a16eb319b00f3"
HOST = "192.168.1.42"
PORT = 9999


class FakeTransport(asyncio.DatagramTransport):
    """Records sent datagrams instead of touching the network."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[bytes] = []
        self.closed = False

    def sendto(self, data: bytes | bytearray | memoryview, addr: Any = None) -> None:
        self.sent.append(bytes(data))

    def is_closing(self) -> bool:
        return self.closed

    def close(self) -> None:
        self.closed = True


class FakeApiDevice(LaMetricDevice):
    """Device whose HTTP API is replaced by canned responses."""

    async def _handle_api_request(
        self,
        uri: str,
        method: str = "GET",
        data: dict[str, Any] | None = None,
    ) -> Any:
        if uri == "/api/v2/device/stream":
            return {
                "protocol": "lmsp",
                "version": "1.0",
                "port": PORT,
                "status": "receiving",
                "canvas": {
                    "pixel": {"size": {"width": 2, "height": 1}},
                    "triangle": {"size": {"width": 4, "height": 2}},
                },
            }

        assert uri == "/api/v2/device/stream/start"
        assert method == "PUT"
        assert data is not None
        assert data["fill_type"] == "scale"
        return {"success": {"data": {"session_id": SESSION_ID}}}


def _install_fake_endpoint(
    monkeypatch: MonkeyPatch,
) -> tuple[FakeTransport, list[tuple[str, int]]]:
    """Replace the loop's UDP endpoint factory. Call inside a running loop."""
    transport = FakeTransport()
    remote_addrs: list[tuple[str, int]] = []

    async def fake_create_datagram_endpoint(
        factory: Callable[[], Any], *, remote_addr: tuple[str, int]
    ) -> tuple[FakeTransport, Any]:
        remote_addrs.append(remote_addr)
        return transport, factory()

    monkeypatch.setattr(
        asyncio.get_running_loop(),
        "create_datagram_endpoint",
        fake_create_datagram_endpoint,
    )

    return transport, remote_addrs


def _config() -> StreamConfig:
    return StreamConfig(
        fill_type=CanvasFillType.SCALE,
        render_mode=CanvasRenderMode.PIXEL,
        post_process=CanvasPostProcess(type=CanvasPostProcessType.NONE),
    )


def test_start_stream_returns_session_id_from_response_mapping(
    monkeypatch: MonkeyPatch,
) -> None:
    async def run() -> None:
        transport, remote_addrs = _install_fake_endpoint(monkeypatch)
        device = FakeApiDevice(host=HOST, api_key="key")

        session_id = await device.start_stream(_config())

        assert session_id == SESSION_ID
        assert remote_addrs == [(HOST, PORT)]

        await device.close()

        assert transport.closed

    asyncio.run(run())


def test_send_stream_data_builds_lmsp_packet_from_stream_state(
    monkeypatch: MonkeyPatch,
) -> None:
    async def run() -> None:
        transport, _ = _install_fake_endpoint(monkeypatch)
        device = FakeApiDevice(host=HOST, api_key="key")
        await device.start_stream(_config())

        pixels = bytes([1, 2, 3, 4, 5, 6])
        await device.send_stream_data(SESSION_ID, pixels)

        expected_header = struct.pack(
            "<4sH16sBBBBHHHHH",
            b"lmsp",
            1,
            bytes.fromhex(SESSION_ID),
            0x00,
            0x00,
            1,
            0x00,
            0,
            0,
            2,
            1,
            len(pixels),
        )

        assert transport.sent == [expected_header + pixels]

    asyncio.run(run())


def test_send_stream_data_requires_active_stream() -> None:
    async def run() -> None:
        device = FakeApiDevice(host=HOST, api_key="key")

        with pytest.raises(LaMetricApiError):
            await device.send_stream_data(SESSION_ID, bytes(6))

    asyncio.run(run())


def test_send_stream_data_rejects_wrong_frame_size(
    monkeypatch: MonkeyPatch,
) -> None:
    async def run() -> None:
        transport, _ = _install_fake_endpoint(monkeypatch)
        device = FakeApiDevice(host=HOST, api_key="key")
        await device.start_stream(_config())

        with pytest.raises(ValueError, match="6 bytes"):
            await device.send_stream_data(SESSION_ID, bytes(5))

        assert transport.sent == []

    asyncio.run(run())
