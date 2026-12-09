---
name: nws-alerts-dev
description: How to change, test and release the NWS Polygon Alerts Home Assistant integration in this repo (custom_components/nws_polygon_alerts). Use for any feature, bug fix, new option, new entity, notification change, test, or release of this integration.
---

# Working on NWS Polygon Alerts

A HACS custom integration that polls api.weather.gov per location and only counts a warning when its polygon contains the point. People rely on it for tornado warnings, so a missed or duplicated alert is the worst bug it can have. Keep that in mind on every change.

## Map

| File | Role |
|---|---|
| `alerts.py` | **No HA imports.** `Alert` dataclass (`from_feature` / `as_dict` / `from_dict`), `point_in_geometry`, `match_alerts` (filters event set, Cancel, non-Actual, expired, polygon vs. zone), `AlertTracker` (diff into new / updated / cleared; a re-issue whose `references` hit an active id is "updated"), `clear_reason` (`ended` vs `left_area`), `categorize` / `by_category` (by event-name suffix: warning, watch, advisory, statement (+Outlook), other) |
| `location.py` | `entity_position(hass, entity_id)`: (lat, lon) from a zone/person/device_tracker's attributes, or None |
| `api.py` | `NWSClient`: `/alerts/active?point=lat,lon&status=actual`, `/alerts/types`. 400/404 → `NWSInvalidLocation`, other errors → `NWSApiError` |
| `coordinator.py` | `NWSAlertsCoordinator` (one per config entry). Reads the position (fixed, or the followed entity's), polls, matches, diffs, then for each change: fires a bus event, renders templates, sends notifications. Keeps last alerts through API failures (`AlertsData.consecutive_failures`, problem at `FAILURE_THRESHOLD`). Saves notified alerts in `Store(f"{DOMAIN}.{entry_id}")` so restarts don't re-alert |
| `config_flow.py` | `user` is a menu → `pin` (name + map pin) or `entity` (entity to follow, optional name); both add tornado/tstorm toggles + devices. `reconfigure` is a menu → `reconfigure_pin` / `reconfigure_entity` (can switch modes). Options menu: `monitoring` / `notifications` / `messages` (sections per template group) |
| `const.py` | All `CONF_*` keys, `DEFAULT_OPTIONS`, `DEFAULT_TEMPLATES`, `COMMON_EVENTS`, event names, `CRITICAL_NOTIFY_DATA` |
| `entity.py` | Base entity: `has_entity_name`, `unique_id = f"{entry_id}_{key}"`, `translation_key = key`, one service device per entry |
| `binary_sensor.py` / `sensor.py` / `button.py` | Entities. Warning sensors exist only while their option is on, and are removed from the registry when it's turned off |
| `strings.json` + `translations/en.json` | **Must stay byte-identical.** Edit one, `cp` to the other |
| `icons.json` | Icons by translation key |

Data flow: `_async_update_data` → `_update_position` → `match_alerts` → `tracker.update` → if anything changed, `_async_save` then `_handle_changes` → `_fire` (always) + `_notify` / `_send` (depends on options).

## Rules that aren't obvious from one file

- **Two location modes, set in `entry.data`, exactly one key:** `CONF_LOCATION` (fixed `{latitude, longitude}`, unique id `"lat,lon"` to 4 dp) or `CONF_LOCATION_ENTITY` (unique id `"entity:<entity_id>"`). Code that needs the point uses `coordinator.lat` / `.lon`, never `entry.data`; for entity entries they change between polls and are `None` until the first fix.
- **Followed entity with no fix:** keep the last known position, set `location_available = False` (drives `binary_sensor.<name>_location_unavailable`). The position is saved in the Store under `"position"` (delayed save) and restored only if `entity_id` still matches. With no position ever, the first refresh raises `UpdateFailed` → setup retry. Re-checks happen only on the poll interval, not when the entity moves (the user chose this).
- **Quiet zones** (`CONF_QUIET_ZONES_ENABLED` + `CONF_QUIET_ZONES`, entity entries only; the options form hides them for pins): inside a zone (`location.zone_containing`, distance to center ≤ radius, using the checked position), notifications are held back but events still fire with `suppressed` / `quiet_zone`. Held-back alert ids live in `coordinator._suppressed`, are stored under `"suppressed"`, and carry over to re-issues via `references`. `_send_held_back` sends them at the first check outside every zone if the point is still in the alert's polygon. A held-back alert that clears gets no all-clear.
- **Two sets of matched alerts per poll:** `AlertsData.alerts` is the monitored set (event filter + zone option). It's what gets diffed, notified, stored and shown by the warning binary sensors and `active_alerts`. `AlertsData.area_alerts` is `match_alerts(..., events=None, include_zone_alerts=True)`: everything at the point, shown only by the five category sensors in `sensor.py`. It's never diffed, stored or notified. Through API failures it keeps the previous set minus expired alerts, like `alerts`.
- **Clear reasons:** queries are by point, so after a move an alert can drop out of the response even though it's still active. `clear_reason` decides with the alert's own polygon (`Alert.geometry`), falling back to "did the position change since the last successful check" for zone alerts. `reason` is only passed to the cleared templates/event.

- **Options are always read as `{**DEFAULT_OPTIONS, **entry.options}`** (coordinator `self.options`, options flow `_opts`). A new option just needs a default in `DEFAULT_OPTIONS`. Existing entries pick it up with no migration. Don't bump `ConfigFlow.VERSION` for that.
- **Any options save reloads the entry** (`add_update_listener` → `async_reload`). So entity creation can safely depend on options at setup time.
- **Stored alerts go through `Alert.as_dict()` / `from_dict()`**, plus `geometry`, which is stored but kept out of `as_dict()` (too big for attributes and events). New `Alert` fields must use `.get(..., default)` in `from_dict` so files written by older versions still load. Keep `test_roundtrip` passing.
- **`as_dict()` output is also the template variables and event data.** Adding a field there exposes it to users' templates and automations. Update the variable list in `strings.json` (`messages.description`) and in the README when you do.
- Critical payload goes **only** to `mobile_app_*` services. Other notify platforms may reject unknown `data` keys.
- Mobile device → service name uses the mobile_app entry's `device_name`, not the HA device name (renaming in HA doesn't rename the service).
- Persistent notification ids are keyed by event type, so an update replaces the card instead of adding one.
- Keep logic that can be pure in `alerts.py` and test it there. HA glue belongs in the coordinator.
- `hacs.json` minimum HA is `2024.12.0`. Don't use HA APIs newer than that without raising it (and mention it in the release notes).

