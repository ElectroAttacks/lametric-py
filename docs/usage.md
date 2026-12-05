# Usage

## Local Device Client

`LaMetricDevice` wraps the local HTTPS API exposed by a device on port `4343`.

```python
import asyncio

from lametric import LaMetricDevice


async def main() -> None:
    async with LaMetricDevice(host="192.168.1.42", api_key="device-api-key") as device:
        state = await device.state
        print(state.display.brightness)


asyncio.run(main())
```

### Common operations

```python
await device.set_audio(25)
await device.set_display(on=True, brightness=75)
await device.set_bluetooth(active=True, name="Office SKY")
```

`set_display` accepts optional `brightness_mode` and `screensaver_config` arguments:

```python
from lametric import (
    BrightnessMode,
    ScreensaverConfig,
    ScreensaverConfigParams,
    ScreensaverModes,
)
from datetime import datetime

await device.set_display(brightness_mode=BrightnessMode.AUTO)

await device.set_display(
    screensaver_config=ScreensaverConfig(
        enabled=True,
        mode=ScreensaverModes.TIME_BASED,
        mode_params=ScreensaverConfigParams(
            enabled=True,
            start_time_gmt=datetime(2000, 1, 1, 22, 0),
            end_time_gmt=datetime(2000, 1, 1, 7, 0),
        ),
    )
)
```

### App management

```python
apps = await device.installed_apps
weather = await device.get_installed_app("com.lametric.weather")
await device.activate_next_app()
await device.activate_previous_app()
await device.activate_widget(app_id="com.example.app", widget_id="main")
```

Trigger a widget action with optional parameters:

```python
await device.activate_action(
    app_id="com.example.app",
    widget_id="main",
    action_id="my_action",
    action_parameters={"key": "value"},
    visible=True,
)
```

### Notifications

#### Sending and dismissing

```python
from lametric import (
    BuiltinSound,
    Notification,
    NotificationData,
    NotificationPriority,
    NotificationSound,
    SimpleFrame,
)

notification = Notification(
    priority=NotificationPriority.INFO,
    model=NotificationData(
        frames=[SimpleFrame(text="Build successful")],
        sound=BuiltinSound(id=NotificationSound.POSITIVE1),
    ),
)

notification_id = await device.send_notification(notification)
await device.dismiss_notification(notification_id)
```

Dismiss the currently displayed notification or clear the whole queue:

```python
await device.dismiss_current_notification()
await device.dismiss_all_notifications()
```

#### Reading the queue

```python
queued = await device.notifications  # list[Notification]
current = await device.current_notification  # Notification | None
```

#### Frame types

`SimpleFrame` shows text with an optional icon. `GoalFrame` displays a progress
indicator; `SpikeChartFrame` renders a compact bar chart:

```python
from lametric import GoalFrame, GoalFrameData, SpikeChartFrame

goal_frame = GoalFrame(
    icon="i1234",
    goal_data=GoalFrameData(start=0, current=42, end=100, unit="%"),
)

chart_frame = SpikeChartFrame(chart_data=[1, 3, 5, 3, 1, 0, 2])
```

#### Sound types

`BuiltinSound` covers both notification and alarm presets — the category is
inferred automatically:

```python
from lametric import AlarmSound, BuiltinSound, NotificationSound

alert_sound = BuiltinSound(id=AlarmSound.ALARM1)  # category set to ALARMS
notify_sound = BuiltinSound(id=NotificationSound.CASH)  # category set to NOTIFICATIONS
```

`WebSound` plays audio from a URL with an optional built-in fallback:

```python
from lametric import WebSound

sound = WebSound(
    url="https://example.com/alert.mp3",
    fallback=BuiltinSound(id=NotificationSound.NOTIFICATION),
)
```

### Pushing content to a custom "Local Push" widget (Private API v1)

