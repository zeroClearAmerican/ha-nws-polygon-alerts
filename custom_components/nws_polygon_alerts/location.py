"""Reading a position from a zone, person or device_tracker entity."""

from __future__ import annotations

import math

from homeassistant.const import (
    ATTR_LATITUDE,
    ATTR_LONGITUDE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.util.location import distance


def entity_position(hass: HomeAssistant, entity_id: str) -> tuple[float, float] | None:
    """(lat, lon) from the entity's attributes, or None if it has no usable fix.

    Router-based device trackers only report home/not_home and never have
    coordinates, so they always return None.
    """
    state = hass.states.get(entity_id)
    if state is None or state.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
        return None
    try:
        lat = float(state.attributes[ATTR_LATITUDE])
        lon = float(state.attributes[ATTR_LONGITUDE])
    except (KeyError, TypeError, ValueError):
        return None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None
    return lat, lon


def zone_containing(
    hass: HomeAssistant, lat: float, lon: float, zone_ids: list[str]
) -> str | None:
    """The first of `zone_ids` whose circle contains (lat, lon), or None.

    Uses the point being checked for alerts (which may be a last known
    position), not the tracker's own state, so both always agree.
    """
    for zone_id in zone_ids:
        state = hass.states.get(zone_id)
        if state is None:
            continue
        try:
            zlat = float(state.attributes[ATTR_LATITUDE])
            zlon = float(state.attributes[ATTR_LONGITUDE])
            radius = float(state.attributes["radius"])
        except (KeyError, TypeError, ValueError):
            continue
        if (d := distance(lat, lon, zlat, zlon)) is not None and d <= radius:
            return zone_id
    return None
