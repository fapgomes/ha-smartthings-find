"""Polling, session upkeep and device state for one SmartThings Find account."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import itertools
import logging
from typing import Any, TypeVar

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
)
from homeassistant.const import Platform
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .account import AccountAuthError, AccountGrant, async_web_login
from .api import (
    BASE_URL,
    OP_RING,
    StfAuthError,
    StfClient,
    StfDevice,
    StfDeviceNotFoundError,
    StfDeviceReport,
    StfError,
    StfLocation,
    create_session,
    format_cookie_header,
    location_request_operations,
    parse_cookie_header,
    parse_menu,
    parse_response_report,
    result_query_operations,
)
from .const import (
    AUTH_FAILURES_BEFORE_REAUTH,
    AUTH_METHOD_ACCOUNT,
    AUTH_METHOD_COOKIE,
    CONF_ACTIVE_INTERVAL,
    CONF_ACTIVE_INTERVAL_MAX,
    CONF_ACTIVE_MODE_OTHERS,
    CONF_ACTIVE_MODE_SMARTTAGS,
    CONF_ACCOUNT,
    CONF_AUTH_METHOD,
    CONF_KEEPALIVE_INTERVAL,
    CONF_MAX_LOCATION_AGE,
    CONF_MOVEMENT_THRESHOLD,
    CONF_UPDATE_INTERVAL,
    DEFAULT_ACTIVE_INTERVAL,
    DEFAULT_ACTIVE_INTERVAL_MAX,
    DEFAULT_ACTIVE_MODE_OTHERS,
    DEFAULT_ACTIVE_MODE_SMARTTAGS,
    DEFAULT_KEEPALIVE_INTERVAL,
    DEFAULT_MAX_LOCATION_AGE,
    DEFAULT_MOVEMENT_THRESHOLD,
    DEFAULT_UPDATE_INTERVAL,
    DEGRADED_RENEW_INTERVAL,
    DOMAIN,
    LOCATION_RESULT_POLL_DELAYS,
    MOVED_DEVICE_WAIT,
    MIN_ACTIVE_INTERVAL,
    MIN_KEEPALIVE_INTERVAL,
    MIN_MOVEMENT_THRESHOLD,
    MIN_UPDATE_INTERVAL,
    REQUEST_FAILED,
    REQUEST_OK,
    REQUEST_PENDING,
    REQUEST_TIMEOUT,
    RING_MESSAGE,
    SESSION_RENEW_MIN_INTERVAL,
    SETUP_AUTH_RETRY_DELAYS,
    SIGNAL_DEVICE_FORGOTTEN,
    SIGNAL_NEW_DEVICES,
    STF_TAG_RENEW_ATTEMPTS,
)
from .models import (
    SOURCE_SMARTTHINGS,
    SOURCE_STF,
    DeviceState,
    apply_geo,
    assign_smartthings,
    backoff_step,
    device_from_store,
    device_from_tag,
    drop_duplicate_stf,
    lost_stf_tags,
    merged_device,
    smartthings_twins,
    state_from_store,
    state_to_store,
)
from .smartthings import (
    StClient as StApiClient,
    StSource,
    StTag,
    accept_language,
    create_st_session,
)
from .store import SessionStore, session_source

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

# Polling drifts by a few seconds; a request due a little later is still sent.
_ACTIVE_INTERVAL_TOLERANCE = timedelta(seconds=10)

type StfConfigEntry = ConfigEntry[StfCoordinator]


def _int_option(entry: ConfigEntry, key: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(entry.options.get(key, default)))
    except (TypeError, ValueError):
        return default


def tracker_unique_id(device_id: str) -> str:
    """Unique ID of a device's tracker entity (format kept from upstream)."""
    return f"{device_id}_tracker"


# An entry in one of these states serves devices or may still start to.
_MAY_SERVE_STATES = (
    ConfigEntryState.LOADED,
    ConfigEntryState.NOT_LOADED,
    ConfigEntryState.SETUP_IN_PROGRESS,
    ConfigEntryState.SETUP_RETRY,
)

# Numbers every successful device list of every entry, in order, so an entry
# can tell whether another one has updated since a device went missing here.
_device_list_numbers = itertools.count(1)


def _ids(device_id: str, device: StfDevice) -> set[str]:
    """Every ID a device is known by: its own and its SmartThings link.

    A tag can be keyed by its STF ID in one entry and by its SmartThings ID
    in another (see ``models.drop_duplicate_stf``).
    """
    return {device_id, device.st_device_id} - {None}


