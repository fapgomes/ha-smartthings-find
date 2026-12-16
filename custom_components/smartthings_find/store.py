"""Private storage for the rotated session cookie and the known devices.

The file keeps upstream's key (``smartthings_find.<entry_id>.session``) and
its ``source_hash``/``cookie`` fields, so an existing installation's rotated
session is reused. ``devices`` is new: it remembers every device ever served,
which is how a device silently dropped by Samsung is noticed after a restart.
"""

from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .account import AccountGrant
from .const import (
    AUTH_METHOD_ACCOUNT,
    AUTH_METHOD_COOKIE,
    CONF_ACCOUNT,
    CONF_AUTH_METHOD,
    CONF_COOKIE,
    DOMAIN,
)
from .identity import is_legacy_unique_id, shared_user_id

STORAGE_VERSION = 1


def _source_hash(configured_cookie: str) -> str:
    """Identify which configured cookie a rotated snapshot descends from."""
    return sha256(f"{AUTH_METHOD_COOKIE}:{configured_cookie}".encode()).hexdigest()


def session_source(data: Mapping[str, Any]) -> str:
    """What an entry's stored session descends from: the cookie or the account."""
    if data.get(CONF_AUTH_METHOD) == AUTH_METHOD_ACCOUNT and (
        grant := AccountGrant.from_dict(data.get(CONF_ACCOUNT))
    ):
        return f"{AUTH_METHOD_ACCOUNT}:{grant.user_id}:{grant.device_id}"
    return str(data.get(CONF_COOKIE) or "").strip()


class SessionStore:
    """Load and save one entry's private session state."""

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._store: Store[dict[str, Any]] = Store(
            hass,
            STORAGE_VERSION,
            f"{DOMAIN}.{entry_id}.session",
            private=True,
            atomic_writes=True,
        )
        self._data: dict[str, Any] = {}

    async def async_load(self) -> None:
        data = await self._store.async_load()
        self._data = data if isinstance(data, dict) else {}

    def rotated_cookie(self, configured_cookie: str) -> str | None:
        """The last rotated cookie, if it descends from ``configured_cookie``."""
        if self._data.get("source_hash") != _source_hash(configured_cookie):
            return None
        cookie = self._data.get("cookie")
        return cookie if isinstance(cookie, str) and cookie else None

    @property
    def devices(self) -> dict[str, dict[str, Any]]:
        devices = self._data.get("devices")
        return devices if isinstance(devices, dict) else {}

    def saved_by(self, source: str) -> bool:
        """Whether a session descending from ``source`` saved the stored data."""
        return self._data.get("source_hash") == _source_hash(source)

    def account_id(self, source: str) -> str | None:
        """The Samsung account of the stored devices, if certain.

        Only when they were saved by a session descending from ``source``
        (see :func:`session_source`): after a change of sign-in, the devices
        of the previous account stay stored until a refresh succeeds.
        Devices restored from the device registry have no recorded account
        and do not count; two different recorded accounts give None.
        """
        if not self.saved_by(source):
            return None
        return shared_user_id(
            (
                data.get("user_id")
                for data in self.devices.values()
                if isinstance(data, dict)
            ),
            skip_unknown=True,
        )

    async def async_save(
        self,
        *,
        configured_cookie: str,
        cookie: str | None = None,
        devices: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        data = dict(self._data)
        if cookie is not None:
            data["source_hash"] = _source_hash(configured_cookie)
            data["cookie"] = cookie
        if devices is not None:
            data["devices"] = devices
        if data != self._data:
            self._data = data
            await self._store.async_save(data)

    async def async_remove(self) -> None:
        self._data = {}
        await self._store.async_remove()


async def async_stored_account_id(
    hass: HomeAssistant, entry: ConfigEntry
) -> str | None:
    """The account recorded with an entry's stored devices, read from disk."""
    store = SessionStore(hass, entry.entry_id)
    await store.async_load()
    return store.account_id(session_source(entry.data))


async def async_entry_account_id(hass: HomeAssistant, entry: ConfigEntry) -> str | None:
    """The Samsung account an entry belongs to, if known.

    Entries set up before more than one account was possible have the
    domain as their unique ID; their account is the one recorded with their
    stored devices.
    """
    if not is_legacy_unique_id(entry.unique_id):
        return entry.unique_id
    return await async_stored_account_id(hass, entry)


async def async_other_account_ids(
    hass: HomeAssistant, entry_id: str | None
) -> set[str]:
    """The known accounts of every entry except ``entry_id``."""
    accounts = set()
    for other in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        if other.entry_id != entry_id and (
            account := await async_entry_account_id(hass, other)
        ):
            accounts.add(account)
    return accounts