## Checklists

**New option:** `CONF_*` + default in `const.py` → field in the right options step in `config_flow.py` (and in `user` only if it's essential at setup) → label + `data_description` in `strings.json`, then copy to `en.json` → use it via `self.options[...]` → README options table → test.

**New entity:** class with a `key` → add it in the platform's `async_setup_entry` (if it depends on an option, remove its registry entry when the option is off, like `WARNING_SENSORS`) → name in `strings.json` `entity.<platform>.<key>` → icon in `icons.json` → README entities table → test that it exists and how it changes state. New platform: add it to `PLATFORMS` in `__init__.py`.

**New bus event or template variable:** `const.py` → coordinator → README Events / Message templates sections → `strings.json` description if it's a template variable.

## Testing

One-time setup (the venv is gitignored; HA needs Python ≥ 3.14.2):

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements_test.txt
```

Run everything:

```bash
.venv/bin/pytest
```

- `tests/test_alerts.py`: plain unittest for `alerts.py` (also runs without the venv).
- `tests/test_config_flow.py`, `tests/test_coordinator.py`: a real HA core with a mocked api.weather.gov.
- `tests/conftest.py` helpers: `make_feature(id, event=, geometry=, refs=, minutes=, **props)`, `set_alerts(aioclient_mock, features, status=)`, `setup_entry(hass, entity_id=None, **options)` (a fixed entry at HOME, or one following `entity_id`), `set_tracker(hass, lat, lon, entity_id=, state=)` (None coordinates = router-style tracker), `refresh(hass, entry)` (runs one poll), plus `POLY` (contains HOME) and `FAR_POLY` (contains `FAR_LAT, FAR_LON`).
- The query point the coordinator sent: `nws.mock_calls[-1][1].query["point"]`.
- Quiet-zone tests: `add_house_zone(hass)`, `quiet_entry_options(**extra)`, and `DOWN_THE_ROAD` (outside the zone, still inside `POLY`) in `test_coordinator.py`.
- Config flow tests go through the menu: `_start(hass, "pin" | "entity")`, `_reconfigure(hass, entry, "reconfigure_pin" | "reconfigure_entity")`.
- Assert on notifications with `async_mock_service(hass, "notify", "<name>")` and on bus events with `async_capture_events`. Set `CONF_PERSISTENT: False` when you don't care about persistent notifications.
- Entity ids in tests are `<platform>.home_<translated name>`, e.g. `binary_sensor.home_tornado_warning`.

Every behaviour change needs a test that fails without it. For notification logic in particular, break the code on purpose once and confirm the test fails.

CI (`.github/workflows/validate.yml`) runs hassfest, HACS validation and pytest. hassfest checks `manifest.json`, `strings.json` structure and translation keys, so keep those valid. There's no local hassfest.

## Releasing (only when the user asks)

The integration is in the HACS default store (since 2026-12-08), so anyone can install it, and people rely on it for tornado warnings. HACS reads GitHub releases from this repo directly: publishing a release here is all it takes to ship, with no change needed in hacs/default. The user's own HA is still the only live test instance.

1. Merge to `main` through a PR with CI green.
2. Bump `version` in `manifest.json` (in the PR is fine). Semver: patch = fix, minor = new feature/option/entity, major = breaking (removed option, renamed entity or event, changed `unique_id`, stored data an older version can't read).
3. Tag `vX.Y.Z` and publish a **GitHub release** (`gh release create vX.Y.Z --target main --notes-file ...`). A bare tag isn't enough for HACS. Release tags are protected: they can't be moved or deleted, so get the version right first.
4. For risky changes (coordinator, matching, notifications, storage, config migration), suggest `--prerelease` first. HACS only offers it to people with "Show beta versions" on, so the user can try it before everyone gets it. Ask; don't decide for them.
5. After install, the user checks: entities present, options menu opens, and **Send test alert** reaches their phone.

**Backward compatibility is required now.** Existing config entries, `entry.data` shapes, stored files, entity ids (unique ids), event names and event fields must keep working after an update. If something has to change, migrate it (`async_migrate_entry` plus a `VERSION` bump, or tolerant `from_dict`) and add a test that loads the old shape. Anything that can't be migrated is a major version with upgrade steps in the release notes.

## Public text

Commits, PR descriptions, release notes and code comments follow the user's global rules: no AI attribution, and run text through `/humanizer` before publishing (say so if it's unavailable). Release notes are user-facing and now reach people who never see this repo: describe what changed for someone running it, and call out anything they need to do after updating.
