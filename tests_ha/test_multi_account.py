"""More than one Samsung account: config flow, options, migration, devices."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from typing import Any
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.smartthings_find import async_setup_entry

from .conftest import DOMAIN, FakeSamsung, device

NEIL = "JSESSIONID=neil"
KELLY = "JSESSIONID=kelly"
SETTINGS = {
    "update_interval": 120,
    "keepalive_interval": 180,
    "mode_smarttags": "passive",
    "mode_others": "passive",
    "active_interval": 300,
    "active_interval_max": 0,
    "movement_threshold": 150,
    "max_location_age": 0,
}


def cookie_entry(cookie: str, unique_id: str | None, **kwargs: Any) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="SmartThings Find",
        unique_id=unique_id,
        data={"auth_method": "cookie", "cookie": cookie},
        options={"update_interval": 120},
        **kwargs,
    )


def store_devices(
    hass_storage: dict[str, Any],
    entry: MockConfigEntry,
    devices: dict[str, str | None],
    *,
    saved_by: str | None = None,
) -> None:
    """Pre-write an entry's session file with devices and their usrId.

    ``saved_by`` is the cookie of the session that saved them (default: the
    entry's own cookie).
    """
    cookie = saved_by if saved_by is not None else entry.data["cookie"]
    hass_storage[f"{DOMAIN}.{entry.entry_id}.session"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.{entry.entry_id}.session",
        "data": {
            "source_hash": sha256(f"cookie:{cookie}".encode()).hexdigest(),
            "cookie": cookie,
            "devices": {
                device_id: {"name": device_id, "type_code": "TAG", "user_id": user_id}
                for device_id, user_id in devices.items()
            }
        },
    }


@pytest.fixture
def accounts(samsung: FakeSamsung) -> FakeSamsung:
    samsung.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE"), device("n-tag", "U-NEIL")]
    samsung.accounts["kelly"] = [device("k-tag", "U-KELLY")]
    samsung.accounts["nobody"] = [device("x-1", None)]
    samsung.accounts["mixed"] = [device("m-1", "U-A"), device("m-2", "U-B")]
    return samsung


async def add_cookie_entry(hass: HomeAssistant, cookie: str) -> dict[str, Any]:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookie"}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"cookie": cookie, **SETTINGS}
    )


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


# --- creating entries -------------------------------------------------------


async def test_second_account_can_be_added(hass: HomeAssistant, accounts: FakeSamsung) -> None:
    first = await add_cookie_entry(hass, NEIL)
    assert first["type"] is FlowResultType.CREATE_ENTRY
    second = await add_cookie_entry(hass, KELLY)
    assert second["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entries = hass.config_entries.async_entries(DOMAIN)
    assert {e.unique_id for e in entries} == {"U-NEIL", "U-KELLY"}
    assert all(e.title == "SmartThings Find" for e in entries)
    assert all(e.state is ConfigEntryState.LOADED for e in entries)
    registry = er.async_get(hass)
    for device_id in ("n-phone", "n-tag", "k-tag"):
        assert registry.async_get_entity_id("device_tracker", DOMAIN, f"{device_id}_tracker")


async def test_same_account_twice_is_refused(hass: HomeAssistant, accounts: FakeSamsung) -> None:
    await add_cookie_entry(hass, NEIL)
    again = await add_cookie_entry(hass, NEIL)
    assert again["type"] is FlowResultType.ABORT
    assert again["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_same_account_as_unmigrated_legacy_entry_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    legacy = cookie_entry(NEIL, DOMAIN)
    legacy.add_to_hass(hass)  # never set up under the new code
    store_devices(hass_storage, legacy, {"n-tag": "U-NEIL"})
    result = await add_cookie_entry(hass, NEIL)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_unidentifiable_account_is_refused_on_create(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    for cookie in ("JSESSIONID=nobody", "JSESSIONID=mixed"):
        result = await add_cookie_entry(hass, cookie)
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": "cannot_identify"}
    assert not hass.config_entries.async_entries(DOMAIN)


def account_grant(user_id: str) -> Any:
    from custom_components.smartthings_find.account import AccountGrant

    return AccountGrant(
        auth_server_url="https://auth.example.invalid",
        userauth_token=f"token-{user_id}",
        user_id=user_id,
        login_id=f"{user_id}@example.invalid",
        device_id="ha-device",
    )


@pytest.fixture
def samsung_account(accounts: FakeSamsung) -> Any:
    """Fake the Samsung Account exchange and web sign-in, below the flow.

    The grant's user id picks the account whose devices the web session gets.
    """
    names = {"U-NEIL": "neil", "U-KELLY": "kelly", "U-NOBODY": "nobody"}
    state: dict[str, Any] = {"logins": 0}

    async def complete_login(session: Any, pending: Any, redirect_uri: str) -> Any:
        return state["grant"]

    async def web_login(session: Any, grant: Any) -> None:
        session.cookie = names[grant.user_id]

    async def new_login(self: Any) -> None:
        state["logins"] += 1
        self._login_url = "https://example.invalid/sign-in"
        self._pending = type("P", (), {"expired": False})()

    import custom_components.smartthings_find.config_flow as cf

    patches = [
        patch.object(cf, "async_complete_login", complete_login),
        patch.object(cf, "async_web_login", web_login),
        patch(
            "custom_components.smartthings_find.coordinator.async_web_login", web_login
        ),
        patch.object(cf.StfConfigFlow, "_async_new_login", new_login),
    ]
    for p in patches:
        p.start()
    yield state
    for p in patches:
        p.stop()


async def add_account_entry(hass: HomeAssistant, state: dict[str, Any], user_id: str) -> Any:
    state["grant"] = account_grant(user_id)
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "account"})
    return await flow.async_configure(
        result["flow_id"], {"redirect_uri": "ms-app://x", **SETTINGS}
    )


async def test_account_sign_in_creates_an_entry_per_account(
    hass: HomeAssistant, samsung_account: dict[str, Any]
) -> None:
    first = await add_account_entry(hass, samsung_account, "U-NEIL")
    assert first["type"] is FlowResultType.CREATE_ENTRY
    assert first["result"].unique_id == "U-NEIL"
    assert first["data"]["account"]["user_id"] == "U-NEIL"
    second = await add_account_entry(hass, samsung_account, "U-KELLY")
    assert second["type"] is FlowResultType.CREATE_ENTRY
    assert second["result"].unique_id == "U-KELLY"
    await hass.async_block_till_done()
    assert all(
        e.state is ConfigEntryState.LOADED for e in hass.config_entries.async_entries(DOMAIN)
    )


async def test_account_sign_in_uses_the_same_check(
    hass: HomeAssistant, accounts: FakeSamsung, samsung_account: dict[str, Any]
) -> None:
    await add_cookie_entry(hass, NEIL)
    result = await add_account_entry(hass, samsung_account, "U-NEIL")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert len(hass.config_entries.async_entries(DOMAIN)) == 1


async def test_account_sign_in_to_an_unidentifiable_account_starts_a_new_link(
    hass: HomeAssistant, accounts: FakeSamsung, samsung_account: dict[str, Any]
) -> None:
    result = await add_account_entry(hass, samsung_account, "U-NOBODY")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_identify"}
    # The code is spent: the form shows a new sign-in link.
    assert samsung_account["logins"] == 2
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_account_reauth_with_another_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung, samsung_account: dict[str, Any]
) -> None:
    await add_account_entry(hass, samsung_account, "U-NEIL")
    await hass.async_block_till_done()
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "account"})
    samsung_account["grant"] = account_grant("U-KELLY")
    result = await flow.async_configure(result["flow_id"], {"redirect_uri": "ms-app://x"})
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["account"]["user_id"] == "U-NEIL"


async def test_disabled_entry_still_has_its_account(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    cookie_entry(
        NEIL, "U-NEIL", disabled_by=config_entries.ConfigEntryDisabler.USER
    ).add_to_hass(hass)
    kelly = cookie_entry(KELLY, "U-KELLY")
    kelly.add_to_hass(hass)
    result = await reconfigure_with_cookie(hass, kelly, "JSESSIONID=neil; x=1")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"
    assert kelly.data["cookie"] == KELLY


# --- replacing credentials --------------------------------------------------


async def reconfigure_with_cookie(
    hass: HomeAssistant, entry: MockConfigEntry, cookie: str
) -> dict[str, Any]:
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookie"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"cookie": cookie}
    )
    # A successful flow reloads the entry in a task: let it finish before
    # the test does, or Home Assistant stops in the middle of it.
    await hass.async_block_till_done()
    return result


async def test_reconfigure_with_another_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    result = await reconfigure_with_cookie(hass, entry, KELLY)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["cookie"] == NEIL
    assert entry.unique_id == "U-NEIL"


async def test_reauth_with_another_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "cookie"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"cookie": KELLY}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data["cookie"] == NEIL


async def test_legacy_entry_reconfigure_checks_the_stored_account(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    entry = cookie_entry(NEIL, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL"})
    result = await reconfigure_with_cookie(hass, entry, KELLY)
    assert result["reason"] == "wrong_account"
    assert entry.unique_id == DOMAIN
    result = await reconfigure_with_cookie(hass, entry, "JSESSIONID=neil; x=1")
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "U-NEIL"


async def test_legacy_entry_without_record_accepts_an_account(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, DOMAIN)
    entry.add_to_hass(hass)
    result = await reconfigure_with_cookie(hass, entry, KELLY)
    assert result["reason"] == "reconfigure_successful"
    assert entry.unique_id == "U-KELLY"


async def test_replacement_with_an_account_another_entry_has_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    await setup(hass, neil)
    await setup(hass, kelly)
    # Same account as the target would be "ok"; another entry's account wins.
    legacy = cookie_entry("JSESSIONID=nobody", DOMAIN)
    legacy.add_to_hass(hass)
    result = await reconfigure_with_cookie(hass, legacy, KELLY)
    assert result["reason"] == "already_configured"
    assert legacy.unique_id == DOMAIN
    assert legacy.data["cookie"] == "JSESSIONID=nobody"


async def test_reconfigure_with_unidentifiable_account_shows_error(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    result = await reconfigure_with_cookie(hass, entry, "JSESSIONID=mixed")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_identify"}
    assert entry.data["cookie"] == NEIL


def count_setups() -> Any:
    """Patch the integration's setup to count how often an entry is set up."""
    return patch(
        "custom_components.smartthings_find.async_setup_entry",
        wraps=async_setup_entry,
    )


@pytest.mark.parametrize("cookie", ["JSESSIONID=neil; x=2", NEIL])
async def test_successful_reconfigure_reloads_the_entry_once(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    caplog: pytest.LogCaptureFixture,
    cookie: str,
) -> None:
    """Reconfigure with the same account updates the entry and reloads it once.

    A new cookie changes the entry, so its update listener reloads it; the
    same cookie changes nothing, so the flow reloads it. Never both, which
    Home Assistant also reports in the log (#7).
    """
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    with count_setups() as setups:
        result = await reconfigure_with_cookie(hass, entry, cookie)
        await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert setups.call_count == 1
    assert "has an update listener" not in caplog.text
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["cookie"] == cookie
    assert entry.unique_id == "U-NEIL"
    # Only the running entry's session stays open.
    assert accounts.sessions_open == 1


async def test_reauth_sets_up_an_entry_that_is_not_set_up(
    hass: HomeAssistant, accounts: FakeSamsung, caplog: pytest.LogCaptureFixture
) -> None:
    """An entry that is not set up has no update listener: the flow reloads it."""
    entry = cookie_entry(NEIL, "U-NEIL")
    entry.add_to_hass(hass)
    with count_setups() as setups:
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "cookie"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cookie": "JSESSIONID=neil; x=2"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert setups.call_count == 1
    assert "has an update listener" not in caplog.text
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["cookie"] == "JSESSIONID=neil; x=2"


async def test_reauth_of_a_running_entry_reloads_it_once(
    hass: HomeAssistant, accounts: FakeSamsung, caplog: pytest.LogCaptureFixture
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    with count_setups() as setups:
        result = await entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"next_step_id": "cookie"}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"cookie": "JSESSIONID=neil; x=2"}
        )
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert setups.call_count == 1
    assert "has an update listener" not in caplog.text
    assert entry.state is ConfigEntryState.LOADED


