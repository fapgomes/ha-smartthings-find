"""SmartTags from the SmartThings platform API.

On some accounts SmartThings Find's ``getDeviceList.do`` no longer returns
the SmartTags, while the Samsung Find app still shows them: it reads them
from the SmartThings API. With a Samsung Account grant the same API is
reachable: the master token mints a SmartThings token, which lists the
account's tags and, through the Find app installed on the account, their
last known positions. Like ``api.py``, this module has no Home Assistant
imports so it can be tested on its own.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    from .api import StfLocation, parse_battery
except ImportError:  # tests import the module on its own
    from api import StfLocation, parse_battery  # type: ignore[no-redef]

# Identity of the SmartThings Android app, as the Find plugin sends it.
ST_CLIENT_ID = "6iado3s6jc"
ST_SCOPE = "iot.client"
ST_APP_VERSION = "1.8.21.28"
ST_DEVICE_MODEL = "Google Pixel 8 Pro"
ST_OS = "Android 14"
ST_USER_AGENT = (
    f"Android/OneApp/{ST_APP_VERSION}/Main ({ST_DEVICE_MODEL}; Android 14/14) "
    "SmartKit/4.423.1"
)

TAG_OCF_TYPE = "x.com.st.d.tag"
FIND_PLUGIN_ID = "com.samsung.android.plugin.fme"
GEOLOCATION_URI = "/trackers/geolocation"
OPERATION = "SMARTTHINGS"


@dataclass(slots=True, frozen=True)
class StTag:
    """A SmartTag as the SmartThings device list describes it."""

    device_id: str
    name: str
    model: str
    # End-to-end encryption: positions probably arrive encrypted.
    encrypted: bool


@dataclass(slots=True)
class StGeo:
    """What ``/trackers/geolocation`` says about one tag."""

    device_id: str
    result_code: str
    location: StfLocation | None
    battery: int | None
    raw: dict[str, Any]


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def parse_tags(items: Iterable[Any], user_id: str) -> list[StTag]:
    """The tags in a SmartThings device list that belong to ``user_id``.

    A tag counts when the user onboarded it or it is shared with them; other
    household members' tags in the same location stay out.
    """
    tags = []
    for item in items:
        if not isinstance(item, dict) or item.get("ocfDeviceType") != TAG_OCF_TYPE:
            continue
        device_id = _text(item.get("deviceId"))
        if not device_id:
            continue
        meta = _dict(_dict(item.get("bleD2D")).get("metadata"))
        owner = _dict(meta.get("onboardedBy")).get("saGuid")
        shareable = _dict(meta.get("shareable"))
        members = shareable.get("members") if shareable.get("enabled") is True else None
        shared = isinstance(members, list) and any(
            _dict(member).get("saGuid") == user_id for member in members
        )
        if owner != user_id and not shared:
            continue
        tags.append(
            StTag(
                device_id=device_id,
                name=_text(item.get("label")) or _text(item.get("name")) or device_id,
                model=_text(_dict(meta.get("vendor")).get("modelName")) or "SmartTag",
                encrypted=_dict(meta.get("e2eEncryption")).get("enabled") is True,
            )
        )
    return tags


def _float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _timestamp_ms(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def parse_geolocations(payload: Any) -> dict[str, StGeo]:
    """Parse the ``execute`` answer of ``/trackers/geolocation`` by device ID."""
    items = _dict(_dict(payload).get("message")).get("items")
    if not isinstance(items, list):
        return {}
    result = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        device_id = _text(item.get("deviceId"))
        if not device_id:
            continue
        positions = [
            position
            for position in item.get("geolocations") or []
            if isinstance(position, dict)
        ]
        newest = max(
            positions,
            key=lambda position: _timestamp_ms(position.get("lastUpdateTime")) or 0,
            default=None,
        )
        location = None
        battery = None
        if newest is not None:
            battery = parse_battery(newest.get("battery"))
            latitude = _float(newest.get("latitude"))
            longitude = _float(newest.get("longitude"))
            stamp = _timestamp_ms(newest.get("lastUpdateTime"))
            if latitude is not None and longitude is not None and stamp:
                location = StfLocation(
                    latitude=latitude,
                    longitude=longitude,
                    accuracy=_float(newest.get("accuracy")),
                    reported_at=datetime.fromtimestamp(stamp / 1000, tz=timezone.utc),
                    operation=OPERATION,
                    location_type="last",
                )
        result[device_id] = StGeo(
            device_id=device_id,
            result_code=str(item.get("resultCode") or ""),
            location=location,
            battery=battery,
            raw=item,
        )
    return result


def time_zone_offset(now: datetime) -> str:
    """``UTC+HH:MM`` for an aware datetime, as the Find plugin sends it."""
    offset = now.utcoffset()
    minutes = int(offset.total_seconds() // 60) if offset is not None else 0
    sign = "+" if minutes >= 0 else "-"
    hours, rest = divmod(abs(minutes), 60)
    return f"UTC{sign}{hours:02d}:{rest:02d}"


def execute_body(
    *,
    grant_user_id: str,
    token: str,
    mobile_id: str,
    language: str,
    uri: str,
    now: datetime,
    extra: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Body of an ``installedapps/{id}/execute`` call to the Find plugin."""
    return {
        "client": {
            "displayMode": "LIGHT",
            "language": language,
            "mobileDeviceId": mobile_id,
            "os": "Android",
            "samsungAccountId": grant_user_id,
            "supportedTemplates": [f"BASIC_V{index}" for index in range(1, 8)],
            "timeZoneOffset": time_zone_offset(now),
            "version": ST_APP_VERSION,
        },
        "parameters": {
            "requester": grant_user_id,
            "requesterToken": token,
            "clientType": "aPlugin",
            "clientVersion": "1",
            "method": "GET",
            "uri": uri,
            "extraUri": None,
            "encodedHeaders": "",
            "encodedBody": "",
            **(extra or {}),
        },
    }
