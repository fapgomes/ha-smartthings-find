"""Battery and last-update sensors for SmartThings Find."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import PERCENTAGE, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import REQUEST_PENDING
from .coordinator import StfConfigEntry, StfCoordinator
from .entity import StfEntity, async_setup_device_entities


async def async_setup_entry(
    hass: HomeAssistant,
    entry: StfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_setup_device_entities(
        hass,
        entry,
        async_add_entities,
        _device_sensors,
    )


def _device_sensors(coordinator: StfCoordinator, device_id: str) -> list[SensorEntity]:
    sensors: list[SensorEntity] = [
        StfBatterySensor(coordinator, device_id),
        StfLastUpdateSensor(coordinator, device_id),
        StfLastResultSensor(coordinator, device_id),
    ]
    # Tags report no network; they relay through nearby Galaxy devices.
    # Not coordinator.data: devices are announced before it is updated.
    device = coordinator.device(device_id)
    if device is None or not device.is_tag:
        sensors.append(StfNetworkSensor(coordinator, device_id))
    return sensors


class StfBatterySensor(StfEntity, SensorEntity):
    """Battery level; SmartThings Find often reports coarse steps."""

    _attr_device_class = SensorDeviceClass.BATTERY
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: StfCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_battery"

    @property
    def native_value(self) -> int | None:
        state = self.state_data
        return state.battery if state else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.state_data
        if not state or not state.battery_at:
            return {}
        return {"battery_time": state.battery_at.isoformat()}


class StfLastUpdateSensor(StfEntity, SensorEntity):
    """When the device last reported its position to Samsung."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_translation_key = "last_update"

    def __init__(self, coordinator: StfCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_last_update"

    @property
    def native_value(self) -> datetime | None:
        state = self.state_data
        return state.location.reported_at if state and state.location else None

    @property
    def icon(self) -> str | None:
        state = self.state_data
        if state and state.request == REQUEST_PENDING:
            return "mdi:progress-clock"
        return "mdi:clock-outline"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.state_data
        return {"location_request": state.request} if state and state.request else {}


class StfNetworkSensor(StfEntity, SensorEntity):
    """Network the device used for its last position (``wifi``...).

    Offline finding positions are relayed by a nearby Galaxy device, so they
    carry no network; the sensor says so instead of ``unknown``.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "network"

    def __init__(self, coordinator: StfCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_network"

    @property
    def native_value(self) -> str | None:
        state = self.state_data
        return state.location.network if state and state.location else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.state_data
        if not state or not state.location or not state.location.wifi_bssid:
            return {}
        return {"wifi_bssid": state.location.wifi_bssid}


class StfLastResultSensor(StfEntity, SensorEntity):
    """Outcome of the device's most recent operation."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_options = ["success", "pending", "failed"]
    _attr_translation_key = "last_result"

    def __init__(self, coordinator: StfCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._attr_unique_id = f"{device_id}_last_result"

    @property
    def native_value(self) -> str | None:
        state = self.state_data
        return state.last_operation.outcome if state and state.last_operation else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self.state_data
        if not state or not state.last_operation:
            return {}
        op = state.last_operation
        return {
            "operation": op.operation,
            "status_code": op.status_code,
            "result_code": op.result_code,
            "created": op.created.isoformat(),
        }
