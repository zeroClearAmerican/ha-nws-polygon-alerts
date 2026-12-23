# NWS Polygon Alerts

A Home Assistant integration that watches the National Weather Service for warnings whose **polygon actually contains your location**, not just your county. It's built for tornado and severe thunderstorm warnings, and you can add any other NWS alert type.

- Monitor as many locations as you want (home, work, the lake house…). Each one is its own entry with its own settings.
- A location can be a fixed pin, or it can follow a zone, a person or a phone's device tracker, so the alerts go wherever that person goes.
- Checks api.weather.gov every 60 seconds by default (adjustable from 30 to 900).
- Turn tornado and severe thunderstorm warnings on or off, and add any other NWS event type.
- See everything else affecting a location at a glance: sensors count the active warnings, watches, advisories, statements and other alerts there, whether or not you get notified about them.
- Write your own title and message templates for tornado, thunderstorm, other alerts and "all clear".
- Choose which phones and tablets get alerts for each location, plus any other `notify.*` service. Mobile app alerts can be marked **critical** so they break through Do Not Disturb. When a warning ends, its alert is removed from those phones, and an update to it replaces the old one.
- Updates to a warning are recognized, so an extended warning doesn't set off your phone a second time.
- Remembers what it already alerted on across restarts and reloads.

## Install