async def submit_options(
    hass: HomeAssistant, entry: MockConfigEntry, cookie: str
) -> dict[str, Any]:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"cookie": cookie, **SETTINGS}
    )


async def test_options_cookie_of_another_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    options = dict(entry.options)
    result = await submit_options(hass, entry, KELLY)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "wrong_account"}
    assert entry.data["cookie"] == NEIL
    assert dict(entry.options) == options
    assert entry.unique_id == "U-NEIL"


async def test_options_cookie_of_another_entrys_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    await setup(hass, cookie_entry(KELLY, "U-KELLY"))
    result = await submit_options(hass, neil, KELLY)
    assert result["errors"] == {"base": "already_configured"}
    assert neil.data["cookie"] == NEIL


async def test_options_cookie_of_an_unidentifiable_account_is_refused(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    options = dict(entry.options)
    result = await submit_options(hass, entry, "JSESSIONID=mixed")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_identify"}
    assert entry.data["cookie"] == NEIL
    assert dict(entry.options) == options
    assert entry.unique_id == "U-NEIL"


async def test_options_cookie_of_the_same_account_is_accepted(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, entry)
    result = await submit_options(hass, entry, "JSESSIONID=neil; x=3")
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.data["cookie"] == "JSESSIONID=neil; x=3"


async def test_options_cookie_identifies_a_legacy_entry(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, DOMAIN)
    await setup(hass, entry)
    assert entry.unique_id == DOMAIN
    result = await submit_options(hass, entry, "JSESSIONID=neil; x=3")
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.unique_id == "U-NEIL"


# --- migrating existing entries ---------------------------------------------


async def test_legacy_entry_is_identified_at_setup(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    entry = cookie_entry(NEIL, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-phone": "U-NEIL", "n-tag": "U-NEIL"})
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    old_device = devices.async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, "n-tag")}, name="Tag"
    )
    old = registry.async_get_or_create(
        "device_tracker",
        DOMAIN,
        "n-tag_tracker",
        config_entry=entry,
        suggested_object_id="neil_s_tag",
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == "U-NEIL"
    assert registry.async_get_entity_id("device_tracker", DOMAIN, "n-tag_tracker") == old.entity_id
    assert old.entity_id == "device_tracker.neil_s_tag"
    kept = devices.async_get_device_by_identifier((DOMAIN, "n-tag"), entry.entry_id)
    assert kept is not None and kept.id == old_device.id
    # Identified before the first refresh: one setup, no reload.
    assert sum(1 for c in accounts.calls if c[0] == "get_device_list") == 1


async def test_legacy_entry_with_a_device_restored_from_the_registry_is_identified(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    """Devices restored from the device registry are stored without usrId."""
    entry = cookie_entry(NEIL, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL", "old": None})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == "U-NEIL"
    result = await add_cookie_entry(hass, NEIL)
    assert result["reason"] == "already_configured"


async def test_legacy_entry_is_not_identified_from_a_previous_sign_in(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    """Reconfigured to Kelly, but the stored devices are still Neil's."""
    entry = cookie_entry(KELLY, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL"}, saved_by=NEIL)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == DOMAIN
    result = await reconfigure_with_cookie(hass, entry, "JSESSIONID=kelly; x=1")
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.unique_id == "U-KELLY"


async def test_legacy_entry_does_not_save_a_previous_sign_ins_devices_as_its_own(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    """Kelly's account lists no device, so only Neil's old ones get saved."""
    accounts.accounts["kelly"] = []
    entry = cookie_entry(KELLY, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL"}, saved_by=NEIL)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await entry.runtime_data.async_refresh()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    # Not Neil's: an entry with no record of its account, as before.
    assert entry.unique_id == DOMAIN


@pytest.mark.parametrize(
    ("stored_device_id", "identified"),
    [("ha-device", True), ("another-device", False)],
    ids=["same_grant", "another_grant"],
)
async def test_legacy_samsung_account_entry_is_identified_from_its_own_grant(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    hass_storage: dict[str, Any],
    stored_device_id: str,
    identified: bool,
) -> None:
    """The store records the grant it descends from as upstream wrote it."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="SmartThings Find",
        unique_id=DOMAIN,
        data={
            "auth_method": "samsung_account",
            "account": account_grant("U-NEIL").as_dict(),
        },
        options={"update_interval": 120},
    )
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL"}, saved_by=NEIL)
    source = f"samsung_account:U-NEIL:{stored_device_id}"
    hass_storage[f"{DOMAIN}.{entry.entry_id}.session"]["data"]["source_hash"] = (
        sha256(f"cookie:{source}".encode()).hexdigest()
    )
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == ("U-NEIL" if identified else DOMAIN)


async def test_legacy_entry_whose_account_another_entry_has_does_not_start(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    await setup(hass, cookie_entry(NEIL, "U-NEIL"))
    calls = len(accounts.calls)
    legacy = cookie_entry(NEIL, DOMAIN)
    legacy.add_to_hass(hass)
    store_devices(hass_storage, legacy, {"n-tag": "U-NEIL"})
    await hass.config_entries.async_setup(legacy.entry_id)
    await hass.async_block_till_done()
    assert legacy.state is ConfigEntryState.SETUP_ERROR
    assert legacy.unique_id == DOMAIN
    assert len(accounts.calls) == calls  # no request made


async def test_legacy_entry_without_record_starts_and_is_identified_next_time(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    entry = cookie_entry(NEIL, DOMAIN)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == DOMAIN
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.unique_id == "U-NEIL"


async def test_diagnostics_report_identity_as_booleans(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    from custom_components.smartthings_find.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    entry = cookie_entry(NEIL, DOMAIN)
    entry.add_to_hass(hass)
    store_devices(hass_storage, entry, {"n-tag": "U-NEIL"})
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["coordinator"]["account_identified"] is True
    assert diagnostics["coordinator"]["entry_identity_matches"] is True
    assert "U-NEIL" not in repr(diagnostics)


@pytest.mark.parametrize(
    ("unique_id", "user_id", "identified", "matches"),
    [
        (DOMAIN, None, False, False),  # Samsung gives no usrId: not identified
        ("U-KELLY", "U-NEIL", True, False),  # recorded another account
    ],
    ids=["unidentified", "mismatched"],
)
async def test_diagnostics_report_an_identity_that_does_not_match(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    unique_id: str,
    user_id: str | None,
    identified: bool,
    matches: bool,
) -> None:
    from custom_components.smartthings_find.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    accounts.accounts["neil"] = [device("n-tag", user_id)]
    entry = cookie_entry(NEIL, unique_id)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["coordinator"]["account_identified"] is identified
    assert diagnostics["coordinator"]["entry_identity_matches"] is matches
    # Neither the stored account nor the entry's own is shown.
    for account in {"U-NEIL", unique_id} - {DOMAIN}:
        assert account not in repr(diagnostics)


# --- a device that moved to another account --------------------------------


def moved_tag(accounts: FakeSamsung, hass: HomeAssistant, hass_storage: dict[str, Any]):
    """The tag moved from Neil's account to Kelly's, keeping its Samsung id."""
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    neil.add_to_hass(hass)
    kelly.add_to_hass(hass)
    # Neil's entry still remembers the tag and has its device and entities.
    store_devices(hass_storage, neil, {"n-phone": "U-NEIL", "n-tag": "U-NEIL"})
    tag = dr.async_get(hass).async_get_or_create(
        config_entry_id=neil.entry_id, identifiers={(DOMAIN, "n-tag")}, name="n-tag"
    )
    er.async_get(hass).async_get_or_create(
        "device_tracker", DOMAIN, "n-tag_tracker", config_entry=neil, device_id=tag.id
    )
    return neil, kelly


def tracker_owner(hass: HomeAssistant, device_id: str) -> str | None:
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "device_tracker", DOMAIN, f"{device_id}_tracker"
    )
    entry = registry.async_get(entity_id) if entity_id else None
    return entry.config_entry_id if entry else None


def tag_owner(hass: HomeAssistant) -> str | None:
    return tracker_owner(hass, "n-tag")


# What a tag gets: no lock or network sensor.
TAG_ENTITIES = {
    "n-tag_tracker",
    "n-tag_battery",
    "n-tag_last_update",
    "n-tag_last_result",
    "n-tag_connected",
    "n-tag_auto_location",
    "stf_ring_start_n-tag",
    "stf_ring_stop_n-tag",
    "stf_update_location_n-tag",
}


def tag_entities(hass: HomeAssistant) -> set[str]:
    return {
        entry.unique_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == DOMAIN and "n-tag" in entry.unique_id
    }


async def start_in_order(hass: HomeAssistant, *entries: MockConfigEntry) -> None:
    for entry in entries:
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


async def stop_all(hass: HomeAssistant, *entries: MockConfigEntry) -> None:
    for entry in entries:
        await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


def reauth_flows(hass: HomeAssistant) -> list[dict[str, Any]]:
    return [
        flow
        for flow in hass.config_entries.flow.async_progress()
        if flow["context"].get("source") == config_entries.SOURCE_REAUTH
    ]


def assert_no_duplicate_unique_id_errors(caplog: pytest.LogCaptureFixture) -> None:
    assert "does not generate unique IDs" not in caplog.text


async def refresh(hass: HomeAssistant, *entries: MockConfigEntry) -> None:
    for entry in entries:
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()


async def delete_tag_from(
    hass: HomeAssistant, entry: MockConfigEntry, device_id: str = "n-tag"
) -> None:
    """What the README says to do: delete the device from its old entry."""
    from custom_components.smartthings_find import async_remove_config_entry_device

    devices = dr.async_get(hass)
    tag = devices.async_get_device_by_identifier((DOMAIN, device_id), entry.entry_id)
    assert tag is not None
    assert await async_remove_config_entry_device(hass, entry, tag)
    devices.async_remove_device(tag.id)
    await hass.async_block_till_done()


@pytest.fixture
async def integration(hass: HomeAssistant) -> None:
    """Set the integration up first, so entries only start when asked."""
    from homeassistant.setup import async_setup_component

    assert await async_setup_component(hass, DOMAIN, {})


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize("old_first", [True, False], ids=["old_first", "new_first"])
async def test_moved_device_stays_with_its_old_entry_until_deleted_there(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    old_first: bool,
) -> None:
    neil, kelly = moved_tag(accounts, hass, hass_storage)
    await start_in_order(hass, *((neil, kelly) if old_first else (kelly, neil)))
    await refresh(hass, neil, kelly, neil)
    assert tag_owner(hass) == neil.entry_id
    assert reauth_flows(hass) == []
    assert_no_duplicate_unique_id_errors(caplog)
    # Once deleted from Neil's entry, Kelly's next update adds it: no reload.
    await delete_tag_from(hass, neil)
    await refresh(hass, kelly)
    assert tag_owner(hass) == kelly.entry_id
    # Later starts, in either order, leave it with Kelly.
    for order in ((neil, kelly), (kelly, neil)):
        await stop_all(hass, neil, kelly)
        await start_in_order(hass, *order)
        await refresh(hass, neil, kelly)
        assert tag_owner(hass) == kelly.entry_id
    assert reauth_flows(hass) == []
    assert_no_duplicate_unique_id_errors(caplog)


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize("old_first", [True, False], ids=["old_first", "new_first"])
async def test_device_moves_while_both_entries_run(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    caplog: pytest.LogCaptureFixture,
    old_first: bool,
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    neil.add_to_hass(hass)
    kelly.add_to_hass(hass)
    await start_in_order(hass, neil, kelly)
    assert tag_owner(hass) == neil.entry_id
    # Neil gives the tag to Kelly; whichever entry updates first.
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    await refresh(hass, *((neil, kelly) if old_first else (kelly, neil)))
    await refresh(hass, neil, kelly)
    assert tag_owner(hass) == neil.entry_id
    assert "n-tag" not in kelly.runtime_data.device_ids()
    assert reauth_flows(hass) == []
    assert_no_duplicate_unique_id_errors(caplog)
    await delete_tag_from(hass, neil)
    await refresh(hass, kelly)
    assert tag_owner(hass) == kelly.entry_id
    assert tag_entities(hass) == TAG_ENTITIES
    assert_no_duplicate_unique_id_errors(caplog)


@pytest.mark.usefixtures("integration")
async def test_moved_device_that_leaves_samsung_before_deletion_does_not_stick_the_new_entry(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    """Kelly's entry does not track the tag while Neil's has its entities."""
    neil, kelly = moved_tag(accounts, hass, hass_storage)
    await start_in_order(hass, neil, kelly)
    await refresh(hass, kelly, neil)
    assert tag_owner(hass) == neil.entry_id
    # The tag leaves both accounts before it is deleted from Neil's entry.
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY")]
    await refresh(hass, kelly, neil, kelly, neil)
    # Neil's entry has the device page, so it asks; Kelly's has nothing to show.
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]
    for flow in reauth_flows(hass):
        hass.config_entries.flow.async_abort(flow["flow_id"])
    await delete_tag_from(hass, neil)
    await refresh(hass, kelly, neil, kelly, neil)
    assert reauth_flows(hass) == []
    # Kelly's entry never tracked it, so a restart does not bring it back.
    await stop_all(hass, neil, kelly)
    await start_in_order(hass, kelly, neil)
    await refresh(hass, kelly, neil, kelly, neil)
    assert tag_owner(hass) is None
    assert "n-tag" not in kelly.runtime_data.device_ids()
    assert reauth_flows(hass) == []


@pytest.mark.usefixtures("integration")
async def test_moved_device_reaches_an_entry_with_no_other_device_by_polling(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    hass_storage: dict[str, Any],
    freezer: Any,
) -> None:
    """Kelly's entry has no entities while Neil's holds her only device."""
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    neil, kelly = moved_tag(accounts, hass, hass_storage)
    accounts.accounts["kelly"] = [device("n-tag", "U-KELLY")]
    await start_in_order(hass, neil, kelly)
    assert tag_owner(hass) == neil.entry_id
    await delete_tag_from(hass, neil)
    # No refresh asked for: Kelly's entry polls on its own.
    freezer.tick(kelly.runtime_data.update_interval)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert tag_owner(hass) == kelly.entry_id


async def test_new_device_of_a_failed_update_gets_its_entities_at_the_next(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    accounts.accounts["neil"].append(device("n-new", "U-NEIL"))
    accounts.rejected.add("n-new")
    await refresh(hass, neil)
    assert not neil.runtime_data.last_update_success
    accounts.rejected.clear()
    await refresh(hass, neil)
    registry = er.async_get(hass)
    assert registry.async_get_entity_id("device_tracker", DOMAIN, "n-new_tracker")


@pytest.mark.usefixtures("integration")
async def test_new_device_that_reaches_another_entry_before_it_is_announced(
    hass: HomeAssistant, accounts: FakeSamsung, caplog: pytest.LogCaptureFixture
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    neil.add_to_hass(hass)
    kelly.add_to_hass(hass)
    await start_in_order(hass, neil, kelly)
    # Neil's update finds a new tag but fails before announcing it.
    accounts.accounts["neil"].append(device("n-new", "U-NEIL"))
    accounts.rejected.add("n-new")
    await refresh(hass, neil)
    assert not neil.runtime_data.last_update_success
    accounts.rejected.clear()
    # The tag moves to Kelly's account, whose entry adds it first.
    accounts.accounts["neil"].pop()
    accounts.accounts["kelly"].append(device("n-new", "U-KELLY"))
    await refresh(hass, kelly, neil, neil)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("device_tracker", DOMAIN, "n-new_tracker")
    assert entity_id is not None
    assert registry.async_get(entity_id).config_entry_id == kelly.entry_id
    assert "n-new" not in neil.runtime_data.device_ids()
    assert reauth_flows(hass) == []
    assert_no_duplicate_unique_id_errors(caplog)


@pytest.mark.usefixtures("integration")
async def test_device_deleted_while_an_update_waits_for_a_snapshot(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    neil, kelly = moved_tag(accounts, hass, hass_storage)
    await start_in_order(hass, neil, kelly)
    from custom_components.smartthings_find import async_remove_config_entry_device

    accounts.held["n-phone"] = asyncio.Event()
    calls = len(accounts.calls)
    update = hass.async_create_task(neil.runtime_data.async_refresh())
    while ("get_snapshot", "n-phone") not in accounts.calls[calls:]:
        await asyncio.sleep(0)
    # As delete_tag_from, without waiting for the update that is held.
    devices = dr.async_get(hass)
    tag = devices.async_get_device_by_identifier((DOMAIN, "n-tag"), neil.entry_id)
    assert await async_remove_config_entry_device(hass, neil, tag)
    accounts.held.pop("n-phone").set()
    await update
    assert neil.runtime_data.last_update_success


@pytest.mark.usefixtures("integration")
@pytest.mark.parametrize("old_first", [True, False], ids=["old_first", "new_first"])
async def test_stored_device_whose_entities_another_entry_has_is_not_restored(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    old_first: bool,
) -> None:
    """Neil's entry stored the tag, but Kelly's has its entities."""
    neil, kelly = moved_tag(accounts, hass, hass_storage)
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("device_tracker", DOMAIN, "n-tag_tracker")
    registry.async_remove(entity_id)
    registry.async_get_or_create("device_tracker", DOMAIN, "n-tag_tracker", config_entry=kelly)
    await start_in_order(hass, *((neil, kelly) if old_first else (kelly, neil)))
    await refresh(hass, neil, kelly, neil)
    assert tag_owner(hass) == kelly.entry_id
    assert "n-tag" not in neil.runtime_data.device_ids()
    assert reauth_flows(hass) == []
    assert_no_duplicate_unique_id_errors(caplog)


@pytest.mark.usefixtures("integration")
async def test_device_gone_from_a_snapshot_waits_for_a_list_asked_for_later(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    neil.add_to_hass(hass)
    kelly.add_to_hass(hass)
    await start_in_order(hass, neil, kelly)
    # Neil's update still lists the tag, then waits for the phone's snapshot.
    accounts.held["n-phone"] = asyncio.Event()
    calls = len(accounts.calls)
    update = hass.async_create_task(neil.runtime_data.async_refresh())
    while ("get_snapshot", "n-phone") not in accounts.calls[calls:]:
        await asyncio.sleep(0)
    # Kelly's entry updates, and only then does the tag move to her account.
    await kelly.runtime_data.async_refresh()
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    accounts.not_found.add("n-tag")
    accounts.held.pop("n-phone").set()
    await update
    assert ("get_snapshot", "n-tag") in accounts.calls[calls:]
    assert reauth_flows(hass) == []  # Kelly's list predates the move
    accounts.not_found.clear()
    await refresh(hass, kelly, neil)
    assert reauth_flows(hass) == []  # Kelly's entry gets it


@pytest.mark.usefixtures("integration")
async def test_another_entrys_request_held_behind_its_lock_counts_from_when_sent(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    neil.add_to_hass(hass)
    kelly.add_to_hass(hass)
    await start_in_order(hass, neil, kelly)
    # Neil's update waits behind another request of his entry.
    lock = neil.runtime_data._lock
    await lock.acquire()
    calls = len(accounts.calls)
    update = hass.async_create_task(neil.runtime_data.async_refresh())
    await asyncio.sleep(0)
    # Meanwhile Kelly's entry updates, and only then does the tag move.
    await kelly.runtime_data.async_refresh()
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    lock.release()
    await update
    assert ("get_device_list", "neil") in accounts.calls[calls:]
    assert reauth_flows(hass) == []  # Kelly's list predates the move
    await refresh(hass, kelly, neil)
    assert reauth_flows(hass) == []  # Kelly's entry gets it


async def test_samsung_account_entry_renews_only_for_a_device_no_entry_gets(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    await add_account_entry(hass, samsung_account, "U-NEIL")
    await add_account_entry(hass, samsung_account, "U-KELLY")
    await hass.async_block_till_done()
    entries = {e.unique_id: e for e in hass.config_entries.async_entries(DOMAIN)}
    neil, kelly = entries["U-NEIL"], entries["U-KELLY"]
    # The tag moves to Kelly's account.
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    await refresh(hass, neil, kelly, neil)
    assert "signing in a new session" not in caplog.text
    # It leaves Kelly's account too. Neil's entry waits for Kelly's next
    # update, then renews its session.
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY")]
    await refresh(hass, kelly, neil)
    assert "signing in a new session" not in caplog.text
    await refresh(hass, kelly, neil)
    assert "signing in a new session" in caplog.text


# A tag can be keyed by its STF ID in one entry and by its SmartThings ID
# (st-...) in another, when only the SmartThings API returns it there.


async def account_entries(
    hass: HomeAssistant, samsung_account: dict[str, Any]
) -> tuple[MockConfigEntry, MockConfigEntry]:
    await add_account_entry(hass, samsung_account, "U-NEIL")
    await add_account_entry(hass, samsung_account, "U-KELLY")
    await hass.async_block_till_done()
    entries = {e.unique_id: e for e in hass.config_entries.async_entries(DOMAIN)}
    return entries["U-NEIL"], entries["U-KELLY"]


@pytest.mark.parametrize("old_first", [True, False], ids=["old_first", "new_first"])
@pytest.mark.parametrize("on_stf", [True, False], ids=["stf_and_api", "api_only"])
async def test_linked_tag_moves_while_both_entries_run(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    old_first: bool,
    on_stf: bool,
) -> None:
    """A tag STF returns with its SmartThings ID moves to Kelly's account.

    Kelly's account returns it from STF and the SmartThings API, or (when
    STF leaves its tags out) from the API only, by its SmartThings ID. From
    STF, Kelly's entry leaves it to Neil's. From the API only, her entry
    shows it as her account lists it, like a tag shared with her, and Neil's
    entry counts the tag as missing once Kelly's updated.
    """
    accounts.accounts["neil"] = [
        device("n-phone", "U-NEIL", "PHONE"),
        device("n-tag", "U-NEIL", st_id="st-n"),
    ]
    accounts.st_tags["U-NEIL"] = ["st-n"]
    neil, kelly = await account_entries(hass, samsung_account)
    assert tracker_owner(hass, "n-tag") == neil.entry_id
    assert "st-n" not in neil.runtime_data.device_ids()
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.st_tags["U-NEIL"] = []
    if on_stf:
        accounts.accounts["kelly"].append(device("n-tag", "U-KELLY", st_id="st-n"))
    accounts.st_tags["U-KELLY"] = ["st-n"]
    await refresh(hass, *((neil, kelly) if old_first else (kelly, neil)))
    await refresh(hass, neil, kelly, neil)
    assert tracker_owner(hass, "n-tag") == neil.entry_id
    assert "n-tag" not in kelly.runtime_data.device_ids()
    assert (tracker_owner(hass, "st-n") == kelly.entry_id) is not on_stf
    assert ("signing in a new session" in caplog.text) is not on_stf
    assert_no_duplicate_unique_id_errors(caplog)
    await delete_tag_from(hass, neil)
    await refresh(hass, kelly)
    # One device, keyed as Kelly's account knows it.
    kept, other = ("n-tag", "st-n") if on_stf else ("st-n", "n-tag")
    assert tracker_owner(hass, kept) == kelly.entry_id
    assert other not in kelly.runtime_data.device_ids()
    assert_no_duplicate_unique_id_errors(caplog)


async def test_tag_whose_old_entry_has_no_link_is_matched_by_the_new_accounts_stf(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neil's entry knows the tag without its SmartThings ID (as stored before 2.5.0)."""
    neil, kelly = await account_entries(hass, samsung_account)
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"].append(device("n-tag", "U-KELLY", st_id="st-n"))
    accounts.st_tags["U-KELLY"] = ["st-n"]
    await refresh(hass, kelly, neil)
    assert {"n-tag", "st-n"}.isdisjoint(kelly.runtime_data.device_ids())
    assert neil.runtime_data.served_elsewhere("n-tag")
    assert_no_duplicate_unique_id_errors(caplog)


async def test_tag_only_the_api_returned_moves_to_an_account_whose_stf_returns_it(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Kelly's entry knows the tag by its SmartThings ID; Neil's STF returns it.

    Different IDs, so each entry shows it as its account lists it.
    """
    accounts.st_tags["U-KELLY"] = ["st-x"]
    neil, kelly = await account_entries(hass, samsung_account)
    assert tracker_owner(hass, "st-x") == kelly.entry_id
    accounts.st_tags["U-KELLY"] = []
    accounts.accounts["neil"].append(device("x-tag", "U-NEIL", st_id="st-x"))
    accounts.st_tags["U-NEIL"] = ["st-x"]
    await refresh(hass, neil, kelly, neil)
    assert tracker_owner(hass, "x-tag") == neil.entry_id
    assert tracker_owner(hass, "st-x") == kelly.entry_id
    assert "st-x" not in neil.runtime_data.device_ids()
    assert_no_duplicate_unique_id_errors(caplog)


async def test_tag_shared_with_another_account_is_shown_there_and_still_missing_here(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Neil shares his tag with Kelly: her entry shows it as her account lists it.

    When Neil's session stops returning it, Neil's entry still signs in a
    new one: Kelly's API listing it says nothing about Neil's session.
    """
    linked_tag_with_neil(accounts)
    accounts.st_tags["U-KELLY"] = ["st-n"]
    neil, kelly = await account_entries(hass, samsung_account)
    assert tracker_owner(hass, "n-tag") == neil.entry_id
    assert tracker_owner(hass, "st-n") == kelly.entry_id
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil, kelly, neil)
    assert not neil.runtime_data.served_elsewhere("n-tag")
    assert "signing in a new session" in caplog.text
    assert_no_duplicate_unique_id_errors(caplog)


async def test_tag_shared_with_an_account_then_moved_to_it_is_listed_there(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Kelly's entry shows Neil's shared tag from the API; then it moves to her account.

    Her STF list then has it, left out as a duplicate of the tag she shows,
    and Neil's entry takes that as the move: no new session.
    """
    linked_tag_with_neil(accounts)
    accounts.st_tags["U-KELLY"] = ["st-n"]
    neil, kelly = await account_entries(hass, samsung_account)
    assert tracker_owner(hass, "st-n") == kelly.entry_id
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.st_tags["U-NEIL"] = []
    accounts.accounts["kelly"].append(device("n-tag", "U-KELLY", st_id="st-n"))
    await refresh(hass, neil, kelly, neil)
    assert "n-tag" not in kelly.runtime_data.device_ids()
    assert neil.runtime_data.served_elsewhere("n-tag")
    assert "signing in a new session" not in caplog.text
    assert_no_duplicate_unique_id_errors(caplog)


@pytest.mark.parametrize("pause", ["saving", "adding_entities"])
async def test_tag_shared_with_both_accounts_is_added_by_one_entry(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    pause: str,
) -> None:
    """Both entries start together, as at startup, and both APIs list a new shared tag.

    Neil's entry pauses after its first update decided to add the tag,
    while it saves or before its platforms add the entities; Kelly's entry
    decides meanwhile, when the registry does not have them yet.
    """
    from custom_components.smartthings_find.store import SessionStore

    neil, kelly = await account_entries(hass, samsung_account)
    await stop_all(hass, neil, kelly)
    for user_id in ("U-NEIL", "U-KELLY"):
        accounts.st_tags[user_id] = ["st-o"]
        accounts.held[f"st:{user_id}"] = asyncio.Event()
    paused, resume = asyncio.Event(), asyncio.Event()
    save = SessionStore.async_save
    forward = hass.config_entries.async_forward_entry_setups

    async def pausing_save(self: Any, **kwargs: Any) -> None:
        if pause == "saving" and neil.entry_id in self._store.key and not resume.is_set():
            paused.set()
            await resume.wait()
        await save(self, **kwargs)

    async def pausing_forward(entry: Any, platforms: Any) -> None:
        if pause == "adding_entities" and entry is neil:
            paused.set()
            await resume.wait()
        await forward(entry, platforms)

    with (
        patch.object(SessionStore, "async_save", pausing_save),
        patch.object(hass.config_entries, "async_forward_entry_setups", pausing_forward),
    ):
        setups = {
            entry: hass.async_create_task(hass.config_entries.async_setup(entry.entry_id))
            for entry in (neil, kelly)
        }
        accounts.held.pop("st:U-NEIL").set()
        await paused.wait()
        accounts.held.pop("st:U-KELLY").set()
        await setups[kelly]
        resume.set()
        await setups[neil]
        await hass.async_block_till_done()
    owners = [e for e in (neil, kelly) if "st-o" in e.runtime_data.device_ids()]
    assert owners == [neil]
    assert tracker_owner(hass, "st-o") == neil.entry_id
    assert_no_duplicate_unique_id_errors(caplog)


def linked_tag_with_neil(accounts: FakeSamsung) -> None:
    accounts.accounts["neil"] = [
        device("n-phone", "U-NEIL", "PHONE"),
        device("n-tag", "U-NEIL", st_id="st-n"),
    ]
    accounts.st_tags["U-NEIL"] = ["st-n"]


def move_linked_tag_to_kellys_api(accounts: FakeSamsung) -> None:
    """Kelly's account gets the tag from the SmartThings API only."""
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.st_tags["U-NEIL"] = []
    accounts.st_tags["U-KELLY"] = ["st-n"]


@pytest.mark.parametrize("old_first", [True, False], ids=["old_first", "new_first"])
async def test_moved_tag_still_in_the_old_accounts_tag_list_does_not_renew(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    old_first: bool,
) -> None:
    """Neil's entry fetched its tag list before the move and keeps it a while."""
    linked_tag_with_neil(accounts)
    neil, kelly = await account_entries(hass, samsung_account)
    accounts.st_cached.add("U-NEIL")
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"].append(device("n-tag", "U-KELLY", st_id="st-n"))
    accounts.st_tags["U-KELLY"] = ["st-n"]
    await refresh(hass, *((neil, kelly) if old_first else (kelly, neil)))
    await refresh(hass, neil, kelly, neil)
    assert neil.runtime_data.is_served("n-tag")  # from the old tag list
    assert "signing in a new session" not in caplog.text


async def test_renewal_is_not_repeated_sooner_when_another_entry_reloads(
    hass: HomeAssistant,
    accounts: FakeSamsung,
    samsung_account: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Kelly's entry reloads between two of Neil's updates while his phone is gone."""
    neil, kelly = await account_entries(hass, samsung_account)
    accounts.accounts["neil"] = [device("n-tag", "U-NEIL")]
    await refresh(hass, neil, kelly, neil)
    assert caplog.text.count("signing in a new session") == 1
    accounts.held["kelly"] = asyncio.Event()
    calls = len(accounts.calls)
    reload = hass.async_create_task(hass.config_entries.async_reload(kelly.entry_id))
    while ("get_device_list", "kelly") not in accounts.calls[calls:]:
        await asyncio.sleep(0)
    # Not refresh(): waiting for every task would wait for Kelly's reload.
    await neil.runtime_data.async_refresh()
    accounts.held.pop("kelly").set()
    await reload
    await refresh(hass, neil)
    assert caplog.text.count("signing in a new session") == 1


async def test_another_entrys_answer_asked_before_a_move_does_not_count(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    await setup(hass, neil)
    await setup(hass, kelly)
    # Kelly's entry asks for its device list; the answer is slow.
    accounts.held["kelly"] = asyncio.Event()
    slow = hass.async_create_task(kelly.runtime_data.async_refresh())
    await asyncio.sleep(0)
    # Meanwhile the tag moves to Kelly's account, and Neil's entry updates
    # (not waiting for every task: Kelly's refresh is still waiting).
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY"), device("n-tag", "U-KELLY")]
    await neil.runtime_data.async_refresh()
    assert reauth_flows(hass) == []
    # Kelly's old answer, without the tag, arrives now.
    accounts.held["kelly"].set()
    await slow
    await hass.async_block_till_done()
    del accounts.held["kelly"]
    await refresh(hass, neil)
    assert reauth_flows(hass) == []  # still waiting for Kelly's next update
    await refresh(hass, kelly, neil)
    assert reauth_flows(hass) == []  # Kelly's entry gets it


async def test_missing_device_with_one_entry_asks_for_a_cookie_at_once(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


async def test_missing_device_asks_for_a_cookie_once_the_other_entry_updated(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    await setup(hass, neil)
    await setup(hass, kelly)
    # The tag disappears from Neil's account, and Kelly's does not get it.
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert reauth_flows(hass) == []  # Kelly's entry may still get it
    await refresh(hass, kelly, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


@pytest.mark.parametrize("interval", [120, 3600], ids=["fast", "slow"])
async def test_missing_device_waits_for_an_entry_that_cannot_start_only_so_long(
    hass: HomeAssistant, accounts: FakeSamsung, freezer: Any, interval: int
) -> None:
    """Whatever its update interval: it has no coordinator to wait for."""
    from custom_components.smartthings_find.const import MOVED_DEVICE_WAIT

    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    broken = MockConfigEntry(
        domain=DOMAIN,
        title="SmartThings Find",
        unique_id="U-OTHER",
        data={"auth_method": "cookie", "cookie": "JSESSIONID=unreachable"},
        options={"update_interval": interval},
    )
    await setup(hass, broken)
    assert broken.state is ConfigEntryState.SETUP_RETRY
    assert not hasattr(broken, "runtime_data")
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert reauth_flows(hass) == []
    freezer.tick(MOVED_DEVICE_WAIT - 60)
    await refresh(hass, neil)
    assert reauth_flows(hass) == []
    freezer.tick(120)
    await refresh(hass, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


async def test_missing_device_does_not_wait_for_a_disabled_entry(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    cookie_entry(
        KELLY, "U-KELLY", disabled_by=config_entries.ConfigEntryDisabler.USER
    ).add_to_hass(hass)
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


async def test_missing_device_does_not_wait_for_an_entry_that_needs_a_new_sign_in(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    from custom_components.smartthings_find.const import AUTH_FAILURES_BEFORE_REAUTH

    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    await setup(hass, neil)
    await setup(hass, kelly)
    # Samsung stops accepting Kelly's cookie while her entry runs.
    accounts.rejected.add("kelly")
    for _ in range(AUTH_FAILURES_BEFORE_REAUTH):
        await refresh(hass, kelly)
    assert kelly.state is ConfigEntryState.LOADED
    assert kelly.runtime_data.reauth_required
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert neil.entry_id in [flow["context"]["entry_id"] for flow in reauth_flows(hass)]


async def test_missing_device_does_not_wait_for_an_entry_that_failed_to_start(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    await setup(hass, neil)
    # A second entry for Neil's account, from before identification: refused.
    duplicate = cookie_entry(NEIL, DOMAIN)
    duplicate.add_to_hass(hass)
    store_devices(hass_storage, duplicate, {"n-tag": "U-NEIL"})
    await hass.config_entries.async_setup(duplicate.entry_id)
    await hass.async_block_till_done()
    assert duplicate.state is ConfigEntryState.SETUP_ERROR
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


async def test_missing_device_waits_two_update_intervals_of_a_slow_entry(
    hass: HomeAssistant, accounts: FakeSamsung, freezer: Any
) -> None:
    from custom_components.smartthings_find.const import MOVED_DEVICE_WAIT

    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = MockConfigEntry(
        domain=DOMAIN,
        title="SmartThings Find",
        unique_id="U-KELLY",
        data={"auth_method": "cookie", "cookie": KELLY},
        options={"update_interval": MOVED_DEVICE_WAIT},
    )
    await setup(hass, neil)
    await setup(hass, kelly)
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE")]
    await refresh(hass, neil)
    freezer.tick(MOVED_DEVICE_WAIT + 60)
    await refresh(hass, neil)
    assert reauth_flows(hass) == []
    freezer.tick(MOVED_DEVICE_WAIT)
    await refresh(hass, neil)
    assert [flow["context"]["entry_id"] for flow in reauth_flows(hass)] == [neil.entry_id]


@pytest.mark.usefixtures("integration")
async def test_device_served_again_gets_its_entities_without_a_reload(
    hass: HomeAssistant, accounts: FakeSamsung, hass_storage: dict[str, Any]
) -> None:
    neil, kelly = moved_tag(accounts, hass, hass_storage)
    await start_in_order(hass, neil, kelly)
    await delete_tag_from(hass, neil)
    await refresh(hass, kelly)
    assert tag_owner(hass) == kelly.entry_id
    # The tag goes back to Neil's account; Kelly's entry lets go of it.
    accounts.accounts["kelly"] = [device("k-tag", "U-KELLY")]
    accounts.accounts["neil"] = [device("n-phone", "U-NEIL", "PHONE"), device("n-tag", "U-NEIL")]
    await refresh(hass, neil, kelly)
    assert tag_owner(hass) == kelly.entry_id
    await delete_tag_from(hass, kelly)
    await refresh(hass, neil)
    assert tag_owner(hass) == neil.entry_id


async def test_removing_one_account_leaves_the_other_running(
    hass: HomeAssistant, accounts: FakeSamsung
) -> None:
    neil = cookie_entry(NEIL, "U-NEIL")
    kelly = cookie_entry(KELLY, "U-KELLY")
    await setup(hass, neil)
    await setup(hass, kelly)
    await hass.config_entries.async_remove(kelly.entry_id)
    await hass.async_block_till_done()
    assert neil.state is ConfigEntryState.LOADED
    await hass.config_entries.async_reload(neil.entry_id)
    await hass.async_block_till_done()
    assert neil.state is ConfigEntryState.LOADED
