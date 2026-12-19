"""Per-device state and its persistence format (no Home Assistant imports)."""

from __future__ import annotations

import math
from dataclasses import MISSING, asdict, dataclass, field, fields
from collections.abc import Collection, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

try:
    from .api import (
        StfDevice,
        StfLocation,
        StfLockStatus,
        StfOperationStatus,
    )
except ImportError:  # imported as a top-level module by the tests
    from api import (  # type: ignore[no-redef]
        StfDevice,
        StfLocation,
        StfLockStatus,
        StfOperationStatus,
    )

if TYPE_CHECKING:
    from .smartthings import StGeo, StTag

# Where a device's data comes from in the current poll (memory only).
SOURCE_STF = "stf"
SOURCE_SMARTTHINGS = "smartthings"


@dataclass(slots=True)
class DeviceState:
    """Everything the entities show for one device."""

    device: StfDevice
    served: bool = True
    battery: int | None = None
    battery_at: datetime | None = None
    location: StfLocation | None = None
    connection: StfOperationStatus | None = None
    last_operation: StfOperationStatus | None = None
    lock: StfLockStatus | None = None
    request: str | None = None
    # Automatic location requests: None follows the default for the device type.
    auto_location: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    source: str = SOURCE_STF


def _smartthings_id(device_id: str, state: DeviceState) -> str:
    """The SmartThings ID a state is known by (its own key for API-only tags)."""
    return state.device.st_device_id or device_id


def smartthings_twins(states: Mapping[str, DeviceState]) -> set[str]:
    """IDs of devices that duplicate a tag already linked under its STF ID.

    Such a device (keyed by a SmartThings ID that an STF-keyed device now
    carries as its link) appears when an API-only tag was created before
    STF returned the tag with its link, for instance right after an
    upgrade. The STF-keyed device wins; the twin is left alone.
    """
    linked = {
        state.device.st_device_id
        for device_id, state in states.items()
        if state.device.st_device_id and state.device.st_device_id != device_id
    }
    return {device_id for device_id in states if device_id in linked}


def lost_stf_tags(
    states: Mapping[str, DeviceState], attempts: Mapping[str, int], limit: int
) -> list[str]:
    """Tags STF used to serve that only the SmartThings API serves now.

    A degraded STF session drops tags while still answering, and a new
    session brings them back with all their actions; on accounts where
    Samsung moved the tags out of STF for good, it never does. So a new
    session is worth trying for these tags, but only ``limit`` times each
    (``attempts`` counts the sessions already signed in for each one).
    """
    twins = smartthings_twins(states)
    return [
        device_id
        for device_id, state in states.items()
        if state.served
        and state.source == SOURCE_SMARTTHINGS
        and state.device.st_device_id
        and state.device.st_device_id != device_id
        and device_id not in twins
        and attempts.get(device_id, 0) < limit
    ]


def merged_device(old: StfDevice, new: StfDevice) -> StfDevice:
    """``new`` from STF, keeping the known SmartThings link if it lacks one."""
    if new.st_device_id is None and old.st_device_id is not None:
        new.st_device_id = old.st_device_id
    return new


def drop_duplicate_stf(
    devices: list[StfDevice], states: Mapping[str, DeviceState]
) -> list[StfDevice]:
    """Leave out STF tags already known under another ID.

    A tag first seen through the SmartThings API is keyed by its SmartThings
    ID; when STF starts returning it (with that ID as ``deviceUuid``), the
    existing device keeps it instead of a second one appearing. A device
    already known under its STF ID is always kept (see
    :func:`smartthings_twins`).
    """
    known = {
        _smartthings_id(device_id, state): device_id
        for device_id, state in states.items()
    }
    return [
        device
        for device in devices
        if not device.st_device_id
        or device.device_id in states
        or known.get(device.st_device_id, device.device_id) == device.device_id
    ]


def assign_smartthings(
    states: Mapping[str, DeviceState],
    tags: Mapping[str, StTag],
    disabled: Collection[str],
) -> tuple[dict[str, str], list[StTag]]:
    """Which devices the SmartThings API serves, and which of its tags are new.

    Returns ``(served, new)``: ``served`` maps the ID of every device STF did
    not serve in this poll, whose SmartThings ID the API lists and that is
    not disabled, to that SmartThings ID; ``new`` lists the API's tags no
    device is known by.
    """
    served: dict[str, str] = {}
    known: set[str] = set(states)
    twins = smartthings_twins(states)
    for device_id, state in states.items():
        st_id = _smartthings_id(device_id, state)
        known.add(st_id)
        if (
            not state.served
            and st_id in tags
            and device_id not in disabled
            and device_id not in twins
        ):
            served[device_id] = st_id
    new = [tag for st_id, tag in tags.items() if st_id not in known]
    return served, new


def device_from_tag(tag: StTag, user_id: str) -> StfDevice:
    """A device for a tag only the SmartThings API returns."""
    return StfDevice(
        device_id=tag.device_id,
        name=tag.name,
        type_code="TAG",
        model=tag.model,
        user_id=user_id,
        raw={"deviceTypeCode": "TAG"},
        st_device_id=tag.device_id,
    )