[![Open your Home Assistant instance and show this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=zeroClearAmerican&repository=ha-nws-polygon-alerts&category=integration)

1. Click the badge above, or add it by hand: in HACS (or the Marketplace), open ⋮ → **Custom repositories**, add `https://github.com/zeroClearAmerican/ha-nws-polygon-alerts`, and pick the **Integration** category.
2. Install **NWS Polygon Alerts** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → NWS Polygon Alerts**.
4. Choose **A fixed point on the map** and drop the pin, or **Follow a zone, person or device tracker** and pick the entity. Repeat for each location.

Open **Configure** on an entry to set:

| Menu | What's there |
|---|---|
| Alert types & polling | Tornado / severe thunderstorm switches, other alert types, match zone-only alerts (watches), poll interval |
| Notifications | Which mobile devices get this location's alerts, other notify services, which events are sent as critical, an alert inside Home Assistant, notify on update, notify on clear, and (for a followed entity) quiet zones |
| Message text | Title and message templates for each category |

To move a location, or switch between a pin and a followed entity, use **⋮ → Reconfigure** on the entry.

### Following a person or device

A followed entity needs GPS coordinates: a zone, a person, or a device tracker from the Home Assistant app. Router-based trackers only know home or away, so they can't be used.

- Its position is read at every check, so it's at most one check interval (60 seconds by default) behind.
- If it loses its position (phone off, tracker `unavailable`), the last known position keeps being checked and `binary_sensor.<name>_location_unavailable` turns on. The last position survives restarts.
- Leaving a warning's polygon while the warning is still active clears it with `reason: left_area`, and the default all-clear message says you're out of the area, not that the warning ended. Coming back into the polygon alerts again.
- **Don't alert when in zones** (Configure → Notifications) is off by default. Turn it on and pick zones, typically ones another entry already covers like Home, so you don't get every alert twice. While the entity is inside one of them, no notifications are sent for this location: no alert, update or all-clear. Sensors and events still update, and events carry `suppressed: true` and `quiet_zone`. If you leave the zone while a warning still covers you, you get that alert at the next check. If it ends first, or you leave its polygon at the same time, you hear nothing about it. Zone membership uses the same position the alerts are checked against.

## Entities (per location)

| Entity | Notes |
|---|---|
| `binary_sensor.<name>_tornado_warning` | `safety` class. Attributes: headline, description, instruction, expires, alerts list. Only exists if tornado monitoring is on |
| `binary_sensor.<name>_severe_thunderstorm_warning` | Same, for severe thunderstorm warnings |
| `binary_sensor.<name>_active_alert` | On if *any* monitored alert covers the location |
| `sensor.<name>_active_alerts` | Count of matching alerts (the types you monitor) |
| `sensor.<name>_warnings` | Count of **every** active warning at the location, of any type. Attributes: `events`, and `alerts` (event, headline, severity, expires, id), newest first |
| `sensor.<name>_watches` | Same, for watches |
| `sensor.<name>_advisories` | Same, for advisories |
| `sensor.<name>_statements_and_outlooks` | Same, for statements (Special Weather Statement, Flood Statement…) and outlooks (Hazardous Weather Outlook…) |
| `sensor.<name>_other_alerts` | Same, for everything else (Air Quality Alert, emergencies, civil messages…) |
| `binary_sensor.<name>_api_problem` | Diagnostic. Turns on after 3 failed checks in a row (one-off 502s from the NWS API are normal) |
| `sensor.<name>_last_successful_check` | Diagnostic timestamp |
| `binary_sensor.<name>_location_unavailable` | Diagnostic, only for locations that follow an entity. On while the entity has no position and the last known one is being used. Attributes: `location_entity`, `latitude`, `longitude`, `quiet_zone` |
| `button.<name>_send_test_alert` | Sends a test through all configured notification channels |

If the API goes down, sensors keep their last known state instead of going `unavailable`, and any alert past its end time still clears.

## Events

Fired on every change, whatever your notification settings are:

- `nws_polygon_alerts_new_alert`
- `nws_polygon_alerts_alert_updated`
- `nws_polygon_alerts_alert_cleared`
- `nws_polygon_alerts_test_alert`

Event data includes `config_entry_id`, `location`, `location_entity` (empty for a fixed pin), `latitude` and `longitude` (the position that was checked), `event`, `headline`, `description`, `instruction`, `severity`, `expires`, `url`, … and the rendered `title` and `message`. `alert_cleared` also has `reason`: `ended` (expired or cancelled) or `left_area` (the location moved out of it). For a followed entity, `suppressed` says whether notifications were held back because it was in a quiet zone, and `quiet_zone` names the zone.

## Message templates

Templates are standard Home Assistant Jinja and can use these variables:

`location`, `event`, `headline`, `description`, `instruction`, `area`, `severity`, `certainty`, `urgency`, `sender`, `sent`, `effective`, `expires`, `ends`, `url`, `latitude`, `longitude`, `location_entity`

The "Alert cleared" templates also get `reason` (`ended` or `left_area`).

Example:

```jinja
🚨 {{ event | upper }} for {{ location }} until {{ as_timestamp(expires) | timestamp_custom('%-I:%M %p') }}
```

## Example automations

Weekly test, replacing the old "Wednesday at noon" check:

```yaml
automation:
  - alias: Weekly tornado alert test
    triggers:
      - trigger: time
        at: "12:00:00"
    conditions:
      - condition: time
        weekday: wed
      - condition: state
        entity_id: binary_sensor.home_active_alert
        state: "off"
    actions:
      - action: button.press
        target:
          entity_id: button.home_send_test_alert
```

Lights and siren on a tornado warning:

```yaml
automation:
  - alias: Tornado warning – lights on
    triggers:
      - trigger: event
        event_type: nws_polygon_alerts_new_alert
        event_data:
          event: Tornado Warning
    actions:
      - action: light.turn_on
        target:
          area_id: house
        data:
          brightness_pct: 100
          color_name: red
```

## How matching works

1. Each check calls `GET /alerts/active?point=<lat>,<lon>&status=actual`, so the API only returns alerts for your area. You don't need to pick a state or county.
2. Alerts with a polygon only count if your point is inside it (ray casting with support for holes and multipolygons; verified to match turf.js).
3. Alerts with no polygon (watches, most advisories) only count if **Also match alerts without a polygon** is on.
4. Cancellations, test messages and alerts past their end time are ignored.
5. The warnings / watches / advisories / statements / other sensors use the same rules for every event type, except that zone-based alerts always count. They never send notifications.
6. For a followed entity, steps 1–5 use wherever it was at that check. When an alert stops matching, it counts as `left_area` if its polygon no longer contains the current position, otherwise `ended`. Alerts without a polygon count as `left_area` if the position changed since the previous check.

<!-- ha-marketplace:exclude-start -->
## Development

Tests need Python 3.14 (whatever the pinned Home Assistant requires):

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest
```

`tests/test_alerts.py` covers `alerts.py`, which has no Home Assistant imports, so `python3 -m unittest tests.test_alerts` runs it without the venv. The other tests start a real Home Assistant core against a mocked api.weather.gov.

To release: bump `version` in `manifest.json`, then tag and publish a GitHub release (`v0.1.1`, …), not just a tag. HACS and the Marketplace will offer the update.
<!-- ha-marketplace:exclude-end -->
