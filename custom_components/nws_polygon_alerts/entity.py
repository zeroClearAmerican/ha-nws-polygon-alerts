"""Base entity."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alerts import Alert
from .const import DOMAIN
from .coordinator import NWSAlertsCoordinator


class NWSAlertsEntity(CoordinatorEntity[NWSAlertsCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: NWSAlertsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="National Weather Service",
            model="Alert monitor",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.weather.gov/",
        )


def alerts_attr(alerts: Iterable[Alert]) -> dict[str, Any]:
    """Short per-alert summaries for state attributes."""
    return {
        "alerts": [
            {
                "event": a.event,
                "headline": a.headline,
                "severity": a.severity,
                "expires": a.end_time.isoformat() if a.end_time else None,
                "id": a.id,
            }
            for a in alerts
        ]
    }
