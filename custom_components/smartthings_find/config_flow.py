"""Config flow for SmartThings Find (Samsung Account or browser Cookie header)."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import AbortFlow
from homeassistant.helpers import selector

from .account import (
    AccountAuthError,
    AccountGrant,
    AccountLoginExpiredError,
    AccountRedirectError,
    PendingLogin,
    async_complete_login,
    async_start_login,
    async_web_login,
)
from .api import (
    BASE_URL,
    StfAuthError,
    StfClient,
    StfConnectionError,
    StfDevice,
    StfError,
    create_session,
    parse_cookie_header,
)
from .const import (
    AUTH_METHOD_ACCOUNT,
    AUTH_METHOD_COOKIE,
    CONF_ACCOUNT,
    CONF_ACTIVE_INTERVAL,
    CONF_ACTIVE_INTERVAL_MAX,
    CONF_ACTIVE_MODE_OTHERS,
    CONF_ACTIVE_MODE_SMARTTAGS,
    CONF_AUTH_METHOD,
    CONF_COOKIE,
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
    DOMAIN,
    MAX_MOVEMENT_THRESHOLD,
    MIN_ACTIVE_INTERVAL,
    MIN_KEEPALIVE_INTERVAL,
    MIN_MOVEMENT_THRESHOLD,
    MIN_UPDATE_INTERVAL,
)
from .identity import account_id, replacement_verdict
from .store import async_entry_account_id, async_other_account_ids

_LOGGER = logging.getLogger(__name__)

# Form field names differ from the stored option keys (upstream compatible).
_FIELD_MODE_SMARTTAGS = "mode_smarttags"
_FIELD_REDIRECT_URI = "redirect_uri"
_FIELD_MODE_OTHERS = "mode_others"
_MODE_PASSIVE = "passive"
_MODE_ACTIVE = "active"

_COOKIE_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiline=True, type=selector.TextSelectorType.TEXT)
)
_REDIRECT_SELECTOR = selector.TextSelector(
    selector.TextSelectorConfig(multiline=True, type=selector.TextSelectorType.TEXT)
)
_MODE_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=[_MODE_PASSIVE, _MODE_ACTIVE],
        mode=selector.SelectSelectorMode.DROPDOWN,
        translation_key="mode",
    )
)


async def async_validate_cookie(cookie_line: str) -> list[StfDevice]:
    """Check a cookie against SmartThings Find; return the account's devices."""
    cookies = parse_cookie_header(cookie_line)
    if not cookies:
        raise StfAuthError("empty cookie")
    session = create_session(cookies)
    try:
        client = StfClient(session)
        await client.check_login()
        return await client.get_devices()
    finally:
        await session.close()


async def _cookie_errors(cookie_line: str) -> tuple[dict[str, str], list[StfDevice]]:
    try:
        devices = await async_validate_cookie(cookie_line)
    except StfAuthError:
        return {"base": "invalid_auth"}, []
    except StfConnectionError:
        return {"base": "cannot_connect"}, []
    except StfError as err:
        _LOGGER.warning("Unexpected SmartThings Find response: %s", err)
        return {"base": "unknown"}, []
    return ({} if devices else {"base": "no_devices"}), devices


async def async_account_check(
    hass: HomeAssistant, entry: ConfigEntry | None, devices: list[StfDevice]
) -> tuple[str | None, str | None]:
    """Which Samsung account ``devices`` belong to, and whether ``entry`` may use it.

    Returns ``(error, account)``: error is None when the account may be used
    (for a new entry when ``entry`` is None), else ``cannot_identify``,
    ``already_configured`` (another entry has it) or ``wrong_account`` (the
    entry belongs to a different account).
    """
    account = account_id(devices)
    if account is None:
        return "cannot_identify", None
    current = await async_entry_account_id(hass, entry) if entry is not None else None
    others = await async_other_account_ids(hass, entry.entry_id if entry else None)
    verdict = replacement_verdict(current, others, account)
    return (None if verdict == "ok" else verdict), account


