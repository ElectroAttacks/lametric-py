"""Tests for the undocumented LaMetric Private API v1 widget push endpoint."""

import asyncio
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from aiohttp.helpers import BasicAuth

from lametric import (
    GoalFrame,
    GoalFrameData,
    LaMetricDevice,
    SimpleFrame,
    SpikeChartFrame,
)


def test_push_widget_content_posts_frames_with_access_token() -> None:
    async def run() -> None:
        class TestDevice(LaMetricDevice):
            async def _handle_api_request(
                self,
                uri: str,
                method: str = "GET",
                data: dict[str, Any] | None = None,
                access_token: str | None = None,
            ) -> Any:
                assert uri == "/api/v1/dev/widget/update/com.lametric.xxx/widget1"
                assert method == "POST"
                assert access_token == "app-access-token"
                assert data == {"frames": [{"icon": 3219, "text": "1"}]}
                return {}

        device = TestDevice(host="192.168.1.42", api_key="device-key")

        await device.push_widget_content(
            app_id="com.lametric.xxx",
            widget_id="widget1",
            access_token="app-access-token",
            frames=[SimpleFrame(icon=3219, text="1")],
        )

    asyncio.run(run())


def test_push_widget_content_serializes_goal_and_chart_frames() -> None:
    async def run() -> None:
        class TestDevice(LaMetricDevice):
            async def _handle_api_request(
                self,
                uri: str,
                method: str = "GET",
                data: dict[str, Any] | None = None,
                access_token: str | None = None,
            ) -> Any:
                assert data == {
                    "frames": [
                        {
                            "icon": "i120",
                            "goalData": {
                                "start": 0,
                                "current": 50,
                                "end": 100,
                                "unit": "%",
                            },
                        },
                        {"chartData": [1, 2, 3]},
                    ]
                }
                return {}

        device = TestDevice(host="192.168.1.42", api_key="device-key")

        await device.push_widget_content(
            app_id="com.lametric.xxx",
            widget_id="widget1",
            access_token="app-access-token",
            frames=[
                GoalFrame(
                    icon="i120",
                    goal_data=GoalFrameData(start=0, current=50, end=100, unit="%"),
                ),
                SpikeChartFrame(chart_data=[1, 2, 3]),
            ],
        )

    asyncio.run(run())


def test_handle_api_request_uses_access_token_header_instead_of_basic_auth() -> None:
    async def run() -> None:
        device = LaMetricDevice(host="192.168.1.42", api_key="device-key")

        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "application/json"}
        mock_response.json = AsyncMock(return_value={"ok": True})

        mock_session = MagicMock()
        mock_session.request = AsyncMock(return_value=mock_response)
        device.session = mock_session

        await device._handle_api_request(
            uri="/api/v1/dev/widget/update/com.lametric.xxx/widget1",
            method="POST",
            data={"frames": []},
            access_token="app-access-token",
        )

        _args, kwargs = mock_session.request.call_args
        assert kwargs["auth"] is None
        assert kwargs["headers"]["X-Access-Token"] == "app-access-token"

    asyncio.run(run())


def test_handle_api_request_defaults_to_basic_auth_without_access_token() -> None:
    async def run() -> None:
        device = LaMetricDevice(host="192.168.1.42", api_key="device-key")

        mock_response = MagicMock()
        mock_response.headers = {"Content-Type": "application/json"}
        mock_response.json = AsyncMock(return_value={"ok": True})

        mock_session = MagicMock()
        mock_session.request = AsyncMock(return_value=mock_response)
        device.session = mock_session

        await device._handle_api_request(uri="/api/v2/device")

        _args, kwargs = mock_session.request.call_args
        assert kwargs["auth"] == BasicAuth("dev", "device-key")
        assert "X-Access-Token" not in kwargs["headers"]

    asyncio.run(run())
