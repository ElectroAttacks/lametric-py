import asyncio
from typing import Any

from lametric import LaMetricDevice


def test_activate_action_sends_params_key_without_parameters() -> None:
    """Regression test: the documented Device API v2 field is "params", not
    "parameters" (confirmed against the official API docs and a reference
    client implementation)."""

    async def run() -> None:
        captured: dict[str, Any] = {}

        class TestDevice(LaMetricDevice):
            async def _handle_api_request(
                self,
                uri: str,
                method: str = "GET",
                data: dict[str, Any] | None = None,
            ) -> Any:
                captured["uri"] = uri
                captured["method"] = method
                captured["data"] = data
                return {}

        device = TestDevice(host="192.168.1.42", api_key="device-key")

        await device.activate_action(
            app_id="com.lametric.clock",
            widget_id="widget1",
            action_id="clock.alarm",
            action_parameters={"enabled": True},
            visible=False,
        )

        assert captured["uri"] == (
            "/api/v2/device/apps/com.lametric.clock/widgets/widget1/actions"
        )
        assert captured["method"] == "POST"
        assert captured["data"] == {
            "id": "clock.alarm",
            "activate": False,
            "params": {"enabled": True},
        }

    asyncio.run(run())


def test_activate_action_omits_params_when_not_given() -> None:
    async def run() -> None:
        captured: dict[str, Any] = {}

        class TestDevice(LaMetricDevice):
            async def _handle_api_request(
                self,
                uri: str,
                method: str = "GET",
                data: dict[str, Any] | None = None,
            ) -> Any:
                captured["data"] = data
                return {}

        device = TestDevice(host="192.168.1.42", api_key="device-key")

        await device.activate_action(
            app_id="com.lametric.clock", widget_id="widget1", action_id="clock.alarm"
        )

        assert captured["data"] == {"id": "clock.alarm", "activate": True}

    asyncio.run(run())
