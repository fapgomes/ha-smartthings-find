"""Tests for telling which Samsung account a device list belongs to."""

from __future__ import annotations

from typing import Any

import pytest

import api
import identity


def devices(*user_ids: Any) -> list[api.StfDevice]:
    """Parse raw ``deviceList`` entries with the given ``usrId`` values."""
    parsed = []
    for index, user_id in enumerate(user_ids):
        raw: dict[str, Any] = {"dvceID": f"d{index}", "deviceTypeCode": "TAG"}
        if user_id is not ...:
            raw["usrId"] = user_id
        device = api._parse_device(raw)
        assert device is not None
        parsed.append(device)
    return parsed


def test_account_id_of_a_single_account() -> None:
    assert identity.account_id(devices("u1", "u1")) == "u1"


def test_account_id_strips_whitespace() -> None:
    assert identity.account_id(devices(" u1", "u1 ")) == "u1"


def test_account_id_accepts_a_numeric_usr_id() -> None:
    assert identity.account_id(devices(12345)) == "12345"


@pytest.mark.parametrize("value", [True, False, {}, [], None, 1.5, "", "  "])
def test_account_id_ignores_values_that_are_not_ids(value: Any) -> None:
    assert identity.account_id(devices(value)) is None


def test_parse_device_drops_usr_id_values_that_are_not_ids() -> None:
    (device,) = devices(True)
    assert device.user_id is None


def test_account_id_is_unknown_when_one_device_has_no_usr_id() -> None:
    assert identity.account_id(devices("u1", ...)) is None


def test_account_id_is_unknown_for_two_accounts() -> None:
    assert identity.account_id(devices("u1", "u2")) is None


def test_account_id_is_unknown_without_devices() -> None:
    assert identity.account_id([]) is None


def test_shared_user_id_can_skip_missing_ids() -> None:
    assert identity.shared_user_id(["u1", None, ""], skip_unknown=True) == "u1"
    assert identity.shared_user_id([None, None], skip_unknown=True) is None
    assert identity.shared_user_id(["u1", "u2", None], skip_unknown=True) is None
    assert identity.shared_user_id(["u1", None]) is None


def test_account_id_never_returns_the_legacy_unique_id() -> None:
    assert identity.account_id(devices("smartthings_find")) is None


@pytest.mark.parametrize(
    ("unique_id", "legacy"),
    [(None, True), ("smartthings_find", True), ("u1", False)],
)
def test_is_legacy_unique_id(unique_id: str | None, legacy: bool) -> None:
    assert identity.is_legacy_unique_id(unique_id) is legacy


@pytest.mark.parametrize(
    ("current", "others", "new", "verdict"),
    [
        (None, set(), "u1", "ok"),  # first entry, or an old one with no record
        ("u1", set(), "u1", "ok"),  # same account signs in again
        ("u1", {"u2"}, "u1", "ok"),
        ("u1", set(), "u2", "wrong_account"),
        (None, {"u2"}, "u2", "already_configured"),
        ("u1", {"u2"}, "u2", "already_configured"),  # taken wins over wrong
    ],
)
def test_replacement_verdict(
    current: str | None, others: set[str], new: str, verdict: str
) -> None:
    assert identity.replacement_verdict(current, others, new) == verdict
