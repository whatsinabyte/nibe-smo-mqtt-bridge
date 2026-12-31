# Architecture — Nibe S-Series MQTT Bridge

Developer reference. Not user documentation — see [DOCS.md](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/DOCS.md) for installation and configuration.

---

## 1. Overview

The bridge is a long-running Python process that sits between a Nibe S-series heat pump controller and Home Assistant. It polls the controller's local REST API on a configurable interval (15–300 seconds), translates the raw register data into HA-native MQTT discovery configs, and publishes state updates. HA treats the result as native entities — no YAML configuration, no custom integration, no cloud dependency.

Data flows in one direction by default: controller → bridge → MQTT broker → HA. Write commands travel the reverse path: HA UI → MQTT command topic → bridge → controller REST API → bridge publishes confirmed state.

The bridge also provisions Lovelace dashboards and a companion card via the HA WebSocket API, and surfaces management controls (mode switching, alarm reset, test suite) as HA entities on a dedicated management device.

---

## 2. System diagram

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/nibe-bridge-simple-dark.svg">
  <img alt="System diagram" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/nibe-bridge-simple.svg">
</picture>

---

## 3. Threading model

The bridge runs seven concurrent execution contexts:

| Context | What runs there |
|---|---|
| **Main thread** | Poll loop — `_poll_loop()` calls `update_all_states()` every `bulk_interval` seconds |
| **Paho network thread** | All MQTT callbacks (`on_connect`, `on_message`, `on_disconnect`) |
| **Write executor** | `ThreadPoolExecutor(max_workers=1)` — serialises all write commands to the controller |
| **Management executor** | `ThreadPoolExecutor(max_workers=2)` — handles management button presses (alarm reset, force poll) |
| **Test executor** | `ThreadPoolExecutor(max_workers=1)` — runs the on-demand pytest suite (the "Run Test Suite" management button), kept separate from the management executor so a long test run can't starve alarm-reset/force-poll handling on that pool's two workers |
| **Registry watcher thread** | Daemon thread — holds a long-lived WebSocket to HA Core for entity registry events |
| **Lovelace thread** | Daemon thread — dashboard provisioning at startup; exits after completion |

**Key invariants:**
- All writes to the controller are serialised through the single-worker write executor. This prevents concurrent PATCH requests from racing. While a value is being learned, a write that would open a scan window of its own — any switch or select except one learned as showing nothing, and except the switch being learned itself (set to another value, its window turns ambiguous and records nothing, so waiting would protect nothing) — waits on that single worker, *before* its PATCH, until the firmware shows the learning write's effect (the point set changes in its window) or the window ends: up to `_POST_WRITE_SCAN_S` (90s) plus `_LEARNING_WAIT_MARGIN_S` (`_wait_for_learning_window`). It would otherwise take the window over, and the points still to come would be linked to the wrong switch. Numbers, buttons and times open no window and don't wait, and neither does the learning write itself: all detection and recording happen on the poll loop (`_release_learning_write`, `_finish_learning_window`). Up to and including 1.4.4, the learning write itself held the worker for the whole window, so a setpoint or button press behind it waited too. A write queued behind a waiting one still doesn't start until it finishes — flipping several switches in quick succession can stack this additively. `_submit_write` logs this explicitly, reporting how many unfinished writes are ahead of the one being submitted. Depth is counted at submit time via `_write_queue_depth` rather than inferred from whether a detection is currently running: that state is only established after the preceding write's PATCH returns, so a burst of switches flipped together all submit before it exists and would each look unqueued. The log deliberately reports queue depth rather than an estimated wait, since whether each queued write opens a detection window at all isn't known until it runs.

Two consequences of that queue follow. `_STALE_WRITE_AGE_S` ages a pending write from when the executor **picked it up** (`started_at`), never from when the command arrived — a write can sit queued arbitrarily long with nothing wrong, and evicting it would drop the pending-write guard and republish the pre-write value, flipping the HA entity back before the write had even been attempted. A write still in the queue is therefore never stale; only one the worker started and never finished is.
- MQTT callbacks never block — heavy work (write commands, management actions) is always dispatched to an executor.
- **No exception may escape an MQTT callback.** The client uses paho's default `suppress_exceptions=False`, so anything propagating out of a callback leaves the network thread's read loop and permanently kills it. That thread is also paho's reconnect loop, so the failure is terminal in both directions: no further commands are delivered and no later reconnect is attempted, leaving a bridge that looks alive but silently ignores Home Assistant until restarted by hand. Every callback — message handlers, `on_connect`, `on_disconnect` — therefore wraps its body in a broad `except Exception` that logs and returns. Note this covers the part that runs *on the callback thread*, which is easy to miss when a handler dispatches its real work to an executor: `ManagementCommandHandler`'s handlers wrapped the closure they hand to `_submit` but not their own `message.payload.decode()` (raises on a malformed payload) or the `_submit` call itself (raises `RuntimeError` once the executor is shut down). Those are guarded centrally in `_sub()`, which wraps every handler as it is registered — including in the record replayed on reconnect — so a handler added later cannot forget. Every other callback carries `@never_raises(log, what)` (`nibe_utils.py`), which logs the exception with a traceback and swallows it, or is a single `try`/`except Exception` of its own; `tests/test_architecture_rules.py` checks that every callback registered with paho is one or the other.
- The main thread and paho network thread share `EntityManager` state. Accesses that must be atomic use the locks already embedded in the data structures (`threading.Lock` on the point registry dict).
- The registry watcher holds no reference to the paho client — all MQTT publishing from registry events goes through `EntityManager`, which holds the client reference.

**Locks in use:**

| Lock | Owner | Guards |
|---|---|---|
| `EntityManager._em_lock` | `nibe_entity_manager.py` | `last_states` writes from the poll loop and the write executor, and every change to `mqtt_enabled_points`, `active_dynamic_points` and `_wanted_points` after startup — enable and disable, mode switches, snapshot restores, dynamic changes (an `RLock`). Startup writes are the exception: see below |
| `EntityManager._post_write_lock` | `nibe_entity_manager.py` | `_window` (a `ScanWindow`) and `_late_tail` (a `LateTail`), each replaced whole — never changed in place — by the poll loop, the write executor and Force Poll on the management executor, so a reader always sees one consistent window. Every assignment to either is made under it (reentrant, since `_start_late_tail` takes it and is also called with it held), and the poll loop ends a late-arrival period only if it is still the one it read (`_late_arrival`), so a period a write began meanwhile is kept |
| `LRUCache` internal lock | `nibe_caching.py` | `_point_string_cache` / `_entity_type_cache`, mutated from both the poll thread and the write/management executors |
| `HAEntityRegistryWatcher._registry_map_lock` | `nibe_ha_integration.py` | `_unique_id_map`, read by callbacks dispatched off the registry watcher's WebSocket thread while the watcher itself mutates it |
| `_regen_timer_lock` (closure-local) | `nibe_lovelace.py`, `_on_enabled_state_change_factory` | the debounce `threading.Timer` reference, to prevent concurrent enable/disable events from orphaning a timer |
| `_menu_dashboard_lock` | `nibe_lovelace.py`, `_setup_menu_dashboard` | one menu dashboard build at a time, and `_last_saved_menu_fingerprint` |
| `EntityManager._pending_writes_lock` | `nibe_entity_manager.py` | `pending_writes`, the pending-write guard (§5.2) |
| `EntityManager._write_queue_lock` | `nibe_entity_manager.py` | `_write_queue_depth`, the count of writes submitted and not yet finished |
| `EntityManager._bulk_fetch_lock` | `nibe_entity_manager.py` | one `_fetch_bulk_data` at a time. Taken without blocking: a second caller (Force Poll) logs "Bulk fetch skipped" and returns `False` |
| `EntityManager._active_entities_lock` | `nibe_entity_manager.py` | `active_entities_by_id` |
| `EntityManager._snapshots_lock` | `nibe_entity_manager.py` | the read-modify-write of `snapshots.json`, so two snapshot commands can't overwrite each other |
| `EntityManager._suppress_lock` | `nibe_entity_manager.py` | `_suppress_enabled_state_depth`, the counter that holds back the enabled-state publish during bulk changes |
| `EntityManager._mgmt_subscriptions_lock` | `nibe_entity_manager.py` | `_mgmt_subscriptions`, the handlers replayed after a broker reconnect |
| `EntityManager._availability_lock` | `nibe_entity_manager.py` | `_availability_sent`, together with the publish it records: "compare with what was sent, publish, record" is one step (`_publish_availability`), because the poll loop, the write executor, the management and watcher threads and the paho thread's reconnect (`republish_availability`) all do it, and a record made late by one could otherwise contradict the message another published in between, leaving a retained "online" that the next poll sees nothing to correct. Reentrant |
| `NibeApiClient._lock` | `nibe_api.py` | one logical request in flight, retries included (§4.2) |
| `HAEntityRegistryWatcher._ws_lock`, `_refresh_timer_lock` | `nibe_ha_integration.py` | the current WebSocket handle, and the debounce timer for registry refreshes |
| `_menu_structure_cache_lock` | `nibe_lovelace.py` | `_menu_structure_cache`, read from several threads |
| `MqttDiscoveryPublisher._warnings_lock` | `nibe_mqtt_publisher.py` | the one-shot warning sets, whose check-then-add would otherwise warn twice |

