"""Polling, alert lifecycle, entities and notifications, end to end."""

from __future__ import annotations

from datetime import timedelta

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_mock_service,
)

from custom_components.nws_polygon_alerts.const import (
    CONF_NOTIFY_DEVICES,
    CONF_NOTIFY_ON_CLEAR,
    CONF_NOTIFY_SERVICES,
    CONF_PERSISTENT,
    CONF_QUIET_ZONES,
    CONF_QUIET_ZONES_ENABLED,
    CONF_TSTORM,
    CRITICAL_NOTIFY_DATA,
    EVENT_CLEARED_ALERT,
    EVENT_NEW_ALERT,
    EVENT_UPDATED_ALERT,
    FAILURE_THRESHOLD,
)

from .conftest import (
    FAR_LAT,
    FAR_LON,
    FAR_POLY,
    HOME_LAT,
    HOME_LON,
    make_entry,
    make_feature,
    refresh,
    set_alerts,
    set_tracker,
    setup_entry,
)


async def test_entities_created(hass: HomeAssistant, nws) -> None:
    await setup_entry(hass)
    for entity_id in (
        "binary_sensor.home_tornado_warning",
        "binary_sensor.home_severe_thunderstorm_warning",
        "binary_sensor.home_active_alert",
        "binary_sensor.home_api_problem",
        "sensor.home_active_alerts",
        "sensor.home_last_successful_check",
        "sensor.home_warnings",
        "sensor.home_watches",
        "sensor.home_advisories",
        "sensor.home_statements_and_outlooks",
        "sensor.home_other_alerts",
        "button.home_send_test_alert",
    ):
        assert hass.states.get(entity_id) is not None, entity_id
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "off"
    assert hass.states.get("sensor.home_active_alerts").state == "0"


async def test_new_update_clear_lifecycle(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    new = async_capture_events(hass, EVENT_NEW_ALERT)
    updated = async_capture_events(hass, EVENT_UPDATED_ALERT)
    cleared = async_capture_events(hass, EVENT_CLEARED_ALERT)
    entry = await setup_entry(
        hass, **{CONF_NOTIFY_SERVICES: ["notify.family"], CONF_PERSISTENT: False}
    )

    # New tornado warning whose polygon contains home.
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    state = hass.states.get("binary_sensor.home_tornado_warning")
    assert state.state == "on"
    assert state.attributes["instruction"] == "TAKE COVER NOW"
    assert len(new) == 1 and new[0].data["event"] == "Tornado Warning"
    assert len(calls) == 1
    assert calls[0].data["title"] == "🚨 TORNADO WARNING – Home 🚨"
    assert "data" not in calls[0].data  # critical payload is mobile_app only

    # Re-issue that references the old id: "updated", no second notification.
    set_alerts(nws, [make_feature("a2", refs=("a",))])
    await refresh(hass, entry)
    assert len(updated) == 1 and len(new) == 1
    assert len(calls) == 1

    # Gone from the feed: cleared + all-clear notification.
    set_alerts(nws, [])
    await refresh(hass, entry)
    assert len(cleared) == 1
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "off"
    assert len(calls) == 2
    assert "cleared" in calls[1].data["title"]


async def test_polygon_outside_location_ignored(hass: HomeAssistant, nws) -> None:
    entry = await setup_entry(hass)
    set_alerts(nws, [make_feature("far", geometry=FAR_POLY)])
    await refresh(hass, entry)
    assert hass.states.get("binary_sensor.home_active_alert").state == "off"


async def test_mobile_app_gets_critical_payload(
    hass: HomeAssistant, nws, caplog: pytest.LogCaptureFixture
) -> None:
    mobile = MockConfigEntry(domain="mobile_app", data={"device_name": "Pixel 9"})
    mobile.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=mobile.entry_id,
        identifiers={("mobile_app", "pixel9")},
        name="Renamed In HA",
    )
    calls = async_mock_service(hass, "notify", "mobile_app_pixel_9")
    entry = await setup_entry(
        hass, **{CONF_NOTIFY_DEVICES: [device.id], CONF_PERSISTENT: False}
    )

    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    assert len(calls) == 1
    assert calls[0].data["data"].pop("tag")
    assert calls[0].data["data"] == CRITICAL_NOTIFY_DATA
    # Deprecated in HA, removed in 2027.10.
    assert "DeviceEntry.config_entries" not in caplog.text


