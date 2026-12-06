"""Config flow, reconfigure and options flow."""

from __future__ import annotations

from homeassistant import config_entries
from homeassistant.const import CONF_LATITUDE, CONF_LONGITUDE, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.nws_polygon_alerts.const import (
    CONF_INCLUDE_ZONE_ALERTS,
    CONF_LOCATION,
    CONF_LOCATION_ENTITY,
    CONF_OTHER_EVENTS,
    CONF_QUIET_ZONES,
    CONF_QUIET_ZONES_ENABLED,
    CONF_SCAN_INTERVAL,
    CONF_TORNADO,
    CONF_TSTORM,
    DOMAIN,
)

from .conftest import HOME_LAT, HOME_LON, set_alerts, set_tracker, setup_entry

USER_INPUT = {
    CONF_NAME: "Home",
    CONF_LOCATION: {CONF_LATITUDE: HOME_LAT, CONF_LONGITUDE: HOME_LON},
    CONF_TORNADO: True,
    CONF_TSTORM: False,
}


ENTITY_INPUT = {
    CONF_LOCATION_ENTITY: "device_tracker.phone",
    CONF_TORNADO: True,
    CONF_TSTORM: True,
}


async def _start(hass: HomeAssistant, step: str = "pin"):
    """Open the add flow and pick `step` from the menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["pin", "entity"]
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_user_flow_creates_entry(hass: HomeAssistant, nws) -> None:
    result = await _start(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "pin"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Home"
    assert result["result"].unique_id == f"{HOME_LAT:.4f},{HOME_LON:.4f}"
    assert result["options"][CONF_TORNADO] is True
    assert result["options"][CONF_TSTORM] is False


async def test_user_flow_invalid_location(hass: HomeAssistant, aioclient_mock) -> None:
    set_alerts(aioclient_mock, status=404)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_location"}


async def test_user_flow_cannot_connect(hass: HomeAssistant, aioclient_mock) -> None:
    set_alerts(aioclient_mock, status=503)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "cannot_connect"}


async def test_duplicate_location_aborts(hass: HomeAssistant, nws) -> None:
    await setup_entry(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_options_monitoring_saves_and_reloads(hass: HomeAssistant, nws) -> None:
    entry = await setup_entry(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "monitoring"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "monitoring"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_TORNADO: True,
            CONF_TSTORM: False,
            CONF_OTHER_EVENTS: ["Flood Warning"],
            CONF_INCLUDE_ZONE_ALERTS: True,
            CONF_SCAN_INTERVAL: 120.0,
        },
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_SCAN_INTERVAL] == 120
    assert entry.options[CONF_OTHER_EVENTS] == ["Flood Warning"]
    # Reloaded with the new options; the tstorm sensor is gone.
    assert entry.runtime_data.options[CONF_TSTORM] is False
    assert hass.states.get("binary_sensor.home_severe_thunderstorm_warning") is None


# ---------------------------------------------------------------- follow an entity


async def test_entity_flow_creates_entry(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    result = await _start(hass, "entity")
    assert result["step_id"] == "entity"

    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTITY_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Pat's phone"  # blank name → entity's name
    assert result["data"] == {CONF_LOCATION_ENTITY: "device_tracker.phone"}
    assert result["result"].unique_id == "entity:device_tracker.phone"


async def test_entity_flow_uses_given_name(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    result = await _start(hass, "entity")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENTITY_INPUT, CONF_NAME: "Pat"}
    )
    assert result["title"] == "Pat"


async def test_entity_flow_zone(hass: HomeAssistant, nws) -> None:
    # zone.home exists by default in tests and follows hass.config.
    hass.states.async_set(
        "zone.work", "0", {"latitude": HOME_LAT, "longitude": HOME_LON, "radius": 100}
    )
    result = await _start(hass, "entity")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**ENTITY_INPUT, CONF_LOCATION_ENTITY: "zone.work"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_entity_without_position_rejected(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, None, None, state="home")  # router-style tracker
    result = await _start(hass, "entity")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTITY_INPUT)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "no_position"}


async def test_entity_outside_nws_coverage(hass: HomeAssistant, aioclient_mock) -> None:
    set_alerts(aioclient_mock, status=400)
    set_tracker(hass, 51.5, -0.12)
    result = await _start(hass, "entity")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTITY_INPUT)
    assert result["errors"] == {"base": "invalid_location"}


async def test_same_entity_twice_aborts(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    await setup_entry(hass, "device_tracker.phone")
    result = await _start(hass, "entity")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], ENTITY_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# ---------------------------------------------------------------- reconfigure


async def _reconfigure(hass: HomeAssistant, entry, step: str):
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.MENU
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": step}
    )


async def test_reconfigure_pin_to_entity_and_back(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass)
    assert hass.states.get("binary_sensor.home_location_unavailable") is None

    result = await _reconfigure(hass, entry, "reconfigure_entity")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "Home", CONF_LOCATION_ENTITY: "device_tracker.phone"},
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert entry.data == {CONF_LOCATION_ENTITY: "device_tracker.phone"}
    assert entry.unique_id == "entity:device_tracker.phone"
    assert entry.runtime_data.location_entity == "device_tracker.phone"
    assert hass.states.get("binary_sensor.home_location_unavailable").state == "off"

    result = await _reconfigure(hass, entry, "reconfigure_pin")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_NAME: "Home", CONF_LOCATION: {CONF_LATITUDE: 36.1, CONF_LONGITUDE: -95.9}},
    )
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert CONF_LOCATION_ENTITY not in entry.data
    assert entry.runtime_data.lat == 36.1
    # The diagnostic sensor only makes sense when following an entity.
    assert hass.states.get("binary_sensor.home_location_unavailable") is None


async def test_reconfigure_entity_without_position(hass: HomeAssistant, nws) -> None:
    entry = await setup_entry(hass)
    set_tracker(hass, None, None, state="home")
    result = await _reconfigure(hass, entry, "reconfigure_entity")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCATION_ENTITY: "device_tracker.phone"}
    )
    assert result["errors"] == {"base": "no_position"}


async def _notifications_form(hass: HomeAssistant, entry):
    result = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "notifications"}
    )


async def test_quiet_zone_fields_only_for_followed_entities(
    hass: HomeAssistant, nws
) -> None:
    pin = await setup_entry(hass)
    result = await _notifications_form(hass, pin)
    assert CONF_QUIET_ZONES not in result["data_schema"].schema

    set_tracker(hass, HOME_LAT, HOME_LON)
    followed = await setup_entry(hass, "device_tracker.phone")
    result = await _notifications_form(hass, followed)
    assert CONF_QUIET_ZONES in result["data_schema"].schema

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_QUIET_ZONES_ENABLED: True, CONF_QUIET_ZONES: ["zone.home"]},
    )
    await hass.async_block_till_done()
    assert followed.options[CONF_QUIET_ZONES_ENABLED] is True
    assert followed.options[CONF_QUIET_ZONES] == ["zone.home"]