async def async_validate_grant(grant: AccountGrant) -> list[StfDevice]:
    """Sign a web session in with the grant; return the account's devices."""
    session = create_session({})
    try:
        await async_web_login(session, grant)
        client = StfClient(session)
        await client.check_login()
        return await client.get_devices()
    finally:
        await session.close()


def _settings_schema(options: Mapping[str, Any]) -> dict[Any, Any]:
    def mode(key: str, default: bool) -> str:
        return _MODE_ACTIVE if options.get(key, default) else _MODE_PASSIVE

    return {
        vol.Required(
            CONF_UPDATE_INTERVAL,
            default=options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL),
        ): vol.All(vol.Coerce(int), vol.Range(min=MIN_UPDATE_INTERVAL, max=86400)),
        vol.Required(
            CONF_KEEPALIVE_INTERVAL,
            default=options.get(CONF_KEEPALIVE_INTERVAL, DEFAULT_KEEPALIVE_INTERVAL),
        ): vol.All(vol.Coerce(int), vol.Range(min=MIN_KEEPALIVE_INTERVAL, max=86400)),
        vol.Required(
            _FIELD_MODE_SMARTTAGS,
            default=mode(CONF_ACTIVE_MODE_SMARTTAGS, DEFAULT_ACTIVE_MODE_SMARTTAGS),
        ): _MODE_SELECTOR,
        vol.Required(
            _FIELD_MODE_OTHERS,
            default=mode(CONF_ACTIVE_MODE_OTHERS, DEFAULT_ACTIVE_MODE_OTHERS),
        ): _MODE_SELECTOR,
        vol.Required(
            CONF_ACTIVE_INTERVAL,
            default=options.get(CONF_ACTIVE_INTERVAL, DEFAULT_ACTIVE_INTERVAL),
        ): vol.All(vol.Coerce(int), vol.Range(min=MIN_ACTIVE_INTERVAL, max=86400)),
        vol.Required(
            CONF_ACTIVE_INTERVAL_MAX,
            default=options.get(CONF_ACTIVE_INTERVAL_MAX, DEFAULT_ACTIVE_INTERVAL_MAX),
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=86400)),
        vol.Required(
            CONF_MOVEMENT_THRESHOLD,
            default=options.get(CONF_MOVEMENT_THRESHOLD, DEFAULT_MOVEMENT_THRESHOLD),
        ): vol.All(
            vol.Coerce(int),
            vol.Range(min=MIN_MOVEMENT_THRESHOLD, max=MAX_MOVEMENT_THRESHOLD),
        ),
        vol.Required(
            CONF_MAX_LOCATION_AGE,
            default=options.get(CONF_MAX_LOCATION_AGE, DEFAULT_MAX_LOCATION_AGE),
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=10080)),
    }


def _options_from_input(user_input: Mapping[str, Any]) -> dict[str, Any]:
    return {
        CONF_UPDATE_INTERVAL: int(user_input[CONF_UPDATE_INTERVAL]),
        CONF_KEEPALIVE_INTERVAL: int(user_input[CONF_KEEPALIVE_INTERVAL]),
        CONF_ACTIVE_MODE_SMARTTAGS: user_input[_FIELD_MODE_SMARTTAGS] == _MODE_ACTIVE,
        CONF_ACTIVE_MODE_OTHERS: user_input[_FIELD_MODE_OTHERS] == _MODE_ACTIVE,
        CONF_ACTIVE_INTERVAL: int(user_input[CONF_ACTIVE_INTERVAL]),
        CONF_ACTIVE_INTERVAL_MAX: int(
            user_input.get(CONF_ACTIVE_INTERVAL_MAX, DEFAULT_ACTIVE_INTERVAL_MAX)
        ),
        CONF_MOVEMENT_THRESHOLD: int(
            user_input.get(CONF_MOVEMENT_THRESHOLD, DEFAULT_MOVEMENT_THRESHOLD)
        ),
        CONF_MAX_LOCATION_AGE: int(user_input[CONF_MAX_LOCATION_AGE]),
    }


