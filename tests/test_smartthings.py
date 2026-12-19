"""Tests for the SmartThings API part: tags and their locations.

All fixtures are synthetic: no real token, device ID or coordinate is used.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import api
import smartthings


def tag_item(
    device_id: str,
    owner: str,
    *,
    ocf: str = "x.com.st.d.tag",
    members: tuple[str, ...] = (),
    shared: bool = False,
    label: str = "Keys",
) -> dict[str, Any]:
    return {
        "deviceId": device_id,
        "label": label,
        "ocfDeviceType": ocf,
        "bleD2D": {
            "metadata": {
                "onboardedBy": {"saGuid": owner},
                "shareable": {
                    "enabled": shared,
                    "members": [{"saGuid": member} for member in members],
                },
                "vendor": {"modelName": "EI-T5600"},
                "e2eEncryption": {"enabled": False},
            }
        },
    }


def test_parse_tags_keeps_owned_and_shared_only() -> None:
    items = [
        tag_item("t1", "me"),
        tag_item("t2", "other"),
        tag_item("t3", "other", shared=True, members=("me",)),
        tag_item("t4", "other", shared=False, members=("me",)),
        tag_item("tv", "me", ocf="oic.d.tv"),
        None,
        {"ocfDeviceType": "x.com.st.d.tag"},
    ]
    tags = smartthings.parse_tags(items, "me")
    assert [tag.device_id for tag in tags] == ["t1", "t3"]


def test_parse_tags_names_and_model() -> None:
    (tag,) = smartthings.parse_tags([tag_item("t1", "me", label="")], "me")
    assert tag.name == "t1"
    assert tag.model == "EI-T5600"
    assert tag.encrypted is False


def test_parse_tags_flags_encryption() -> None:
    item = tag_item("t1", "me")
    item["bleD2D"]["metadata"]["e2eEncryption"]["enabled"] = True
    del item["bleD2D"]["metadata"]["vendor"]
    (tag,) = smartthings.parse_tags([item], "me")
    assert tag.encrypted is True
    assert tag.model == "SmartTag"


def test_parse_geolocations_takes_newest_position() -> None:
    payload = {
        "statusCode": 200,
        "message": {
            "items": [
                {
                    "deviceId": "t1",
                    "resultCode": "200",
                    "geolocations": [
                        {
                            "latitude": "41.5",
                            "longitude": "-8.4",
                            "accuracy": "12.5",
                            "lastUpdateTime": 1766000000000,
                            "battery": "MEDIUM",
                        },
                        {
                            "latitude": "41.6",
                            "longitude": "-8.5",
                            "accuracy": "30",
                            "lastUpdateTime": 1766000600000,
                            "battery": "LOW",
                        },
                    ],
                }
            ]
        },
    }
    geo = smartthings.parse_geolocations(payload)["t1"]
    assert geo.result_code == "200"
    assert geo.location is not None
    assert (geo.location.latitude, geo.location.longitude) == (41.6, -8.5)
    assert geo.location.accuracy == 30.0
    assert geo.location.reported_at == datetime(
        2025, 12, 17, 19, 43, 20, tzinfo=timezone.utc
    )
    assert geo.location.operation == "SMARTTHINGS"
    assert geo.location.location_type == "last"
    assert geo.battery == api.parse_battery("LOW")


def test_parse_geolocations_empty_list() -> None:
    payload = {
        "message": {"items": [{"deviceId": "t2", "resultCode": "200", "geolocations": []}]}
    }
    geo = smartthings.parse_geolocations(payload)["t2"]
    assert geo.location is None
    assert geo.battery is None


def test_parse_geolocations_skips_unreadable_coordinates() -> None:
    payload = {
        "message": {
            "items": [
                {
                    "deviceId": "t3",
                    "resultCode": "200",
                    "geolocations": [
                        {
                            "latitude": "ZW5jcnlwdGVk",
                            "longitude": "",
                            "lastUpdateTime": 1766000000000,
                            "battery": "FULL",
                        }
                    ],
                }
            ]
        }
    }
    geo = smartthings.parse_geolocations(payload)["t3"]
    assert geo.location is None
    assert geo.battery == 100


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"message": None},
        {"message": {"items": [None, {"resultCode": "200"}]}},
    ],
)
def test_parse_geolocations_tolerates_bad_shapes(payload: Any) -> None:
    assert smartthings.parse_geolocations(payload) == {}


def test_time_zone_offset() -> None:
    tz = timezone(timedelta(hours=-3, minutes=-30))
    assert smartthings.time_zone_offset(datetime(2026, 1, 1, tzinfo=tz)) == "UTC-03:30"
    assert (
        smartthings.time_zone_offset(datetime(2026, 1, 1, tzinfo=timezone.utc))
        == "UTC+00:00"
    )


def test_execute_body_shape() -> None:
    body = smartthings.execute_body(
        grant_user_id="u1",
        token="tok",
        mobile_id="m1",
        language="pt-PT",
        uri="/trackers/geolocation",
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
        extra={"stDids": "t1,t2"},
    )
    client = body["client"]
    assert client["samsungAccountId"] == "u1"
    assert client["mobileDeviceId"] == "m1"
    assert client["language"] == "pt-PT"
    assert client["timeZoneOffset"] == "UTC+00:00"
    assert client["supportedTemplates"][0] == "BASIC_V1"
    assert client["supportedTemplates"][-1] == "BASIC_V7"
    params = body["parameters"]
    assert (params["requester"], params["requesterToken"]) == ("u1", "tok")
    assert (params["uri"], params["stDids"]) == ("/trackers/geolocation", "t1,t2")
    assert (params["method"], params["clientType"], params["clientVersion"]) == (
        "GET",
        "aPlugin",
        "1",
    )
    assert params["extraUri"] is None
    assert (params["encodedHeaders"], params["encodedBody"]) == ("", "")
