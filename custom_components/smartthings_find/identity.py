"""Which Samsung account a device list belongs to.

Every device in ``deviceList`` carries its owner's ``usrId``, with either
sign-in method, so it identifies the account an entry is signed in to. Like
``api.py``, this module has no Home Assistant imports so it can be tested on
its own.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import Any, Literal

try:
    from .api import StfDevice
    from .const import DOMAIN
except ImportError:  # tests import the module on its own
    from api import StfDevice  # type: ignore[no-redef]
    from const import DOMAIN  # type: ignore[no-redef]

Verdict = Literal["ok", "already_configured", "wrong_account"]


def account_id(devices: Iterable[StfDevice]) -> str | None:
    """The ``usrId`` every device shares, or None when that is not certain.

    None for an empty list, a device without ``usrId``, or two different
    ones.
    """
    return shared_user_id(device.user_id for device in devices)


def shared_user_id(
    user_ids: Iterable[Any], *, skip_unknown: bool = False
) -> str | None:
    """The one user id in ``user_ids``, or None when there is not exactly one.

    With ``skip_unknown``, missing ids are left out instead of making the
    answer None: stored devices restored from the device registry have none.
    ``DOMAIN`` is never an account: entries set up before more than one
    account was possible use it as their unique ID.
    """
    ids = {user_id.strip() if isinstance(user_id, str) else "" for user_id in user_ids}
    if skip_unknown:
        ids.discard("")
    if len(ids) != 1:
        return None
    (only,) = ids
    return only if only and only != DOMAIN else None


def is_legacy_unique_id(unique_id: str | None) -> bool:
    """Whether an entry predates per-account unique IDs."""
    return unique_id is None or unique_id == DOMAIN


def replacement_verdict(
    current: str | None, others: Collection[str], new: str
) -> Verdict:
    """May an entry be signed in to account ``new``?

    ``current`` is the account the entry belongs to (None for a new entry, or
    an old one that never recorded its account); ``others`` are the accounts
    of the other entries.
    """
    if new in others:
        return "already_configured"
    if current is not None and current != new:
        return "wrong_account"
    return "ok"