def _settings_errors(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Checks across settings fields that the schema cannot express."""
    maximum = int(user_input.get(CONF_ACTIVE_INTERVAL_MAX, DEFAULT_ACTIVE_INTERVAL_MAX))
    if 0 < maximum < int(user_input[CONF_ACTIVE_INTERVAL]):
        return {CONF_ACTIVE_INTERVAL_MAX: "max_below_interval"}
    return {}


def _cookie_data(cookie_line: str) -> dict[str, Any]:
    return {CONF_AUTH_METHOD: AUTH_METHOD_COOKIE, CONF_COOKIE: cookie_line.strip()}


def _account_data(grant: AccountGrant) -> dict[str, Any]:
    return {CONF_AUTH_METHOD: AUTH_METHOD_ACCOUNT, CONF_ACCOUNT: grant.as_dict()}


_PLACEHOLDERS = {"stf_url": str(BASE_URL).rstrip("/")}


class StfConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up one SmartThings Find account."""

    VERSION = 1

    def __init__(self) -> None:
        # Entry being re-authenticated or reconfigured (None when creating).
        self._entry: ConfigEntry | None = None
        self._pending: PendingLogin | None = None
        self._login_url = ""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        # One entry per Samsung account; the account is known after sign-in.
        return self.async_show_menu(step_id="user", menu_options=["account", "cookie"])

    async def async_step_reauth(
        self, _entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._entry = self._get_reauth_entry()
        return self.async_show_menu(
            step_id="reauth_confirm", menu_options=["account", "cookie"]
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        self._entry = self._get_reconfigure_entry()
        return self.async_show_menu(
            step_id="reconfigure", menu_options=["account", "cookie"]
        )

    async def _async_finish(
        self,
        data: dict[str, Any],
        user_input: Mapping[str, Any],
        devices: list[StfDevice],
    ) -> ConfigFlowResult | None:
        """Create or update the entry; None when the account is unknown."""
        error, account = await async_account_check(self.hass, self._entry, devices)
        if account is None:
            return None
        if error is not None:
            raise AbortFlow(error)
        if self._entry is not None:
            return self._update_and_abort(self._entry, data, account)
        await self.async_set_unique_id(account)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="SmartThings Find", data=data, options=_options_from_input(user_input)
        )

    def _update_and_abort(
        self, entry: ConfigEntry, data: dict[str, Any], account: str
    ) -> ConfigFlowResult:
        """Save the new sign-in and reload the entry once (#7).

        A set-up entry has an update listener that reloads it when its data
        changes, so ``async_update_reload_and_abort`` would reload it a second
        time, and Home Assistant logs a warning for that. The flow reloads the
        entry itself only when no listener will: the entry is not set up (its
        sign-in failed at start-up) or its data did not change.
        """
        changed = self.hass.config_entries.async_update_entry(
            entry, data=data, unique_id=account
        )
        if not changed or not entry.update_listeners:
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        reason = (
            "reconfigure_successful"
            if self.source == SOURCE_RECONFIGURE
            else "reauth_successful"
        )
        return self.async_abort(reason=reason)

    def _schema(self, fields: dict[Any, Any]) -> vol.Schema:
        """The step's own fields, plus the settings when creating the entry."""
        if self._entry is None:
            fields = {**fields, **_settings_schema({})}
        return vol.Schema(fields)

    async def async_step_cookie(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors, devices = await _cookie_errors(user_input[CONF_COOKIE])
            if not errors:
                result = await self._async_finish(
                    _cookie_data(user_input[CONF_COOKIE]), user_input, devices
                )
                if result is not None:
                    return result
                errors = {"base": "cannot_identify"}
        return self.async_show_form(
            step_id="cookie",
            data_schema=self._schema({vol.Required(CONF_COOKIE): _COOKIE_SELECTOR}),
            description_placeholders=_PLACEHOLDERS,
            errors=errors,
        )

    async def _async_new_login(self) -> None:
        country = (self.hass.config.country or "US").lower()
        language = self.hass.config.language or "en"
        locale = language if "-" in language else f"{language}-{country.upper()}"
        # Re-authentication keeps the installation id Samsung already knows.
        previous = (
            AccountGrant.from_dict(self._entry.data.get(CONF_ACCOUNT))
            if self._entry is not None
            else None
        )
        session = create_session({})
        try:
            self._login_url, self._pending = await async_start_login(
                session,
                country,
                locale,
                device_id=previous.device_id if previous else None,
            )
        finally:
            await session.close()

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and self._pending is not None:
            errors, grant, devices = await self._async_account_errors(
                self._pending, str(user_input.get(_FIELD_REDIRECT_URI) or "")
            )
            if grant is not None:
                result = await self._async_finish(
                    _account_data(grant), user_input, devices
                )
                if result is not None:
                    return result
                errors = {"base": "cannot_identify"}
            if errors.get("base") != "invalid_redirect":
                # A failed exchange spends the code: the next try needs a new link.
                self._pending = None

        if self._pending is None or self._pending.expired:
            try:
                await self._async_new_login()
            except StfError as err:
                _LOGGER.warning("Cannot start the Samsung Account sign-in: %s", err)
                return self.async_abort(reason="cannot_connect")

        return self.async_show_form(
            step_id="account",
            data_schema=self._schema(
                {vol.Required(_FIELD_REDIRECT_URI): _REDIRECT_SELECTOR}
            ),
            description_placeholders={"login_url": self._login_url},
            errors=errors,
        )

    @staticmethod
    async def _async_account_errors(
        pending: PendingLogin, redirect_uri: str
    ) -> tuple[dict[str, str], AccountGrant | None, list[StfDevice]]:
        session = create_session({})
        try:
            grant = await async_complete_login(session, pending, redirect_uri)
        except AccountLoginExpiredError:
            return {"base": "login_expired"}, None, []
        except AccountRedirectError:
            return {"base": "invalid_redirect"}, None, []
        except AccountAuthError:
            return {"base": "account_rejected"}, None, []
        except StfConnectionError:
            return {"base": "cannot_connect"}, None, []
        except StfError as err:
            _LOGGER.warning("Unexpected Samsung Account response: %s", err)
            return {"base": "unknown"}, None, []
        finally:
            await session.close()

        try:
            devices = await async_validate_grant(grant)
        except StfAuthError:
            return {"base": "account_rejected"}, None, []
        except StfConnectionError:
            return {"base": "cannot_connect"}, None, []
        except StfError as err:
            _LOGGER.warning("Unexpected SmartThings Find response: %s", err)
            return {"base": "unknown"}, None, []
        if not devices:
            return {"base": "no_devices"}, None, []
        return {}, grant, devices

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return StfOptionsFlow()


class StfOptionsFlow(OptionsFlow):
    """Polling options, with an optional cookie replacement for cookie entries."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        cookie_entry = (
            entry.data.get(CONF_AUTH_METHOD, AUTH_METHOD_COOKIE) == AUTH_METHOD_COOKIE
        )
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _settings_errors(user_input)
            cookie_line = str(user_input.get(CONF_COOKIE) or "").strip()
            if not errors and cookie_line and cookie_line != entry.data.get(CONF_COOKIE):
                errors, devices = await _cookie_errors(cookie_line)
                if not errors:
                    error, account = await async_account_check(
                        self.hass, entry, devices
                    )
                    if error is not None or account is None:
                        errors = {"base": str(error)}
                    else:
                        # One update, so the entry reloads once.
                        self.hass.config_entries.async_update_entry(
                            entry,
                            unique_id=account,
                            data=_cookie_data(cookie_line),
                            options=_options_from_input(user_input),
                        )
            if not errors:
                return self.async_create_entry(data=_options_from_input(user_input))

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    **({vol.Optional(CONF_COOKIE): _COOKIE_SELECTOR} if cookie_entry else {}),
                    **_settings_schema(entry.options),
                }
            ),
            description_placeholders=_PLACEHOLDERS,
            errors=errors,
        )