def apply_geo(state: DeviceState, geo: StGeo) -> None:
    """Take a SmartThings answer's position and battery when they are newer.

    The battery keeps the time of the position it came with, which can be
    days old, rather than the time of the request.
    """
    state.raw["st_geolocation"] = geo.raw
    location = geo.location
    if location is not None and (
        state.location is None or location.reported_at > state.location.reported_at
    ):
        state.location = location
    if (
        geo.battery is not None
        and geo.reported_at is not None
        and (state.battery_at is None or geo.reported_at > state.battery_at)
    ):
        state.battery = geo.battery
        state.battery_at = geo.reported_at


def device_from_store(device_id: str, data: dict[str, Any]) -> StfDevice:
    return StfDevice(
        device_id=device_id,
        name=str(data.get("name") or device_id),
        type_code=str(data.get("type_code") or ""),
        model=str(data.get("model") or ""),
        user_id=data.get("user_id"),
        raw={},
        st_device_id=(
            data["st_device_id"] if isinstance(data.get("st_device_id"), str) else None
        ),
    )


# Last known values survive restarts: Samsung's snapshot does not always
# repeat them (a watch's answer to a location request, for instance).
_SAVED_FIELDS: dict[str, type] = {
    "location": StfLocation,
    "connection": StfOperationStatus,
    "last_operation": StfOperationStatus,
    "lock": StfLockStatus,
}


def _to_json(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _to_json(item) for key, item in value.items()}
    return value


def _dataclass_from_json(cls: type, data: Any) -> Any:
    if not isinstance(data, dict):
        return None
    values = {}
    for item in fields(cls):
        value = data.get(item.name)
        if value is None:
            if item.default is MISSING:
                return None  # a required field is missing: discard
            continue
        if isinstance(value, str) and "datetime" in str(item.type):
            try:
                value = datetime.fromisoformat(value)
            except ValueError:
                return None
        values[item.name] = value
    try:
        return cls(**values)
    except TypeError:
        return None


def state_to_store(state: DeviceState) -> dict[str, Any]:
    device = state.device
    data: dict[str, Any] = {
        "name": device.name,
        "type_code": device.type_code,
        "model": device.model,
        "user_id": device.user_id,
        "st_device_id": device.st_device_id,
        "battery": state.battery,
        "battery_at": _to_json(state.battery_at),
        "auto_location": state.auto_location,
    }
    for name in _SAVED_FIELDS:
        value = getattr(state, name)
        data[name] = _to_json(asdict(value)) if value is not None else None
    return data


def state_from_store(device_id: str, data: dict[str, Any]) -> DeviceState:
    state = DeviceState(device=device_from_store(device_id, data), served=False)
    battery = data.get("battery")
    state.battery = battery if isinstance(battery, int) else None
    if isinstance(data.get("battery_at"), str):
        try:
            state.battery_at = datetime.fromisoformat(data["battery_at"])
        except ValueError:
            state.battery = None
    auto_location = data.get("auto_location")
    state.auto_location = auto_location if isinstance(auto_location, bool) else None
    for name, cls in _SAVED_FIELDS.items():
        setattr(state, name, _dataclass_from_json(cls, data.get(name)))
    return state


# ----------------------------------------------------------------------
# Backoff of automatic location requests

_EARTH_RADIUS_M = 6_371_000


def distance_m(a: StfLocation, b: StfLocation) -> float:
    """Great-circle distance between two positions, in metres."""
    lat1, lat2 = math.radians(a.latitude), math.radians(b.latitude)
    dlat = lat2 - lat1
    dlon = math.radians(b.longitude - a.longitude)
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 2 * _EARTH_RADIUS_M * math.asin(math.sqrt(h))


def has_moved(
    before: StfLocation | None, after: StfLocation | None, threshold_m: float
) -> bool:
    """Whether ``after`` is a newer position clearly away from ``before``.

    Positions closer than either fix's accuracy are treated as the same
    place, so a coarse network fix does not count as movement.
    """
    if after is None:
        return False
    if before is None:
        return True
    if after.reported_at <= before.reported_at:
        return False
    limit = max(threshold_m, before.accuracy or 0, after.accuracy or 0)
    return distance_m(before, after) > limit


def next_active_interval(
    current: timedelta, fast: timedelta, slow: timedelta | None, moved: bool
) -> timedelta:
    """The time until the next automatic request to a device.

    It doubles while the device stays put, up to ``slow``, and goes back to
    ``fast`` when it moves. Without a ``slow`` above ``fast`` it stays fixed.
    """
    if slow is None or slow <= fast or moved:
        return fast
    return min(current * 2, slow)


def backoff_step(
    anchor: StfLocation | None,
    after: StfLocation | None,
    current: timedelta,
    fast: timedelta,
    slow: timedelta | None,
    threshold_m: float,
) -> tuple[StfLocation | None, timedelta]:
    """One backoff decision: the new anchor and the next interval.

    The anchor is the position where the device was last seen to arrive. It
    only moves when the device moves, so slow drift and positions picked up
    by the regular polling between requests still add up to movement.
    """
    moved = has_moved(anchor, after, threshold_m)
    return (after if moved else anchor), next_active_interval(current, fast, slow, moved)