async def test_phone_alert_cleared_when_last_of_its_type_ends(
    hass: HomeAssistant, nws
) -> None:
    mobile = MockConfigEntry(domain="mobile_app", data={"device_name": "Pixel 9"})
    mobile.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=mobile.entry_id, identifiers={("mobile_app", "pixel9")}
    )
    calls = async_mock_service(hass, "notify", "mobile_app_pixel_9")
    entry = await setup_entry(
        hass,
        **{
            CONF_NOTIFY_DEVICES: [device.id],
            CONF_PERSISTENT: False,
            CONF_NOTIFY_ON_CLEAR: False,
        },
    )

    set_alerts(nws, [make_feature("a"), make_feature("b")])
    await refresh(hass, entry)
    tag = calls[0].data["data"]["tag"]
    calls.clear()

    # "b" still covers us, so the phone keeps its alert.
    set_alerts(nws, [make_feature("b")])
    await refresh(hass, entry)
    assert calls == []

    set_alerts(nws, [])
    await refresh(hass, entry)
    assert [c.data for c in calls] == [
        {"message": "clear_notification", "data": {"tag": tag}}
    ]


async def test_quiet_polls_dont_write_new_states(hass: HomeAssistant, nws) -> None:
    # Every state write is a recorder row; at a 60 s poll that adds up.
    entry = await setup_entry(hass)
    set_alerts(nws, [])
    await refresh(hass, entry)
    before = {s.entity_id: s.last_updated for s in hass.states.async_all()}
    await refresh(hass, entry)
    changed = [
        s.entity_id
        for s in hass.states.async_all()
        if s.entity_id in before and s.last_updated != before[s.entity_id]
    ]
    # The last-check timestamp is the only state that should move (to the second).
    assert set(changed) <= {"sensor.home_last_successful_check"}


async def test_api_failures_keep_state_then_flag_problem(hass: HomeAssistant, nws) -> None:
    entry = await setup_entry(hass)
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    set_alerts(nws, status=502)
    for _ in range(FAILURE_THRESHOLD - 1):
        await refresh(hass, entry)
    assert hass.states.get("binary_sensor.home_api_problem").state == "off"
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"

    await refresh(hass, entry)
    assert hass.states.get("binary_sensor.home_api_problem").state == "on"
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"


