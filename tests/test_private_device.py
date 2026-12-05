"""Tests for the undocumented LaMetric private API client (``/api/v1``)."""

import asyncio
import gzip
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiohttp
import pytest

from lametric import (
    DeviceSettingsPage,
    LaMetricPrivateApiAuthError,
    LaMetricPrivateApiConnectionError,
    LaMetricPrivateApiError,
    LaMetricPrivateDevice,
    LoginChallenge,
    coerce_like,
    merge_settings,
    resolve_script,
    settings_script,
)


def _make_response(status: int, text: str) -> MagicMock:
    response = MagicMock()
    response.status = status
    response.text = AsyncMock(return_value=text)
    return response


def _make_session(response: MagicMock) -> MagicMock:
    session = MagicMock()
    session.request = AsyncMock(return_value=response)
    return session


def _make_get_session(response: MagicMock) -> MagicMock:
    """Build a session mock whose ``.get()`` behaves as an async context manager."""

    class FakeCtx:
        async def __aenter__(self) -> MagicMock:
            return response

        async def __aexit__(self, *_exc_info: object) -> bool:
            return False

    session = MagicMock()
    session.get = MagicMock(return_value=FakeCtx())
    return session


# ---------------------------------------------------------------------------
# _request() - auth headers and error mapping
# ---------------------------------------------------------------------------


def test_request_sends_auth_cookie_when_authorised() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="my-key", password="pw")
        device.session = _make_session(_make_response(200, '{"ok": true}'))

        result = await device._request("GET", "/api/v1/info")

        assert result == {"ok": True}
        _args, kwargs = device.session.request.call_args
        assert kwargs["headers"]["Cookie"] == (
            "no-auth-challenge=1; authorization=my-key:pw"
        )

    asyncio.run(run())


def test_request_without_authorised_flag_skips_cookie() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, "{}"))

        await device._request("POST", "/api/v1/user/request", authorised=False)

        _args, kwargs = device.session.request.call_args
        assert "Cookie" not in kwargs["headers"]

    asyncio.run(run())


def test_request_raises_auth_error_without_configured_key() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")

        with pytest.raises(LaMetricPrivateApiAuthError):
            await device._request("GET", "/api/v1/info")

    asyncio.run(run())


def test_request_raises_auth_error_on_401() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(401, ""))

        with pytest.raises(LaMetricPrivateApiAuthError) as excinfo:
            await device._request("GET", "/api/v1/info")

        assert excinfo.value.status == 401

    asyncio.run(run())


def test_request_raises_generic_error_on_other_4xx() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(404, "not found"))

        with pytest.raises(LaMetricPrivateApiError) as excinfo:
            await device._request("GET", "/api/v1/apps/missing")

        assert excinfo.value.status == 404

    asyncio.run(run())


def test_request_returns_none_for_empty_body() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, "   "))

        assert await device._request("GET", "/api/v1/info") is None

    asyncio.run(run())


def test_request_returns_raw_text_for_non_json_body() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, "plain text"))

        assert await device._request("GET", "/api/v1/info") == "plain text"

    asyncio.run(run())


def test_request_raises_connection_error_on_timeout() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k", request_timeout=0.01)

        async def _slow(*_args: Any, **_kwargs: Any) -> MagicMock:
            await asyncio.sleep(1)
            return _make_response(200, "{}")

        device.session = MagicMock()
        device.session.request = AsyncMock(side_effect=_slow)

        with pytest.raises(LaMetricPrivateApiConnectionError):
            await device._request("GET", "/api/v1/info")

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Apps - settings read/write
# ---------------------------------------------------------------------------


def test_get_widget_settings_returns_empty_dict_for_non_dict_response() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, "null"))

        assert await device.get_widget_settings("pkg", "w1") == {}

    asyncio.run(run())


def test_put_widget_settings_rejects_empty_settings() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")

        with pytest.raises(LaMetricPrivateApiError, match="empty"):
            await device.put_widget_settings("pkg", "w1", {})

    asyncio.run(run())