class StfCoordinator(DataUpdateCoordinator[dict[str, DeviceState]]):
    """Own the web session, poll every device and run device commands."""

    config_entry: StfConfigEntry

    def __init__(self, hass: HomeAssistant, entry: StfConfigEntry) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(
                seconds=_int_option(
                    entry,
                    CONF_UPDATE_INTERVAL,
                    DEFAULT_UPDATE_INTERVAL,
                    MIN_UPDATE_INTERVAL,
                )
            ),
        )
        self._keepalive_interval = _int_option(
            entry,
            CONF_KEEPALIVE_INTERVAL,
            DEFAULT_KEEPALIVE_INTERVAL,
            MIN_KEEPALIVE_INTERVAL,
        )
        self._active_tags = bool(
            entry.options.get(CONF_ACTIVE_MODE_SMARTTAGS, DEFAULT_ACTIVE_MODE_SMARTTAGS)
        )
        self._active_others = bool(
            entry.options.get(CONF_ACTIVE_MODE_OTHERS, DEFAULT_ACTIVE_MODE_OTHERS)
        )
        self._active_interval = timedelta(
            seconds=_int_option(
                entry,
                CONF_ACTIVE_INTERVAL,
                DEFAULT_ACTIVE_INTERVAL,
                MIN_ACTIVE_INTERVAL,
            )
        )
        active_max = _int_option(
            entry, CONF_ACTIVE_INTERVAL_MAX, DEFAULT_ACTIVE_INTERVAL_MAX, 0
        )
        self._active_interval_max = (
            timedelta(seconds=active_max) if active_max else None
        )
        self._movement_threshold = _int_option(
            entry,
            CONF_MOVEMENT_THRESHOLD,
            DEFAULT_MOVEMENT_THRESHOLD,
            MIN_MOVEMENT_THRESHOLD,
        )
        # Current automatic interval of each device (backoff, in memory only).
        self._active_intervals: dict[str, timedelta] = {}
        self._backoff_anchors: dict[str, StfLocation | None] = {}
        # Set while Samsung refuses the session, until a refresh succeeds.
        self.reauth_required = False
        max_age = _int_option(entry, CONF_MAX_LOCATION_AGE, DEFAULT_MAX_LOCATION_AGE, 0)
        self.max_location_age = timedelta(minutes=max_age) if max_age else None
        self._store = SessionStore(hass, entry.entry_id)
        self._client: StfClient | None = None
        # Every request goes through this lock: the CSRF token and the cookie
        # jar are shared and rotate.
        self._lock = asyncio.Lock()
        self._states: dict[str, DeviceState] = {}
        # Counts and types per list of the last getDeviceList.do, for diagnostics.
        self._device_lists: dict[str, Any] = {}
        self._auth_failures = 0
        self._last_request = datetime.min.replace(tzinfo=timezone.utc)
        self._degraded_reported = False
        self._last_renewal: datetime | None = None
        self._degraded_renewal: datetime | None = None
        # Number of this entry's last successful device list.
        self.device_list_number = 0
        # Devices no longer served here, and since which device list and when.
        self._missing_since: dict[str, tuple[int, datetime]] = {}
        # Devices STF lists here whose entities another entry has: not
        # tracked here until they are deleted from that entry.
        self._held_elsewhere: set[str] = set()
        # Every device STF's last device list had, also those left out as
        # duplicates of a tag known by its SmartThings ID (``lists``).
        self._stf_listed: set[str] = set()
        # New devices not yet announced to the platforms: kept until an
        # update succeeds, so a failed one does not lose them.
        self._unannounced: list[str] = []
        self._location_tasks: dict[str, asyncio.Task[None]] = {}
        self._location_requested: dict[str, datetime] = {}
        # SmartThings API (Samsung Account entries only), created on first use.
        self._st: StSource | None = None
        self._st_unexpected: str | None = None
        # New sessions signed in for each tag STF stopped returning (memory only).
        self._stf_tag_renewals: dict[str, int] = {}
        self._stf_tag_given_up: set[str] = set()

    # ------------------------------------------------------------------
    # Setup and teardown

    @property
    def _account(self) -> AccountGrant | None:
        """The Samsung Account grant, for entries signed in that way."""
        if self.config_entry.data.get(CONF_AUTH_METHOD) != AUTH_METHOD_ACCOUNT:
            return None
        return AccountGrant.from_dict(self.config_entry.data.get(CONF_ACCOUNT))

    @property
    def _session_source(self) -> str:
        """What the stored session descends from: the cookie or the account."""
        return session_source(self.config_entry.data)

    async def async_setup(self) -> None:
        """Restore the session and the known devices, then validate the session."""
        await self._store.async_load()
        # Devices saved before a change of sign-in may be another account's:
        # they keep no account, so saving them again cannot identify this
        # entry as that account (see ``SessionStore.account_id``).
        saved_here = self._store.saved_by(self._session_source)
        for device_id, data in self._store.devices.items():
            state = state_from_store(device_id, data)
            if not saved_here:
                state.device.user_id = None
            self._states[device_id] = state
        # Installations upgraded from upstream have no device list stored yet;
        # the device registry still remembers them.
        registry = dr.async_get(self.hass)
        for entry in dr.async_entries_for_config_entry(
            registry, self.config_entry.entry_id
        ):
            for domain, device_id in entry.identifiers:
                if domain == DOMAIN and device_id not in self._states:
                    self._states[device_id] = DeviceState(
                        device=device_from_store(
                            device_id, {"name": entry.name, "model": entry.model}
                        ),
                        served=False,
                    )
        # Never tracked here while another entry has its entities.
        for device_id in [d for d in self._states if self._registered_elsewhere(d)]:
            del self._states[device_id]

        account = self._account is not None
        candidates = [self._store.rotated_cookie(self._session_source)]
        if not account:
            candidates.append(self._session_source)
        last_error: StfError | None = None
        for cookie_line in dict.fromkeys(c for c in candidates if c):
            cookies = parse_cookie_header(cookie_line)
            if not cookies:
                continue
            session = create_session(cookies)
            client = StfClient(session)
            try:
                if account:
                    # A new session is cheap to get: no retries on an old one.
                    await client.check_login()
                else:
                    await self._check_login_with_retries(client)
            except StfError as err:
                await session.close()
                last_error = err
                if isinstance(err, StfAuthError):
                    continue
                raise ConfigEntryNotReady(str(err)) from err
            self._client = client
            return

        if account:
            try:
                self._client = await self._async_account_client()
            except AccountAuthError as err:
                raise ConfigEntryAuthFailed(str(err)) from err
            except StfError as err:
                raise ConfigEntryNotReady(str(err)) from err
            self._last_renewal = datetime.now(timezone.utc)
            return

        if last_error is None:
            raise ConfigEntryAuthFailed("No SmartThings Find cookie configured")
        raise ConfigEntryAuthFailed(str(last_error)) from last_error

    @staticmethod
    async def _check_login_with_retries(client: StfClient) -> None:
        """A single ``Logout`` answer is occasionally transient."""
        for delay in SETUP_AUTH_RETRY_DELAYS:
            try:
                await client.check_login()
                return
            except StfAuthError:
                await asyncio.sleep(delay)
        await client.check_login()

    async def async_config_entry_first_refresh(self) -> None:
        await super().async_config_entry_first_refresh()
        # Home Assistant only polls a coordinator that has listeners. Keep
        # polling with no entities too, so a device another entry holds, or
        # one added to the account later, is picked up at an update.
        self.config_entry.async_on_unload(self.async_add_listener(lambda: None))
        # Only needed when polling is slower than the session's idle timeout.
        if self._keepalive_interval < self.update_interval.total_seconds():
            self.config_entry.async_on_unload(
                async_track_time_interval(
                    self.hass,
                    self._async_keepalive,
                    timedelta(seconds=self._keepalive_interval),
                    name=f"{DOMAIN} keepalive",
                )
            )

    async def async_shutdown(self) -> None:
        for task in self._location_tasks.values():
            task.cancel()
        self._location_tasks.clear()
        await super().async_shutdown()
        if self._client is not None:
            await self._client.session.close()
            self._client = None
        if self._st is not None:
            await self._st.client.close()
            self._st = None

    async def async_remove_store(self) -> None:
        await self._store.async_remove()

    # ------------------------------------------------------------------
    # Requests

    async def _request(self, call: Callable[[StfClient], Awaitable[_T]]) -> _T:
        if self._client is None:
            raise StfAuthError("No session")
        async with self._lock:
            try:
                result = await call(self._client)
            except StfAuthError:
                # A rejected request was not carried out, so it is safe to
                # repeat it once on a new session.
                if not await self._async_renew_session_locked():
                    raise
                result = await call(self._client)
            self._last_request = datetime.now(timezone.utc)
            return result

    async def _async_account_client(self) -> StfClient:
        """Sign a new web session in with the Samsung Account grant."""
        grant = self._account
        if grant is None:
            raise StfAuthError("No Samsung Account grant")
        session = create_session({})
        client = StfClient(session)
        try:
            await async_web_login(session, grant)
            await client.check_login()
        except BaseException:
            await session.close()
            raise
        return client

    async def _async_renew_session_locked(self, *, force: bool = False) -> bool:
        """Replace a rejected session with a new one (Samsung Account only).

        Call with ``self._lock`` held. Returns False when there is no account
        grant or a session was renewed too recently; raises
        :class:`AccountAuthError` when Samsung no longer accepts the grant.
        """
        if self._account is None:
            return False
        now = datetime.now(timezone.utc)
        if (
            not force
            and self._last_renewal is not None
            and (now - self._last_renewal).total_seconds() < SESSION_RENEW_MIN_INTERVAL
        ):
            return False
        self._last_renewal = now
        client = await self._async_account_client()
        old, self._client = self._client, client
        if old is not None:
            await old.session.close()
        _LOGGER.info("Signed in to SmartThings Find with a new session")
        return True

    async def _persist(self) -> None:
        if self._client is None:
            return
        await self._store.async_save(
            configured_cookie=self._session_source,
            cookie=format_cookie_header(self._client.cookies()),
            devices={
                device_id: state_to_store(state)
                for device_id, state in self._states.items()
            },
        )

    def _auth_failed(self, err: StfAuthError) -> Exception:
        """Count a rejected session; ask to sign in again once it persists."""
        if isinstance(err, AccountAuthError):
            return ConfigEntryAuthFailed(
                f"Samsung no longer accepts the account sign-in: {err}"
            )
        self._auth_failures += 1
        if self._auth_failures >= AUTH_FAILURES_BEFORE_REAUTH:
            return ConfigEntryAuthFailed(
                f"SmartThings Find session expired: {err}"
            )
        _LOGGER.warning(
            "SmartThings Find rejected the session (%s/%s): %s",
            self._auth_failures,
            AUTH_FAILURES_BEFORE_REAUTH,
            err,
        )
        return UpdateFailed(f"SmartThings Find rejected the session: {err}")

    async def _async_keepalive(self, _now: datetime) -> None:
        idle = datetime.now(timezone.utc) - self._last_request
        if idle.total_seconds() < self._keepalive_interval * 0.9:
            return
        try:
            await self._request(lambda client: client.check_login())
        except StfError as err:
            _LOGGER.debug("Keepalive failed: %s", err)

    # ------------------------------------------------------------------
    # Polling

    def _default_auto_location(self, device: StfDevice) -> bool:
        """The SmartTag / other devices mode from the options."""
        return self._active_tags if device.is_tag else self._active_others

    def auto_location(self, device_id: str) -> bool:
        """Whether location requests are sent automatically to the device."""
        state = self._states.get(device_id)
        if state is None:
            return False
        if state.auto_location is not None:
            return state.auto_location
        return self._default_auto_location(state.device)

    async def async_set_auto_location(self, device_id: str, enabled: bool) -> None:
        state = self._states.get(device_id)
        if state is None:
            return
        state.auto_location = enabled
        await self._persist()
        self.async_update_listeners()

    def _auto_location_due(self, device_id: str, now: datetime) -> bool:
        if self._from_smartthings(device_id) or not self.auto_location(device_id):
            return False
        last = self._location_requested.get(device_id)
        if last is None:
            return True
        interval = self._active_intervals.get(device_id, self._active_interval)
        return now - last >= interval - _ACTIVE_INTERVAL_TOLERANCE

    def _update_backoff(self, device_id: str, after: StfLocation | None) -> None:
        """Lengthen the automatic interval while the device stays put.

        ``after`` is the newest position after the request, or None when
        nothing was sent.
        """
        anchor, interval = backoff_step(
            self._backoff_anchors.get(device_id),
            after,
            self._active_intervals.get(device_id, self._active_interval),
            self._active_interval,
            self._active_interval_max,
            self._movement_threshold,
        )
        self._backoff_anchors[device_id] = anchor
        self._active_intervals[device_id] = interval
        _LOGGER.debug(
            "%s: next automatic request in %s",
            self._states[device_id].device.name if device_id in self._states else device_id,
            interval,
        )

    async def _async_update_data(self) -> dict[str, DeviceState]:
        try:
            data = await self._async_poll()
        except ConfigEntryAuthFailed:
            self.reauth_required = True
            self.async_update_listeners()
            raise
        except UpdateFailed:
            # Home Assistant only tells the entities about the first failure
            # in a row; trackers still need to re-check max_location_age.
            self.async_update_listeners()
            raise
        self.reauth_required = False
        return data

    async def _async_poll(self) -> dict[str, DeviceState]:
        number = 0

        def ask(client: StfClient) -> Awaitable[tuple[list[StfDevice], dict[str, Any]]]:
            # Numbered when sent, not when answered: a slow answer must not
            # look newer than another entry's request made after this one.
            nonlocal number
            number = next(_device_list_numbers)
            return client.get_device_list()

        try:
            devices, self._device_lists = await self._request(ask)
        except StfAuthError as err:
            raise self._auth_failed(err) from err
        except StfError as err:
            raise UpdateFailed(str(err)) from err
        self._auth_failures = 0
        self.device_list_number = number

        self._stf_listed = {device.device_id for device in devices}
        if self._account is not None:
            # Cookie entries never read the SmartThings API: every STF device counts.
            devices = drop_duplicate_stf(devices, self._states)
        self._unannounced.extend(self._merge_device_list(devices))
        for device in devices:
            # Not a device left to another entry (see _merge_device_list).
            if (state := self._states.get(device.device_id)) is not None:
                state.source = SOURCE_STF
        registry = dr.async_get(self.hass)
        now = datetime.now(timezone.utc)

        # STF first, so a slow SmartThings API cannot delay it. The loop only
        # sees devices STF served in this poll. A copy: a device may be
        # deleted while a snapshot is awaited.
        for device_id, state in list(self._states.items()):
            if not state.served or state.source == SOURCE_SMARTTHINGS:
                continue
            device_entry = self._registry_device(registry, device_id)
            if device_entry is not None and device_entry.disabled:
                continue
            device = state.device
            if self._auto_location_due(device_id, now):
                self._start_location_request(device_id)
            try:
                snapshot = await self._request(
                    lambda client, d=device: client.get_snapshot(d.device_id)
                )
            except StfDeviceNotFoundError:
                state.served = False
                continue
            except StfAuthError as err:
                raise self._auth_failed(err) from err
            except StfError as err:
                # Keep the last known values; the next cycle retries.
                _LOGGER.debug("Snapshot for %s failed: %s", device.name, err)
                continue
            state.raw["snapshot"] = snapshot
            self._merge_report(state, parse_response_report(snapshot))

        await self._async_poll_smartthings(registry, now)
        await self._async_check_degraded()
        # Nothing below waits until the devices are announced, so two entries
        # adding the same device (a tag shared with both accounts) cannot
        # both pass this check: the one that announces first keeps it. A
        # device announced late may have reached another entry first; it has
        # no entities here, so it is left to that entry as if never seen.
        for device_id in self._unannounced:
            if device_id in self._states and self._registered_elsewhere(device_id):
                del self._states[device_id]
        new_ids = [
            device_id
            for device_id in dict.fromkeys(self._unannounced)
            if device_id in self._states
        ]
        self._unannounced.clear()
        if new_ids:
            async_dispatcher_send(
                self.hass,
                SIGNAL_NEW_DEVICES.format(entry_id=self.config_entry.entry_id),
                new_ids,
            )
        await self._persist()
        return dict(self._states)

    def _from_smartthings(self, device_id: str) -> bool:
        """Whether the device's data comes from the SmartThings API.

        A tag first seen there is keyed by its SmartThings ID and never
        served by STF (see ``drop_duplicate_stf``); a twin of a linked STF
        tag (see ``smartthings_twins``) is left alone and never counts as
        missing.
        """
        state = self._states.get(device_id)
        return state is not None and (
            state.source == SOURCE_SMARTTHINGS
            or state.device.st_device_id == device_id
            or device_id in smartthings_twins(self._states)
        )

    async def _async_poll_smartthings(
        self, registry: dr.DeviceRegistry, now: datetime
    ) -> None:
        """Serve the tags STF did not return from the SmartThings API.

        Samsung Account entries only. Never raises: a SmartThings failure
        keeps the last values and is logged once, so it cannot fail the STF
        poll or ask for a new sign-in. A new device is added to the ones to
        announce at once, while the locations are still awaited, so another
        entry does not take it for announced (``_registered_elsewhere``).
        """
        grant = self._account
        if grant is None:
            return
        try:
            if self._st is None:
                self._st = StSource(
                    StApiClient(
                        create_st_session(),
                        grant,
                        language=accept_language(
                            getattr(self.hass.config, "language", None),
                            getattr(self.hass.config, "country", None),
                        ),
                    )
                )
            tags = self._tags_not_elsewhere(await self._st.tags(now))
            disabled = {
                device_id
                for device_id in self._states
                if (entry := self._registry_device(registry, device_id)) is not None
                and entry.disabled
            }
            served, new = assign_smartthings(self._states, tags, disabled)
            for tag in new:
                self._states[tag.device_id] = DeviceState(
                    device=device_from_tag(tag, grant.user_id),
                    source=SOURCE_SMARTTHINGS,
                )
                served[tag.device_id] = tag.device_id
                self._unannounced.append(tag.device_id)
            for device_id, st_id in served.items():
                state = self._states[device_id]
                if device_id == st_id:
                    # Only the API knows it: follow renames there.
                    state.device = device_from_tag(tags[st_id], grant.user_id)
                state.served = True
                state.source = SOURCE_SMARTTHINGS
            geos = await self._st.locations(list(dict.fromkeys(served.values())), now)
            for device_id, st_id in served.items():
                if (geo := geos.get(st_id)) is not None:
                    apply_geo(self._states[device_id], geo)
            self._st_unexpected = None
        except Exception as err:  # noqa: BLE001 - must never fail the STF poll
            # Only the type: the message may hold an ID, and diagnostics are shared.
            text = type(err).__name__
            if text != self._st_unexpected:
                self._st_unexpected = text
                _LOGGER.warning("SmartThings API part failed: %s", text, exc_info=True)
        while self._st is not None and (event := self._st.take_log_event()) is not None:
            level, text = event
            if level == "warning":
                _LOGGER.warning("SmartThings API: %s", text)
            else:
                _LOGGER.info(text)

    def _tags_not_elsewhere(self, tags: dict[str, StTag]) -> dict[str, StTag]:
        """The API's tags without those this entry may not add.

        Those another entry has under the same ID (Home Assistant would
        refuse their entities), and those this entry's STF list has but
        leaves to another entry (``_held_elsewhere``). A tag the API lists
        for several accounts (shared with them) is shown by each, as each
        account lists it.
        """
        known = {
            known_id
            for device_id, state in self._states.items()
            for known_id in _ids(device_id, state.device)
        }
        return {
            st_id: tag
            for st_id, tag in tags.items()
            if st_id in known
            or not (st_id in self._held_elsewhere or self._registered_elsewhere(st_id))
        }

    def _registry_device(
        self, registry: dr.DeviceRegistry, device_id: str
    ) -> dr.DeviceEntry | None:
        """This entry's registry device for a SmartThings Find device id."""
        get_by_identifier = getattr(registry, "async_get_device_by_identifier", None)
        if get_by_identifier is not None:
            return get_by_identifier((DOMAIN, device_id), self.config_entry.entry_id)
        # Home Assistant releases before identifiers became per-entry.
        return registry.async_get_device(identifiers={(DOMAIN, device_id)})

    def _merge_device_list(self, devices: list[StfDevice]) -> list[str]:
        """Update served flags; return the ids of devices seen for the first time."""
        served = {device.device_id: device for device in devices}
        new_ids = []
        held = set()
        for device_id, device in served.items():
            state = self._states.get(device_id)
            if state is not None:
                state.device = merged_device(state.device, device)
                state.served = True
            elif self._registered_elsewhere(device_id):
                # Both IDs: its SmartThings ID must not add it either.
                held |= _ids(device_id, device)
            else:
                self._states[device_id] = DeviceState(device=device)
                new_ids.append(device_id)
        self._held_elsewhere = held
        for device_id, state in self._states.items():
            if device_id not in served:
                state.served = False
        return new_ids

    async def _async_check_degraded(self) -> None:
        """React when known devices stop being served.

        Samsung sometimes keeps accepting a session but stops returning some
        devices (seen with SmartTags). The cookie is not rejected, so only a
        missing device reveals it. With a Samsung Account grant a new session
        is signed in (at most every ``DEGRADED_RENEW_INTERVAL``); with a
        cookie, a new cookie is requested. Devices disabled in Home Assistant
        are ignored; a device really removed from the account can be deleted
        from Home Assistant, which also forgets it here.

        A tag STF stopped returning but the SmartThings API still serves is
        shown from the API meanwhile; a new session is still tried for it,
        up to ``STF_TAG_RENEW_ATTEMPTS`` times, since a degraded session is
        one cause and a new session brings the tag back with its actions.

        With more than one entry, a device may have moved to another entry's
        account: it is not missing while Samsung lists it for another entry,
        and it waits until every other entry has updated since (at most
        ``MOVED_DEVICE_WAIT``), because one that has not may still get it.
        """
        registry = dr.async_get(self.hass)
        now = datetime.now(timezone.utc)
        missing = []
        waiting = []
        # Devices STF no longer returns here and no other entry's account lists.
        gone: set[str] = set()

        def counts_as_missing(device_id: str) -> bool:
            if self.served_elsewhere(device_id):
                return False
            gone.add(device_id)
            since = self._missing_since.get(device_id)
            if since is None:
                # Numbered now, also when a snapshot rather than the list
                # showed it gone: only device lists asked for later count.
                since = (next(_device_list_numbers), now)
                self._missing_since[device_id] = since
            if self._other_entry_may_serve(since, now):
                waiting.append(self._states[device_id].device.name)
                return False
            return True

        for device_id, state in self._states.items():
            # A SmartThings tag's absence says nothing about the session.
            if state.served or self._from_smartthings(device_id):
                continue
            entry = self._registry_device(registry, device_id)
            if entry is not None and entry.disabled:
                continue
            if counts_as_missing(device_id):
                missing.append(state.device.name)

        lost: list[str] = []
        if self._account is not None:
            # A tag back on STF (or gone) starts over.
            self._stf_tag_renewals = {
                device_id: count
                for device_id, count in self._stf_tag_renewals.items()
                if (state := self._states.get(device_id)) is not None
                and state.source == SOURCE_SMARTTHINGS
            }
            self._stf_tag_given_up &= set(self._stf_tag_renewals)
            for device_id, count in self._stf_tag_renewals.items():
                if count >= STF_TAG_RENEW_ATTEMPTS and device_id not in self._stf_tag_given_up:
                    self._stf_tag_given_up.add(device_id)
                    _LOGGER.info(
                        "SmartThings Find did not return %s after %s new sessions; "
                        "it stays shown from the SmartThings API, without actions",
                        self._states[device_id].device.name,
                        count,
                    )
            # A tag may have moved to another entry's account, while this
            # API's tag list, fetched less often, still has it.
            lost = [
                device_id
                for device_id in lost_stf_tags(
                    self._states, self._stf_tag_renewals, STF_TAG_RENEW_ATTEMPTS
                )
                if counts_as_missing(device_id)
            ]
        for device_id in self._missing_since.keys() - gone:
            del self._missing_since[device_id]

        if waiting:
            _LOGGER.debug(
                "Not counting %s as missing yet: another entry has not updated",
                ", ".join(sorted(waiting)),
            )
        if not missing and not lost:
            if not waiting:
                # Every device is back: the session is fine again. A device
                # still waiting for another entry may yet count as missing.
                self._degraded_reported = False
                self._degraded_renewal = None
            return
        if self._account is not None:
            names = missing + [self._states[device_id].device.name for device_id in lost]
            if await self._async_renew_degraded(names):
                for device_id in lost:
                    self._stf_tag_renewals[device_id] = (
                        self._stf_tag_renewals.get(device_id, 0) + 1
                    )
            return
        if self._degraded_reported:
            return
        self._degraded_reported = True
        _LOGGER.warning(
            "SmartThings Find no longer returns %s for this session; "
            "the session is probably degraded, provide a new cookie",
            ", ".join(sorted(missing)),
        )
        self.config_entry.async_start_reauth(self.hass)

    async def _async_renew_degraded(self, missing: list[str]) -> bool:
        """Sign in a new session (throttled); True when one was signed in."""
        now = datetime.now(timezone.utc)
        if (
            self._degraded_renewal is not None
            and (now - self._degraded_renewal).total_seconds() < DEGRADED_RENEW_INTERVAL
        ):
            return False
        self._degraded_renewal = now
        _LOGGER.warning(
            "SmartThings Find no longer returns %s for this session; "
            "signing in a new session",
            ", ".join(sorted(missing)),
        )
        try:
            async with self._lock:
                await self._async_renew_session_locked(force=True)
        except AccountAuthError as err:
            raise ConfigEntryAuthFailed(
                f"Samsung no longer accepts the account sign-in: {err}"
            ) from err
        except StfError as err:
            _LOGGER.warning("Could not sign in a new SmartThings Find session: %s", err)
            return False
        # The devices come back with the next update.
        self.config_entry.async_create_background_task(
            self.hass, self.async_request_refresh(), f"{DOMAIN} refresh after renewal"
        )
        return True

    @staticmethod
    def _merge_report(
        state: DeviceState, report: StfDeviceReport, *, fresh: bool = False
    ) -> None:
        """Apply newer values from a report.

        ``fresh`` marks an answer to a request just sent, so its battery is
        current even when the value did not change. Snapshots repeat cached
        values, so for them the time only moves when the value changes.
        """
        if report.battery is not None and (fresh or report.battery != state.battery):
            state.battery = report.battery
            state.battery_at = datetime.now(timezone.utc)
        location = report.location
        if location is not None and (
            state.location is None or location.reported_at > state.location.reported_at
        ):
            state.location = location
        if report.lock is not None and (
            state.lock is None or report.lock.checked_at > state.lock.checked_at
        ):
            state.lock = report.lock
        for attr in ("connection", "last_operation"):
            new = getattr(report, attr)
            old = getattr(state, attr)
            if new is None:
                continue
            # Same creation time: the same operation, keep the finished copy.
            if (
                old is None
                or new.created > old.created
                or (new.created == old.created and new.outcome != "pending")
            ):
                setattr(state, attr, new)

    # ------------------------------------------------------------------
    # Commands

    def _state(self, device_id: str) -> DeviceState:
        state = self._states.get(device_id)
        if state is None or not state.served:
            raise HomeAssistantError(
                f"SmartThings Find is not serving device {device_id}"
            )
        if self._from_smartthings(device_id):
            raise HomeAssistantError(
                f"{state.device.name} comes from the SmartThings API; "
                "this action is not available for it yet"
            )
        return state

    async def _command(self, call: Callable[[StfClient], Awaitable[None]]) -> None:
        try:
            await self._request(call)
        except StfAuthError as err:
            raise HomeAssistantError(
                "SmartThings Find rejected the session; the command was not sent"
            ) from err
        except StfError as err:
            raise HomeAssistantError(f"SmartThings Find command failed: {err}") from err

    async def async_ring(self, device_id: str, start: bool) -> None:
        device = self._state(device_id).device
        extra: dict[str, Any] = {"status": "start" if start else "stop"}
        if start:
            extra["lockMessage"] = RING_MESSAGE
        await self._command(
            lambda client: client.add_operation(device, OP_RING, **extra)
        )

    async def async_request_location(self, device_id: str) -> None:
        """Wake the device and collect the answer in the background."""
        self._state(device_id)
        if device_id in self._location_tasks:
            return
        await self._send_location_request(device_id)

    def _start_location_request(self, device_id: str) -> None:
        """Automatic request: same as the button, without surfacing errors."""
        if device_id in self._location_tasks:
            return
        # Counted from the attempt, so a failing device is not retried every cycle.
        self._location_requested[device_id] = datetime.now(timezone.utc)

        async def _run() -> None:
            try:
                await self._send_location_request(device_id, automatic=True)
            except HomeAssistantError as err:
                _LOGGER.debug("Active location request failed: %s", err)
                # Not sent: no new position, so count it as staying put.
                self._update_backoff(device_id, None)

        self.config_entry.async_create_background_task(
            self.hass, _run(), f"{DOMAIN} active location {device_id}"
        )

    async def _send_location_request(
        self, device_id: str, *, automatic: bool = False
    ) -> None:
        state = self._state(device_id)
        device = state.device
        self._location_requested[device_id] = datetime.now(timezone.utc)
        # Answers are recognised by their creation time; allow for clock skew.
        sent_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        sent: list[str] = []
        for operation in location_request_operations(device):
            try:
                await self._command(
                    lambda client, op=operation: client.add_operation(device, op)
                )
            except HomeAssistantError:
                if not sent:
                    state.request = REQUEST_FAILED
                    self.async_update_listeners()
                    raise
                break
            sent.append(operation)
        state.request = REQUEST_PENDING
        self.async_update_listeners()
        task = self.config_entry.async_create_background_task(
            self.hass,
            self._collect_location(state, sent, sent_at, automatic=automatic),
            f"{DOMAIN} location result {device_id}",
        )
        self._location_tasks[device_id] = task
        task.add_done_callback(lambda _t: self._location_tasks.pop(device_id, None))

    async def _collect_location(
        self,
        state: DeviceState,
        operations: list[str],
        sent_at: datetime,
        *,
        automatic: bool = False,
    ) -> None:
        """Poll each operation's result (and, for tags, their location).

        For automatic requests the outcome also sets the next interval.
        """
        device = state.device
        previous = state.location.reported_at if state.location else None
        pending = list(operations)

        for delay in LOCATION_RESULT_POLL_DELAYS:
            await asyncio.sleep(delay)
            for operation in list(pending):
                queried = result_query_operations(device, operation)
                try:
                    result = await self._request(
                        lambda client, q=queried: client.get_operation_result(
                            device, q
                        )
                    )
                except StfError as err:
                    _LOGGER.debug("Result of %s for %s failed: %s", operation, device.name, err)
                    continue
                state.raw[f"operation_result_{operation}"] = result
                report = parse_response_report(result)
                fresh = any(report.answered_since(op, sent_at) for op in queried)
                self._merge_report(state, report, fresh=fresh)
                if fresh:
                    pending.remove(operation)

            if device.is_tag and pending:
                try:
                    tag = await self._request(
                        lambda client: client.get_tag_location(device, previous)
                    )
                except StfError as err:
                    _LOGGER.debug("Tag location for %s failed: %s", device.name, err)
                else:
                    state.raw["tag_location"] = tag
                    report = parse_response_report(tag)
                    self._merge_report(state, report)
                    if report.location is not None and (
                        previous is None or report.location.reported_at > previous
                    ):
                        pending.clear()

            if not pending:
                state.request = REQUEST_OK
                if automatic:
                    self._update_backoff(device.device_id, state.location)
                self.async_set_updated_data(dict(self._states))
                return
            self.async_update_listeners()

        state.request = REQUEST_TIMEOUT
        if automatic:
            self._update_backoff(device.device_id, state.location)
        self.async_update_listeners()
        await self.async_request_refresh()

    # ------------------------------------------------------------------
    # Helpers for entities, device removal and diagnostics

    @callback
    def device_ids(self) -> list[str]:
        return list(self._states)

    @callback
    def device(self, device_id: str) -> StfDevice | None:
        """The current device, also for one announced before the next update."""
        state = self._states.get(device_id)
        return state.device if state is not None else None

    @callback
    def device_info(self, device_id: str) -> DeviceInfo:
        device = self._states[device_id].device
        return DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer="Samsung",
            name=device.name,
            model=device.model or None,
            configuration_url=str(BASE_URL),
        )

    def supports(self, device_id: str, feature: str) -> bool:
        """Whether the server offers ``feature`` (``ring``, ``ringStop``,
        ``location``...) for the device; assume yes until a snapshot says."""
        state = self._states.get(device_id)
        if state is None:
            return True
        if self._from_smartthings(device_id):
            return False
        return parse_menu(state.raw.get("snapshot")).get(feature, True)

    # A device keeps its Samsung id when it moves to another account, so two
    # entries' accounts can list the same device. Its entities stay with the
    # entry that has them until it is deleted there; the other entry only
    # notes that Samsung lists it (``lists``). A tag shared with several
    # accounts is shown by each entry as its account lists it (by its
    # SmartThings ID when only the SmartThings API returns it).

    def _other_entries(self) -> list[ConfigEntry]:
        return [
            entry
            for entry in self.hass.config_entries.async_entries(
                DOMAIN, include_ignore=False, include_disabled=False
            )
            if entry.entry_id != self.config_entry.entry_id
        ]

    def _other_coordinators(self) -> list[StfCoordinator]:
        """The other set-up entries' coordinators.

        Home Assistant deletes ``runtime_data`` when an entry unloads, so an
        entry that has a coordinator there is set up.
        """
        return [
            other
            for entry in self._other_entries()
            if isinstance(other := getattr(entry, "runtime_data", None), StfCoordinator)
        ]

    @callback
    def served_elsewhere(self, device_id: str) -> bool:
        """Whether Samsung lists this device for another set-up entry now."""
        return any(other.lists(device_id) for other in self._other_coordinators())

    def _other_entry_may_serve(
        self, since: tuple[int, datetime], now: datetime
    ) -> bool:
        """Whether another entry may still get a device missing ``since``.

        True while one that serves devices, or may still start to, has not
        updated since the device went missing here: for at most
        ``MOVED_DEVICE_WAIT``, or two of its update intervals if longer. One
        that needs a new sign-in will not update, so it is not waited for.
        """
        number, at = since
        waited = (now - at).total_seconds()
        for entry in self._other_entries():
            if entry.state not in _MAY_SERVE_STATES:
                continue
            other = getattr(entry, "runtime_data", None)
            if not isinstance(other, StfCoordinator):
                limit = MOVED_DEVICE_WAIT
            elif other.device_list_number >= number or other.reauth_required:
                # Updated since, or signed out until the user signs in again.
                continue
            else:
                interval = other.update_interval
                limit = max(
                    MOVED_DEVICE_WAIT,
                    2 * interval.total_seconds() if interval else 0,
                )
            if waited < limit:
                return True
        return False

    def _registered_elsewhere(self, device_id: str) -> bool:
        """Whether another entry has, or is adding, this device's entities.

        They stay there until the device is deleted from that entry, which
        is what the README tells the user to do after moving a device. Home
        Assistant would also refuse them while that entry uses them ("does
        not generate unique IDs"). An entry that announced the device is
        adding them, before the registry has them.
        """
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id(
            Platform.DEVICE_TRACKER, DOMAIN, tracker_unique_id(device_id)
        )
        registered = registry.async_get(entity_id) if entity_id else None
        if registered is not None:
            return registered.config_entry_id != self.config_entry.entry_id
        return any(
            device_id in other._states and device_id not in other._unannounced
            for other in self._other_coordinators()
        )

    def is_served(self, device_id: str) -> bool:
        state = self._states.get(device_id)
        return state is not None and state.served

    def lists(self, device_id: str) -> bool:
        """Whether Samsung lists the device here, tracked here or not.

        From STF's whole device list: a tag this entry already shows from
        the SmartThings API (shared with this account before it moved here)
        is left out of the devices, but its account lists it.
        """
        return device_id in self._stf_listed or self.is_served(device_id)

    async def async_forget_device(self, device_id: str) -> None:
        self._states.pop(device_id, None)
        async_dispatcher_send(
            self.hass,
            SIGNAL_DEVICE_FORGOTTEN.format(entry_id=self.config_entry.entry_id),
            device_id,
        )
        await self._persist()

    def diagnostics(self) -> dict[str, Any]:
        stored_account = self._store.account_id(self._session_source)
        return {
            "auth_method": self.config_entry.data.get(
                CONF_AUTH_METHOD, AUTH_METHOD_COOKIE
            ),
            "last_session_renewal": (
                self._last_renewal.isoformat() if self._last_renewal else None
            ),
            "auth_failures": self._auth_failures,
            "degraded_reported": self._degraded_reported,
            # Booleans only: the account id identifies the person.
            "account_identified": stored_account is not None,
            "entry_identity_matches": (
                stored_account is not None
                and stored_account == self.config_entry.unique_id
            ),
            "last_request": self._last_request.isoformat(),
            "device_lists": self._device_lists,
            "smartthings": self._smartthings_diagnostics(),
            "devices": {
                device_id: {
                    "name": state.device.name,
                    "type_code": state.device.type_code,
                    "model": state.device.model,
                    "served": state.served,
                    "battery": state.battery,
                    "battery_at": state.battery_at,
                    "location_at": state.location.reported_at if state.location else None,
                    "location_operation": (
                        state.location.operation if state.location else None
                    ),
                    "request": state.request,
                    "auto_location": self.auto_location(device_id),
                    "location_requested": self._location_requested.get(device_id),
                    "active_interval": self._active_intervals.get(
                        device_id, self._active_interval
                    ).total_seconds(),
                    "connection": asdict(state.connection) if state.connection else None,
                    "lock": asdict(state.lock) if state.lock else None,
                    "last_operation": (
                        asdict(state.last_operation) if state.last_operation else None
                    ),
                    "raw": state.raw,
                }
                for device_id, state in self._states.items()
            },
        }

    def _smartthings_diagnostics(self) -> dict[str, Any] | None:
        """Counts and states only: no IDs, names or positions."""
        if self._account is None:
            return None
        source = self._st
        if source is None:
            return {"started": False}
        tags = source.cached_tags
        linked = {
            state.device.st_device_id
            for device_id, state in self._states.items()
            if state.device.st_device_id and state.device.st_device_id != device_id
        }
        codes: dict[str, int] = {}
        for code in source.result_codes.values():
            codes[code] = codes.get(code, 0) + 1
        return {
            "started": True,
            "tags": len(tags),
            "linked": len(linked & set(tags)),
            "smartthings_only": len(set(tags) - linked),
            "served_by_smartthings": sum(
                1
                for state in self._states.values()
                if state.served and state.source == SOURCE_SMARTTHINGS
            ),
            "encrypted": sum(1 for tag in tags.values() if tag.encrypted),
            "app_found": source.app_found,
            "result_codes": codes,
            "last_error": source.last_error,
            "unexpected_error": self._st_unexpected,
            "stf_tags_retrying": sum(
                1
                for device_id, count in self._stf_tag_renewals.items()
                if count < STF_TAG_RENEW_ATTEMPTS
            ),
            "stf_tags_given_up": len(self._stf_tag_given_up),
            "list_age_s": (
                round((datetime.now(timezone.utc) - source.listed_at).total_seconds())
                if source.listed_at
                else None
            ),
        }
