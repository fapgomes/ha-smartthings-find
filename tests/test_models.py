"""Round trip of the persisted device state."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import api
import models
import smartthings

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


# ----------------------------------------------------------------------
# Linking STF tags with the SmartThings API



def tag_state(device_id: str, st_id: str | None, *, served: bool = True) -> models.DeviceState:
    device = api.StfDevice(device_id, "Keys", "TAG", "", "u1", {}, st_device_id=st_id)
    return models.DeviceState(device=device, served=served)


def stf_tag(device_id: str, st_id: str | None) -> api.StfDevice:
    return api.StfDevice(device_id, "Keys", "TAG", "", "u1", {}, st_device_id=st_id)


def st_tag(device_id: str) -> smartthings.StTag:
    return smartthings.StTag(device_id, "Keys", "EI-T5600", False)


def test_drop_duplicate_stf_keeps_the_tag_it_already_has() -> None:
    states = {"200": tag_state("200", "st-1")}
    devices = [stf_tag("200", "st-1"), stf_tag("300", None)]
    assert models.drop_duplicate_stf(devices, states) == devices


def test_drop_duplicate_stf_skips_a_tag_known_by_its_smartthings_id() -> None:
    states = {"st-1": tag_state("st-1", "st-1")}
    devices = [stf_tag("200", "st-1"), stf_tag("300", "st-2")]
    assert models.drop_duplicate_stf(devices, states) == [devices[1]]


def test_assign_smartthings_takes_tags_stf_stopped_serving() -> None:
    states = {"200": tag_state("200", "st-1", served=False)}
    served, new = models.assign_smartthings(states, {"st-1": st_tag("st-1")}, set())
    assert served == {"200": "st-1"}
    assert new == []


def test_assign_smartthings_leaves_stf_served_tags() -> None:
    states = {"200": tag_state("200", "st-1", served=True)}
    served, new = models.assign_smartthings(states, {"st-1": st_tag("st-1")}, set())
    assert served == {}
    assert new == []


def test_assign_smartthings_new_tags_and_disabled() -> None:
    states = {
        "200": tag_state("200", "st-1", served=False),
        "st-5": tag_state("st-5", "st-5", served=False),
    }
    tags = {tag: st_tag(tag) for tag in ("st-1", "st-5", "st-9")}
    served, new = models.assign_smartthings(states, tags, {"200"})
    assert served == {"st-5": "st-5"}
    assert new == [tags["st-9"]]


def test_assign_smartthings_without_st_id_uses_none() -> None:
    states = {"200": tag_state("200", None, served=False)}
    served, new = models.assign_smartthings(states, {"st-1": st_tag("st-1")}, set())
    assert served == {}
    assert new == [st_tag("st-1")]


def test_device_from_tag_and_report_from_geo() -> None:
    device = models.device_from_tag(st_tag("st-1"), "u1")
    assert (device.device_id, device.name, device.type_code, device.model) == (
        "st-1",
        "Keys",
        "TAG",
        "EI-T5600",
    )
    assert device.user_id == "u1"
    assert device.st_device_id == "st-1"
    assert device.raw == {"deviceTypeCode": "TAG"}
    assert device.is_tag


def test_device_state_defaults_to_stf_source() -> None:
    assert tag_state("200", None).source == models.SOURCE_STF
    assert models.SOURCE_SMARTTHINGS == "smartthings"


def test_drop_duplicate_stf_keeps_a_known_stf_tag_over_its_api_twin() -> None:
    # Upgrade gap: the STF tag "X" had no recorded link when the API-only
    # twin "S" was created; STF returning it again must keep "X".
    states = {"X": tag_state("X", None, served=False), "S": tag_state("S", "S")}
    devices = [stf_tag("X", "S")]
    assert models.drop_duplicate_stf(devices, states) == devices


def test_assign_smartthings_leaves_the_twin_of_a_linked_tag() -> None:
    states = {"X": tag_state("X", "S", served=True), "S": tag_state("S", "S", served=False)}
    served, new = models.assign_smartthings(states, {"S": st_tag("S")}, set())
    assert served == {}
    assert new == []
    assert models.smartthings_twins(states) == {"S"}


def test_twin_restored_from_the_registry_is_recognised() -> None:
    restored = models.DeviceState(device=models.device_from_store("S", {}), served=False)
    states = {"X": tag_state("X", "S", served=False), "S": restored}
    served, _new = models.assign_smartthings(states, {"S": st_tag("S")}, set())
    assert served == {"X": "S"}
    assert models.smartthings_twins(states) == {"S"}


def test_merged_device_keeps_the_link() -> None:
    old = stf_tag("X", "S")
    new = stf_tag("X", None)
    assert models.merged_device(old, new).st_device_id == "S"
    assert models.merged_device(old, stf_tag("X", "T")).st_device_id == "T"


def test_apply_geo_takes_position_and_battery_with_their_time() -> None:
    state = tag_state("st-1", "st-1")
    location = api.StfLocation(41.5, -8.4, 10.0, T1, "SMARTTHINGS", "last")
    models.apply_geo(state, smartthings.StGeo("st-1", "200", location, 55, {"x": 1}, T1))
    assert state.location == location
    assert (state.battery, state.battery_at) == (55, T1)
    assert state.raw["st_geolocation"] == {"x": 1}


def test_apply_geo_never_goes_back_in_time() -> None:
    state = tag_state("st-1", "st-1")
    newer = api.StfLocation(41.6, -8.5, 10.0, T2, "LOCATION", "basic")
    state.location, state.battery, state.battery_at = newer, 100, T2
    older = api.StfLocation(41.5, -8.4, 10.0, T1, "SMARTTHINGS", "last")
    models.apply_geo(state, smartthings.StGeo("st-1", "200", older, 15, {}, T1))
    assert state.location == newer
    assert (state.battery, state.battery_at) == (100, T2)


def test_apply_geo_without_battery_time_keeps_the_battery() -> None:
    state = tag_state("st-1", "st-1")
    models.apply_geo(state, smartthings.StGeo("st-1", "200", None, None, {}, None))
    assert (state.battery, state.battery_at, state.location) == (None, None, None)


def st_served(device_id: str, st_id: str | None) -> models.DeviceState:
    state = tag_state(device_id, st_id, served=True)
    state.source = models.SOURCE_SMARTTHINGS
    return state


def test_lost_stf_tags_are_linked_tags_served_by_smartthings() -> None:
    states = {
        "X": st_served("X", "S1"),  # STF used to serve it: candidate
        "S2": st_served("S2", "S2"),  # only the API ever knew it
        "Y": tag_state("Y", "S3", served=True),  # STF still serves it
        "Z": tag_state("Z", "S4", served=False),  # served by nobody
    }
    assert models.lost_stf_tags(states, {}, 3) == ["X"]


def test_lost_stf_tags_stop_after_the_limit() -> None:
    states = {"X": st_served("X", "S1"), "W": st_served("W", "S5")}
    assert models.lost_stf_tags(states, {"X": 3, "W": 2}, 3) == ["W"]


def test_lost_stf_tags_leave_twins_out() -> None:
    states = {"X": st_served("X", "S"), "S": st_served("S", "S")}
    states["S"].device.st_device_id = "S"
    assert models.lost_stf_tags(states, {}, 3) == ["X"]
