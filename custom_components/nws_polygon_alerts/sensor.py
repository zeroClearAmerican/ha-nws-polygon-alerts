"""Sensors: monitored alert count, per-category area alerts, last successful check."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .alerts import CATEGORIES, Alert, by_category
from .coordinator import NWSAlertsCoordinator, NWSConfigEntry
from .entity import NWSAlertsEntity, alerts_attr

# Translation/unique key for each category's sensor.
CATEGORY_KEYS = {
    "warning": "warnings",
    "watch": "watches",
    "advisory": "advisories",
    "statement": "statements",
    "other": "other_alerts",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NWSConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        [
            AlertCountSensor(coordinator),
            LastCheckSensor(coordinator),
            *(AreaAlertsSensor(coordinator, c) for c in CATEGORIES),
        ]
    )


class AlertCountSensor(NWSAlertsEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: NWSAlertsCoordinator) -> None:
        super().__init__(coordinator, "active_alerts")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.data.alerts)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        alerts = self.coordinator.data.alerts.values()
        return {
            "events": sorted({a.event for a in alerts}),
            "monitored_events": sorted(self.coordinator.monitored_events),
        }


class LastCheckSensor(NWSAlertsEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NWSAlertsCoordinator) -> None:
        super().__init__(coordinator, "last_check")

    @property
    def native_value(self) -> datetime | None:
        return self.coordinator.data.last_success


class AreaAlertsSensor(NWSAlertsEntity, SensorEntity):
    """How many active alerts of one category cover the location, of any type.

    Independent of the monitored types and notification settings; it's for
    seeing everything that affects the location.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator: NWSAlertsCoordinator, category: str) -> None:
        super().__init__(coordinator, CATEGORY_KEYS[category])
        self._category = category

    def _alerts(self) -> list[Alert]:
        return by_category(self.coordinator.data.area_alerts.values())[self._category]

    @property
    def native_value(self) -> int:
        return len(self._alerts())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        alerts = sorted(
            self._alerts(), key=lambda a: a.sent.timestamp() if a.sent else 0, reverse=True
        )
        return {"events": sorted({a.event for a in alerts})} | alerts_attr(alerts)
