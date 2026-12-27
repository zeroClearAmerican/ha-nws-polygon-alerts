"""Binary sensors: per-warning-type, any-alert, API problem, location problem."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_TORNADO,
    CONF_TSTORM,
    DOMAIN,
    FAILURE_THRESHOLD,
    SEVERE_TSTORM_WARNING,
    TORNADO_WARNING,
)
from .coordinator import NWSAlertsCoordinator, NWSConfigEntry
from .entity import NWSAlertsEntity, alerts_attr

# (translation/unique key, NWS event name, option that enables it)
WARNING_SENSORS = (
    ("tornado_warning", TORNADO_WARNING, CONF_TORNADO),
    ("severe_thunderstorm_warning", SEVERE_TSTORM_WARNING, CONF_TSTORM),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NWSConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    registry = er.async_get(hass)

    def remove_stale(key: str) -> None:
        # Don't leave behind a sensor that can never turn on.
        if entity_id := registry.async_get_entity_id(
            "binary_sensor", DOMAIN, f"{entry.entry_id}_{key}"
        ):
            registry.async_remove(entity_id)

    for key, event, option in WARNING_SENSORS:
        if coordinator.options[option]:
            entities.append(WarningBinarySensor(coordinator, key, event))
        else:
            remove_stale(key)

    entities.append(AnyAlertBinarySensor(coordinator))
    entities.append(ProblemBinarySensor(coordinator))
    if coordinator.location_entity:
        entities.append(LocationProblemBinarySensor(coordinator))
    else:
        remove_stale(LocationProblemBinarySensor.KEY)
    async_add_entities(entities)


class WarningBinarySensor(NWSAlertsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.SAFETY

    def __init__(self, coordinator: NWSAlertsCoordinator, key: str, event: str) -> None:
        super().__init__(coordinator, key)
        self._event = event

    def _matching(self) -> list[Any]:
        return [a for a in self.coordinator.data.alerts.values() if a.event == self._event]

    @property
    def is_on(self) -> bool:
        return bool(self._matching())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        matching = self._matching()
        attrs: dict[str, Any] = {}
        if matching:
            latest = max(matching, key=lambda a: a.sent.timestamp() if a.sent else 0)
            attrs.update(
                headline=latest.headline,
                description=latest.description,
                instruction=latest.instruction,
                expires=latest.end_time.isoformat() if latest.end_time else None,
                sender=latest.sender,
            )
        return attrs | alerts_attr(matching)


class AnyAlertBinarySensor(NWSAlertsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.SAFETY

    def __init__(self, coordinator: NWSAlertsCoordinator) -> None:
        super().__init__(coordinator, "any_alert")

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data.alerts)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return alerts_attr(self.coordinator.data.alerts.values())


class ProblemBinarySensor(NWSAlertsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NWSAlertsCoordinator) -> None:
        super().__init__(coordinator, "api_problem")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data.problem

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # No last-success time here: it changes every poll and would record a
        # row each time. sensor.<name>_last_successful_check has it.
        d = self.coordinator.data
        return {
            "consecutive_failures": d.consecutive_failures,
            "failure_threshold": FAILURE_THRESHOLD,
            "last_error": d.last_error,
        }


class LocationProblemBinarySensor(NWSAlertsEntity, BinarySensorEntity):
    """On while the followed entity has no position and the last known one is used."""

    KEY = "location_unavailable"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: NWSAlertsCoordinator) -> None:
        super().__init__(coordinator, self.KEY)

    @property
    def is_on(self) -> bool:
        return not self.coordinator.data.location_available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        c = self.coordinator
        return {
            "location_entity": c.location_entity,
            "latitude": c.lat,
            "longitude": c.lon,
            "quiet_zone": c.data.quiet_zone,
        }
