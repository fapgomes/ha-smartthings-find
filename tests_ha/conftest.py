"""Home Assistant tests for more than one Samsung account.

Samsung is replaced by ``FakeSamsung``: a cookie value names an account, and
each account has a list of devices. Home Assistant does not run on Windows;
on Linux or macOS, in a virtual environment:

    python3 -m pip install -r tests_ha/requirements.txt
    python3 -m pytest tests_ha
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest

from custom_components.smartthings_find.api import (
    StfAuthError,
    StfDevice,
    StfDeviceNotFoundError,
    StfError,
)
from custom_components.smartthings_find.smartthings import StTag

DOMAIN = "smartthings_find"


def device(
    device_id: str,
    user_id: str | None,
    type_code: str = "TAG",
    st_id: str | None = None,
) -> StfDevice:
    """An STF device; ``st_id`` is a tag's SmartThings ID (``deviceUuid``)."""
    raw: dict[str, Any] = {"dvceID": device_id}
    return StfDevice(
        device_id=device_id,
        name=f"Device {device_id}",
        type_code=type_code,
        model="",
        user_id=user_id,
        raw=raw,
        st_device_id=st_id,
    )


@dataclass
class FakeSamsung:
    """Accounts by cookie value, and every request made.

    ``held`` delays an account's device list answer (taken when asked), or a
    device's snapshot, until the event is set; ``rejected`` accounts' device
    lists and devices' snapshots fail as signed out, and ``not_found``
    devices' snapshots as unknown.
    """

    accounts: dict[str, list[StfDevice]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    sessions_open: int = 0
    held: dict[str, asyncio.Event] = field(default_factory=dict)
    rejected: set[str] = field(default_factory=set)
    not_found: set[str] = field(default_factory=set)
    # The SmartThings API's tags (their SmartThings IDs) by account user id;
    # a ``st_cached`` account's entry keeps the tag list it fetched last, as
    # the real one does between fetches (every 30 minutes).
    st_tags: dict[str, list[str]] = field(default_factory=dict)
    st_cached: set[str] = field(default_factory=set)

    def devices(self, cookie: str) -> list[StfDevice]:
        if cookie not in self.accounts:
            raise StfError(f"unknown cookie {cookie}")
        return list(self.accounts[cookie])


class FakeSession:
    def __init__(self, fake: FakeSamsung, cookies: dict[str, str]) -> None:
        self.fake = fake
        self.cookie = cookies.get("JSESSIONID", "")
        fake.sessions_open += 1
        self.closed = False

    async def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.fake.sessions_open -= 1


class FakeClient:
    def __init__(self, session: FakeSession, *args: Any) -> None:
        self.session = session
        self.fake = session.fake

    def cookies(self) -> dict[str, str]:
        return {"JSESSIONID": self.session.cookie}

    async def check_login(self) -> str:
        self.fake.calls.append(("check_login", self.session.cookie))
        return "csrf"

    async def get_devices(self) -> list[StfDevice]:
        devices, _ = await self.get_device_list()
        return devices

    async def get_device_list(self) -> tuple[list[StfDevice], dict[str, Any]]:
        self.fake.calls.append(("get_device_list", self.session.cookie))
        if self.session.cookie in self.fake.rejected:
            raise StfAuthError(self.session.cookie)
        devices = self.fake.devices(self.session.cookie)
        if (held := self.fake.held.get(self.session.cookie)) is not None:
            await held.wait()
        return devices, {}

    async def get_snapshot(self, device_id: str) -> dict[str, Any]:
        self.fake.calls.append(("get_snapshot", device_id))
        if (held := self.fake.held.get(device_id)) is not None:
            await held.wait()
        if device_id in self.fake.rejected:
            raise StfAuthError(device_id)
        if device_id in self.fake.not_found:
            raise StfDeviceNotFoundError(device_id)
        return {}


class FakeStClient:
    """The SmartThings API client of one Samsung Account grant."""

    def __init__(self, session: Any, grant: Any, **kwargs: Any) -> None:
        self.grant = grant

    async def close(self) -> None:
        pass


class FakeStSource:
    """The SmartThings API as the coordinator reads it: tags, no positions.

    Like the real one, it says when it last fetched its tag list (``listed_at``).
    """

    def __init__(self, fake: FakeSamsung, client: FakeStClient) -> None:
        self.fake = fake
        self.client = client
        self.cached_tags: dict[str, StTag] = {}
        self.app_found = True
        self.result_codes: dict[str, str] = {}
        self.last_error: str | None = None
        self.listed_at = None

    async def tags(self, now: Any) -> dict[str, StTag]:
        user_id = self.client.grant.user_id
        if user_id in self.fake.st_cached and self.listed_at is not None:
            return dict(self.cached_tags)
        self.fake.calls.append(("st_tags", user_id))
        self.listed_at = now
        self.cached_tags = {
            st_id: StTag(device_id=st_id, name=f"Tag {st_id}", model="", encrypted=False)
            for st_id in self.fake.st_tags.get(user_id, [])
        }
        return dict(self.cached_tags)

    async def locations(self, ids: Any, now: Any) -> dict[str, Any]:
        """No positions; ``held`` under ``st:<user id>`` delays the answer."""
        user_id = self.client.grant.user_id
        self.fake.calls.append(("st_locations", user_id))
        if (held := self.fake.held.get(f"st:{user_id}")) is not None:
            await held.wait()
        return {}

    def take_log_event(self) -> None:
        return None


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: Any) -> None:
    """Load custom_components/ in every test."""


@pytest.fixture
def samsung() -> Any:
    fake = FakeSamsung()

    def create_session(cookies: dict[str, str], *args: Any) -> FakeSession:
        return FakeSession(fake, cookies)

    targets = [
        "custom_components.smartthings_find.coordinator",
        "custom_components.smartthings_find.config_flow",
    ]
    patches = [patch(f"{t}.create_session", create_session) for t in targets]
    patches += [patch(f"{t}.StfClient", FakeClient) for t in targets]
    coordinator = "custom_components.smartthings_find.coordinator"
    patches += [
        patch(f"{coordinator}.create_st_session", lambda: None),
        patch(f"{coordinator}.StApiClient", FakeStClient),
        patch(f"{coordinator}.StSource", lambda client: FakeStSource(fake, client)),
    ]
    for p in patches:
        p.start()
    yield fake
    for p in patches:
        p.stop()