def test_update_widget_settings_merges_and_writes_back() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        responses = iter(
            [
                _make_response(200, '{"color": {"scheme": "red"}, "speed": "5"}'),
                _make_response(200, "{}"),
            ]
        )
        device.session = MagicMock()
        device.session.request = AsyncMock(side_effect=lambda *a, **kw: next(responses))

        written = await device.update_widget_settings(
            "pkg", "w1", {"color.scheme": "blue", "speed": 7}
        )

        assert written == {"color": {"scheme": "blue"}, "speed": "7"}

    asyncio.run(run())


def test_get_apps_status_returns_list_as_is() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(
            _make_response(200, '[{"package": "a"}, {"package": "b"}]')
        )

        assert await device.get_apps_status() == [
            {"package": "a"},
            {"package": "b"},
        ]

    asyncio.run(run())


def test_get_device_icons_filters_non_dict_items() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(
            _make_response(200, '[{"id": 1}, "not-a-dict", {"id": 2}]')
        )

        assert await device.get_device_icons() == [{"id": 1}, {"id": 2}]

    asyncio.run(run())


def test_get_device_settings_flattens_sections_and_options() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(
            _make_response(
                200,
                """
                {
                    "settings_descriptor": [
                        {
                            "title": "Display",
                            "options": [
                                {"class": "brightness", "title": "Brightness"},
                                {"class": "no-title-option"},
                                {"ignored": "missing class"}
                            ]
                        },
                        "not-a-section"
                    ]
                }
                """,
            )
        )

        pages = await device.get_device_settings()

        assert pages == [
            DeviceSettingsPage(
                control="brightness",
                title="Brightness",
                id=None,
                section="Display",
            ),
            DeviceSettingsPage(
                control="no-title-option",
                title="no-title-option",
                id=None,
                section="Display",
            ),
        ]

    asyncio.run(run())


def test_get_device_settings_stringifies_numeric_id() -> None:
    """Regression test: the device may send "id" as a JSON number, but
    DeviceSettingsPage.id is typed str | None."""

    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(
            _make_response(
                200,
                """
                {
                    "settings_descriptor": [
                        {
                            "title": "Display",
                            "options": [
                                {"class": "brightness", "title": "Brightness", "id": 42}
                            ]
                        }
                    ]
                }
                """,
            )
        )

        pages = await device.get_device_settings()

        assert pages == [
            DeviceSettingsPage(
                control="brightness",
                title="Brightness",
                id="42",
                section="Display",
            ),
        ]
        assert isinstance(pages[0].id, str)

    asyncio.run(run())


def test_update_widget_settings_raises_when_nothing_to_merge_into() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, "null"))

        with pytest.raises(LaMetricPrivateApiError, match="No settings found"):
            await device.update_widget_settings("pkg", "w1", {"speed": 1})

    asyncio.run(run())


def test_get_settings_page_returns_none_on_404() -> None:
    async def run() -> None:
        response = MagicMock()
        response.status = 404

        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_get_session(response)

        assert await device.get_settings_page("pkg") is None

    asyncio.run(run())


def test_get_settings_page_returns_script_name_and_source() -> None:
    async def run() -> None:
        index_html = (
            '<script src="./static/js/vendor.js"></script>'
            '<script src="./static/js/main.abc123.js"></script>'
        )
        script_source = "console.log('settings page')"

        responses = iter(
            [
                MagicMock(status=200, content=MagicMock()),
                MagicMock(status=200, content=MagicMock()),
            ]
        )

        async def index_chunks() -> Any:
            yield index_html.encode()

        async def script_chunks() -> Any:
            yield script_source.encode()

        chunk_iters = iter([index_chunks(), script_chunks()])

        class SequentialGetCtx:
            async def __aenter__(self) -> MagicMock:
                response = next(responses)
                response.content.iter_chunked = MagicMock(
                    return_value=next(chunk_iters)
                )
                return response

            async def __aexit__(self, *_exc_info: object) -> bool:
                return False

        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = MagicMock()
        device.session.get = MagicMock(return_value=SequentialGetCtx())

        result = await device.get_settings_page("pkg")

        assert result == ("main.abc123.js", script_source)

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Login flow
# ---------------------------------------------------------------------------


