"""Tests for the SmartThings API part: tags and their locations.

All fixtures are synthetic: no real token, device ID or coordinate is used.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

import aiohttp
import pytest
from aiohttp import web
from yarl import URL

import account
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


# ----------------------------------------------------------------------
# HTTP client and source, against a local fake server

GRANT = account.AccountGrant(
    auth_server_url="https://eu-auth2.samsungosp.com",
    userauth_token="master-1",
    user_id="me",
    login_id="login-1",
    device_id="dev-1",
)
NOW = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)


class FakeSt:
    """Samsung auth server, SmartThings client and API in one fake."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.authorize_answers: list[tuple[int, dict[str, Any]]] = []
        self.tokens = 0
        self.challenge = ""
        self.device_answers: list[tuple[int, dict[str, Any]]] = []
        self.devices: dict[str, Any] = {"items": [tag_item("t1", "me")]}
        self.apps: dict[str, Any] = {
            "items": [
                {"installedAppId": "other", "ui": {"pluginId": "com.example"}},
                {"installedAppId": "app-1", "ui": {"pluginId": smartthings.FIND_PLUGIN_ID}},
            ]
        }
        self.execute: dict[str, Any] = {
            "statusCode": 200,
            "message": {"items": [{"deviceId": "t1", "resultCode": "200", "geolocations": []}]},
        }
        self.base = ""
        self.apps_status = 200
        self.execute_status = 200

    async def handle(self, request: web.Request) -> web.Response:
        path = request.path
        params: dict[str, Any] = dict(request.query)
        if request.method == "POST":
            if request.content_type == "application/json":
                params["json"] = await request.json()
            else:
                params.update(await request.post())
        params["authorization"] = request.headers.get("Authorization")
        self.calls.append((path, params))
        if path == "/auth/oauth2/v2/authorize":
            self.challenge = params.get("code_challenge", "")
            status, body = (
                self.authorize_answers.pop(0)
                if self.authorize_answers
                else (200, {"code": "st-code"})
            )
            return web.json_response(body, status=status)
        if path == "/auth/oauth2/token":
            digest = hashlib.sha256(params["code_verifier"].encode()).digest()
            expected = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
            if expected != self.challenge or params["code"] != "st-code":
                return web.json_response({"error": "invalid_grant"}, status=400)
            self.tokens += 1
            return web.json_response(
                {"access_token": f"tok-{self.tokens}", "access_token_expires_in": 86400}
            )
        if path == "/devices":
            if self.device_answers:
                status, body = self.device_answers.pop(0)
                return web.json_response(body, status=status)
            return web.json_response(self.devices)
        if path == "/installedapps":
            return web.json_response(self.apps, status=self.apps_status)
        if path == "/installedapps/app-1/execute":
            return web.json_response(self.execute, status=self.execute_status)
        return web.Response(status=404)

    def paths(self, path: str) -> list[dict[str, Any]]:
        return [params for called, params in self.calls if called == path]