async def test_restart_does_not_realert(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    entry = await setup_entry(
        hass, **{CONF_NOTIFY_SERVICES: ["notify.family"], CONF_PERSISTENT: False}
    )
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    assert len(calls) == 1

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await refresh(hass, entry)
    assert len(calls) == 1


# ---------------------------------------------------------------- follow an entity

PHONE = "device_tracker.phone"


async def test_entity_follows_tracker_and_reports_left_area(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    cleared = async_capture_events(hass, EVENT_CLEARED_ALERT)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(
        hass, PHONE, **{CONF_NOTIFY_SERVICES: ["notify.family"], CONF_PERSISTENT: False}
    )

    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"
    assert len(calls) == 1

    # Drive out of the polygon; the warning is still active.
    set_tracker(hass, FAR_LAT, FAR_LON)
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    method, url, _, _ = nws.mock_calls[-1]
    assert url.query["point"] == f"{FAR_LAT:.4f},{FAR_LON:.4f}"
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "off"
    assert cleared[-1].data["reason"] == "left_area"
    assert cleared[-1].data["location_entity"] == PHONE
    assert cleared[-1].data["latitude"] == FAR_LAT
    assert "no longer inside" in calls[-1].data["message"]

    # Drive back in: it's a new alert again for this location.
    set_tracker(hass, HOME_LAT, HOME_LON)
    await refresh(hass, entry)
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"
    assert calls[-1].data["title"].startswith("🚨 TORNADO WARNING")


async def test_left_area_even_when_api_stops_returning_alert(
    hass: HomeAssistant, nws
) -> None:
    """After a move the point query may not return the old alert at all."""
    cleared = async_capture_events(hass, EVENT_CLEARED_ALERT)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE)
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    set_tracker(hass, FAR_LAT, FAR_LON)
    set_alerts(nws, [])
    await refresh(hass, entry)
    assert cleared[-1].data["reason"] == "left_area"


async def test_alert_ending_while_staying_put_is_ended(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    cleared = async_capture_events(hass, EVENT_CLEARED_ALERT)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(
        hass, PHONE, **{CONF_NOTIFY_SERVICES: ["notify.family"], CONF_PERSISTENT: False}
    )
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    set_alerts(nws, [])
    await refresh(hass, entry)
    assert cleared[-1].data["reason"] == "ended"
    assert "expired or been cancelled" in calls[-1].data["message"]


async def test_tracker_loses_position_keeps_last_known(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE)
    problem = "binary_sensor.home_location_unavailable"
    assert hass.states.get(problem).state == "off"

    set_alerts(nws, [make_feature("a")])
    hass.states.async_set(PHONE, "unavailable")
    await refresh(hass, entry)
    assert hass.states.get(problem).state == "on"
    assert hass.states.get(problem).attributes["latitude"] == HOME_LAT
    _, url, _, _ = nws.mock_calls[-1]
    assert url.query["point"] == f"{HOME_LAT:.4f},{HOME_LON:.4f}"
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"

    set_tracker(hass, HOME_LAT, HOME_LON)
    await refresh(hass, entry)
    assert hass.states.get(problem).state == "off"


async def test_setup_waits_for_first_position(hass: HomeAssistant, nws) -> None:
    entry = make_entry(PHONE)
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_restart_uses_saved_position(hass: HomeAssistant, nws) -> None:
    """After a restart the tracker may not have reported yet."""
    set_tracker(hass, FAR_LAT, FAR_LON)
    entry = await setup_entry(hass, PHONE)
    await entry.runtime_data._async_save()  # normally a delayed save

    hass.states.async_remove(PHONE)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.runtime_data.lat, entry.runtime_data.lon) == (FAR_LAT, FAR_LON)
    assert hass.states.get("binary_sensor.home_location_unavailable").state == "on"


async def test_static_entry_has_no_location_sensor(hass: HomeAssistant, nws) -> None:
    await setup_entry(hass)
    assert hass.states.get("binary_sensor.home_location_unavailable") is None


# ---------------------------------------------------------------- quiet zones

HOUSE = "zone.house"
# Outside the house zone but still inside POLY.
DOWN_THE_ROAD = (36.0, -95.9)


def quiet_entry_options(**extra):
    return {
        CONF_NOTIFY_SERVICES: ["notify.family"],
        CONF_PERSISTENT: False,
        CONF_QUIET_ZONES_ENABLED: True,
        CONF_QUIET_ZONES: [HOUSE],
        **extra,
    }


def add_house_zone(hass: HomeAssistant) -> None:
    hass.states.async_set(
        HOUSE, "1", {"latitude": HOME_LAT, "longitude": HOME_LON, "radius": 200}
    )


async def test_quiet_zone_holds_back_then_alerts_on_leaving(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    new = async_capture_events(hass, EVENT_NEW_ALERT)
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())

    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    # Sensors and events still reflect the warning; only notifications wait.
    assert hass.states.get("binary_sensor.home_tornado_warning").state == "on"
    assert new[-1].data["suppressed"] is True
    assert new[-1].data["quiet_zone"] == HOUSE
    assert hass.states.get("binary_sensor.home_location_unavailable").attributes[
        "quiet_zone"
    ] == HOUSE
    assert calls == []

    await refresh(hass, entry)  # still home: still quiet
    assert calls == []

    set_tracker(hass, *DOWN_THE_ROAD)
    await refresh(hass, entry)
    assert len(calls) == 1
    assert calls[0].data["title"].startswith("🚨 TORNADO WARNING")
    assert len(new) == 1  # no second new_alert event

    await refresh(hass, entry)  # sent once only
    assert len(calls) == 1


async def test_quiet_zone_switch_off_ignores_zones(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(
        hass, PHONE, **quiet_entry_options(**{CONF_QUIET_ZONES_ENABLED: False})
    )
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    assert len(calls) == 1


async def test_quiet_zone_ignored_for_fixed_locations(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    entry = await setup_entry(hass, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    assert len(calls) == 1


async def test_held_back_alert_that_ends_is_never_announced(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    cleared = async_capture_events(hass, EVENT_CLEARED_ALERT)
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    set_alerts(nws, [])
    await refresh(hass, entry)
    assert cleared[-1].data["suppressed"] is True

    set_tracker(hass, *DOWN_THE_ROAD)
    await refresh(hass, entry)
    assert calls == []  # no alert and no all-clear


async def test_leaving_zone_and_polygon_together_stays_quiet(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    set_tracker(hass, FAR_LAT, FAR_LON)
    await refresh(hass, entry)
    assert calls == []


async def test_leaving_zone_during_api_outage_checks_polygon(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    set_alerts(nws, status=502)
    set_tracker(hass, FAR_LAT, FAR_LON)  # out of the zone and the polygon
    await refresh(hass, entry)
    assert calls == []
    set_tracker(hass, *DOWN_THE_ROAD)  # back inside the polygon
    await refresh(hass, entry)
    assert len(calls) == 1


async def test_reissue_of_held_back_alert_is_sent_once_after_leaving(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)
    set_alerts(nws, [make_feature("a2", refs=("a",))])  # extended while home
    await refresh(hass, entry)
    assert calls == []

    set_tracker(hass, *DOWN_THE_ROAD)
    await refresh(hass, entry)
    assert len(calls) == 1

    # Re-issued after leaving, but it was held back: first notification is owed
    # even with notify_on_update off.
    entry2_calls = len(calls)
    set_tracker(hass, HOME_LAT, HOME_LON)
    set_alerts(nws, [make_feature("b")])
    await refresh(hass, entry)
    set_tracker(hass, *DOWN_THE_ROAD)
    set_alerts(nws, [make_feature("b2", refs=("b",))])
    await refresh(hass, entry)
    assert len(calls) == entry2_calls + 1


async def test_held_back_alert_survives_restart(hass: HomeAssistant, nws) -> None:
    calls = async_mock_service(hass, "notify", "family")
    add_house_zone(hass)
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE, **quiet_entry_options())
    set_alerts(nws, [make_feature("a")])
    await refresh(hass, entry)

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert calls == []

    set_tracker(hass, *DOWN_THE_ROAD)
    await refresh(hass, entry)
    assert len(calls) == 1


# ---------------------------------------------------------------- area alert sensors

CATEGORY_SENSORS = (
    "sensor.home_warnings",
    "sensor.home_watches",
    "sensor.home_advisories",
    "sensor.home_statements_and_outlooks",
    "sensor.home_other_alerts",
)


def counts(hass: HomeAssistant) -> list[str]:
    return [hass.states.get(e).state for e in CATEGORY_SENSORS]


async def test_category_sensors_show_everything_at_location(
    hass: HomeAssistant, nws
) -> None:
    calls = async_mock_service(hass, "notify", "family")
    # Only tornado warnings are monitored, and zone alerts are off.
    entry = await setup_entry(
        hass,
        **{
            CONF_TSTORM: False,
            CONF_NOTIFY_SERVICES: ["notify.family"],
            CONF_PERSISTENT: False,
        },
    )
    assert counts(hass) == ["0"] * 5

    set_alerts(
        nws,
        [
            make_feature("tor"),
            make_feature("svr", "Severe Thunderstorm Warning"),
            make_feature("far", "Flash Flood Warning", geometry=FAR_POLY),
            make_feature("tw", "Tornado Watch", geometry=None),
            make_feature("wind", "Wind Advisory", geometry=None),
            make_feature("sps", "Special Weather Statement"),
            make_feature("hwo", "Hazardous Weather Outlook", geometry=None),
            make_feature("aq", "Air Quality Alert", geometry=None),
            make_feature("old", "Flood Watch", geometry=None, minutes=-5),
            make_feature("x", "Wind Advisory", geometry=None, messageType="Cancel"),
        ],
    )
    await refresh(hass, entry)
    # warnings: tor + svr (polygon outside → excluded); watches: tw (expired
    # Flood Watch excluded); advisories: wind (cancel excluded); statements:
    # sps + hwo; other: aq.
    assert counts(hass) == ["2", "1", "1", "2", "1"]

    watches = hass.states.get("sensor.home_watches")
    assert watches.attributes["events"] == ["Tornado Watch"]
    assert watches.attributes["alerts"][0]["headline"] == "Tornado Watch tw"
    assert hass.states.get("sensor.home_statements_and_outlooks").attributes[
        "events"
    ] == ["Hazardous Weather Outlook", "Special Weather Statement"]

    # Monitoring and notifications are unchanged: only the tornado warning.
    assert hass.states.get("sensor.home_active_alerts").state == "1"
    assert len(calls) == 1


async def test_category_sensors_survive_api_failure(
    hass: HomeAssistant, nws, freezer
) -> None:
    entry = await setup_entry(hass)
    set_alerts(
        nws,
        [
            make_feature("tw", "Tornado Watch", geometry=None),
            make_feature("soon", "Wind Advisory", geometry=None, minutes=2),
        ],
    )
    await refresh(hass, entry)
    assert hass.states.get("sensor.home_advisories").state == "1"

    set_alerts(nws, status=503)
    freezer.tick(timedelta(minutes=5))
    await refresh(hass, entry)
    # Kept through the outage, except what has since expired.
    assert hass.states.get("sensor.home_watches").state == "1"
    assert hass.states.get("sensor.home_advisories").state == "0"


async def test_category_sensors_follow_tracker(hass: HomeAssistant, nws) -> None:
    set_tracker(hass, HOME_LAT, HOME_LON)
    entry = await setup_entry(hass, PHONE)
    set_alerts(nws, [make_feature("svr", "Severe Thunderstorm Warning")])
    await refresh(hass, entry)
    assert hass.states.get("sensor.home_warnings").state == "1"

    set_tracker(hass, FAR_LAT, FAR_LON)
    await refresh(hass, entry)
    assert hass.states.get("sensor.home_warnings").state == "0"