def test_request_login_returns_challenge() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(
            _make_response(
                200,
                '{"challenge": {"uuid": "abc-123", "type": "button"}}',
            )
        )

        challenge = await device.request_login()

        assert challenge == LoginChallenge(uuid="abc-123", type="button")

    asyncio.run(run())


def test_request_login_url_encodes_group() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(
            _make_response(
                200,
                '{"challenge": {"uuid": "abc-123", "type": "button"}}',
            )
        )

        await device.request_login(group="web admin&x=1")

        _args, _kwargs = device.session.request.call_args
        assert (
            _args[1] == "http://1.2.3.4/api/v1/user/request?group=web%20admin%26x%3D1"
        )

    asyncio.run(run())


def test_request_login_raises_on_malformed_response() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, "{}"))

        with pytest.raises(LaMetricPrivateApiError, match="Unexpected login answer"):
            await device.request_login()

    asyncio.run(run())


def test_request_login_returns_color_pick_challenge() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(
            _make_response(
                200,
                '{"challenge": {"uuid": "abc-123", "type": "pick_color",'
                ' "duration": 60, "state": "in-progress",'
                ' "options": {"colors": ["ff0000", "00ff00", "0000ff"]}}}',
            )
        )

        challenge = await device.request_login()

        assert challenge == LoginChallenge(
            uuid="abc-123",
            type="pick_color",
            duration=60,
            state="in-progress",
            colors=["ff0000", "00ff00", "0000ff"],
        )

    asyncio.run(run())


def test_answer_login_color_puts_color_to_challenge() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, "{}"))

        await device.answer_login_color("abc-123", "ff0000")

        call_args, kwargs = device.session.request.call_args
        assert call_args[0] == "PUT"
        assert call_args[1] == "http://1.2.3.4/api/v1/user/challenge/abc-123"
        assert kwargs["json"] == {"color": "ff0000"}

    asyncio.run(run())


def test_answer_login_password_puts_password_to_challenge() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, "{}"))

        await device.answer_login_password("abc-123", "secret")

        call_args, kwargs = device.session.request.call_args
        assert call_args[0] == "PUT"
        assert call_args[1] == "http://1.2.3.4/api/v1/user/challenge/abc-123"
        assert kwargs["json"] == {"password": "secret"}

    asyncio.run(run())


def test_login_state_returns_state_field() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, '{"state": "resolved"}'))

        assert await device.login_state("abc-123") == "resolved"

    asyncio.run(run())


def test_login_state_returns_empty_string_for_non_dict_response() -> None:
    """Regression test: a plain-text/non-JSON body must not raise AttributeError."""

    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, "not json"))

        assert await device.login_state("abc-123") == ""

    asyncio.run(run())


def test_finish_login_returns_key_and_password() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(
            _make_response(200, '{"user": {"key": "new-key", "password": "new-pw"}}')
        )

        key, password = await device.finish_login("abc-123")

        assert (key, password) == ("new-key", "new-pw")

    asyncio.run(run())


def test_finish_login_raises_without_key() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4")
        device.session = _make_session(_make_response(200, '{"user": {}}'))

        with pytest.raises(LaMetricPrivateApiError, match="no login"):
            await device.finish_login("abc-123")

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Simple GET wrappers - each must hit its own, distinct endpoint path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("method_name", "args", "expected_path"),
    [
        ("get_app", ("pkg",), "/api/v1/apps/pkg"),
        ("get_widget_settings", ("pkg", "w1"), "/api/v1/apps/pkg/w1/settings"),
        ("get_dmx", (), "/api/v1/dmx"),
        ("get_info", (), "/api/v1/info"),
        ("get_display", (), "/api/v1/display"),
        ("get_screensaver", (), "/api/v1/screensaver"),
        ("get_status", (), "/api/v1/status"),
        ("get_layout", (), "/api/v1/layout"),
        ("get_privacy", (), "/api/v1/privacy"),
        ("get_autoupdate", (), "/api/v1/autoupdate"),
        ("get_clock", (), "/api/v1/clock"),
        ("get_locale", (), "/api/v1/i18n/locale"),
    ],
)
def test_get_dict_methods_hit_their_own_endpoint(
    method_name: str, args: tuple[str, ...], expected_path: str
) -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, '{"ok": true}'))

        result = await getattr(device, method_name)(*args)

        assert result == {"ok": True}
        call_args, _kwargs = device.session.request.call_args
        assert call_args[1] == f"http://1.2.3.4{expected_path}"

    asyncio.run(run())