Custom [indicator apps](https://developer.lametric.com) with their
"Communication type" set to **Local Push** accept content pushed directly
over the local network. This uses the undocumented **Private API v1**
(`/api/v1/dev/widget/update`), authenticated with the per-app access token
shown on the app's details page instead of the device API key:

```python
await device.push_widget_content(
    app_id="com.lametric.xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
    widget_id="1",
    access_token="app-specific-access-token",
    frames=[SimpleFrame(icon=3219, text="42")],
)
```

`frames` accepts the same `SimpleFrame`, `GoalFrame`, and `SpikeChartFrame`
types used for notifications. This only works for custom apps you created
yourself — built-in LaMetric apps do not accept pushed content, and "Poll"
apps must be updated at their configured data URL instead.

## Cloud Client

`LaMetricCloud` wraps `developer.lametric.com` with bearer-token authentication.

```python
import asyncio

from lametric import LaMetricCloud


async def main() -> None:
    async with LaMetricCloud(token="developer-token") as cloud:
        user = await cloud.current_user  # CloudUser
        devices = await cloud.devices  # list[CloudDevice]
        print(user.name)
        print([device.name for device in devices])


asyncio.run(main())
```

## Private API Client (undocumented, `/api/v1`)

> [!WARNING]
> `LaMetricPrivateDevice` wraps the **undocumented** local web-admin API used
> internally by the LaMetric mobile app and the device's own web portal
> (plain HTTP, port 80). It is reverse-engineered, not covered by LaMetric's
> official API reference, and response shapes may change across firmware
> versions without notice. Prefer `LaMetricDevice` (Device API v2) whenever
> an operation is available there.

It exposes app/effect settings, DMX (SKY), and device settings that the
documented Device API v2 does not cover. Authentication reuses the device
API key as a cookie (`authorization=<key>:`), or a key/password pair
obtained through the device's own pairing flow:

```python
import asyncio

from lametric import LaMetricPrivateDevice


async def main() -> None:
    async with LaMetricPrivateDevice(
        host="192.168.1.42", key="device-api-key"
    ) as device:
        info = await device.get_info()
        print(info)


asyncio.run(main())
```

### Pairing (obtaining a key/password without the device API key)

Some operations (or older devices) require a web-admin login obtained via a
physical button press on the device, instead of reusing the Device API v2 key:

```python
async with LaMetricPrivateDevice(host="192.168.1.42") as device:
    challenge = await device.request_login()  # user presses the device button
    while await device.login_state(challenge.uuid) == "in-progress":
        ...  # poll, e.g. with asyncio.sleep(1)

    key, password = await device.finish_login(challenge.uuid)
    device.key, device.password = key, password
```

### App / widget settings

```python
settings = await device.get_widget_settings(package="com.lametric.xxxx", widget="w1")

# Re-reads current settings, merges the given (possibly dotted) keys while
# preserving each value's existing JSON type, and writes the result back.
await device.update_widget_settings(
    package="com.lametric.xxxx",
    widget="w1",
    changes={"color.scheme": "blue", "speed": 7},
)

await device.clone_widget(package="com.lametric.xxxx", widget="w1")
await device.delete_widget(package="com.lametric.xxxx", widget="w1")

order = await device.get_app_order()
await device.put_app_order(order)
```

### DMX (SKY)

```python
config = await device.get_dmx()
await device.put_dmx(config)
await device.highlight_panel(panel="panel-uuid", color="#FFFF00")
```

### Device settings, display, screensaver, locale, and more

```python
await device.get_info()
await device.get_display()
await device.get_screensaver()
await device.set_screensaver({"enabled": True})
await device.get_status()
await device.set_device_shared(True)
await device.get_device_settings()  # list[DeviceSettingsPage]
await device.get_clock()
await device.get_locale()
await device.get_layout()
```

See [`src/lametric/private_api.py`](https://github.com/ElectroAttacks/lametric-py/blob/main/src/lametric/private_api.py)
for the full method list. Most endpoints return loosely-typed `dict`/`list`
objects rather than typed models, since their shape is app-specific or not
documented. `request_login()` and `get_device_settings()` return typed
`LoginChallenge` / `DeviceSettingsPage` dataclasses instead, since those
shapes are either stable (documented in this module) or constructed by the
client itself.

## Errors

The clients raise a small hierarchy of custom exceptions:

- `LaMetricApiError` for generic API failures
- `LaMetricAuthenticationError` for invalid credentials or token issues
- `LaMetricConnectionError` for timeouts, DNS issues, and transport failures
- `LaMetricUnsupportedError` for unsupported operations
- `LaMetricPrivateApiError` (and `LaMetricPrivateApiAuthError` /
  `LaMetricPrivateApiConnectionError`) for errors from `LaMetricPrivateDevice`
