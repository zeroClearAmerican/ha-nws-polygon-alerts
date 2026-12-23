"""Polling coordinator: fetch, match, diff and notify."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import TemplateError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store
from homeassistant.helpers.template import Template
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util, slugify

from .alerts import (
    Alert,
    AlertChanges,
    AlertTracker,
    clear_reason,
    match_alerts,
    point_in_geometry,
)
from .api import NWSApiError, NWSClient
from .const import (
    CONF_CLEAR_MESSAGE,
    CONF_CLEAR_TITLE,
    CONF_CRITICAL_EVENTS,
    CONF_INCLUDE_ZONE_ALERTS,
    CONF_LOCATION,
    CONF_LOCATION_ENTITY,
    CONF_NOTIFY_ON_CLEAR,
    CONF_NOTIFY_ON_UPDATE,
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_SERVICES,
    CONF_OTHER_EVENTS,
    CONF_OTHER_MESSAGE,
    CONF_OTHER_TITLE,
    CONF_PERSISTENT,
    CONF_QUIET_ZONES,
    CONF_QUIET_ZONES_ENABLED,
    CONF_SCAN_INTERVAL,
    CONF_TORNADO,
    CONF_TORNADO_MESSAGE,
    CONF_TORNADO_TITLE,
    CONF_TSTORM,
    CONF_TSTORM_MESSAGE,
    CONF_TSTORM_TITLE,
    CRITICAL_NOTIFY_DATA,
    DEFAULT_OPTIONS,
    DEFAULT_TEMPLATES,
    DOMAIN,
    EVENT_CLEARED_ALERT,
    EVENT_NEW_ALERT,
    EVENT_TEST_ALERT,
    EVENT_UPDATED_ALERT,
    FAILURE_THRESHOLD,
    SEVERE_TSTORM_WARNING,
    TORNADO_WARNING,
)
from .location import entity_position, zone_containing

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
# A followed entity's position is saved this long after it last changed, so
# GPS updates don't turn into a disk write every poll.
POSITION_SAVE_DELAY = 60

type NWSConfigEntry = ConfigEntry[NWSAlertsCoordinator]


@dataclass
class AlertsData:
    alerts: dict[str, Alert] = field(default_factory=dict)
    last_success: datetime | None = None
    last_error: str | None = None
    consecutive_failures: int = 0
    # False while a followed entity has no position and the last known one is used.
    location_available: bool = True
    # Quiet zone the followed entity is in (notifications held back), if any.
    quiet_zone: str | None = None
    # Every active alert covering the location, any type, polygon or zone.
    # Informational only (category sensors): never diffed or notified.
    area_alerts: dict[str, Alert] = field(default_factory=dict)

    @property
    def problem(self) -> bool:
        return self.consecutive_failures >= FAILURE_THRESHOLD

    def has_event(self, event: str) -> bool:
        return any(a.event == event for a in self.alerts.values())


class NWSAlertsCoordinator(DataUpdateCoordinator[AlertsData]):
    config_entry: NWSConfigEntry

    def __init__(self, hass: HomeAssistant, entry: NWSConfigEntry) -> None:
        self.options: dict[str, Any] = {**DEFAULT_OPTIONS, **entry.options}
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {entry.title}",
            update_interval=timedelta(seconds=self.options[CONF_SCAN_INTERVAL]),
        )
        # Either a fixed point, or an entity whose position is read every poll.
        self.location_entity: str | None = entry.data.get(CONF_LOCATION_ENTITY)
        self.lat: float | None = None
        self.lon: float | None = None
        if not self.location_entity:
            loc = entry.data[CONF_LOCATION]
            self.lat = float(loc[CONF_LATITUDE])
            self.lon = float(loc[CONF_LONGITUDE])
        self.location_available = True
        # Position used for the last successful match (for clear reasons).
        self._checked_position: tuple[float, float] | None = None
        # Active alerts whose notification was held back in a quiet zone. They're
        # sent at the first check outside the zone, if still inside the polygon.
        self._suppressed: set[str] = set()
        self.location_name: str = entry.title
        self.client = NWSClient(async_get_clientsession(hass))
        self.tracker = AlertTracker()
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )

    async def async_restore(self) -> None:
        """Reload alerts we already notified about, so a restart/reload doesn't re-alert."""
        stored = await self._store.async_load() or {}
        now = dt_util.utcnow()
        pos = stored.get("position") or {}
        if self.location_entity and pos.get("entity_id") == self.location_entity:
            # Lets a restart proceed even if the tracker hasn't reported yet.
            self.lat, self.lon = float(pos["latitude"]), float(pos["longitude"])
        for raw in stored.get("active", []):
            try:
                alert = Alert.from_dict(raw)
            except (KeyError, TypeError):
                continue
            if not alert.is_expired(now):
                self.tracker.active[alert.id] = alert
        self._suppressed = set(stored.get("suppressed", [])) & set(self.tracker.active)

    def _storage_data(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "active": [
                {**a.as_dict(), "geometry": a.geometry}
                for a in self.tracker.active.values()
            ]
        }
        if suppressed := sorted(self._suppressed & set(self.tracker.active)):
            data["suppressed"] = suppressed
        if self.location_entity and self.lat is not None:
            data["position"] = {
                "entity_id": self.location_entity,
                "latitude": self.lat,
                "longitude": self.lon,
            }
        return data

    async def _async_save(self) -> None:
        await self._store.async_save(self._storage_data())

    def _update_position(self) -> None:
        """Read the followed entity. Without a fix, keep the last known position."""
        if not self.location_entity:
            return
        pos = entity_position(self.hass, self.location_entity)
        if pos is None:
            if self.location_available:
                _LOGGER.warning(
                    "%s: %s has no position, checking the last known one",
                    self.location_name,
                    self.location_entity,
                )
            self.location_available = False
            return
        if not self.location_available:
            _LOGGER.info("%s: %s has a position again", self.location_name, self.location_entity)
        self.location_available = True
        if pos != (self.lat, self.lon):
            self.lat, self.lon = pos
            self._store.async_delay_save(self._storage_data, POSITION_SAVE_DELAY)

    # ------------------------------------------------------------ config

    @property
    def monitored_events(self) -> set[str]:
        events = set(self.options[CONF_OTHER_EVENTS])
        if self.options[CONF_TORNADO]:
            events.add(TORNADO_WARNING)
        else:
            events.discard(TORNADO_WARNING)
        if self.options[CONF_TSTORM]:
            events.add(SEVERE_TSTORM_WARNING)
        else:
            events.discard(SEVERE_TSTORM_WARNING)
        return events

    def _quiet_zone(self, lat: float, lon: float) -> str | None:
        if not (self.location_entity and self.options[CONF_QUIET_ZONES_ENABLED]):
            return None
        return zone_containing(self.hass, lat, lon, self.options[CONF_QUIET_ZONES])

    # ------------------------------------------------------------ polling

    async def _async_update_data(self) -> AlertsData:
        previous = self.data
        now = dt_util.utcnow()
        self._update_position()
        if self.lat is None or self.lon is None:
            # Only possible before the followed entity has ever had a position.
            raise UpdateFailed(f"{self.location_entity} has no position yet")
        lat, lon = self.lat, self.lon
        quiet_zone = self._quiet_zone(lat, lon)
        try:
            features = await self.client.active_alerts(lat, lon)
        except NWSApiError as err:
            if previous is None:
                # First refresh: let HA retry setup later.
                raise UpdateFailed(str(err)) from err
            failures = previous.consecutive_failures + 1
            log = _LOGGER.warning if failures >= FAILURE_THRESHOLD else _LOGGER.debug
            log("%s: alert fetch failed (%d in a row): %s", self.location_name, failures, err)
            # Keep last known alerts, minus any that have since expired.
            current = {
                k: a for k, a in previous.alerts.items() if not a.is_expired(now)
            }
            data = AlertsData(
                alerts=current,
                area_alerts={
                    k: a for k, a in previous.area_alerts.items() if not a.is_expired(now)
                },
                last_success=previous.last_success,
                last_error=str(err),
                consecutive_failures=failures,
                location_available=self.location_available,
                quiet_zone=quiet_zone,
            )
            checked = self._checked_position
        else:
            current = match_alerts(
                features,
                lat,
                lon,
                self.monitored_events,
                self.options[CONF_INCLUDE_ZONE_ALERTS],
                now,
            )
            data = AlertsData(
                alerts=current,
                area_alerts=match_alerts(features, lat, lon, None, True, now),
                last_success=now,
                location_available=self.location_available,
                quiet_zone=quiet_zone,
            )
            checked = (lat, lon)

        moved = self._checked_position is not None and checked != self._checked_position
        changes = self.tracker.update(current)
        suppressed_before = set(self._suppressed)
        if changes.new or changes.updated or changes.cleared:
            reasons = {
                a.id: clear_reason(a, lat, lon, moved, now) for a in changes.cleared
            }
            await self._async_save()
            await self._handle_changes(changes, reasons, quiet_zone)
        if not quiet_zone:
            await self._send_held_back(lat, lon)
        if self._suppressed != suppressed_before:
            await self._async_save()
        self._checked_position = checked
        return data

    # ------------------------------------------------------------ notifications

    async def _handle_changes(
        self, changes: AlertChanges, reasons: dict[str, str], quiet_zone: str | None
    ) -> None:
        """Fire events for every change; notify unless in a quiet zone.

        Events always fire, with `suppressed` saying whether notifications were
        held back and `quiet_zone` saying where.
        """
        quiet = {"suppressed": bool(quiet_zone), "quiet_zone": quiet_zone}

        for alert in changes.new:
            _LOGGER.info("%s: new %s (%s)", self.location_name, alert.event, alert.id)
            title, message = self._render_alert(alert)
            self._fire(EVENT_NEW_ALERT, alert, title, message, **quiet)
            if quiet_zone:
                _LOGGER.info("%s: in %s, holding back notification", self.location_name, quiet_zone)
                self._suppressed.add(alert.id)
            else:
                await self._notify(alert, title, message)

        for alert in changes.updated:
            _LOGGER.info("%s: updated %s (%s)", self.location_name, alert.event, alert.id)
            # A re-issue of a held-back alert is still owed its first notification.
            pending = any(r in self._suppressed for r in alert.references)
            self._suppressed.difference_update(alert.references)
            title, message = self._render_alert(alert)
            self._fire(EVENT_UPDATED_ALERT, alert, title, message, **quiet)
            if quiet_zone:
                if pending:
                    self._suppressed.add(alert.id)
            elif pending or self.options[CONF_NOTIFY_ON_UPDATE]:
                await self._notify(alert, title, message)
            elif self.options[CONF_PERSISTENT]:
                # Refresh the on-screen card text without pinging phones.
                self._persistent(alert, title, message)

        for alert in changes.cleared:
            reason = reasons[alert.id]
            # Never announced, so no all-clear either.
            pending = alert.id in self._suppressed
            self._suppressed.discard(alert.id)
            _LOGGER.info(
                "%s: cleared %s (%s, %s)", self.location_name, alert.event, alert.id, reason
            )
            title = self._render(CONF_CLEAR_TITLE, alert, reason=reason)
            message = self._render(CONF_CLEAR_MESSAGE, alert, reason=reason)
            self._fire(
                EVENT_CLEARED_ALERT,
                alert,
                title,
                message,
                reason=reason,
                suppressed=bool(quiet_zone) or pending,
                quiet_zone=quiet_zone,
            )
            # Another warning of the same type still shares the card and phone tag.
            if not any(a.event == alert.event for a in self.tracker.active.values()):
                tag = self._notification_id(alert)
                persistent_notification.async_dismiss(self.hass, tag)
                await self._clear_phones(tag)
            if self.options[CONF_NOTIFY_ON_CLEAR] and not quiet_zone and not pending:
                await self._send(title, message, critical=False)

    async def _send_held_back(self, lat: float, lon: float) -> None:
        """Out of the quiet zone: send what was held back, if it still applies."""
        for alert_id in sorted(self._suppressed):
            alert = self.tracker.active.get(alert_id)
            if alert is None:
                self._suppressed.discard(alert_id)
                continue
            if alert.geometry and not point_in_geometry(lat, lon, alert.geometry):
                # Left the zone but not into this warning (e.g. during an API
                # outage, before the next successful check clears it).
                continue
            self._suppressed.discard(alert_id)
            _LOGGER.info(
                "%s: left quiet zone, sending held-back %s (%s)",
                self.location_name,
                alert.event,
                alert.id,
            )
            title, message = self._render_alert(alert)
            await self._notify(alert, title, message)

    def _template_keys(self, alert: Alert) -> tuple[str, str]:
        if alert.event == TORNADO_WARNING:
            return CONF_TORNADO_TITLE, CONF_TORNADO_MESSAGE
        if alert.event == SEVERE_TSTORM_WARNING:
            return CONF_TSTORM_TITLE, CONF_TSTORM_MESSAGE
        return CONF_OTHER_TITLE, CONF_OTHER_MESSAGE

    def _render_alert(self, alert: Alert) -> tuple[str, str]:
        title_key, message_key = self._template_keys(alert)
        return self._render(title_key, alert), self._render(message_key, alert)

    def _variables(self, alert: Alert, **extra: Any) -> dict[str, Any]:
        return {
            **alert.as_dict(),
            "location": self.location_name,
            "location_entity": self.location_entity,
            "latitude": self.lat,
            "longitude": self.lon,
            **extra,
        }

    def _render(self, key: str, alert: Alert, **extra: Any) -> str:
        variables = self._variables(alert, **extra)
        for source in (self.options.get(key), DEFAULT_TEMPLATES[key]):
            if not source:
                continue
            try:
                return str(
                    Template(source, self.hass).async_render(variables, parse_result=False)
                ).strip()
            except TemplateError as err:
                _LOGGER.error("Template %s failed, using default: %s", key, err)
        return alert.headline or alert.event

    def _fire(
        self, event_type: str, alert: Alert, title: str, message: str, **extra: Any
    ) -> None:
        self.hass.bus.async_fire(
            event_type,
            {
                "config_entry_id": self.config_entry.entry_id,
                **self._variables(alert, **extra),
                "title": title,
                "message": message,
            },
        )

    def _notification_id(self, alert: Alert) -> str:
        # Keyed on event type so updates replace the existing card.
        slug = alert.event.lower().replace(" ", "_")
        return f"{DOMAIN}_{self.config_entry.entry_id}_{slug}"

    def _persistent(self, alert: Alert, title: str, message: str) -> None:
        persistent_notification.async_create(
            self.hass, message, title, self._notification_id(alert)
        )

    async def _notify(self, alert: Alert, title: str, message: str) -> None:
        if self.options[CONF_PERSISTENT]:
            self._persistent(alert, title, message)
        await self._send(
            title,
            message,
            critical=alert.event in self.options[CONF_CRITICAL_EVENTS],
            tag=self._notification_id(alert),
        )

    def _device_services(self) -> list[str]:
        """Map selected mobile-app devices to their notify.mobile_app_* service."""
        dev_reg = dr.async_get(self.hass)
        services: list[str] = []
        for device_id in self.options[CONF_NOTIFY_DEVICES]:
            device = dev_reg.async_get(device_id)
            if device is None:
                _LOGGER.warning(
                    "%s: notification device %s no longer exists",
                    self.location_name,
                    device_id,
                )
                continue
            # HA removes `config_entries` in 2027.10; versions before
            # `config_entry_id` existed only have the set.
            entry_id = getattr(device, "config_entry_id", None)
            for entry_id in [entry_id] if entry_id else device.config_entries:
                entry = self.hass.config_entries.async_get_entry(entry_id)
                if entry is None or entry.domain != "mobile_app":
                    continue
                # mobile_app names its service after the name the phone registered
                # with, which doesn't change if the device is renamed in HA.
                name = entry.data.get("device_name") or device.name or ""
                services.append(f"mobile_app_{slugify(name)}")
                break
        return services

    def _targets(self) -> list[str]:
        targets: list[str] = []
        for service in [
            *self._device_services(),
            *(s.removeprefix("notify.") for s in self.options[CONF_NOTIFY_SERVICES]),
        ]:
            if service not in targets:
                targets.append(service)
        return targets

    async def _clear_phones(self, tag: str) -> None:
        """Remove the alert from phones; critical alerts otherwise stay until swiped."""
        for service in self._targets():
            if service.startswith("mobile_app_") and self.hass.services.has_service(
                "notify", service
            ):
                try:
                    await self.hass.services.async_call(
                        "notify",
                        service,
                        {"message": "clear_notification", "data": {"tag": tag}},
                    )
                except Exception:  # noqa: BLE001 - one bad target shouldn't block the rest
                    _LOGGER.exception("Failed to clear notification via notify.%s", service)

    async def _send(
        self, title: str, message: str, critical: bool, tag: str | None = None
    ) -> None:
        for service in self._targets():
            if not self.hass.services.has_service("notify", service):
                _LOGGER.warning(
                    "%s: notify.%s doesn't exist, skipping", self.location_name, service
                )
                continue
            payload: dict[str, Any] = {"title": title, "message": message}
            # Only the mobile app understands this payload; other notify
            # platforms may reject unknown data keys.
            if service.startswith("mobile_app_"):
                data = {**CRITICAL_NOTIFY_DATA} if critical else {}
                if tag:
                    # Same tag lets updates replace it and the all-clear remove it.
                    data["tag"] = tag
                if data:
                    payload["data"] = data
            try:
                await self.hass.services.async_call("notify", service, payload)
            except Exception:  # noqa: BLE001 - one bad target shouldn't block the rest
                _LOGGER.exception("Failed to send notification via notify.%s", service)

    async def async_send_test(self) -> None:
        """Send a test notification through every configured channel."""
        title = f"Test alert – {self.location_name}"
        message = (
            f"This is a test of the NWS alert system for {self.location_name}. "
            "No action is needed."
        )
        self.hass.bus.async_fire(
            EVENT_TEST_ALERT,
            {
                "config_entry_id": self.config_entry.entry_id,
                "location": self.location_name,
                "title": title,
                "message": message,
            },
        )
        if self.options[CONF_PERSISTENT]:
            persistent_notification.async_create(
                self.hass, message, title, f"{DOMAIN}_{self.config_entry.entry_id}_test"
            )
        await self._send(title, message, critical=False)