def test_get_supported_locales_filters_and_stringifies() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(
            _make_response(200, '{"supported": ["en", "de", 7]}')
        )

        result = await device.get_supported_locales("language")

        assert result == ["en", "de", "7"]
        call_args, _kwargs = device.session.request.call_args
        assert call_args[1] == "http://1.2.3.4/api/v1/i18n/locales/language"

    asyncio.run(run())


def test_get_supported_locales_returns_empty_list_without_supported_key() -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, "{}"))

        assert await device.get_supported_locales("region") == []

    asyncio.run(run())


@pytest.mark.parametrize(
    ("method_name", "args", "expected_method", "expected_path", "expected_json"),
    [
        ("put_dmx", ({"a": 1},), "PUT", "/api/v1/dmx", {"a": 1}),
        (
            "highlight_panel",
            ("panel-uuid", "#FF0000"),
            "POST",
            "/api/v1/dmx/highlight",
            {"uuid": "panel-uuid", "color": "#FF0000"},
        ),
        (
            "set_screensaver",
            ({"enabled": True},),
            "PUT",
            "/api/v1/screensaver",
            {"enabled": True},
        ),
        (
            "set_device_shared",
            (True,),
            "PUT",
            "/api/v1/security",
            {"access": "public"},
        ),
        (
            "set_device_shared",
            (False,),
            "PUT",
            "/api/v1/security",
            {"access": "private"},
        ),
        (
            "set_privacy",
            ({"analytics": False},),
            "PUT",
            "/api/v1/privacy",
            {"analytics": False},
        ),
        (
            "set_autoupdate",
            (True,),
            "PUT",
            "/api/v1/autoupdate",
            {"enabled": True},
        ),
        (
            "set_clock",
            ({"timezone": "UTC"},),
            "PUT",
            "/api/v1/clock",
            {"timezone": "UTC"},
        ),
        (
            "set_locale",
            ("en_US",),
            "PUT",
            "/api/v1/i18n/locale",
            {"locale": "en_US"},
        ),
        (
            "set_text_animation",
            ("Scroll", 0.5),
            "PUT",
            "/api/v1/display/text",
            {"scroll_type": "Scroll", "scroll_speed": 0.5},
        ),
        (
            "set_text_animation",
            ("Scroll", None),
            "PUT",
            "/api/v1/display/text",
            {"scroll_type": "Scroll"},
        ),
    ],
)
def test_write_methods_send_expected_method_path_and_payload(
    method_name: str,
    args: tuple[Any, ...],
    expected_method: str,
    expected_path: str,
    expected_json: dict[str, Any],
) -> None:
    async def run() -> None:
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_session(_make_response(200, ""))

        await getattr(device, method_name)(*args)

        call_args, call_kwargs = device.session.request.call_args
        assert call_args[0] == expected_method
        assert call_args[1] == f"http://1.2.3.4{expected_path}"
        assert call_kwargs["json"] == expected_json

    asyncio.run(run())


# ---------------------------------------------------------------------------
# download() - size guard and retries
# ---------------------------------------------------------------------------