**What `_em_lock` does not cover: the startup writes.** Before `initial_discovery_complete` is set, the three retained-state handlers (`on_active_dynamic_message`, `on_wanted_points_message`, `on_reclassified_points_message`, on paho's thread) add ids to `active_dynamic_points`, `_wanted_points` and `_binary_sensor_reclassified`, while the main thread's `discover_points` and `restore_from_mqtt` add to `active_dynamic_points`, `_wanted_points` and `_absent_at_startup`, none of them under the lock. That is safe because each handler returns at once when `initial_discovery_complete` is set (so paho writes nothing after startup), every one of these writes only adds ids (a union of the retained topic, the file and the broker's enabled list, so order does not matter, and each add is one atomic call under the GIL), a loop over such a set runs over a copy (`restore_from_mqtt` loops over `sorted(mqtt_enabled_points)` because an enable or disable command can arrive while it runs), and the file fallback for `_wanted_points` runs only while the set is empty, with the file written before the retained topic. Removing ids, or reading a set and then deciding, belongs under `_em_lock`; a new startup write must be an addition and keep the early return. A test pins the early return of those handlers, and another fails when a loop runs directly over one of these shared sets or tables instead of a copy. Lock order: `_em_lock` is the outermost lock, every other lock of `EntityManager` is taken inside it and none is taken while holding itself unless it is an `RLock`; a test builds the nesting from the code and fails on a cycle.

---

## 4. Module reference

### 4.1 `generate_nibe_mqtt.py` — entrypoint

The orchestration layer. Owns configuration parsing, startup sequencing, the poll loop, and clean shutdown. Contains no business logic.

`main()` delegates to four named functions:

- `_build_infrastructure(cfg)` — creates the API client and MQTT client, connects to the broker, and returns a `set_entity_manager` closure used to wire the entity manager into MQTT `on_connect` after it is constructed
- `_run_startup_sequence(...)` — assembles all subsystems, runs discovery and MQTT scan, applies the initial mode, starts threads, publishes snapshots
- `_poll_loop(em, pub, initial_mode)` — runs until `KeyboardInterrupt`; implements exponential backoff (5s × N, capped at 60s) and a bridge alert after 5 consecutive failures
- `_shutdown(...)` — drains executors with a 35-second hard timeout, publishes offline status, optionally clears retained MQTT topics (`NIBE_REMOVE_FRONTEND=1`). That 35s budget is *shared* across the write, management and test executors, so anything that blocks one of them uninterruptibly starves the rest: shutdown must first signal every long in-flight wait to stop. Three exist, and all are signalled before the drain begins — `abort_test_suite()` kills an in-flight test subprocess; `EntityManager.begin_shutdown()` breaks the learning-detection wait, which would otherwise hold the single write worker for the remainder of a 90s window; and that in turn calls `NibeApiClient.begin_shutdown()`, after which no new request is started and a pending retry is abandoned. Without the last one, a single logical request against an unresponsive controller runs two 30s socket timeouts with a backoff between them (~62s) while holding the client's serializing lock, so a second caller waits that long again before its own request even begins. Executor threads are non-daemon, so a wait that outlives the budget also blocks interpreter exit via Python's own atexit join, leaving the container to be SIGKILLed mid-shutdown rather than exiting cleanly.

**Configuration priority** (highest → lowest): CLI flags → environment variables (non-credential settings only, e.g. `NIBE_MODE`, `NIBE_LANGUAGE`, `NIBE_MODE_SWITCH_BEHAVIOR`) → `/data/options.json` → `/config/secrets.yaml` or `/homeassistant/secrets.yaml` → defaults.

**Device identity persistence:** `_derive_device_id()` builds the HA device identifier from the controller's serial number (`nibe_<serial>`) and persists it to `/data/device_id`. A later startup where the device is transiently unreachable (serial not available in that startup's API response) reuses the persisted id rather than falling back to the generic config default — without this, device_id flip-flops across restarts depending on whether that specific connection attempt happened to succeed, and every entity gets recreated under a different HA device identity each time, most visibly the Management device (published unconditionally at every startup regardless of whether point discovery succeeds), leaving the old one behind as an orphaned empty duplicate device in HA.

**Durability of `/data` fallback files:** every one of these files (`applied_mode`, `wanted_points.json`, `reclassified_points.json`, `snapshots.json`, `dynamic_point_map.json`) is read back with its parse failure swallowed as "no data", so a half-written file doesn't surface as an error — it silently discards whatever it held.

They are therefore always written via a uniquely-named sibling temp file plus `os.replace` (`nibe_utils.atomic_write_text`, which `DynamicPointMap.to_file` uses too), never by truncating the destination: `open(path, "w")` empties the file before the new contents land, and being killed in that gap is a real scenario, since the shutdown drain budget can exceed a supervisor's stop grace period. This is what makes the write-ahead ordering used by `_persist_applied_mode`, `_persist_wanted_points` and `_persist_dynamic_map` (file first, then the retained MQTT topic) actually hold — the file can only ever be one whole version behind, never empty.

The temp name must be unique per call rather than a fixed `path + ".tmp"`: none of the callers hold a common lock and they are reachable from the MQTT command thread, the management executor, the registry watcher thread and the poll thread simultaneously, so a shared temp path lets concurrent writers truncate each other's half-written file and rename the mixture into place — measured at roughly half of concurrent runs, alongside spurious `FileNotFoundError`s from one writer's `os.replace` consuming another's temp file.

**What this module does not do:** no entity type logic, no MQTT topic construction, no Nibe API calls outside of the startup sequence wiring.

---

### 4.2 `nibe_api.py` — NibeApiClient

All HTTP communication with the controller. Nothing in this module knows about MQTT, HA, or entity types. Callers receive plain Python dicts/booleans.

**TLS:** the controller uses a self-signed certificate. The client creates an `ssl.SSLContext` with verification disabled — there is no CA chain available for the controller's cert.

**Authentication:** HTTP Basic Auth, Base64-encoded, sent as an `Authorization` header on every request.

**Retry policy:** one automatic retry on transient errors with full-jitter backoff (`random.uniform(0, min(2.0s, 10.0s))`). Full jitter prevents correlated retries if multiple callers hit the same transient failure simultaneously.

**One request in flight, writes included:** `request()` holds `self._lock` for each logical request (retries included) so the controller never sees overlapping requests — added after GitHub discussion #2 traced connection drops to overlapping load. The write paths (`write_point`, `reset_notifications`, `write_device_mode`) can't use `request()` (no retry, and they need the raw `HTTPError` to log the controller's own error body), and used to call `urlopen` directly, so writes and management actions bypassed that lock entirely and could overlap the poll thread's bulk fetch. They now send through `_urlopen_serialized()`, which holds the same lock, and refuse to start once `begin_shutdown()` has been called, same as `request()`.

**Writability (`is_writable_point`):** a point is writable if it is a holding register (or a REST-only `MODBUS_NO_REGISTER` point: 32824 and 32825, power limitation), never by the firmware's `isWritable` flag — it disagrees with the register type for 17 holding registers, 3478 "Reset alarm" among them (see docs/known-firmware-quirks.md). `write_point` used to refuse those locally, so 4064's select and 3478's button failed every time without the controller being asked; now the controller's own per-point verdict decides (it accepts 4064 and answers 3478 with HTTP 400). Judged per REST point: an input and a holding register can share a Modbus register number. `SAFETY_READ_ONLY_POINTS` overrides it: the registers DOCS.md lists as intentionally unexposed (55749, 55884, the manual hourly prices, 4030 "More hot water (Number of minutes)" and 3478 "Reset alarm", which the controller answers with HTTP 400, the inverter triggers 257, 4908 and 4909, the service functions 3754 "Activate forced control" and 22150 "Heat pump test silent mode", 1948 "Holiday function status", and 4084 "Max step internal additional heat", a value the controller keeps itself) are never writable and are classified as read-only sensors, before any other detection. That boundary used to rest on `isWritable`, which never covered 55884 or the manual hourly prices.

**`write_point` range check:** `min == max` is this firmware's "no bounds declared" convention for every entity type, so the check is skipped in that case — not only when the entity's `is_degenerate_range` flag is set, which only `build_number_config` ever sets. Before, switches and buttons reporting `min=max=0` (3754 "Activate forced control", 8982 "Away mode status", 12392/12393, and 3478 "Reset alarm" until it became read-only) had every write of 1 rejected locally as "above maximum 0": they could be switched off but never on, and 8982 is overridden to a switch precisely because of that bogus maximum (3754 was too, until it became read-only).

**Known firmware deviations from the documented API spec:**
1. `GET /points` returns `"value"` where the spec shows `"datavalue"`
2. `PATCH /points` returns the full point object rather than `{"variableId": "modified"}`
3. `GET /points/{id}` returns HTTP 404 for inactive dynamic points (undocumented — treated as `None` return)

**`write_device_mode()`** uses lowercase JSON body keys (`"aidmode"` / `"smartmode"`) matching the URL path segment. This is confirmed working on firmware 4.12.6 — the spec is ambiguous about case.

**What this module does not do:** no MQTT, no entity management, no HA notifications.

---

### 4.3 `nibe_entity_detection.py` — pure classification functions

Stateless pure functions and lookup tables. No I/O, no state, no imports from the rest of the bridge. Every function is trivially unit-testable in isolation.

**Entity type detection (`detect_entity_type`):** the firmware metadata can't decide everything, so the order is fixed.

1. `SAFETY_READ_ONLY_POINTS`, the registers the bridge never writes, are read-only sensors.
2. `ENTITY_TYPE_OVERRIDES`, the hand-kept table of confirmed exceptions, wins over what follows.
3. A holding register is a setting. A text register gets a text entity; a point with a manual `VALUE_MAPPINGS` entry, or a firmware `description` that lists at least two values, is a select; a 0–1 `u8` register without a unit is a switch; anything else is a number.
4. An input register is a sensor, or a `binary_sensor` when `_is_auto_binary_sensor` says so: `u8`, 0–1, no unit, not writable, not in `_BINARY_SENSOR_EXCLUSIONS`, a mapping (if any) of exactly 0 and 1, and a description of at most two values.

The firmware gives no signal that tells a two-state boolean from a two-value enum, so the binary-sensor rule has two backstops. `_BINARY_SENSOR_EXCLUSIONS` lists the multi-state registers found so far, and the entity manager reclassifies a `binary_sensor` as a sensor on the first value other than 0 or 1 (`_reclassify_binary_sensor`), which is a new entity id in Home Assistant. Registers the rule can't reach (holding registers, other sizes) are set in `ENTITY_TYPE_OVERRIDES`.

**Value labels (`get_value_mapping`):** the manual `VALUE_MAPPINGS` table first, then the values the firmware's `description` lists (in the language asked for), then `INPUT_ONLY_LABELS`, which applies only to an input register without a unit.

**Divisor handling:** all firmware values are integers. `divisor` converts them to display values (`raw / divisor`). `divisor: 0` is treated as 1 (firmware quirk). Only four divisors appear in practice: 1, 10, 60, 100.

**Enum-description parsing:** firmware `description` strings encoding value→label mappings (e.g. `"0 = Off, 1 = Active"`) aren't consistent about separator — most registers use `'='`, some use `':'` instead, and at least one mixes both within the same string. `_split_mapping_part()` tries `'='` then `':'` per comma-separated segment (not per whole string) so a mixed description parses every pair correctly. Both `parse_description_mapping()` (value display) and `_detect_holding_entity()`'s `select`-vs-`number` classification call through this shared helper — they used to be two independent ad-hoc `'='`-only checks, which meant a colon-only register's *value* could translate correctly while its *entity type* still didn't.

**`VALUE_MAPPINGS` translation:** `VALUE_MAPPINGS` itself is hand-maintained, English-only value→label tables for registers the firmware's own `description` string doesn't enumerate cleanly enough for `parse_description_mapping()` to use — entirely separate from the `language` config option's `Accept-Language` header, which only affects labels the *firmware* returns, not this file's own hardcoded ones.

**`INPUT_ONLY_LABELS`:** a second, smaller table of the same kind for points that are not in the reference dumps, so their register type and unit are unknown here (read-only status points from the firmware's value lists). `get_value_mapping()` takes the controller's own `description` when it lists values (it is in the language asked for) and uses an entry only when the point's metadata does not say holding register and gives no unit; otherwise the point stays as it was. A holding register would otherwise get text published into a number or switch entity, and a unit or state class on a text sensor makes Home Assistant reject every state update. Its labels are translated like `VALUE_MAPPINGS`'s and its points have `MAPPING_STATUS` entries.

Since `nibe_entity_detection.py` must stay pure, translating these labels happens one layer up: `generate_nibe_mqtt.py`'s `main()` loads `translations/<lang>.yaml`'s `value_mappings:` section once at startup via `_load_value_mapping_translations()` (`nibe_entity_manager.py`) and passes the resulting `{english_label: translated_label}` dict into both `EntityManager` and `MqttDiscoveryPublisher`/`build_select_config()` (`nibe_discovery_config.py`), which look up each `VALUE_MAPPINGS` label through it (falling through to the original English label on any miss) wherever it's published or parsed back from a write — `sensor` state, and `select`'s state, options list, and command round-trip.

Only the thirty-one languages with an existing `translations/<lang>.yaml` file get a `value_mappings:` section at all; any other configured language falls back to the English labels, the same fail-safe behavior as an unsupported REST API language code.

The translations follow NIBE's own wording wherever NIBE has one: the controller's value descriptions in that language (local dumps for de, nl and sv) and the myUplink cloud's option lists (all eleven languages, for the labels of 55000, 10897, 14952 and 2500), the most common wording winning, and after those NIBE's installer manuals (SMO S40, VVM S320 or S1155, the newest edition on file per language): the option lists of their menus, e.g. 4.1's operating modes, and the SG Ready section's names for the four states, with the word for "mode" left out as in English. Labels of read-only status points (`INPUT_ONLY_LABELS` and the labels added with it) follow the controller's own wording in each language where it is a full word; where it is only a display abbreviation, or would collide with another label in that language, the earlier wording stays, and a label with no text there stays English.

Romanian, Estonian, Russian, Hungarian, Slovak, Lithuanian, Latvian, Slovenian, Bulgarian and Ukrainian (ro, et, ru, hu, sk, lt, lv, sl, bg, uk) have their files from their manuals alone — the VVM S320 and SMO S40 installer manuals from NIBE's own country pages and document search: only the labels those manuals name are translated, and the cloud labels stay English. A label taken from a menu is the menu's text exactly, abbreviations included (Norwegian "Bare till.varme", French "Rad. + pl. chauff."): the controller abbreviates because the full words don't fit its screen, and the bridge shows what the screen shows.

Bosnian, Croatian, Faroese, Greek, Icelandic, Portuguese, Serbian, Albanian and Turkish (bs, hr, fo, el, is, pt, sr, sq, tr) have their files from the controller's own language catalogue (firmware 4.15) where it words a label as a full word, and otherwise from hand translation; their settings page text is hand-translated too, so a native speaker's fixes are welcome. Serbian is in the Latin script, as the controller shows it.

On/off and the cloud labels keep their source's wording rather than a menu's (Spanish "Off" is not the menu's "Desc."), and one exception keeps the bridge's own word: wordings that would give two labels the same text (German "Aktiv" for both Active and Running), which `test_value_mappings_translations_are_unique_within_each_language` refuses.

**Description and range can contradict each other.** A register's `description` may enumerate more options than its declared `minValue`/`maxValue` admits. The ECS "External adjustment input" registers (14318-14325) describe three options — `0: Zones, 1: Climate system, 2: Profile` — while declaring `maxValue: 1`. `detect_entity_type()` classifies them as `select` and `parse_description_mapping()` yields all three, so the published entity offers an option the register will refuse.

This is deliberately left alone rather than filtered against the declared range. NIBE's range metadata is demonstrably not authoritative — 4.13.12 alone moved three `maxValue`s and dropped one `minValue` tenfold — so a description enumerating a third option is at least as likely to be right as the bound that excludes it. The two failure modes are not symmetrical: dropping a valid option silently removes a function the user has no way to reach, whereas keeping an invalid one fails safely, since the controller rejects the write and `optimistic: false` leaves the entity showing its real value.

**Per-point override tables (`UNIT_OVERRIDES`, `DIVISOR_OVERRIDES`, `RANGE_OVERRIDES`, `DEVICE_CLASS_OVERRIDES`):** the firmware's own self-reported metadata is trusted by default, but a handful of confirmed exceptions need correcting per-point. `DEVICE_CLASS_OVERRIDES` is there for a sensor's device class and has no entries at present.

`UNIT_OVERRIDES` corrects only a displayed unit label (e.g. a switch firmware wrongly declares `unit: '%'` on); `DIVISOR_OVERRIDES` (paired with `apply_divisor_override()`) corrects the actual scale of a value, for the rarer case where the label is right but the number itself is wrong by a fixed factor — since this changes real math rather than just a string, it must be applied at every point a fresh metadata dict enters the system (`EntityManager._index_point` at discovery, `EntityManager._fetch_bulk_data` every poll), not just once downstream.

`RANGE_OVERRIDES` corrects a declared raw `minValue`/`maxValue` the same way (3702's minimum is a factor of ten too low); `apply_metadata_overrides()` applies it together with the divisor override at both entry points, and to the single-point response `_force_readback` publishes after a failed write, so the corrected bound reaches HA's number range, `write_point`'s own range check and the readback alike.

See [`docs/known-firmware-quirks.md`](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/known-firmware-quirks.md) for the full catalog of *why* each entry exists — evidence, confirmation source, and the GitHub issue/release where it was fixed.

**`clean_string()`** strips `U+00AD` soft-hyphens that the firmware embeds in register titles. These are invisible in most editors but corrupt entity IDs if not removed.

**Mode sets** (`ESSENTIAL_POINTS`, `UPLINK_POINTS` for the `monitoring` mode, `ADVANCED_POINTS`, and `MENU_POINTS`, which is filled at startup from the menu structure) are `frozenset[int]` values, collected in `MODES`. `all` uses `None` as sentinel, replaced at runtime with the full discovered point list. `none` is an empty frozenset.

**`UNSET_AT_MAX_POINTS`** are the points whose register maximum (2147483647) means "never set": the 24 manual hourly prices. The entity manager publishes such a reading as unavailable.

**What this module does not do:** no I/O, no state, no side effects of any kind.

---

### 4.3a `nibe_system_detection.py` — pure system detection

Names the connected system from the controller's own type codes: point 2527 (the controller, "Heat pump type (EB100)") and point 2471 (the heat pump, "Heat pump type (EB101)"). Labels come from the `VALUE_MAPPINGS` tables in `nibe_entity_detection.py`; `HEAT_PUMP_TYPE_FAMILY` and `CONTROLLER_TYPE_FAMILY` say which family a code implies. An SMO S40 (40) is deliberately not in the second table: it can sit with air/water or ground-source units, so only the heat pump code (or a controller with the heat pump built in, such as the S1155) decides.

`detect_system()` returns the labels, the family (heat pump code, then controller code, then the family of the model name, else `None`, meaning "do not filter menus") and any code that is present but has no label. `family_from_model_name()` is the model-name rule that `_detect_controller_family` used to be. `nibe_lovelace.py` uses the family when it builds the Menus dashboard, from the bulk data at that moment. `nibe_ha_integration.update_system_detection()` publishes the "Detected System" sensor each poll and sends one persistent notification per set of unknown codes (id `nibe_unrecognised_system`), dismissed once they are recognised.

When the API sends no product name, the Management device's Model (`MqttDiscoveryPublisher._management_model`) is the detected system's text instead of "Nibe S-series", an unknown code shown as `unknown type N`; the management configs are republished when that text changes. Until a poll has returned data (`MqttDiscoveryPublisher.system_checked`) there is neither, and both devices are sent without a Model, so a restart leaves the one Home Assistant holds instead of putting the generic one over it. The data entities' device follows it the same way (`MqttDiscoveryPublisher._entity_device`: the API's own name wins, else the detected system) and also shows the firmware of the controller (point 2509) and the heat pump's outdoor unit (2453) as `sw_version` (`firmware_label`, `EntityManager.firmware_versions`), so when the system or a version changes `update_system_detection` has `EntityManager.republish_entity_devices` send every active entity's config again (a config whose content is unchanged is not sent). The Management device shows the bridge's version as its firmware and names the data entities' device as its `via_device`.

The dashboard remembers which family it was built for (`EntityManager.menu_dashboard_family`). If a later poll's detection names another one, as when the first build ran before the codes were read, `update_system_detection()` regenerates the dashboard once through the same callback as the Regenerate Dashboard button. Nothing is held back: an unknown family builds the unfiltered dashboard, which is the safe superset.

The startup point set `MODES['menus']` is still built from the model name alone, before any type code has been read. For a controller whose name is not recognised it is therefore the unfiltered set, a superset of what the dashboard shows; points that exist only on the other family's hardware are not on the controller, so no entities are created for them.

---

### 4.4 `nibe_entity_manager.py` — EntityManager

The largest module and the core of the bridge. Owns the full lifecycle of every data point as a HA entity.

**Point registry:** all discovered points are indexed by `variableId` in a dict. It is populated at startup via `discover_points()`. A point that first appears in a later poll is classified and added by `_index_static_point`, unless it is a dynamic point, which is handled separately (see below).

**MQTT-first state:** retained discovery configs in the broker are the single source of truth for which entities are enabled. On restart, `scan_mqtt_discovery()` reads these back rather than keeping a separate state file. This means the bridge survives restarts without losing user customisations.

**State publishing:** a state is published when it differs from the last one published for the point (`last_states`), by however little: the firmware's `change` metadata is a setting's step, not a publish threshold (the controller shows the THS-10, `change` 5, in 0.1 °C steps). An unchanged state is never republished: it is retained and HA keeps it until a new one arrives. It used to be republished every poll interval, on the reasoning that HA needed repeats for continuous history (it doesn't); with menus mode's ~900 entities that, together with the per-poll availability repeats, was about 1,150 messages a poll — 176 in three minutes now, against 13,859 before, measured on the e2e stack. `force` (the readback after a failed write) always publishes, and so does a point not in `_state_sent` — the points published since the MQTT connection was made, cleared by `resubscribe_all`, so the poll a reconnect forces resends every state (the broker may have lost its retained messages). Trade-off: HA's "last reported" timestamp no longer advances while a value stays the same — availability, not that timestamp, says whether the bridge is alive.

**LRU cache (`LRUCache`, defined in `nibe_caching.py`):** entity type classifications and point string representations are cached in an `LRUCache(max_size=2000)` to avoid recomputing on every poll cycle — see §4.4a.

**Pending write guard:** when a write command is dispatched, the affected point is marked "pending". State publishes for that point are suppressed until the API confirms the write or the guard times out. This prevents the HA UI from flipping back to the old value while the write is in flight. `optimistic: false` is set on all writable discovery configs for the same reason.

**Entity ids changed by a type change (`_report_entity_id_changes`):** a point whose entity type changes is a new entity in Home Assistant, under a new entity id, so automations and dashboards using the old one break silently. `publish_entity_discovery` appends `(point_id, old_domain, new_domain, title)` to the publisher's `type_changes` deque whenever it clears a stale domain; after every poll the entity manager drains it and, once no change has followed for `_ID_CHANGE_QUIET_S` and the registry watcher knows every new id (`entity_id_resolver`, set to `HAEntityRegistryWatcher.entity_id_for` at startup) or `_ID_CHANGE_MAX_WAIT_S` has passed, sends one notification listing old → new. The watcher starts after discovery, so for the startup republish that carries an update's type changes it can't supply the old id; it is then derived from the new one (HA generates both from device and entity name, differing only in the domain unless the user renamed the entity), and every line names the entity and point so a renamed one is still recognisable. For a runtime change (a binary sensor reclassified) the watcher's own old id is used.
**Firmware updates (`_check_firmware_update`):** an update is recognised by a changed version register (`_FIRMWARE_VERSION_POINTS`). Not watertight: 2509 holds the SMO S40's major.minor only (the full version, patch level included, is only in myUplink's cloud API as `firmware.currentFwVersion`), so a patch-only release goes unnoticed — 14 of NIBE's 69 releases, and since the local REST API exists (4.7.6, 4.8.7, 4.12.8) none changed a register. The third number is not a count within a minor (4.13 started at .12, 4.12.6 was followed by .8).

`/data/firmware_record.json` holds every static point's `firmware_fingerprint()` — register type, Modbus register, size, range, divisor, unit, with any value an override replaced put back (`apply_metadata_overrides` keeps the firmware's originals under `firmware_original`) — plus title and entity type for the entry's text, a checksum over ids and fingerprints only (`_fingerprint_checksum`), the version registers and the API language. Steady polls cost two comparisons: the point set, and a hash of the identities of the bulk data's metadata objects (`_fetch_bulk_data` replaces one only when its content changed).

A full comparison is due after either changes and once per process start, and runs once the point set has been unchanged for `_ABSENT_GRACE_S` — a restarting controller serves a partial list for about a minute that stays the same across several polls (4.13.12), so "same as the previous poll" would not do. With a version change it writes one changelog entry (`source: "firmware_change"`): a `note` naming the versions (`_format_version`), and the static points added, removed and changed. Without one, a changed checksum only renews the record: a setting, connected hardware or a patch-only release can't be told apart.

A different API language renews it silently too, since 17 units are localised ("DM" / "GRD MIN"). Dynamic points have a per-point section, compared the moment each appears with its last recorded fingerprint and kept while hidden: a setting shows or hides them but cannot change their description, so a difference is the firmware's — reported version change or not, in the next update entry or one of their own once the point set is stable.

Which dynamic points are present is recorded as well (`dynamic_present`): an update keeps the controller's settings, so at a version change the ones present before but not after count as removed and the newly present ones as added; between updates their presence is a setting and only renews the record. Every record write logs at DEBUG ("Firmware record written").
**State classes by point id (`UNITLESS_QUANTITY_POINTS`, `TOTAL_INCREASING_POINTS`):** HA treats a sensor as numeric, with a graph and long-term statistics, only when it has a unit or a state class. Most unitless sensors are codes (operating modes, statuses, alarm numbers, relay bitmasks) that read better as state bars, and titles follow the language setting, so no title rule can tell the two apart. The quantities are therefore an allow-list by point id, and `is_unitless_quantity()` gives those a `measurement` state class, unless value labels make the state text. An unknown point keeps its bars. The manual hourly prices (26817–26840) are left out: their format is undocumented and "no price" is the register maximum. Running totals (compressor starts, operating-hour counters) are a second list: `build_sensor_config` gives them `total_increasing`, so statistics show the increase per period. Countdowns and per-program timers with the same units stay `measurement`. See [`docs/known-firmware-quirks.md`](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/known-firmware-quirks.md) ("No sign of whether a number is a code, a quantity or a running total").

**Setting step (`change`):** a number's step in Home Assistant is the firmware's `change` metadata in display units (`change / divisor`): 5 at divisor 10 for the room setpoints, so 0.5 °C — the step of menu 1.1.1 on a live controller — and myUplink's `stepValue` for the same points is the same number. Without it (0 or missing), one raw unit. It is not a publish threshold: a measurement's resolution is its divisor, and every real change is published (see the Change bullet above).

HA enforces the step but a phone's number field has no arrows to show it (the field stays a box: a slider is too hard to set exactly), so the Nibe Menus dashboard shows every setting it can as a tile (`_setting_tile`): −/+ buttons (HA's numeric-input feature, which steps by the entity's own step) for a number, a drop-down for a select, a toggle for a switch, a press button for a button; a time has no tile feature and stays a row.

The tile is named by the menu's label and, for a setting with a factory default (`point_defaults`), shows the `default_status` attribute next to the state — only then, as the bridge publishes the attribute for those alone, and a tile asking for an attribute its entity never has is a dead reference (Spook reports them).

That attribute (`default`, or `✏️ default: 20 °C`; on/off for a switch and the option label for a select, translated) is the live form of the ✏️ badge, which is fixed at build time and so stayed after a setting was put back: `_process_and_publish_state` tells the publisher whether a setting differs from its `meaningful_default` (the same rule as the dashboard's "default: X"), and `update_default_status` republishes the attributes only when that flips.

A state that shows a label (a select, a sensor with a value mapping, the status sensor 2022) has a `raw_value` attribute with the number behind it: `_process_and_publish_state` calls `update_raw_value` right after the state, on every poll, and the publisher republishes the attributes only when the number changes. The attribute topic is separate from the state topic, so the number can arrive a moment after the label. Two values can share a label, hence the call is not tied to a state change.

Above each tile, in one vertical-stack so the masonry columns can never separate them, an info box carries its range, its step when that is more than one raw unit (`_build_point_steps`) and the setting's own note, followed by its tip and its warning (all three are shown, the warning closest to the control) — moved there from the section's card, so an explanation sits next to its control. Other settings keep the section-label row, ✏️ badge and all, with their callouts just above. The card's details panel shows a number's step.

**Value label confirmation (`MAPPING_STATUS`):** a hard-coded `VALUE_MAPPINGS` entry is only as good as its evidence, and many can only be checked on hardware the reference installation lacks. `MAPPING_STATUS` records per point whether its labels are `confirmed` (every value matched on a live controller, or given by the firmware's own description, or by its value list for a read-only point), `partial` (some values confirmed) or `inferred` (none confirmed, including entries of unrecorded origin from the initial commit). `mapping_status()` publishes it as the static `mapping` attribute — static, so HA's recorder stores the attribute set once — and as `mapping_status` in the card's metadata, where the details panel links inferred and partial ones to the `value_labels.md` issue template. Only sensors and selects are classified; HA shows binary sensors as on/off, so their 0/1 labels are never displayed. A status not in `MAPPING_STATUSES` is never published.
**Snapshot save/restore:** up to 10 named snapshots of the enabled entity set are persisted to `/data/snapshots.json`. Restore is blocked in `menus` and `all` mode (too many entities to restore safely). Flush mode replaces the entire enabled set; merge mode adds to it. A replacing restore (flush) also un-wants the points it excludes that are wanted but not enabled (`_excluded_wanted_points`) — points disabled after `_ABSENT_GRACE_S` of absence stay wanted so that their return re-enables them, which would otherwise undo the restored selection; a replace-mode switch in `apply_mode` does the same.

Known dynamic points are left to the dynamic path. A snapshot records the mode the bridge applied (`_applied_mode_known`, falling back to `/data/applied_mode`) — it used to read the file alone, which is missing wherever `/data` didn't survive (a reinstall), so snapshots were saved as mode `unknown`. The restore guard (no restore in menus/all mode) and the "available settings changed" notification's wording read the mode the same way; with the file alone, a restore in menus mode went ahead.

Every save/restore/delete command's outcome is published on the non-retained `nibe/browser/snapshots/result` topic and shown in the card — it used to be only logged, so a refused save (the 10-snapshot limit) or restore looked to the user exactly like a success. This restore-time flush/merge choice is independent of the `mode_switch_behavior` config option below — the two operate on different triggers (a snapshot restore action vs. an actual mode change) and don't interact.

**Mode reconciliation (`apply_mode()`):** called only on a fresh install or a detected mode change across a restart (never on an ordinary same-mode restart, so manual Entity Manager additions survive normal restarts). Reconciles the enabled set to the target mode's points, protecting active dynamic points from ever being disabled by a mode change — a dynamic point's presence is firmware-state-driven, not mode-driven, so switching modes never kills a live dynamic entity, and a dynamic point's appearance is never suppressed by the current mode either (only `mqtt_enabled_points` minus `protected` is disabled; new dynamic points are enabled unconditionally regardless of mode). Whether points outside the new mode's set get disabled at all is governed by the `mode_switch_behavior` config option: `replace` (default) disables them; `merge` never disables anything, only adds the new mode's points.

**Wanted points (`_wanted_points`, a reactive safety net):** complements `dynamic_point_map`'s predictive, controller-driven tracking (which only ever registers writable switch/select points as candidate controllers — an unbounded numeric register can't safely be probed exhaustively in learning mode).

A point that's dynamically tracked but not itself a switch/select (e.g. a `number`) can only ever be linked to its controller via the narrow post-write-scan-window path; if that window is missed — a change on the controller that `_controller_side_change` can't attribute (two switches changed in one poll, or an HA write pending at the time), or a point that only shows up after the late-arrival period — the point permanently falls back to being treated as an ordinary static point, and the generic "absent from bulk data" disable (`_update_entity_state`) has no memory of it ever having been wanted.

`_wanted_points: set[int]` (persisted to the retained `BrowserTopic.WANTED_POINTS` MQTT topic plus a `/data/wanted_points.json` file fallback) is a causality-agnostic set of every point explicitly enabled by the user via `enable_entity()`, `apply_mode()`, or `restore_snapshot()` — never by the dynamic-tracking machinery itself, or it would fight that mechanism's own lifecycle. `_reconcile_wanted_points()` runs after every bulk fetch and re-enables any wanted point that has reappeared but isn't currently enabled.

`restore_from_mqtt()` also backfills the set from `mqtt_enabled_points`, which matters more than it looks: the set was previously written only when an entity was *enabled*, while the normal restart path rebuilds entities from retained discovery configs without passing through that code — so after every restart the bridge ran with dozens of live entities and an empty wanted set, and the safety net could not fire for any of them. Anything in the broker's enabled list was enabled deliberately at some point, which is precisely what the set records.

A mode switch or snapshot flush explicitly un-marks the points it disables (an intentional override); the generic "absent from bulk data" disable explicitly does not (`remove_from_wanted=False`) — that's the whole point of the mechanism. It runs once on the first successful poll after startup, then on any successful poll whose point set contains an id the previous one didn't — judged by set difference, not size, since a point leaving and another returning in the same poll leaves the count unchanged.

A wanted point can only need re-enabling once it is back, so that is exactly as effective as running on every poll, without giving the poll loop a chance to fight a point left wanted while intentionally disabled. (Before, `_fetch_bulk_data` returned False for a successful poll with no dynamic change whenever any dynamic point was known, which `update_all_states` read as a busy lock — so on any install that had learned a dynamic point, a wanted point returning after the absence-grace disable was re-indexed but never re-enabled.)

**Absence is not removal (`_ABSENT_GRACE_S`):** disabling an entity is destructive — it clears the retained discovery config, so Home Assistant deletes the entity and with it the history and every dashboard, automation and template reference. A point simply missing from one bulk response is therefore *not* treated as removed by the firmware. `_update_entity_state` publishes `offline` immediately (honest and non-destructive: unavailable in HA, everything else preserved) and records the first miss in `_absent_since`; only after five continuous minutes of absence does it disable.

The reason is observed behaviour, not caution: during a 4.13.12 firmware update the controller served 1145 of its 1169 points for about a minute across four polls, and the previous immediate-disable path deleted thirteen entities — BT25 among them — which then returned a minute later with nothing left to attach to. The record is cleared the moment the point reappears, so a later gap starts its own full grace period instead of inheriting an expired one. It is also cleared whenever the entity is disabled (`_disable_entity_locked`): a disabled entity isn't polled, so its point reappearing could never clear it.

Re-enabling while the point is present clears it anyway (the enable publishes the current state), but re-enabled while the point happened to be absent again, the absence was measured from that stale first miss and the entity was destroyed on the next poll — narrow, but exactly the loss the grace period exists to prevent. A point disabled this way is also removed from `all_points_by_id`, with its card metadata cleared and a fresh point list published — the same cleanup as a dynamic disappearance.

Left indexed, the card kept listing it until the next restart, and `enable_entity`/`restore_snapshot` (which treat `all_points_by_id` as "exists in firmware") would create an entity for it that could only go unavailable again. It stays in `_wanted_points`: if it returns, `_fetch_bulk_data` re-indexes and announces it before `_reconcile_wanted_points` re-enables it. The same applies to an enabled point that is missing at startup: `restore_from_mqtt` can't rebuild it (no metadata), so it is kept — retained config untouched, marked wanted — and tracked in `_absent_at_startup`.

After each successful poll `_expire_absent_at_startup` untracks it if it has returned (the wanted-points reconciliation re-enables it), or clears its retained config once it has been absent for `_ABSENT_GRACE_S`. Before, such a point was simply dropped: the runtime grace path only covers active entities, so a point removed while the bridge was down stayed an unavailable entity in HA forever. That includes the 90s post-write window (`post_write_active`): only a point already known to be dynamic (in the dynamic map, or active) is taken for a dynamic disappearance there.

Any absent point used to be — a static sensor missing for one poll within 90s of any write (a controller restart, a partial response) was disabled on the spot, deleting its HA entity and history.

**Startup dynamic reconciliation runs before the MQTT scan.** `_reconcile_dynamic_points()` is called from inside `discover_points()`, before `scan_mqtt_discovery()` has filled `mqtt_enabled_points` from the broker, so that set is always empty there. When it decides a dynamic point is gone (absent from bulk, or no longer expected because its controlling switch changed while the bridge was down), `_clear_retained_discovery()` clears the point's retained discovery config even though it isn't (yet) known to be enabled — sweeping every domain in `_DISCOVERY_DOMAINS`, since the domain it was published under isn't known before the scan. Gating that clear on `mqtt_enabled_points` meant it never fired at startup: the scan then found the config, `restore_from_mqtt()` skipped it for having no metadata, and HA kept a ghost entity nothing would ever remove. `restore_from_mqtt()` also rebuilds the entity stats counts from zero, since points enabled before the scan were already counted once.

**Sentinel value handling (`_process_and_publish_state`):** two distinct forms, both resulting in `offline` (unavailable in HA) rather than a misleading state value, and both entirely separate from the absence/removal handling above — the point is present in the bulk response either way, just not carrying a trustworthy current value.

The first is a type-extreme sentinel (`-32768`/`65535`/`-2147483648`/`4294967295` for `s16`/`u16`/`s32`/`u32`) meaning "sensor not connected" — applies to every entity type, completely silent (no log), by original design: it's extremely common (any disconnected accessory sensor hits it) and always means the same understood thing.

The second, added when firmware-declared min/max bounds turned out not to be a formality (an unconfigured zone's "desired room temperature" reports `0` outside its own declared 5.0-35.0 °C range, which made HA's MQTT `number` platform reject the value and log a warning every poll), is scoped to `number` entities only — minValue/maxValue doesn't reliably bound other entity types (e.g. a `time` register's natural range routinely exceeds whatever small metadata range it happens to declare).

`0` is treated as this firmware's own recognised "unconfigured" convention and stays silent; any other out-of-range value doesn't match a known convention and logs one warning per `point_id` (deduplicated via `_range_warnings_issued`, the same set `nibe_discovery_config.py`'s own one-time build-time diagnostic uses) — worth a human's attention rather than assumed understood. A `select` whose value is none of its options is published `offline` the same way, with the same one-time warning: HA rejects such a state (warning every poll) and keeps showing the last valid option, so the entity claimed a setting the controller no longer had.

The next valid value brings it back.

**Data entities need the bridge's topic too:** each data entity's discovery config lists two availability topics with `availability_mode: all` — its own and `MgmtTopic.AVAIL`. The own topic carries the per-point decision (outage, sentinel, range, dropped total); the bridge topic carries the broker's last will, so a killed or crashed bridge (which cannot publish anything itself) turns every data entity unavailable at once. Before this only the management entities followed the bridge topic, and a kill left the data entities `online` with stale values. `entity_info["availability_topic"]` stays the own topic, which is what the bridge publishes to. `dev/e2e/tests/shutdown.spec.ts` kills the bridge and asserts Home Assistant shows the entities unavailable; `upgrade-path.spec.ts` covers the first start over the previous release's retained configs.

**Availability and cleared states are sent on change only (`_publish_availability`, `_clear_state_once`):** every entity's availability is retained, so repeating it changes nothing — yet each poll used to send every entity's `online` again, and a sentinel or out-of-range entity was sent `online` first and `offline` after, with its state cleared again: about 1,150 messages a poll with 909 entities, each one processed by Home Assistant (and each flip two state changes in its recorder). Measured the same from 1.2.6 to 1.3.0, so not a regression, just a cost. Now an entity's availability is decided once per poll — `online` is sent only after the sentinel, range and option checks have passed — and sent only when it differs from what was last sent on that topic (`_availability_sent`); a cleared state is cleared once until a valid value is published (`_state_cleared`). Both are forgotten when an entity is disabled and in `republish_availability`, which runs after a reconnect, when the broker may have lost its retained messages.

**Reclassification is persistent:** a `binary_sensor` observed reporting a value other than 0/1 is reclassified to `sensor` (`_reclassify_binary_sensor`), and the set of such points is persisted — retained `BrowserTopic.RECLASSIFIED_POINTS` plus `/data/reclassified_points.json`, loaded before discovery like the wanted-points set — and applied by `_get_cached_entity_type`.

It used to live only in memory, so after every restart (and every time a reclassified dynamic point reappeared) static detection made it a `binary_sensor` again: the restore deleted the `sensor` entity in HA to publish a `binary_sensor`, and the first poll reversed it — two entity deletions per restart. The reclassification also republishes the point's per-point card metadata (`nibe/browser/meta/{id}`) and the card's point catalog (below); without them the Entity Manager card listed the point as a binary sensor until the bridge restarted.

It updates the point's `all_points_by_id` entry as well as the entity's `point_data`: a poll without change detection re-indexes every point into a fresh dict, so the two are not necessarily the same object, and the catalog (built from `all_points_by_id`) went out still saying binary_sensor — caught by the e2e harness. The card itself now re-renders when an existing entity's type or title changes, not only its dynamic flag.

**Entity Manager card robustness.** Two card-side fixes from the same pass: a search no longer bypasses the type/status/writable/dynamic filters (a search match used to return before they were applied, so "Select All" — which selects the whole filtered list — could pick up entities the filters hid, and a bulk Disable then deleted them); and `setConfig()` on a live card, which Lovelace issues when it re-applies the card's config, now puts the rebuilt DOM back in step with the card's state (`_restoreViewState`: table redrawn, search/filter controls restored, the mobile filter panel kept as it was, an open changelog, snapshots or entity-details modal reopened) instead of leaving an empty table, blank controls over still-active filters, and a vanished modal — the likeliest cause of the intermittent changelog-modal failure in `sg-ready-dynamic-discovery.spec.ts`.

An open snapshots modal is also redrawn when the applied mode changes, since its "restore disabled in this mode" warning and disabled Restore buttons depend on it. `disconnectedCallback()` no longer resets `eventListenersSet`: Lovelace detaches and re-inserts card elements while it lays out a view, the shadow DOM and its listeners survive that, and `connectedCallback()` re-attached them to the same controls — every control got two handlers, so a column header sorted descending on its first click and never flipped back, the mobile filter toggle opened and closed in one tap, and Enable/Disable selected sent each command twice.

**The card's point catalog is kept current (`_point_catalog_changed` / `_flush_point_catalog`).** The card learns which points exist from two retained topics — `all_metadata` (every point's metadata in one message) and `point_list` (the ids) — plus per-point `meta/{id}` updates.

Home Assistant does not deliver retained messages to a freshly loaded card in any fixed order (observed against HA 2026.9: `all_metadata` arriving after `meta/{id}`), and `all_metadata` used to be published only at discovery, so whenever it arrived last its stale contents won — a reclassified point reverted to binary_sensor, and a point deindexed since startup could be re-added after `point_list` had pruned it.

Every runtime change to the point set (dynamic appearance/disappearance, absence-grace disable, re-index) and every reclassification now republishes `point_list` straight away and marks `all_metadata` dirty; `update_all_states` publishes it once at the end of the poll, so whichever topic arrives last is current. The deferral matters: `all_metadata` is about half a megabyte, and two of those call sites run once per point — an accessory install or a firmware update changes dozens of points in a single poll, and publishing per point would push that many half-megabyte messages through the broker into every open card.

**Changelog sequence (`_seq`):** the retained changelog history carries a `_seq` that the card uses to discard a stale retained replay — it ignores any history whose `_seq` isn't above the last one it applied. The bridge restarted that counter at 0 in every process, so a card left open across a bridge restart ignored every changelog update until reloaded. Loading the retained history at startup now continues the sequence from its `_seq`. The same handler also ignores any history below the last `_seq` this process published: the subscription stays active for the whole run, so the bridge receives its own publishes back, and the echo of an earlier publish arriving after a later one used to reload the older history over the newer — losing the latest entry for good with the next publish.

**Aid/smart mode cache:** `_publish_device_modes` serves aid/smart mode from `device_modes_cache` to avoid an extra device-info call every poll. The cache is refetched when dirty (set by the bridge's own mode writes and by Force Poll) and also whenever it is older than `_DEVICE_MODES_MAX_AGE_S` (5 minutes). Without that expiry, a mode changed on the controller itself or from another app never reached HA until the bridge restarted.

**The running-totals guard, as a diagram.** The paragraph below gives the reasons and the details.

```mermaid
stateDiagram-v2
    [*] --> Published
    Published --> Published: value at or above the last one<br/>(published and remembered)
    Published --> Held: value below the last one<br/>(entity shown as unavailable)
    Held --> Held: still lower, for less than _RUNNING_TOTAL_RESET_S
    Held --> Published: value back at or above the last one
    Held --> Published: lower for _RUNNING_TOTAL_RESET_S (15 min)<br/>accepted as a real reset and saved at once
    note right of Published
        Last values are saved at most hourly (_RUNNING_TOTALS_SAVE_S)
        and loaded at start (_load_running_totals), so a drop right
        after a power cut that restarted both is caught too
    end note
```

**Running totals (`_running_total_dropped`):** a restarting controller can serve 0 for a lifetime counter (docs/known-firmware-quirks.md), and Home Assistant takes any decrease of a `total_increasing` sensor for a counter reset, counting the whole total again in its statistics. So a sensor whose discovery config has `state_class: total_increasing` (`entity_info["is_running_total"]`, set by the publisher) is published unavailable — availability only, the retained state keeps the last value — while its value, divisor applied, is below the last one published, and published as usual once it is back. A lower value lasting `_RUNNING_TOTAL_RESET_S` (15 minutes) is accepted as a real reset. The last values are written to `_RUNNING_TOTALS_FILE` at most hourly (`_RUNNING_TOTALS_SAVE_S`; they only go up, so an older copy is still a safe reference for a drop to 0, and the flash isn't written every poll) and at once when a reset is accepted, and loaded before the first fetch at startup, so a drop right after a power cut that restarted both is caught too. Countdowns are measurements, never `total_increasing`, so they don't pass here.

**`baseline_point_ids` and re-learnability:** a point that first appears outside a post-write scan window, before its real controlling switch/select has ever been learned, gets indexed as a plain static point (`is_dynamic: False`) and added to `baseline_point_ids` rather than auto-enabled. The appearance-detection guard in `_fetch_bulk_data()` requires `point_id not in self.baseline_point_ids`, so `_update_entity_state`'s generic disable fallback discards the point from `baseline_point_ids` whenever it disables it (mirroring what the post-write-scan disappearance branch already did) — without this, a point that ever took this path would be permanently stuck unable to be routed through the dynamic-learning path again, even after a correct, HA-driven write to its real controller reopens a legitimate scan window.

**A switch changed on the controller (`_controller_side_change`):** a scan window is opened by an HA write, so a switch flipped on the controller's own display used to leave the points it shows indexed as static. Each poll, before the bulk response is processed, `_controller_side_change` compares the candidate switches/selects in `dynamic_point_map` against the previous poll's values in `bulk_data`.

When exactly one changed to a value not learned yet, no HA write is pending or queued, and no previously served point is missing other than a known dynamic one (a restarting controller serves a partial list with odd values), `_fetch_bulk_data` opens the same scan window an HA write does, for that point — bookkeeping only, nothing is written to the controller. It is opened in time for points arriving in that same poll as well as later ones (the firmware serves a switch's points about a minute after it changes), and turns change detection on for that poll even when no dynamic point is known yet.

Each (point, value) opens at most one such window per run, so a switch the controller flips by itself can't keep the poll loop at the window's 5 s interval. A window already open for an HA write is left alone. The changelog entry it produces carries `triggered_by.changed_on: "controller"`, which the card shows as "set on the controller to".

**The scan window's life, as a diagram.** The paragraphs below give the rules and the reasons: what a window records, when it is ambiguous, and what happens after it ends.

```mermaid
stateDiagram-v2
    [*] --> Idle
    Idle --> Open: HA write to a switch or select with an unlearned value<br/>or a controlling one (_open_post_write_scan)
    Idle --> Open: a switch is flipped on the controller<br/>(_controller_side_change)
    Idle --> LateTail: HA write to a switch learned as showing nothing<br/>(tail starts after the 90 s)
    Open --> Open: new points appear<br/>(_publish_dynamic_changes records them<br/>under the window's value)
    Open --> Ambiguous: another switch changes<br/>(_other_switch_spoils_window)<br/>or the same switch gets a second value
    Open --> Ended: 90 s (_POST_WRITE_SCAN_S), polling every 5 s
    Ambiguous --> Ended: 90 s, nothing is recorded
    Ended --> LateTail: update_all_states starts _late_tail<br/>(180 s plus one poll) and calls<br/>_finish_learning_window
    LateTail --> Open: new points in a poll<br/>(_window_opened_by_poll)
    LateTail --> Idle: first use, value changes,<br/>another switch changes, or time runs out
    Idle --> [*]
    note right of Idle
        A window opened by a poll (_attributable_poll) needs
        no HA write pending or queued and no sign of a
        restarting controller
    end note
```

**Learning window (`_finish_learning_window`, `_wait_for_learning_window`):** an HA write to a value not learned yet opens a scan window carrying that value (`ScanWindow.learning_value`). Points appearing in it are recorded as they arrive (`_publish_dynamic_changes`), and the window remembers that some did (`saw_points`). When it ends, `update_all_states` hands it to `_finish_learning_window`. If nothing appeared, that records "shows nothing" for the value, together with the switch's known points still present.

Otherwise it leaves the value to a later write: when points appeared but weren't recorded under this value, when attribution was blocked (an API failure or a restarting controller in the window), or when shutdown cut the window short. The next write that would open a window of its own waits for it (`_wait_for_learning_window`, §3) and goes ahead as soon as the point set changes (`_release_learning_write`), after what appeared has been recorded. Waiting out the full window there made setting a point the switch had just shown wait up to 90 s. If a write to another switch takes the window over before it ends, the value stays unlearned too.

Up to and including 1.4.4, a separate loop on the write worker did this detection by comparing the point list's size, with none of `_attributable_poll`'s guards.

**What a window records (`recordable_value`):** a window remembers the value its switch was set to (`ScanWindow.value`: the value written, or the value seen on the controller). Points appearing in it are recorded under that value only while the controller still reports it. A second write to the same switch with a different value while the window is open makes the window ambiguous (`value` None), and nothing in it is recorded. Both rules are needed because the REST API's point list lags its values by up to a minute (docs/known-firmware-quirks.md). Turned on and straight off, a switch's "on" points can first appear when it already reads off. Before, they were recorded under whatever the switch read at that moment, so "off" was taught to show them too. They are still shown as entities; only the learned map is left alone.

**Another switch changing during a window (`_other_switch_spoils_window`):** when a switch or select other than the window's own changes on the controller while a window is open — one that could show settings, so not one learned as showing nothing — the window turns ambiguous the same way and a value being learned stays unlearned. Outside a window, `_controller_side_change` already refused to link points when more than one candidate changed; inside one, nothing looked, and a second switch's settings were recorded under the first. Found by `dev/e2e/tests/dynamic-learning-scenarios.spec.ts` (scenario F).

**Two disappearance routes:** during a window, a known dynamic point that goes missing is removed in `_fetch_bulk_data` (known dynamic ∩ active dynamic points) and, failing that, in `_update_entity_state` ((known dynamic ∪ active dynamic) ∩ enabled). They are not redundant. The first disables what it removes, so the second never sees those points. The second catches active dynamic points the map no longer knows (after Flush Dynamic Map) and enabled known-dynamic points missing from the active set.

**Points arriving after the scan window (`_late_arrival`):** the firmware serves the points a switch shows about a minute after it changes, but not always within the 90 s window. A window that ended before they came recorded "shows nothing" for the written value and — `record_outcome` infers a two-value switch's other value — for its other value too, so the switch was taken for one that shows nothing: case A1, never scanned again, its points indexed as static whenever they came.

Now every window that ends leaves a late-arrival period (`_late_tail`: point, value, until), lasting `_LATE_ARRIVAL_S` (180 s) plus one poll interval, at the normal poll rate. A write to a switch already learned as showing nothing (case A1), and a learned value set on the controller, open no window but leave the same period after 90 s, so a switch learned wrongly before is corrected the next time its points come.

In a poll during the period, points that are new — not served by the previous poll, not indexed, not known dynamic — open a scan window for that switch in that same poll, which records them as its points through the usual `_publish_dynamic_changes` path (`record_outcome` replaces the value's empty list and marks the switch controlling). The period ends at its first use, when the switch no longer has that value, or when another switch or select changes.

`_attributable_poll` holds the guards it shares with `_controller_side_change`: no HA write pending or queued (other than one to the period's own switch), and no sign of a restarting or updating controller — a previously served point missing other than a known dynamic one, a changed firmware version register (`_FIRMWARE_VERSION_POINTS`), or a failed poll (`_handle_api_failure`) block both for `_ABSENT_GRACE_S` and drop the period, since the points such a controller serves next are the firmware's.

**The two functions dynamic detection runs through, and their parts.** Each part is tested on its own in `tests/test_entity_manager_dynamic_parts.py`, in addition to the tests that drive the two functions as a whole.
- `_fetch_bulk_data()` fetches one bulk response and reads the scan window once for the whole cycle (`window_snapshot`): a write can replace it while the cycle runs, and re-reading it would credit this cycle's changes to the other write's switch. Outside a window, `_window_opened_by_poll` may open one: a switch changed on the controller, or points arriving late. Inside one, `_other_switch_spoils_window` may spoil it. Per point, `_update_bulk_entry` keeps `bulk_data` and the string cache in place. A point new since the last poll goes to `_is_dynamic_appearance`: it is dynamic in a window or when known dynamic; otherwise it is a permanent firmware addition, indexed as static (`_index_static_point`). `_dynamic_disappearances` lists the active known dynamic points that went missing. `_handle_dynamic_changes` marks `saw_points`, calls `_publish_dynamic_changes`, and releases a write waiting for the learning window when the point set changed. It runs even when the poll isn't detecting, because a write can open a window after the poll loop decided not to detect. `_note_api_success` clears the API-failure bookkeeping.
- `_publish_dynamic_changes()` builds one change event: `_add_appeared_points` indexes and enables, `_record_window_outcome` records under the window's value (only when `recordable_value` allows it), `_remove_disappeared_points` disables and deindexes, `_triggered_by` names the switch, and `_notify_dashboard_updated` sends the per-switch notification.

Both were once over 350 lines each and marked "do not refactor". The 2026-10 detection rewrite first moved their decisions into `nibe_attribution` (§4.4b), then split them into the parts above. In both stages the existing tests stayed unchanged as proof that behaviour stayed the same. The only exception was a test that read `_fetch_bulk_data`'s source, which now reads `_update_bulk_entry`.

**What this module does not do:** no raw HTTP, no MQTT topic string construction, no HA registry watching, no notification sending.

The MQTT protocol between the bridge and the Entity Manager card is documented in [`docs/card-api.md`](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/card-api.md).

---

### 4.4a `nibe_caching.py` — LRUCache

Extracted from `nibe_entity_manager.py`. A small, generic cache class with no knowledge of Nibe/HA/MQTT concepts.

**`LRUCache`:** a bounded-size, thread-safe least-recently-used cache. Each public method acquires an internal `threading.Lock` — required because `EntityManager` reads and writes it from both the poll thread and the write/management executor threads.

**What this module does not do:** no Nibe/HA/MQTT-specific logic — the class is generic and reusable.

---

### 4.4b `nibe_attribution.py` — pure attribution decisions

The decisions behind linking points that appear in a poll to the switch or select whose change made them appear: whether a poll may be attributed at all (`poll_verdict`, `version_changed`), which candidates changed (`changed_candidates`), what a change on the controller calls for (`controller_side_decision`), what a late arrival links (`late_arrival_decision`), and what the end of a learning window means (`learning_outcome`). Also the two state values `EntityManager` keeps for it, `ScanWindow` and `LateTail`, frozen so they are only ever replaced whole. No I/O, no state, no clock, no imports from the rest of the bridge: `EntityManager` gathers the inputs under its locks, calls these and applies the result, which keeps the hardest part of dynamic learning testable as plain properties (`tests/test_attribution.py`).

### 4.5 `nibe_mqtt_publisher.py` — MqttDiscoveryPublisher

Single source of truth for all MQTT topic strings and discovery config payloads. Builds and publishes HA MQTT discovery configs for every entity type the bridge supports.

**Topic ownership:** all fixed topic strings are defined as class attributes on `MgmtTopic` and `BrowserTopic` enums. No topic string is constructed outside this module.

**Discovery config structure:** each entity type (sensor, binary_sensor, switch, select, number, button) has a dedicated builder — now living in `nibe_discovery_config.py` (§4.5a) — that populates the mandatory and optional HA discovery fields. The builders use `optimistic: false` on all writable types to prevent HA from optimistically reflecting the command before the bridge confirms the write. This module calls those builders and owns publishing the results.

**Entity type changes:** when a point's entity type changes (a reclassification, or an override update between restarts), `publish_entity_discovery` clears the old domain's retained config, attributes and availability topics, and forgets the point's attributes hash as well as its config hash. The attributes payload is identical across the change, so keeping that hash made the new domain's attributes topic look already published, and the entity reached HA with no attributes at all.

**Debug-only entities:** `Flush Dynamic Map`, `Run Test Suite`, `Test Suite Result`, `Test API Connection`, and `Connectivity Check Result` are only published when `debug_mode=True`. When `debug_mode=False`, empty retained payloads are sent to those discovery topics so HA removes the entities. A full HA restart is required for the entity registry to reflect the removal.

**What this module does not do:** no HTTP, no entity lifecycle tracking, no threading.

For the full topic list and JSON schemas for every topic this module publishes, see [`docs/card-api.md`](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/card-api.md).

---

### 4.5a `nibe_discovery_config.py` — pure discovery config builders

Extracted from `nibe_mqtt_publisher.py`. Pure functions that build HA MQTT discovery config dicts — one builder per entity type (sensor, binary_sensor, switch, select, number, button).

**Why extracted:** keeps config-building testable in isolation from MQTT I/O, and keeps `nibe_mqtt_publisher.py` focused on publishing.

**Circular-import avoidance:** builders take topic strings as parameters rather than importing `EntityManager` or constructing topics themselves, since `MgmtTopic`/`BrowserTopic` (owned by `nibe_mqtt_publisher.py`) are the only source of topic strings project-wide.

**What this module does not do:** no MQTT publishing, no I/O of any kind.

---

### 4.6 `nibe_dynamic_map.py` — DynamicPointMap

A causal table recording which writable switch/select points cause dynamic points to appear or disappear in the firmware's bulk fetch response.

**Why this exists:** some Nibe operating modes expose extra registers only while active (e.g. manual-mode setpoints appear when the heating curve is switched to manual). Without the map, the bridge can only detect these by comparing two consecutive bulk fetches — slow and unreliable. With the map, a write to a known controlling point opens a scan window (90 s, polled every 5 s) in which the bulk fetch shows and hides its known dynamic points straight away, without any learning; a write to a point known not to control anything opens no window.

**Causal learning:** the map self-populates. On first observation of a write to a switch/select point, the bridge records the outcome (which dynamic points appeared or disappeared) as a `DynamicPointEntry`. A write to a value whose outcome is already known doesn't need to learn it again: the known dynamic points are routed as dynamic wherever they appear, in a window or outside one. `fetch_point()` isn't part of this; it only reads a point back after a failed write.

Both recordings — `_publish_dynamic_changes` when points appear in a window, and `_finish_learning_window` when a learning window ends with none — record, for the value, the points that newly appeared *plus* this controller's already-known dynamic points that are still present. `record_outcome` replaces a value's list, and a point shown under more than one of a select's values stays present when switching between them, so it never "newly appears": recording only new arrivals dropped it from the second value's list, and the next restart's reconcile then removed the still-live point as stale. When no points are shared, the addition is empty and nothing changes.

**`mark_absent_as_firmware_removed(bulk_point_ids)`:** the counterpart to `restore_from_bulk` — when a previously known dynamic point stops appearing in the bulk fetch response, it is marked as firmware-removed rather than left in a stale "active" state. Wired into `EntityManager.discover_points()`, which passes both methods every point in the startup bulk response (`bulk_data`'s keys).

It used to pass `baseline_point_ids`, which deliberately leaves known dynamic points out — so every entry for a switch/select that is itself dynamic was marked firmware-removed on every startup while the controller was serving it, and the restore could never clear it. Such an entry is skipped by `expected_active_dynamic_points`, so the points it shows stopped being expected: the startup reconcile deleted their live entities as stale, the dashboard stopped injecting them, and the select was never probed again.

Found by the e2e harness (`menus-nested-dynamic.spec.ts`), not by any unit test, since the unit tests' fake fetch filled `all_points_by_id` without `bulk_data`. Marking an entry whose point is genuinely absent at startup is still right — but such a switch/select is very often a dynamic one whose controller is merely off, and the startup was the only place an entry was ever restored.

So every successful poll now also calls `restore_from_bulk` (`EntityManager._restore_reappeared_map_entries`) and persists the map when an entry came back; before, a dynamic select hidden at the last restart kept having its learned outcomes ignored, was never probed and had nothing injected below it on the menu dashboard, until a later restart happened to catch it present.

**Persistence:** the map is serialised to JSON and kept in two places that `EntityManager._persist_dynamic_map()` writes together, the file first: the retained MQTT topic `nibe/browser/dynamic_point_map` (primary) and `/data/dynamic_point_map.json` (fallback, read at startup only when nothing came back from MQTT). The module touches the file only in `to_file` and `from_file`; it does no MQTT or HTTP.

**What this module does not do:** no MQTT, no HTTP, and file access only in `to_file` and `from_file`. Otherwise a plain data structure with JSON serialisation.

---

### 4.7 `nibe_ha_integration.py` — HA integration layer

Everything that talks to HA itself rather than to the Nibe device or the MQTT broker.

**`notify_ha()` / `dismiss_ha()`:** create and clear HA persistent notifications via the Supervisor REST API (`http://supervisor/core/api/services/notify`). Notification links use absolute URLs constructed by `_get_ha_base_url()` — relative `/local/` paths are intercepted by the HA frontend router and do not navigate correctly from notification cards.

**`_get_ha_base_url()`:** fetches `internal_url` / `external_url` from `GET http://supervisor/core/api/config`. Result is cached in a module-level global after first fetch. Returns `''` on failure so callers always get a string.

**`_get_ha_language()`:** same endpoint, cache/retry pattern, and empty-string-on-failure contract as `_get_ha_base_url()` above, but reads the `language` field instead — used by `load_config()` in `generate_nibe_mqtt.py` to auto-detect the Nibe REST API query language (the `language` config option) when it's left at `"auto"`. Deliberately a separate request/cache from `_get_ha_base_url()` rather than sharing one, so a failure or retry cooldown in one doesn't couple to the other.

**`HAEntityRegistryWatcher`:** a long-lived WebSocket subscriber to `ws://supervisor/core/websocket`. Subscribes to `entity_registry_updated` events and maintains a local cache of `unique_id → entity_id` mappings in `_unique_id_map`, guarded by `_registry_map_lock` (§3) since it is read from callbacks dispatched off the watcher's own WebSocket thread while the watcher mutates it. This replaces the previously required companion HA automation. The watcher handles the known HA behaviour where MQTT entity create/remove events omit `unique_id` from the event payload — on such events it schedules a debounced asynchronous full registry refresh.

For `remove` events specifically, that refresh alone isn't enough: a `remove` event still carries the stale `entity_id`, and something reading `entity_id_for()` in the meantime (most notably the menu dashboard regen, triggered off the same disable) can resolve the point to that stale id and bake it into a saved Lovelace config before the slower refresh completes — confirmed happening in the wild, with the dashboard save landing a second and a half before the correcting refresh did.

So the `remove` branch also does an immediate synchronous reverse lookup (scanning `_unique_id_map` by value, not key, since the event doesn't give the key) and deletes any entry pointing at that `entity_id` right away, closing the window instead of racing the async refresh. The scheduled refresh still runs afterward as a safety net.

`refresh_registry()` replaces every `nibe_` entry with the registry's current contents rather than merging into them — it used to only add or overwrite, so an entity HA no longer had stayed resolvable until the next watcher reconnect, and a refresh whose fetch was in flight when the remove event arrived could re-add the entry the reverse scan had just deleted. Non-`nibe_` entries are left alone, and an unsuccessful response changes nothing. `_on_entity_enabled()` / `_on_entity_disabled()` take a lock-protected snapshot of the map before resolving a point, rather than reading the live (potentially concurrently-mutated) dict.

A disable made in HA while the add-on was stopped — or while the watcher was disconnected — sends no event, so after every successful connect `_reconcile_user_disabled` handles every entity of the bridge's that the registry lists as `disabled_by: user` but the bridge still has enabled: a static one is mirrored (before, the card kept listing it as enabled while HA had it disabled), a dynamic one gets the event path's treatment below — re-enabled in HA, since the firmware controls it.

Dynamic entities used to be skipped, so one disabled while the add-on was stopped stayed disabled for good; once re-enabled the registry no longer lists it, so nothing repeats on later reconnects. With the controller unreachable at startup, a dynamic entity isn't in the enabled set yet (the restore skips points without metadata), so the check is also registered on `EntityManager._after_deferred_discovery` and repeats when deferred discovery completes and reactivates it — before, the one check at connect missed it and it stayed disabled in HA.

An entity it handles is dropped from `_user_disabled_entities`, so the second run doesn't repeat it off the same registry fetch. For a dynamic entity disabled in HA, the event path now clears `disabled_by` through HA's registry API (`_clear_disabled_by`, on its own short-lived Supervisor connection): it used to only republish the discovery config, which leaves registry state untouched (confirmed against HA 2026.9), so the entity stayed disabled in HA although DOCS.md promises the bridge re-enables it.

The registry event HA then fires for that re-enable is the bridge's own echo (`_self_reenabled`, recorded before the update is sent: the event reaches the watcher's own connection and can be handled before the update's response is read, which happens when the re-enable runs off the watcher thread), not the user re-enabling the entity — treated as one, it replaced the "dynamic entity disabled in HA" notification (same id) with a false "re-enabled via the HA entity settings" one.

Renames follow the same pattern: HA's registry `update` event never carries `unique_id` (for any integration — it isn't in HA's own event payload), only the new `entity_id` and `old_entity_id`, so `_apply_entity_id_rename` remaps by value immediately and, for one of the bridge's entities, schedules the menu dashboard regen. A rename of an entity the watcher hasn't mapped yet (its create event's debounced refresh still pending) matches nothing; the regen is then requested after that refresh (`_regen_after_refresh`), which brings in the new id, instead of being lost.

A rename doesn't change the enabled set, which is otherwise the only thing that regenerates that dashboard, so it used to keep the old entity_id — an "entity not available" row — until a restart. The same holds for a changed entity type (a select becoming a switch keeps its unique_id but HA gives it a new entity_id), so any registry refresh that maps one of the bridge's points to a new or different entity_id regenerates the dashboard too, as the Regenerate Dashboard button would.

**Management command handlers:** `ManagementCommandHandler` subscribes to management MQTT topics published by the card and HA buttons. Duplicate button presses while a test run is in flight are dropped silently via a `threading.Event` guard. Exit codes: `0` = passed, `-1` = timed out, `-2` = launch error, other = failed. The actual test-suite execution is delegated to `run_test_suite()` in `nibe_test_runner.py` (§4.7a).

**What this module does not do:** no Nibe API calls, no discovery config publishing, no entity lifecycle management.

---

### 4.7a `nibe_test_runner.py` — run_test_suite

Extracted from the `_handle_run_tests` closure in `nibe_ha_integration.py`. `run_test_suite(mqtt_client, notify_fn, dismiss_fn, get_base_url_fn, done_event)` runs the bridge's own pytest suite on demand (triggered by the "Run Test Suite" management button) and publishes the result.

**Dependency injection:** takes `notify_fn` / `dismiss_fn` / `get_base_url_fn` as parameters rather than importing `notify_ha` / `dismiss_ha` / `_get_ha_base_url` directly, avoiding a circular import back into `nibe_ha_integration.py`.

**What this module does not do:** no MQTT topic construction, no entity lifecycle management.

---

### 4.7b `nibe_connectivity_check.py` — run_connectivity_check

`run_connectivity_check(host, base_url, ca_cert_path, auth_header)` runs an independent `ping` + `curl` diagnostic against the configured Nibe controller, triggered by the "Test API Connection" management button (`ManagementCommandHandler._handle_test_connection`). Added to make "the bridge can't reach the device" reports diagnosable without needing SSH/terminal access to the HA host.

**Deliberately independent of `NibeApiClient`/`urllib`:** shells out to `ping`/`curl` rather than reusing the bridge's own HTTP client, so the check shares no code, bug, or misconfiguration with it — the result can genuinely distinguish "a bug in our client" from "a real network/TLS/credentials problem". When `auth_header` is supplied (the bridge's real, configured `Authorization` value) and a CA cert path is configured, the check exercises the exact same TLS verification mode and credentials the bridge itself uses, so it can tell a network failure, a TLS/CA failure, and a credentials failure (HTTP 401/403) apart from each other in one run.

**What this module does not do:** no MQTT publishing, no HA notifications (`ManagementCommandHandler` handles reporting the result, same separation as `nibe_test_runner.py`).

---

### 4.8 `nibe_lovelace.py` — Lovelace provisioning

All interaction with the HA frontend. Creates and maintains two dashboards and the companion card resource registration.

**Nibe Bridge dashboard:** created once on first start. Never overwritten — if the user deletes it, it is recreated on the next restart (every startup asks HA whether it exists; the `/data/lovelace_provisioned` flag no longer short-circuits that check, since it outlives a deleted dashboard and used to prevent the recreate entirely). Contains the Entity Manager card and management controls. Creating it takes two calls — `lovelace/dashboards/create`, then `lovelace/config/save` — and a dashboard that exists is not necessarily configured: if the save failed (a dropped socket, `_ws_call`'s deadline while HA is busy starting), every later startup used to return early on "already exists" and the dashboard never got its card, though in `none` mode that card is the only place to enable entities. So when the dashboard exists, the bridge also asks for its config and writes the card only when HA answers `config_not_found` (confirmed against HA 2026.9.1) — the state an unsaved storage dashboard is in. A config that exists, including one the user has customised, and a failed lookup are both left alone.

**Uninstall teardown (`remove_frontend`):** removes the card file and the debug test report next to it in `/homeassistant/www` (served unauthenticated at `/local/`; the report used to be left behind), the resource registration, the Nibe Bridge dashboard and the Nibe Menus dashboard (via `_remove_menu_dashboard`, on its own connection). The menu dashboard used to be left out, though DOCS.md lists it among what the option cleans up — and since the same shutdown clears every retained discovery config, a menus-mode uninstall left a dashboard of rows for entities that no longer existed.

**Nibe Menus dashboard:** rebuilt from scratch on every restart (and on-demand via "Regenerate Dashboard"). Mirrors the full SMO S40 installer menu structure from `menu_structure.yaml` (187 menus, ~1,070 settings). Dynamic points are injected below their controlling switch when active and removed when inactive. A known dynamic point is never rendered as a row of its own, only injected below a rendered row — so `_build_dynamic_injection` also nests chains: a controller's list carries the active points of any of its dynamic points that are themselves controllers, right after that point and with one more `↳`.

Every writable switch/select is tracked as a possible controller, dynamic ones included, and before this a point shown by a dynamic select was enabled in HA but appeared nowhere on the dashboard. Dynamic points are injected below their controller's row whether or not the controller itself has an HA entity: disabling a controller in HA changes nothing on the device — its setting stays, the bulk fetch keeps reading it, and the points it shows stay live, enabled entities with current values.

They used to be injected only below an enabled controller and vanished from the dashboard with it; the controller's row now reads "not enabled in HA · current value: X" (from `bulk_data`, `_build_controller_values`), which says why the rows below exist and that the setting can only be changed at the controller. An injected row shows the point's declared range — none when it declares `min == max`, this firmware's "no bounds declared" convention shared by about half of all points (it used to read e.g. "Fan speed · 0 – 0 %").

(A dynamic point whose controller has no row at all — not placed in `menu_structure.yaml` — is still not shown.) **Saved once per change.** A dynamic change used to save the same dashboard twice. The 2 s debounce merges only builds that haven't started yet, and the registry watcher's refresh, which maps the new entities about 5 s after HA creates them, schedules another build while the first is still waiting for the registry. Every save fires `lovelace_updated`, so open browsers reloaded the dashboard twice.

`_setup_menu_dashboard_lovelace` now remembers a fingerprint of the config it last saved (`_last_saved_menu_fingerprint`) and skips an identical save while the dashboard exists. A dashboard that has to be created, and the first save after a start, are always saved. `_menu_dashboard_lock` runs builds one at a time, so a build started earlier can't save after one started later (e.g. a switch turned off while the build for turning it on is still waiting). The duplicate build still runs its registry wait; the watcher's trigger stays, since it is what catches an entity_id change that leaves the enabled set alone.

**Menu links for the card.** After each build `_setup_menu_dashboard_build` publishes `nibe/browser/menu_links` (`MqttDiscoveryPublisher.publish_menu_links`): per point, the menus that list it and the view that holds each (`_build_point_menu_links`), so the Entity Manager card's Menu button can jump there. It works from `_shown_menu_structure` — the same family and accessory filtering the dashboard itself applies — and from the paths of the views the build really made, so a link never leads to a menu that is not there. `remove_menu_dashboard(publisher)` publishes it empty in every other mode, clearing what a menus-mode run left retained. The publisher keeps the last payload and `republish_retained_state` publishes it again, so a broker that lost its retained messages gets the links back on reconnect. Points added below a controlling switch (dynamic injection) are not in it.

Only ever built when `mode == 'menus'` — `EntityManager._publish_dynamic_changes()`'s HA notification checks the currently applied mode (`_read_applied_mode_from_file() == 'menus'`) before wording itself around this dashboard, falling back to pointing at the Nibe Bridge dashboard (provisioned in every mode) otherwise.

**Split menus (`split_submenus`) and subviews:** a top-level menu tagged `split_submenus: true` in `menu_structure.yaml` — currently menus 1, 4, and 7, plus submenu 3.1 specifically rather than its parent menu 3 — doesn't get flattened into one dashboard view. Instead `_build_view_specs()` turns it into a small "hub" view (its own description/warning/note/tip, plus a list of links to its own children — `_build_hub_children_card()`) and one further view per immediate submenu, each rendered fully on its own.

The flag isn't limited to top-level menus: `_find_split_descendants()` walks the rest of the tree looking for it on any submenu, letting one oversized branch (e.g. menu 3.1, "Operating info") be pulled out into its own view even though its parent (menu 3) isn't otherwise split — `_render_section()` leaves a short "jump to its own view" card (`_build_jump_out_card()`) where that submenu would have appeared inline.

Every view produced this way except the hub itself is marked `"subview": true` in the Lovelace config (requires HA 2024.8+) — it's left out of the dashboard's top tab strip and reached only via the hub's links, showing HA's native back-arrow in its header instead.

This exists because flattening a menu with hundreds of settings across a dozen submenus into one tab made that tab unusably long; it also means a cross-reference between two submenus of a split menu, written as "menu X.Y" in another submenu's text, becomes a real clickable link instead of same-page dead text (`_linkify_menu_refs()`/`_resolve_view_id()` resolve to the most specific known view id, not just the top-level one).

**Dashboard creation guard:** the check for whether the dashboard already exists requires a successful `lovelace/dashboards` list call. A failed list call is distinguished from "zero dashboards exist" — a failed call does not proceed to a creation attempt that would always fail.

**Regen debounce:** menu dashboard regeneration is debounced — rapid enable/disable operations queue a single regen rather than triggering one per entity change. The debounce is wired into `EntityManager` via a callback registered by `schedule_menu_dashboard_regen()`. The pending `threading.Timer` reference is guarded by `_regen_timer_lock` (§3) so that a cancel-then-replace under concurrent enable/disable events can never orphan a timer (the previous timer firing after being "cancelled" by a racing thread).

**Retry logic:** dashboard regen retries up to 3 times at 3-second intervals when active dynamic point entity IDs are not yet in the HA entity registry, handling the race between MQTT discovery processing and dashboard build. The registry-stability wait is a named helper, `_wait_for_registry_stable()`, extracted from `_setup_menu_dashboard`. The set of points it expects to resolve (`available_menu_points`) is built from `EntityManager.mqtt_enabled_points` — the live enabled set — not `all_points_by_id`, which also holds points that are indexed but not enabled and so can never resolve.

It used to hold firmware-removed points as well (the absence-grace disable didn't deindex them, see §4.4), so the wait plateaued a few points short of 100% on every run instead of ever reaching a genuinely complete count. Because that wait accepts a stable count at 70% completeness, it can exit with a just-enabled point still unresolved — HA's registry create event never carries `unique_id`, so the id only arrives through the watcher's debounced refresh, which usually lands after the regen reads entity ids.

So after the wait, if any expected menu or dynamic point is still unresolved, `_setup_menu_dashboard` does one synchronous `refresh_registry()` before building, instead of saving that row as "not enabled" with no retry (the retry above only re-checks dynamic points).

**`_ws_call()` timeout:** each WebSocket request/response call is bounded by an overall deadline (`timeout` seconds from the call, not per-`recv()`). Earlier versions reset a fresh per-`recv()` timeout on every loop iteration, which meant a peer trickling unrelated messages could keep the call alive far past its nominal timeout; the deadline now shrinks with elapsed time and the call gives up once it passes.

**Debug-only view:** an "Unplaced settings" tab is appended to the Nibe Menus dashboard only when `debug_mode=True`. It shows all firmware points not yet documented in `menu_structure.yaml`, grouped into writable/review, writable/series, and read-only sections. Points declaring `min == max` — this firmware's "no bounds declared" convention — are left out when read-only (status fields with nothing to adjust) but listed, with "no declared range", when writable: those are exactly what the tab exists to surface, and used to be skipped as well (point 6016 in the reference dump).

**What this module does not do:** no Nibe API calls, no MQTT publishing outside of resource registration, no entity lifecycle management.

---

### 4.9 `nibe_utils.py` — shared utilities

Shared helpers, so they aren't duplicated across modules: `fmt_ts(ts)` formats a Unix timestamp as a human-readable string; `TLS_COMPAT_CIPHERS` is the cipher string both the real connection and the connectivity check use; `atomic_write_text(path, payload)` writes a `/data` file through a unique temp file and `os.replace` (see "Durability of `/data` fallback files" in §4.1); `device_cert_name(ca_cert_path)` reads the configured `nibe_ca_cert` and returns the certificate's common name when it is a single non-CA certificate without a subjectAltName (the controller's own, which is then pinned), else None. No state, no imports from the rest of the bridge; `atomic_write_text` and `device_cert_name` are its only I/O.

---

## 5. Cross-cutting concerns

### 5.1 MQTT topic structure

Two namespaces:

**HA discovery** (`homeassistant/`): standard HA MQTT discovery topics. Discovery configs are retained. State and command topics are entity-specific.

**Browser/card** (`nibe/browser/`): bridge-specific topics consumed by the Entity Manager card. All retained except command topics. Key topics:

| Topic | Content |
|---|---|
| `nibe/browser/all_metadata` | Gzip-compressed JSON of all point metadata |
| `nibe/browser/enabled_state` | Current enabled/disabled state per point |
| `nibe/browser/dynamic_point_map` | Serialised DynamicPointMap |
| `nibe/browser/changelog/history` | Persistent changelog of dynamic point changes |
| `nibe/browser/snapshots` | Current snapshot list |
| `nibe/browser/bridge/status` | `online` / `offline` |
| `nibe/browser/bridge/alert` | Not retained: one JSON event per alert (`alert_type`, also as `event_type`, `severity`, `message`, `context`). Also the state topic of the Bridge Alerts event entity |

### 5.2 Pending write guard

When a write command arrives on a command topic:
1. The point is marked pending in `EntityManager`
2. The requested state is published right away (`_publish_requested_state`)
3. The write is dispatched to the write executor
4. Poll values for that point are held back until the controller reports the written value, so a stale one can't replace the requested state
5. On failure: the pending mark is cleared and the controller's own value is read back and republished (`_force_readback`); failing that, the next poll republishes it

The same flow as a diagram. The upper half is the write itself, the lower half is what each poll does with the pending entry (`_update_entity_state`). The dotted line joins them.

```mermaid
flowchart TD
    HA["HA sends a command<br/>(MQTT command topic)"] --> HC["_handle_command<br/>parse the payload"]
    HC -->|"payload invalid"| DROP1["dropped, logged"]
    HC -->|"value already set<br/>(not a button)"| DROP2["skipped as a duplicate"]
    HC --> PEND["pending_writes[point] is set<br/>poll values for it are held back"]
    PEND --> REQ["_publish_requested_state<br/>HA shows the requested value at once"]
    REQ --> SUB["_submit_write<br/>single-worker write executor"]
    SUB --> W["_handle_command_worker<br/>a switch or select that opens a scan window<br/>first waits in _wait_for_learning_window"]
    W --> API["write_point to the controller REST API"]
    API -->|"accepted"| OK["write counted as successful<br/>a switch or select opens or skips a scan window<br/>(see the learning window diagram)"]
    API -->|"rejected or no answer"| FAIL["pending entry removed<br/>error notification"]
    FAIL --> RB["_force_readback<br/>controller value is read and republished"]

    OK -.->|"every poll"| UES["_update_entity_state"]
    UES --> Q1{"pending entry<br/>for the point?"}
    Q1 -->|"no"| PUB["controller value published<br/>as usual"]
    Q1 -->|"yes"| Q2{"read-back equals<br/>the written value?"}
    Q2 -->|"yes"| CONF["confirmed by API<br/>pending entry removed"]
    Q2 -->|"no"| Q3{"older than _STALE_WRITE_AGE_S<br/>since the worker started it?"}
    Q3 -->|"yes"| Q4{"did the API accept<br/>the write?"}
    Q3 -->|"no"| HOLD["held back<br/>requested value stays shown"]
    Q4 -->|"no, the worker never returned"| EVICT1["WARNING: write executor may be stuck<br/>pending entry evicted"]
    Q4 -->|"yes"| Q5{"does the controller still<br/>read the pre-write value?"}
    Q5 -->|"yes"| EVICT2["INFO: the controller didn't keep the value<br/>pending entry evicted"]
    Q5 -->|"no"| EVICT3["INFO: adjusted by the controller,<br/>or the value moved on<br/>pending entry evicted"]
    CONF --> PUB
    EVICT1 --> PUB
    EVICT2 --> PUB
    EVICT3 --> PUB
```

Only a write that started and never returned is a warning. Where the API accepted the write but no read-back matched, the controller either kept its old value (4564 "More hot water" in hot water demand Large, where the function is unavailable) or changed it to something else (3823 "Max. internal additional heat" rounded to a heater step, 781 "Degree minutes" counting on): nothing the user can act on, so INFO.

`optimistic: false` in the discovery config keeps HA following the bridge's state topic rather than the command payload. The bridge publishes the requested state at once rather than after the write, because HA's toggle flips back when the state hasn't followed within two seconds, and the controller takes about 1.5 s, sometimes more, to accept a write: publishing only after it made a switch go on, off and on again.

### 5.3 Startup sequence

The configuration is parsed and MQTT connected before this (`_build_infrastructure`). `_run_startup_sequence` in `generate_nibe_mqtt.py` then runs, in this order:

1. Build the `EntityManager` and the `MqttDiscoveryPublisher`.
2. Load the menu structure and fill `MODES['menus']` (`MENU_POINTS`).
3. `discover_points()` — fetches all point metadata from the API.
4. Publish the management entities (and the initial device modes).
5. `scan_mqtt_discovery()` — reads the retained discovery configs back — then the startup action, chosen from whether entities exist and which mode was applied (`apply_startup_action`):
   - **apply** (a fresh install): enable the configured mode.
   - **restore** (same mode as before): `restore_from_mqtt()` rebuilds the active entities from the configs the scan found and republishes those whose hash changed.
   - **reconcile** (the mode changed): restore, then apply the new mode.
6. Publish the enabled set and the snapshots.
7. Start the registry watcher and the Lovelace provisioning thread. In `menus` mode the menu dashboard build is scheduled; in any other mode that dashboard is removed.
8. Publish the initial stats and device modes. The poll loop starts once the function returns.

Steps 3–5 happen before the poll loop starts, so HA always has a consistent entity set on app restart.

**What a reconnect and Home Assistant's birth message trigger, as a diagram.** The two paragraphs below say why each step is there.

```mermaid
flowchart TD
    CONN["MQTT connects or reconnects<br/>(on_connect)"] --> RS["resubscribe_all<br/>subscriptions replayed, _state_sent cleared"]
    RS --> RA["republish_availability"]
    RA --> RRS["republish_retained_state"]
    RS -.-> POLL["the poll a reconnect forces<br/>publishes every state again"]
    BIRTH["Home Assistant birth message<br/>online on homeassistant/status<br/>(_handle_ha_status)"] --> RRS
    RRS --> Q{"shutdown has begun?"}
    Q -->|"yes"| NONE["nothing is republished"]
    Q -->|"no"| RM["_resend_dynamic_removals<br/>clears the config of known dynamic points<br/>that have no entity"]
    RM --> ENT["each active entity<br/>forget_published_hashes, publish_entity_discovery"]
    ENT --> CAT["management discovery, the card's catalog<br/>and enabled set"]
    CAT --> REC["wanted and reclassified points, applied mode,<br/>dynamic map, snapshots, changelog"]
```

**Retained state is republished, not assumed.** The bridge treats its retained MQTT messages as the record of which entities exist (step 4 reads the discovery configs back), but retained messages survive a broker restart only if the broker persists them: Mosquitto doesn't by default, and even with persistence it saves only on a clean shutdown and periodically, so a crash loses recent changes.

Reconnecting used to restore only subscriptions, availability and states — after a broker lost its retained messages the card went empty, every entity vanished at Home Assistant's next restart, and the bridge's own next restart found no configs, took it for a fresh install and re-applied the mode, dropping manual additions.

`EntityManager.republish_retained_state()` now republishes everything the bridge keeps retained — entity discovery (bypassing the unchanged-config cache via `forget_published_hashes`), management discovery, the card's catalog and enabled set, the wanted/reclassified/applied-mode records, the dynamic map, snapshots and changelog — on every reconnect, and when Home Assistant's MQTT birth message (`online` on `homeassistant/status`) says HA has started, HA's documented convention for discovery publishers. On a broker that kept everything it sends the same payloads again.

It does nothing once shutdown has begun: with `remove_frontend`, shutdown clears every retained topic, and a reconnect landing in that window would otherwise put them all back.

**Removals are resent too.** An entity is removed by clearing its retained config, and the broker passes that empty message only to clients connected at that moment; it keeps nothing, since an empty retained message deletes the retained one. A Home Assistant that was reconnecting just then never hears of the removal, finds no config when it is back, and keeps the entity until it restarts. Dynamic points come and go with their switch, so `_resend_dynamic_removals()` clears the config (every domain, as `_clear_retained_discovery` does for a point whose domain isn't known) of each known dynamic point that has no entity and isn't enabled: first thing in `republish_retained_state()`, and at the end of `apply_startup_action()`, once the enabled set is in place (before that, an enabled point simply hasn't been restored yet, so `_enabled_set_restored` gates it). It holds `_em_lock`, which a point appearing holds while it publishes its config. Points removed in other ways (a mode change, a manual disable) aren't covered.

### 5.4 Alarm polling

Alarms use a separate fast poll (`_ALARM_POLL_INTERVAL = 10s`) independent of the main bulk poll interval. This is fixed and not user-configurable — alarm latency is safety-relevant and should not be degraded by a slow poll interval choice.

The "Active Alarms" HA persistent notification (`update_alarm_state`) is re-sent whenever the *set* of active alarms changes — not just on 0 → N — and dismissed when they clear. It used to be sent once and left alone while any alarm stayed active, so a second alarm, or one replacing another, only showed on the sensor. It is sent with a fixed notification id, so HA replaces it in place rather than stacking a new one. On the first successful alarm poll after a start, a zero-alarm result also dismisses it even though this process never sent one: a notification left from before a restart is otherwise unknown to the bridge, and alarms that cleared while it was down used to leave it in HA until dismissed by hand. The same applies to the two notifications about an unreachable controller, "Started Without Device" and "API Unreachable": both promise to clear once the controller answers, but only the process that raised one knew it was showing, so after a restart while the controller was down — often the user's own troubleshooting step — they stayed for good. Both are now dismissed on the process's first successful bulk fetch, as the write-error notification already was at startup.

---

## 6. Test suite

Over 5,000 tests, at 100% line and branch coverage. Philosophy: correctness over coverage metrics — the suite exists to make refactoring safe, not to hit a percentage target, but a full mutation-testing pass (mutmut) across every module confirmed the coverage is substantive rather than incidental.

For setup instructions and how to run the suite locally, see [CONTRIBUTING.md](CONTRIBUTING.md).

**Structure:**
- `conftest.py` — shared fixtures, Hypothesis strategies, profile registration
- One test file per source module for most modules — see the ownership table in [CONTRIBUTING.md](CONTRIBUTING.md#test-file-ownership)
- `test_entity_manager.py` plus 11 subsystem-split files (`test_entity_manager_snapshots.py`, `_changelog.py`, `_dynamic.py`, `_dynamic_parts.py`, `_controller_side.py`, `_running_totals.py`, `_polling.py`, `_commands.py`, `_lifecycle.py`, `_state.py`, `_discovery.py`) cover `nibe_entity_manager.py`, which outgrew a single test file
- **Real-infrastructure integration suites** — every other file above proves the code calls its collaborators (an MQTT client, `urlopen`, a WebSocket) correctly using mocks; these instead run the real thing (a real mosquitto broker, a real `http.server`, a hand-built real WebSocket server, real filesystem operations) to prove the actual wire/OS-level behaviour, not just the mocked contract:
  - `test_api_integration.py` — `NibeApiClient` against a real HTTP(S) server (retry/error handling, TLS verification, real Authorization-header checking, chunked transfer-encoding)
  - `test_mqtt_broker_integration.py` — discovery publish/cleanup, unclean disconnect + resubscribe, broker restart, outbound queue backpressure, broker auth rejection, corrupted retained configs, oversized packets — against a real mosquitto broker. Skipped unless `NIBE_MQTT_TEST_HOST` is set (see `dev/mosquitto.sh`)
  - `test_ha_supervisor_integration.py` — `notify_ha`/`dismiss_ha` and `HAEntityRegistryWatcher` against a real HTTP + hand-built WebSocket stub Supervisor (auth rejection, dropped connections, ping/pong keepalive, reconnect racing a debounced refresh)
  - `test_filesystem_integration.py` — `wanted_points.json`, `dynamic_point_map.json`, and `menu_structure.yaml` recovery against real file corruption, permission-denied, and disk-full conditions
  - `test_end_to_end_startup.py` — a full `_build_infrastructure()` + `_run_startup_sequence()` + `_shutdown()` run against real stubs for all three external interfaces (Nibe API, MQTT broker, HA Supervisor) at once. Skipped unless `NIBE_MQTT_TEST_HOST` is set; must not run concurrently with `test_mqtt_broker_integration.py` against the same broker (see that file's own docstring)

**Testing approaches used:**
- `unittest.TestCase` + `MagicMock` for unit tests
- Hypothesis property-based tests with `@example` pins grounded in real firmware observations
- `RuleBasedStateMachine` state machines for complex subsystems: `EntityManagerMachine`, `LRUCacheMachine`, `DynamicPointMapMachine`
- pytest-xdist parallel execution (`-n auto --dist=loadscope`, in CI and locally)
- pytest-randomly for test order randomisation

**Hypothesis profiles:**

| Profile | max_examples | Notes |
|---|---|---|
| `ci` | 20 | Fast, used in normal `pytest` runs |
| `thorough` | 500 | Manual deep runs |
| `nightly` | 500 + stateful_step_count=50 | Full nightly suite |

All profiles use `database=None` — required to prevent `FlakyStrategyDefinition` errors from non-deterministic Unicode surrogate hashing on Python 3.12+.

**Critical constraints:**
- `@freeze_time` decorator is **forbidden** in `test_entity_manager.py`. It causes xdist worker contamination of iterator-based `time.time` mocks. Use `patch('nibe_entity_manager.time.time', return_value=...)` instead.
- `TestRestoreSnapshot.setUp` patches `_read_applied_mode_from_file` to return `'essential'` — prevents xdist cross-worker `/data/applied_mode` file contamination.
- All test paths must patch `notify_ha` and `dismiss_ha` — live calls during test runs create persistent HA notifications.

**Mutation testing status (2026-10-30):** every module had a full run after the dynamic-learning rewrite, and every "survived" verdict was rechecked with plain pytest (`./run-mutmut.sh --verify <module>`). What surfaced got a test or a code fix; a second full run and its triage followed. A survivor left in the last column was read and is equivalent: it changes nothing a caller can see (log text, codec-name case, `None` vs `False` read as a truth value, `.get()` defaults only compared with other values), or differs only for input the firmware doesn't send (checked against the firmware dumps).

| Module | First run | Second run | Left after triage |
|---|---:|---:|---:|
| `nibe_entity_manager.py` | 509 | 90 | 69 |
| `nibe_lovelace.py` | 276 | 73 | 59 |
| `nibe_ha_integration.py` | 79 | 35 | 32 |
| `nibe_entity_detection.py` | 113 | 33 | 19 |
| `generate_nibe_mqtt.py` | 134 | 25 | 11 |
| `nibe_test_runner.py` | 29 | 19 | 14 |
| `nibe_mqtt_publisher.py` | 74 | 15 | 13 |
| `nibe_api.py` | 34 | 10 | 10 |
| `nibe_utils.py` | 0 | 4 | 3 |
| `nibe_connectivity_check.py` | 9 | 3 | 3 |
| `nibe_discovery_config.py` | 15 | 2 | 2 |
| `nibe_dynamic_map.py` | 23 | 2 | 0 |
| `nibe_caching.py` | 1 | 1 | 1 |
| `nibe_attribution.py` | 0 | 0 | 0 |
| **Total** | **1,296** | **312** | **236** |

The last column comes from reapplying the second run's survivors to the final code with plain pytest, not from a third full run, so a mutant on a line changed during that triage hasn't been through mutmut. `nibe_utils.py` rises from 0 because `atomic_write_text` moved there from two other modules.

**Process note on empirical verification:** mutation-testing empirical verification (apply a mutant for real, run the test suite, check pass/fail) must be run in the **foreground**, in small batches — never as an unattended background batch script. This project's per-module workflow shares one `mutants/` sandbox directory and one `pyproject.toml`, both overwritten whenever work switches to a different module; a background verification loop can silently have its sandbox swapped out from under it by a concurrent or closely-sequenced operation, producing verdicts that look complete and consistent but are wrong.

**Clocks:** a duration that stays inside the process (a deadline, a retry cooldown) is measured with `time.monotonic()`, so a clock step (an ODROID without a battery clock gets its time from NTP after boot) cannot shorten or stretch it: `_ws_call`'s deadline and the two HA lookup cooldowns. Values that are published or saved (`timestamp`, `last_updated`, the change history, `bridge_start_time`) stay wall-clock, and so do the learning/attribution windows, pending-write ages and grace periods in `nibe_entity_manager.py`: they are compared with timestamps taken from the same wall clock, about 200 test references patch `time.time` for them, and a half-converted mix would be worse than either. A step at boot can end one such window early once; moving them to a monotonic clock is a refactor of its own.

**Scale and soak:** `tests/test_scale_soak.py` enables all 1,169 points of the real S40 dump and polls 120 times with 25 values changing per poll (skipped without `reference-dumps/`). Measured 2026-12-25 on the development Mac: about 69 ms per poll, +0.15 MB over 100 polls, 25-45 publishes per poll (only the changing points). The test asserts the trend (memory growth, poll time drift, no full republish), not absolute times, which are several times slower on the ODROID.

**Real-dump rules:** `tests/test_dump_invariants.py` pushes every point of both dumps through classification, discovery and state publishing and checks the rules Home Assistant enforces (select options, number step and range, unique ids, state matching the entity's own config).

**Test lists:** each module's list in `run-mutmut.sh` must contain every test file that reaches its lines; `dev/check_mutation_lists.py` finds lines that only unlisted files cover (needs a run with `--cov-context=test`, see CONTRIBUTING.md). `tests/test_mutation_config.py` checks that the listed files exist and that every module in `app/` has a list or a recorded exclusion. CI enforces `--cov-fail-under=99.5` on line coverage (99.96% on 2026-12-25).

**mutmut reliability caveat:** mutmut 3.7.0 (the version this was observed with; `requirements-dev.txt` now asks for >=3.8.0) calls `pytest.main()` **in-process** — once for its own baseline coverage-collection stats and again per mutant tested. Calling `pytest.main()` more than once in the same interpreter is explicitly unsupported by pytest, and has been observed to corrupt `tmp_path_factory`'s internal cleanup and crash the worker, producing false `survived`/`no tests` verdicts even on an already-fully-closed module. **No bulk `mutmut run`/`mutmut results` output — even from a single-module isolated run — may be trusted without per-mutant empirical verification**: apply the diff from `mutmut show <id>` by hand and run the real test file with a plain `pytest` invocation, not through mutmut. `mutmut show <id>` itself remains reliable (only applies a patch and prints it, no test execution). `./run-mutmut.sh <module>` scopes a run to one module and its test files for faster, lower-blast-radius investigation, but does not fix the underlying unreliability.

Note: `run-mutmut.sh` regenerates the `mutants/` sandbox from scratch on every invocation, so a run's exact kill-rate/survivor numbers aren't retained once a later run overwrites the sandbox. Record `mutmut export-cicd-stats` output somewhere durable immediately after a run finishes if the exact figures need to survive past the session that produced them.

Pragma syntax: a trailing `# pragma: no mutate` protects only the first line of its statement (mutmut 3.8's `pragma_handling.py` records the statement's start line), so on the closing `)` of a multi-line call it leaves every argument line open. Wrap a multi-line statement in a `# pragma: no mutate start` / `# pragma: no mutate end` pair instead (text after `start` is allowed). Formatting can turn a one-line call with a trailing pragma into a multi-line one, so check again after `ruff format`. mutmut PR #614 (merged 2026-10-26, not yet in a release when this was written) makes a bare pragma at the end of a line *inside* brackets cover that line; its description states that a pragma on the closing `)` still maps to the statement's first line, so the start/end form stays the one to use after upgrading.

**JavaScript test suite (`app/nibe-entity-manager-card.js`):** Vitest+jsdom
(the real card element driven through a stubbed `hass`) plus a Playwright
smoke suite, at 100% statement, branch, function and line coverage on the
card file (CI fails below 99% on any of them), with ESLint as its
lint gate — entirely separate tooling from the Python suite above, scoped
to `app/`. See [CONTRIBUTING.md](CONTRIBUTING.md#javascript-test-suite-entity-manager-card)
for setup/run instructions.

**Real end-to-end harness (`dev/e2e/`):** a Docker Compose stack — real
Home Assistant, real Mosquitto, the actual bridge built from this repo's
own `Dockerfile`, and a mock Nibe REST API replaying real firmware dumps
(`reference-dumps/`) — proving the full loop through a real browser driving
the real card against a real HA frontend, not any suite's approximation of
one. Manual/on-demand only, not wired into CI; run via `dev/e2e/run.sh`.
This resolves what §7's Parked Work table used to list as "Contract
emulator / end-to-end testing" — the REST API side is satisfied by
replaying real dumps rather than a full hardware emulation, which turned
out to be sufficient. See [dev/e2e/README.md](dev/e2e/README.md).

---

## 6a. The e2e harness: what we learned

This section originally recorded three bugs that surfaced *in the harness*
while adding a single scenario, none in the feature under test, and
concluded it was "more brittle than its small test count suggests". A later
pass — upgrading the pinned Home Assistant from 2024.10.1 to
2026.9.1, having let it go two years stale — confirmed that generously,
turning up six more, again all in the harness:

- Three services were brought up without `--build` (`mock-nibe-api`,
  `ha-seed`, and originally `bridge`), so an edit to any of their
  COPYed sources was silently ignored and every run tested a stale
  image. Each was found the same way: debugging a file that had
  already been fixed.
- HA's MQTT config flow grew a required `other_settings` section, and
  `grant_type=password` on `/auth/token` stopped working (it was never
  a documented API). `seed_ha.py` now drives the real login flow and
  prints the config-flow schema HA hands it, so the next such change
  is one log line rather than probing the API by hand.
- HA's login form lost its accessible field labels, breaking all
  thirteen specs at once with a locator timeout that named nothing
  relevant. The login sequence lived duplicated in every spec; it is
  now `tests/support/ha-login.ts`, addressing fields by form `name`
  and retrying the whole attempt.
- HA accepts TCP connections well before it is ready, and the harness
  gated on "the port answers" plus a fixed sleep. That was enough for
  2024.10 and not for 2026.9: the first four specs failed with three
  different errors while the fifth onward passed, reading as four
  unrelated bugs rather than one slow startup. `run.sh` now polls
  `/api/config` for `"state": "RUNNING"`.

**Deliberately not wired into CI.** The harness replays
`reference-dumps/all_points_en.json`, which is gitignored developer-local
data: it carries no serial number, IP or other identifier, but it does
describe a real installation's accessory configuration, setpoints and a
snapshot of its sensor readings. Running it in CI would mean committing
that to a public repository, uploading it as a large hand-maintained
secret, or sanitising it — and sanitising is the worst of the three,
because several specs pick their candidate points *by value* (sentinel
readings, `isOk` flags, binary_sensor-shaped registers), so neutralised
values would quietly make CI exercise a different candidate set than a
local run does. The harness therefore stays manual and on-demand. The
cost is real and worth stating: it only runs when someone remembers to
run it, and the last time anyone did it found seven harness bugs.

Restarting **any** container also reloads every open Home Assistant page in
the browser — the frontend's connection drops and it reloads (verified by
restarting the unrelated mock API mid-spec). A spec therefore cannot keep UI
state such as an open modal or a card instance across a container restart:
assert on what the bridge publishes instead, or deliver the triggering
message without a restart. `changelog-seq-restart.spec.ts` once claimed to
keep a card open across a bridge restart and passed vacuously because of it.

Also accepted rather than solved: Colima re-syncs published port forwards
whenever a container starts or stops, so a spec that stops one can break
the *next* spec's first navigation. The login helper and the two
container-stopping specs retry through it. This is a macOS/Colima
artifact and would not affect a native-Docker host.

**Parallel stacks.** The specs share one stack's state, so one stack runs
them one at a time — the suite had grown to ~26 minutes that way.
`dev/e2e/stacks.sh` brings up identical stacks next to run.sh's (own
compose project, ports 10000 apart, own seed directory) and Playwright
runs one worker per stack (`E2E_STACKS`), each pinned to its stack by
`TEST_PARALLEL_INDEX` (`tests/support/stacks.ts`). Specs run newest-edited
first, then longest first from recorded durations; the bridge mounts
`app/` (`BRIDGE_APP_DIR`) so code changes and negative controls need no
image rebuild. Three stacks ran the full suite in ~14 minutes. Running in
a new order also surfaced specs that depended on what an earlier spec
happened to leave behind (`sg-ready-dynamic-discovery.spec.ts` assumed
point 10613 was disabled): each spec has to set up its own preconditions.
Details in `dev/e2e/README.md`.

The lesson worth keeping is that a harness pinned to a two-year-old Home
Assistant is validating against something no user runs, and every one of
these was the harness misreporting rather than a defect in the bridge —
which needed no changes at all for 2026.9.1.

## 6b. Open work

Nothing is planned in the code. The mappings and values still to be confirmed on a controller (pool,
frost protection, PV operating modes, model codes, shunt and ACS states) and the comparison with a
Modbus integration's history are tracked as a checklist in issue #162.

Recently-closed items are folded into §4 (module reference) where the knowledge is permanently relevant.

---

## 7. Parked work

These items were considered and deliberately not pursued. Recorded here to avoid relitigating the decisions.

| Item | Reason parked |
|---|---|
| Moving EntityManager constructor params to `__init__` | `device_info` requires an API response — awkward at construction time; low benefit for single-developer project |
| Manual electricity price registers 26817–26840 | Modbus TCP write path; undocumented format |
| Zone temperature setpoints 32342–32380 | Zones 2–40 report value 0; unclear if real hardware |
| Modbus TCP sensor injection | Safety concern — writing arbitrary Modbus registers |
| Aid Mode re-test | Requires re-enabling backup heater in installer settings first |
| WebSocket `ws.close()` testability | Paho internal; not worth mocking |
| ThreadPoolExecutor worker testability | Threading internals; not worth mocking |

---

## 8. Hardware notes

**Target hardware:** Hardkernel ODROID-M1 (aarch64), running Home Assistant OS. AppArmor profile (`apparmor.txt`) is present but has no effect on aarch64 — the ODROID-M1 kernel does not include AppArmor support. The profile is effective on amd64 installations.

**Controller:** SMO S40 with S2125 heat pump. The S2125 has reversible cooling built in natively — no separate cooling accessory required.

**Minimum firmware:** 4.5.7. Tested on 4.12.6 and 4.15.

**THS-10 room sensor overrides** required because firmware reports non-standard units or wrong entity types:
- Humidity points (50827, and every other wireless unit's): firmware reports `%RH`, which HA does not accept as a humidity unit. The class is derived from `%RH`, and `ha_unit()` publishes `%`; no per-point entry.
- Point 50825: `UNIT_OVERRIDES` with `"%"` — firmware reports no unit
- Points 5110, 5214, 32824: `ENTITY_TYPE_OVERRIDES` as `'switch'`

**Other confirmed overrides:**
- Point 8982: `'switch'` — firmware reports `max=0`, auto-detection fails
- Point 22077 (AUX from Modbus): `'binary_sensor'` — an s16 holding register, auto-detects wrong
- Points 3754, 22150, 1948 (Holiday function status) and 4084 (Max step internal additional heat): read-only sensors through `SAFETY_READ_ONLY_POINTS`, not an override
- Point 4797 (SPA area): `'sensor'`, with a value mapping for its labels. The areas the controller offers depend on the market, so a dropdown can't follow them
