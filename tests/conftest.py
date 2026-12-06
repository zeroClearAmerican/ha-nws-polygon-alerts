"""Shared fixtures for the Home Assistant tests.

test_alerts.py is plain unittest and doesn't use any of this.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
)

from custom_components.nws_polygon_alerts.const import (
    CONF_LOCATION,
    CONF_LOCATION_ENTITY,
    DEFAULT_OPTIONS,
    DOMAIN,
)

ALERTS_URL = "https://api.weather.gov/alerts/active"
TYPES_URL = "https://api.weather.gov/alerts/types"

# Broken Arrow, OK, plus a square polygon around it. GeoJSON is [lon, lat].
HOME_LAT, HOME_LON = 36.033152, -95.765713
POLY = {
    "type": "Polygon",
    "coordinates": [
        [[-96.0, 35.8], [-95.5, 35.8], [-95.5, 36.2], [-96.0, 36.2], [-96.0, 35.8]]
    ],
}
# Inside FAR_POLY, outside POLY.
FAR_LAT, FAR_LON = 30.5, -79.5
FAR_POLY = {
    "type": "Polygon",
    "coordinates": [[[-80, 30], [-79, 30], [-79, 31], [-80, 30]]],
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let HA load custom_components/nws_polygon_alerts."""
    yield


def make_feature(
    id_: str,
    event: str = "Tornado Warning",
    geometry: dict[str, Any] | None = POLY,
    refs: tuple[str, ...] = (),
    minutes: int = 30,
    **props: Any,
) -> dict[str, Any]:
    """A GeoJSON alert feature shaped like api.weather.gov's, ending `minutes` from now."""
    now = dt_util.utcnow()
    end = (now + timedelta(minutes=minutes)).isoformat()
    return {
        "id": f"https://api.weather.gov/alerts/{id_}",
        "type": "Feature",
        "geometry": geometry,
        "properties": {
            "id": id_,
            "event": event,
            "status": "Actual",
            "messageType": "Alert",
            "headline": f"{event} {id_}",
            "description": "desc",
            "instruction": "TAKE COVER NOW",
            "severity": "Extreme",
            "areaDesc": "Tulsa, OK",
            "senderName": "NWS Tulsa OK",
            "sent": now.isoformat(),
            "effective": now.isoformat(),
            "expires": end,
            "ends": end,
            "references": [{"identifier": r} for r in refs],
            **props,
        },
    }


def set_alerts(
    aioclient_mock: AiohttpClientMocker,
    features: list[dict[str, Any]] | None = None,
    *,
    status: int = 200,
) -> None:
    """Replace what the fake api.weather.gov returns for /alerts/active."""
    aioclient_mock.clear_requests()
    aioclient_mock.get(
        ALERTS_URL,
        status=status,
        json={"type": "FeatureCollection", "features": features or []},
    )
    aioclient_mock.get(
        TYPES_URL, json={"eventTypes": ["Tornado Warning", "Flood Warning"]}
    )


@pytest.fixture
def nws(aioclient_mock: AiohttpClientMocker) -> AiohttpClientMocker:
    """Fake API with no active alerts. Call set_alerts() to change it."""
    set_alerts(aioclient_mock)
    return aioclient_mock


def make_entry(entity_id: str | None = None, **options: Any) -> MockConfigEntry:
    """A fixed-point entry at HOME, or one following `entity_id`."""
    if entity_id:
        unique_id = f"entity:{entity_id}"
        data: dict[str, Any] = {CONF_LOCATION_ENTITY: entity_id}
    else:
        unique_id = f"{HOME_LAT:.4f},{HOME_LON:.4f}"
        data = {CONF_LOCATION: {CONF_LATITUDE: HOME_LAT, CONF_LONGITUDE: HOME_LON}}
    return MockConfigEntry(
        domain=DOMAIN,
        title="Home",
        unique_id=unique_id,
        data=data,
        options={**DEFAULT_OPTIONS, **options},
    )


def set_tracker(
    hass: HomeAssistant,
    lat: float | None,
    lon: float | None,
    entity_id: str = "device_tracker.phone",
    state: str = "not_home",
) -> None:
    """Put a GPS tracker at (lat, lon). None for both means no coordinates."""
    attrs: dict[str, Any] = {"friendly_name": "Pat's phone", "source_type": "gps"}
    if lat is not None:
        attrs |= {"latitude": lat, "longitude": lon, "gps_accuracy": 10}
    hass.states.async_set(entity_id, state, attrs)


async def setup_entry(
    hass: HomeAssistant, entity_id: str | None = None, **options: Any
) -> MockConfigEntry:
    entry = make_entry(entity_id, **options)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Run one poll right now."""
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