def test_download_raises_when_exceeding_max_bytes() -> None:
    async def run() -> None:
        async def iter_chunks() -> Any:
            yield b"x" * 10

        response = MagicMock()
        response.status = 200
        response.content.iter_chunked = MagicMock(return_value=iter_chunks())

        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_get_session(response)

        with pytest.raises(LaMetricPrivateApiError, match="larger than"):
            await device.download("http://1.2.3.4/big", max_bytes=5)

    asyncio.run(run())


def test_download_retries_on_connection_error_then_succeeds() -> None:
    async def run() -> None:
        async def iter_chunks() -> Any:
            yield b"ok"

        response = MagicMock()
        response.status = 200
        response.content.iter_chunked = MagicMock(return_value=iter_chunks())

        class FailThenSucceedCtx:
            def __init__(self, raise_once: list[bool]) -> None:
                self._raise_once = raise_once

            async def __aenter__(self) -> MagicMock:
                if self._raise_once.pop(0):
                    raise aiohttp.ClientConnectionError("boom")
                return response

            async def __aexit__(self, *_exc_info: object) -> bool:
                return False

        raise_once = [True, False]
        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = MagicMock()
        device.session.get = MagicMock(
            side_effect=lambda *a, **kw: FailThenSucceedCtx(raise_once)
        )

        body = await device.download("http://1.2.3.4/icon.png")

        assert body == b"ok"
        assert device.session.get.call_count == 2

    asyncio.run(run())


def test_get_raw_decompresses_gzip_without_content_encoding_header() -> None:
    async def run() -> None:
        compressed = gzip.compress(b"console.log('hi')")

        async def iter_chunks() -> Any:
            yield compressed

        response = MagicMock()
        response.status = 200
        response.content.iter_chunked = MagicMock(return_value=iter_chunks())

        device = LaMetricPrivateDevice(host="1.2.3.4", key="k")
        device.session = _make_get_session(response)

        body = await device.get_raw("/api/v1/apps/pkg/res/main.js")

        assert body == b"console.log('hi')"

    asyncio.run(run())


# ---------------------------------------------------------------------------
# Module-level helper functions
# ---------------------------------------------------------------------------


def test_coerce_like_matches_existing_bool_type() -> None:
    assert coerce_like(True, "false") is False
    assert coerce_like(False, "yes") is True


def test_coerce_like_matches_existing_numeric_string_type() -> None:
    assert coerce_like("71", 42) == "42"
    assert coerce_like("71", 3.0) == "3"
    assert coerce_like("71", True) == "1"


def test_coerce_like_matches_existing_int_and_float_types() -> None:
    assert coerce_like(1, "2") == 2
    assert coerce_like(1.0, "2.5") == 2.5


def test_coerce_like_passes_through_unknown_types() -> None:
    assert coerce_like(None, "value") == "value"


def test_merge_settings_applies_dotted_path_and_keeps_type() -> None:
    current = {"color": {"scheme": "red"}, "speed": "5"}

    merged = merge_settings(current, {"color.scheme": "blue", "speed": 9})

    assert merged == {"color": {"scheme": "blue"}, "speed": "9"}
    # The original object must not be mutated.
    assert current == {"color": {"scheme": "red"}, "speed": "5"}


def test_merge_settings_creates_missing_intermediate_objects() -> None:
    merged = merge_settings({}, {"a.b.c": 1})

    assert merged == {"a": {"b": {"c": 1}}}


def test_settings_script_prefers_main_script() -> None:
    html = (
        '<script src="./static/js/vendor.a1b2.js"></script>'
        '<script src="./static/js/main.c3d4.js"></script>'
    )

    assert settings_script(html) == "./static/js/main.c3d4.js"


def test_settings_script_returns_none_without_scripts() -> None:
    assert settings_script("<html></html>") is None


def test_resolve_script_handles_relative_and_absolute_paths() -> None:
    assert (
        resolve_script(
            "/api/v1/apps/pkg/res/assets/web_settings", "./static/js/main.js"
        )
        == "/api/v1/apps/pkg/res/assets/web_settings/static/js/main.js"
    )
    assert resolve_script("/api/v1/apps/pkg/res", "/other/path/main.js") == (
        "/other/path/main.js"
    )