def run_st(
    fake: FakeSt,
    scenario: Callable[[smartthings.StClient], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    async def _main() -> Any:
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", fake.handle)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = site._server.sockets[0].getsockname()[1]
        base = URL(f"http://127.0.0.1:{port}/")
        fake.base = str(base).rstrip("/")
        # The real check only allows Samsung hosts over https.
        monkeypatch.setattr(account, "trusted_auth_server", lambda _value: fake.base)
        client = smartthings.StClient(
            api.create_session({}, base),
            GRANT,
            client_url=base,
            api_url=base,
            language="pt-PT",
        )
        try:
            return await scenario(client)
        finally:
            await client.close()
            await runner.cleanup()

    return asyncio.run(_main())


def test_st_token_exchanges_code(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(client: smartthings.StClient) -> smartthings.StToken:
        return await smartthings.async_st_token(client.session, GRANT, now=NOW)

    token = run_st(fake, scenario, monkeypatch)
    assert token.access_token == "tok-1"
    assert token.expires_at == NOW + timedelta(seconds=86400)
    (authorize,) = fake.paths("/auth/oauth2/v2/authorize")
    assert authorize["client_id"] == "6iado3s6jc"
    assert authorize["scope"] == "iot.client"
    assert authorize["code_challenge_method"] == "S256"
    assert authorize["userauth_token"] == "master-1"
    assert authorize["physical_address_text"] == "dev-1"
    (exchange,) = fake.paths("/auth/oauth2/token")
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["client_id"] == "6iado3s6jc"


def test_st_token_retries_without_login_id(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.authorize_answers = [(200, {"privacyAccepted": "N"}), (200, {"code": "st-code"})]

    async def scenario(client: smartthings.StClient) -> smartthings.StToken:
        return await smartthings.async_st_token(client.session, GRANT, now=NOW)

    assert run_st(fake, scenario, monkeypatch).access_token == "tok-1"
    first, second = fake.paths("/auth/oauth2/v2/authorize")
    assert "login_id" in first and "login_id" not in second


def test_st_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.authorize_answers = [(401, {"error": "invalid_token"})]

    async def scenario(client: smartthings.StClient) -> None:
        await smartthings.async_st_token(client.session, GRANT, now=NOW)

    with pytest.raises(account.AccountAuthError):
        run_st(fake, scenario, monkeypatch)


def test_list_tags_follows_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(client: smartthings.StClient) -> list[smartthings.StTag]:
        fake.device_answers = [
            (200, {"items": [tag_item("t1", "me")], "_links": {"next": {"href": f"{fake.base}/devices?page=2"}}}),
            (200, {"items": [tag_item("t2", "me")], "_links": {"next": None}}),
        ]
        return await client.list_tags()

    tags = run_st(fake, scenario, monkeypatch)
    assert [tag.device_id for tag in tags] == ["t1", "t2"]
    first, second = fake.paths("/devices")
    assert first["includeHidden"] == "true"
    assert second["page"] == "2"
    assert first["authorization"] == "Bearer tok-1"


def test_list_tags_does_not_follow_foreign_next_links(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()
    fake.device_answers = [
        (200, {"items": [tag_item("t1", "me")], "_links": {"next": {"href": "https://evil.example/devices"}}}),
    ]

    async def scenario(client: smartthings.StClient) -> list[smartthings.StTag]:
        return await client.list_tags()

    tags = run_st(fake, scenario, monkeypatch)
    assert [tag.device_id for tag in tags] == ["t1"]
    assert len(fake.paths("/devices")) == 1


def test_request_renews_token_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.device_answers = [(401, {"error": "expired"})]

    async def scenario(client: smartthings.StClient) -> list[smartthings.StTag]:
        return await client.list_tags()

    assert [tag.device_id for tag in run_st(fake, scenario, monkeypatch)] == ["t1"]
    assert fake.tokens == 2
    assert [call["authorization"] for call in fake.paths("/devices")] == [
        "Bearer tok-1",
        "Bearer tok-2",
    ]


def test_request_rejected_twice_is_not_an_auth_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()
    fake.device_answers = [(401, {}), (403, {})]

    async def scenario(client: smartthings.StClient) -> None:
        await client.list_tags()

    with pytest.raises(api.StfError) as caught:
        run_st(fake, scenario, monkeypatch)
    assert not isinstance(caught.value, api.StfAuthError)


def test_find_app_id_picks_fme(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(client: smartthings.StClient) -> str | None:
        return await client.find_app_id()

    assert run_st(fake, scenario, monkeypatch) == "app-1"
    fake = FakeSt()
    fake.apps = {"items": [{"installedAppId": "other", "ui": {"pluginId": "x"}}]}
    assert run_st(fake, scenario, monkeypatch) is None


def test_tag_locations_posts_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(client: smartthings.StClient) -> dict[str, smartthings.StGeo]:
        return await client.tag_locations("app-1", ["t1", "t2"])

    geos = run_st(fake, scenario, monkeypatch)
    assert list(geos) == ["t1"]
    (call,) = fake.paths("/installedapps/app-1/execute")
    assert call["authorization"] == "Bearer tok-1"
    parameters = call["json"]["parameters"]
    assert parameters["stDids"] == "t1,t2"
    assert parameters["uri"] == "/trackers/geolocation"
    assert parameters["requesterToken"] == "tok-1"
    assert call["json"]["client"]["language"] == "pt-PT"


def test_tag_locations_rejected_inside_the_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()
    fake.execute = {"statusCode": 500, "errorCode": "Internal", "message": None}

    async def scenario(client: smartthings.StClient) -> None:
        await client.tag_locations("app-1", ["t1"])

    with pytest.raises(api.StfError):
        run_st(fake, scenario, monkeypatch)


def run_source(
    fake: FakeSt,
    scenario: Callable[[smartthings.StSource], Any],
    monkeypatch: pytest.MonkeyPatch,
) -> Any:
    async def wrapped(client: smartthings.StClient) -> Any:
        return await scenario(smartthings.StSource(client))

    return run_st(fake, wrapped, monkeypatch)


def test_source_caches_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(source: smartthings.StSource) -> None:
        await source.tags(NOW)
        await source.tags(NOW + timedelta(minutes=10))
        assert len(fake.paths("/devices")) == 1
        tags = await source.tags(NOW + timedelta(minutes=31))
        assert list(tags) == ["t1"]
        assert len(fake.paths("/devices")) == 2
        assert source.listed_at == NOW + timedelta(minutes=31)

    run_source(fake, scenario, monkeypatch)


def test_source_keeps_last_list_on_error_and_logs_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()

    async def scenario(source: smartthings.StSource) -> None:
        assert list(await source.tags(NOW)) == ["t1"]
        assert source.take_log_event() is None
        later = NOW + timedelta(minutes=31)
        fake.device_answers = [(500, {}), (500, {})]
        assert list(await source.tags(later)) == ["t1"]
        event = source.take_log_event()
        assert event is not None and event[0] == "warning"
        assert source.last_error
        # Failures wait RETRY_INTERVAL before the next attempt.
        assert list(await source.tags(later + timedelta(minutes=31))) == ["t1"]
        assert source.take_log_event() is None
        assert len(fake.paths("/devices")) == 3
        assert list(await source.tags(later + timedelta(minutes=62))) == ["t1"]
        assert source.take_log_event() == ("info", "SmartThings API works again")
        assert source.last_error is None

    run_source(fake, scenario, monkeypatch)


def test_source_without_app(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.apps = {"items": []}

    async def scenario(source: smartthings.StSource) -> None:
        assert await source.locations(["t1"], NOW) == {}
        assert source.app_found is False
        event = source.take_log_event()
        assert event is not None and event[0] == "warning"
        assert await source.locations(["t1"], NOW + timedelta(minutes=1)) == {}
        assert len(fake.paths("/installedapps")) == 1

    run_source(fake, scenario, monkeypatch)


def test_source_locations(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(source: smartthings.StSource) -> None:
        assert await source.locations([], NOW) == {}
        assert fake.calls == []
        geos = await source.locations(["t1"], NOW)
        assert list(geos) == ["t1"]
        assert source.app_found is True
        assert source.result_codes == {"t1": "200"}
        await source.locations(["t1"], NOW)
        assert len(fake.paths("/installedapps")) == 1

    run_source(fake, scenario, monkeypatch)


def test_list_tags_stops_on_a_repeated_next_link(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()

    async def scenario(client: smartthings.StClient) -> list[smartthings.StTag]:
        page = {"items": [tag_item("t1", "me")], "_links": {"next": {"href": f"{fake.base}/devices?page=2"}}}
        fake.device_answers = [(200, page)] * 5
        return await client.list_tags()

    run_st(fake, scenario, monkeypatch)
    assert len(fake.paths("/devices")) == 2


def test_source_backs_off_after_a_failed_list(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.device_answers = [(500, {})]

    async def scenario(source: smartthings.StSource) -> None:
        assert await source.tags(NOW) == {}
        assert await source.tags(NOW + timedelta(minutes=2)) == {}
        assert len(fake.paths("/devices")) == 1
        assert list(await source.tags(NOW + timedelta(minutes=31))) == ["t1"]
        assert len(fake.paths("/devices")) == 2

    run_source(fake, scenario, monkeypatch)


def test_source_holds_off_after_a_refused_token(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeSt()
    fake.authorize_answers = [(401, {})]

    async def scenario(source: smartthings.StSource) -> None:
        assert await source.tags(NOW) == {}
        later = NOW + timedelta(minutes=31)
        assert await source.tags(later) == {}
        assert await source.locations(["t1"], later) == {}
        assert len(fake.paths("/auth/oauth2/v2/authorize")) == 1
        assert list(await source.tags(NOW + smartthings.REFUSED_BACKOFF)) == ["t1"]

    run_source(fake, scenario, monkeypatch)


def test_source_list_error_is_not_cleared_by_locations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()

    async def scenario(source: smartthings.StSource) -> None:
        await source.tags(NOW)
        later = NOW + timedelta(minutes=31)
        fake.device_answers = [(500, {})]
        await source.tags(later)
        await source.locations(["t1"], later)
        events = drain(source)
        assert [level for level, _text in events] == ["warning"]
        assert source.last_error

    run_source(fake, scenario, monkeypatch)


def test_source_missing_app_is_logged_once_across_lists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()
    fake.apps = {"items": []}

    async def scenario(source: smartthings.StSource) -> None:
        events = []
        for minutes in (0, 31, 62):
            now = NOW + timedelta(minutes=minutes)
            await source.tags(now)
            await source.locations(["t1"], now)
            events += drain(source)
        assert [level for level, _text in events] == ["warning"]
        assert len(fake.paths("/devices")) == 3

    run_source(fake, scenario, monkeypatch)


def drain(source: smartthings.StSource) -> list[tuple[str, str]]:
    events = []
    while (event := source.take_log_event()) is not None:
        events.append(event)
    return events


def test_source_looks_the_app_up_again_after_it_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()

    async def scenario(source: smartthings.StSource) -> None:
        assert list(await source.locations(["t1"], NOW)) == ["t1"]
        fake.execute_status = 404
        assert await source.locations(["t1"], NOW + timedelta(minutes=2)) == {}
        fake.execute_status = 200
        later = NOW + timedelta(minutes=33)
        assert list(await source.locations(["t1"], later)) == ["t1"]
        assert len(fake.paths("/installedapps")) == 2

    run_source(fake, scenario, monkeypatch)


def test_source_retries_a_connection_error_sooner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeSt()
    fake.apps_status = 503

    async def scenario(source: smartthings.StSource) -> None:
        assert await source.locations(["t1"], NOW) == {}
        fake.apps_status = 200
        assert await source.locations(["t1"], NOW + timedelta(minutes=2)) == {}
        soon = NOW + smartthings.CONNECTION_RETRY_INTERVAL
        assert list(await source.locations(["t1"], soon)) == ["t1"]

    run_source(fake, scenario, monkeypatch)


def test_parse_geolocations_keeps_the_time_of_the_battery() -> None:
    payload = {
        "message": {
            "items": [
                {
                    "deviceId": "t3",
                    "resultCode": "200",
                    "geolocations": [
                        {"latitude": "x", "lastUpdateTime": 1766000000000, "battery": "FULL"}
                    ],
                }
            ]
        }
    }
    geo = smartthings.parse_geolocations(payload)["t3"]
    assert geo.reported_at == datetime(2025, 12, 17, 19, 33, 20, tzinfo=timezone.utc)
    empty = smartthings.parse_geolocations(
        {"message": {"items": [{"deviceId": "t4", "geolocations": []}]}}
    )["t4"]
    assert empty.reported_at is None


def test_st_session_has_no_cookies_and_the_app_user_agent() -> None:
    async def scenario() -> None:
        session = smartthings.create_st_session()
        try:
            assert isinstance(session.cookie_jar, aiohttp.DummyCookieJar)
            assert session.headers["User-Agent"] == smartthings.ST_USER_AGENT
        finally:
            await session.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("language", "country", "expected"),
    [
        ("pt", "PT", "pt-PT"),
        ("pt-BR", None, "pt-BR"),
        ("pt-BR", "PT", "pt-BR"),
        ("pt", None, "pt"),
        ("en", None, "en-US"),
        (None, None, "en-US"),
        ("", "US", "en-US"),
    ],
)
def test_accept_language(language: str | None, country: str | None, expected: str) -> None:
    assert smartthings.accept_language(language, country) == expected
