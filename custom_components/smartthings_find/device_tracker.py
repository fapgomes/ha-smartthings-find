"""Device trackers for SmartThings Find."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BASE_URL, StfLocation
from .coordinator import StfConfigEntry, StfCoordinator, tracker_unique_id
from .entity import StfEntity, async_setup_device_entities

_ICON_BASE = f"{str(BASE_URL).rstrip('/')}/img/device_icon"

_TYPE_ICONS = {
    "PHONE": "phone",
    "PHONE DEVICE": "phone",
    "TAB": "tablet",
    "TAB DEVICE": "tablet",
    "PC": "laptop",
    "PC DEVICE": "laptop",
    "SPEN": "spen_pro",
    "VR": "vr",
    "AR": "ar",
}
_SUBTYPE_ICONS = {
    "BUDS": {
        "CANAL": "buds_pair",
        "CANAL2": "attic_pair",
        "CANAL3": "buds3_pair",
        "CANAL4": "buds4_pair",
        "OPEN": "bean_pair",
        "TWS_3RD_PARTY": "tws_pair",
    },
    "WATCH": {"WATCH": "watch", "FIT": "band", "RING": "ring"},
    "WEARABLE": {"WATCH": "watch", "FIT": "band", "RING": "ring"},
}
_SUBTYPE_DEFAULTS = {"BUDS": "buds_pair", "WATCH": "watch", "WEARABLE": "watch"}


def device_icon_url(raw: dict[str, Any]) -> str | None:
    """The picture the SmartThings Find website shows for a device."""
    type_code = str(raw.get("deviceTypeCode") or "").upper()
    if type_code == "TAG":
        icon = (raw.get("icons") or {}).get("coloredIcon")
        if isinstance(icon, str) and icon.startswith("http"):
            return icon
        if isinstance(icon, str) and icon.startswith("/"):
            return f"{str(BASE_URL).rstrip('/')}{icon}"
        return None
    if type_code in _SUBTYPE_ICONS:
        sub_type = str(raw.get("subType") or "").upper()
        name = _SUBTYPE_ICONS[type_code].get(sub_type, _SUBTYPE_DEFAULTS[type_code])
        return f"{_ICON_BASE}/{name}.svg"
    if type_code in _TYPE_ICONS:
        return f"{_ICON_BASE}/{_TYPE_ICONS[type_code]}.svg"
    return None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_setup_device_entities(
        hass,
        entry,
        async_add_entities,
        lambda coordinator, device_id: [StfTracker(coordinator, device_id)],
    )


class StfTracker(StfEntity, TrackerEntity):
    """Position of a device as last reported to SmartThings Find."""

    _attr_name = None
    _attr_source_type = SourceType.GPS

    def __init__(self, coordinator: StfCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = tracker_unique_id(device_id)

    @property
    def force_update(self) -> bool:
        """Only write the state when the position changes.

        TrackerEntity forces every write, so each poll would give an unchanged
        (possibly hours old) position a new ``last_updated``. ``person`` takes
        the most recently updated GPS tracker, so that stale position would
        keep overriding the companion app's current one.
        """
        return False

    @property
    def available(self) -> bool:
        """Stay available through failed updates while the device is served.

        A failed update (a DNS error, for instance) would make the tracker
        ``unavailable``; when it recovers, the unchanged position would be
        written again with a new timestamp and show up in the history as a
        new point. Failed updates still refresh the state, so
        ``max_location_age`` applies while they last. Once Samsung refuses
        the session for good, the position is no longer reported.
        """
        return (
            self.coordinator.is_served(self._device_id)
            and not self.coordinator.reauth_required
        )

    @property
    def _position(self) -> StfLocation | None:
        """The last position, unless older than the configured maximum age."""
        state = self.state_data
        if not state or not state.location:
            return None
        max_age = self.coordinator.max_location_age
        if (
            max_age is not None
            and datetime.now(timezone.utc) - state.location.reported_at > max_age
        ):
            return None
        return state.location

    @property
    def entity_picture(self) -> str | None:
        state = self.state_data
        return device_icon_url(state.device.raw) if state else None

    @property
    def latitude(self) -> float | None:
        location = self._position
        return location.latitude if location else None

    @property
    def longitude(self) -> float | None:
        location = self._position
        return location.longitude if location else None

    @property
    def location_accuracy(self) -> float:
        location = self._position
        if location and location.accuracy is not None:
            return location.accuracy
        return 0

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.state_data
        if not state or not state.location:
            return {}
        return {
            "location_time": state.location.reported_at.isoformat(),
            "location_source": state.location.operation,
            "location_type": state.location.location_type,
        }
