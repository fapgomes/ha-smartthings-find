"""Round trip of the persisted device state."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import api
import models

T1 = datetime(2026, 9, 29, 22, 14, 42, tzinfo=timezone.utc)
T2 = datetime(2026, 9, 29, 22, 29, 11, tzinfo=timezone.utc)


def test_state_round_trip() -> None:
    device = api.StfDevice("738", "Watch", "WEARABLE", "SM-L310", "u1", {"x": 1})
    state = models.DeviceState(device=device, battery=45, battery_at=T1)
    state.location = api.StfLocation(
        41.5, -8.4, 11.7, T1, "LOCATION", "basic", "wifi", "aa:bb"
    )
    state.connection = api.StfOperationStatus(
        "CHECK_CONNECTION", "2800", "1200", T1, T1, True
    )
    state.last_operation = api.StfOperationStatus("LOCATION", "2800", "1200", T1, T1)
    state.lock = api.StfLockStatus(locked=True, remote_locked=False, checked_at=T2)
    state.request = "ok"
    state.auto_location = True

    data = models.state_to_store(state)
    restored = models.state_from_store("738", data)

    assert restored.served is False  # until Samsung returns it again
    assert restored.device.name == "Watch" and restored.device.type_code == "WEARABLE"
    assert restored.battery == 45 and restored.battery_at == T1
    assert restored.location == state.location
    assert restored.connection == state.connection
    assert restored.last_operation == state.last_operation
    assert restored.lock == state.lock
    assert restored.request is None
    assert restored.auto_location is True


def test_old_store_entries_without_state() -> None:
    # Store written by 2.0.x (device fields only) or damaged values.
    restored = models.state_from_store(
        "1", {"name": "Tag", "type_code": "TAG", "location": {"latitude": 1}}
    )
    assert restored.device.is_tag
    assert restored.battery is None and restored.location is None
    assert restored.auto_location is None  # follows the mode in the options


def loc(lat: float, lon: float, acc: float | None, at: datetime) -> api.StfLocation:
    return api.StfLocation(lat, lon, acc, at, "LOCATION")


def test_distance_m_known_value() -> None:
    # 0.01° of latitude is about 1112 m.
    distance = models.distance_m(loc(41.0, -8.0, 10, T1), loc(41.01, -8.0, 10, T2))
    assert abs(distance - 1112) < 5


def test_has_moved_true_beyond_threshold() -> None:
    assert models.has_moved(loc(41.0, -8.0, 10, T1), loc(41.01, -8.0, 10, T2), 150)


def test_has_moved_false_within_threshold() -> None:
    # About 111 m.
    assert not models.has_moved(loc(41.0, -8.0, 10, T1), loc(41.001, -8.0, 10, T2), 150)


def test_has_moved_ignores_jitter_within_accuracy() -> None:
    assert not models.has_moved(loc(41.0, -8.0, 10, T1), loc(41.01, -8.0, 2000, T2), 150)


def test_has_moved_requires_newer_location() -> None:
    assert not models.has_moved(loc(41.0, -8.0, 10, T2), loc(41.01, -8.0, 10, T1), 150)
    assert not models.has_moved(loc(41.0, -8.0, 10, T1), None, 150)


def test_has_moved_first_location_counts() -> None:
    assert models.has_moved(None, loc(41.0, -8.0, 10, T1), 150)


def test_next_interval_doubles_up_to_max() -> None:
    fast, slow = timedelta(seconds=120), timedelta(seconds=1200)
    assert models.next_active_interval(fast, fast, slow, False) == timedelta(seconds=240)
    assert models.next_active_interval(timedelta(seconds=960), fast, slow, False) == slow
    assert models.next_active_interval(slow, fast, slow, False) == slow


def test_next_interval_resets_on_movement() -> None:
    fast, slow = timedelta(seconds=120), timedelta(seconds=1200)
    assert models.next_active_interval(slow, fast, slow, True) == fast


def test_next_interval_disabled_when_max_not_above_fast() -> None:
    fast = timedelta(seconds=300)
    assert models.next_active_interval(fast, fast, None, False) == fast
    assert models.next_active_interval(fast, fast, timedelta(seconds=120), False) == fast


def test_backoff_step_keeps_anchor_while_put_so_drift_adds_up() -> None:
    fast, slow = timedelta(seconds=120), timedelta(seconds=1200)
    anchor = loc(41.0, -8.0, 10, T1)
    t3 = T2 + timedelta(minutes=10)
    # About 100 m: not movement, the anchor stays.
    anchor, interval = models.backoff_step(
        anchor, loc(41.0009, -8.0, 10, T2), fast, fast, slow, 150
    )
    assert anchor.reported_at == T1 and interval == timedelta(seconds=240)
    # About 200 m from the anchor, though only 100 m from the last position.
    anchor, interval = models.backoff_step(
        anchor, loc(41.0018, -8.0, 10, t3), interval, fast, slow, 150
    )
    assert anchor.reported_at == t3 and interval == fast


def test_backoff_step_without_anchor_starts_fast() -> None:
    fast, slow = timedelta(seconds=120), timedelta(seconds=1200)
    after = loc(41.0, -8.0, 10, T1)
    assert models.backoff_step(None, after, slow, fast, slow, 150) == (after, fast)
    assert models.backoff_step(None, None, fast, fast, slow, 150) == (
        None,
        timedelta(seconds=240),
    )


def test_st_device_id_survives_the_store() -> None:
    device = api.StfDevice("200", "Tag", "TAG", "", "u1", {}, st_device_id="st-1")
    data = models.state_to_store(models.DeviceState(device=device))
    assert data["st_device_id"] == "st-1"
    assert models.state_from_store("200", data).device.st_device_id == "st-1"
    assert models.device_from_store("201", {}).st_device_id is None
