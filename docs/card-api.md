# Entity Manager Card — MQTT API Reference

This document describes the MQTT protocol between the Nibe S-Series MQTT Bridge and the Entity Manager card (`nibe-entity-manager-card.js`). It covers every topic the card subscribes to, every topic it publishes to, and the JSON schema for each payload — plus a few other bridge-published topics that aren't part of the card's own protocol but are documented here anyway since they're useful for automations or an alternative dashboard.

All topics in this document are fixed strings — none are per-entity or dynamically constructed. Per-entity HA discovery topics (`homeassistant/*/nibe_*/config`) are standard HA MQTT discovery and are not covered here.

For the source-level description of topic ownership and the publisher/handler modules, see [ARCHITECTURE.md — section 4.5](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/ARCHITECTURE.md#45-nibe_mqtt_publisherpy--mqttdiscoverypublisher) (topic construction) and [section 4.7](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/ARCHITECTURE.md#47-nibe_ha_integrationpy--ha-integration-layer) (management command handling).

---

## Topic namespaces

| Namespace | Purpose |
|---|---|
| `homeassistant/` | Standard HA MQTT discovery topics — entity configs, state, commands |
| `nibe/browser/` | Bridge-internal topics — card data, bridge health, management commands |

---

## Bridge → Card topics (subscribed by card)

These topics are published by the bridge and consumed by the card. All are retained unless noted.

---

### `nibe/browser/all_metadata`

**Retained.** Published at startup, and again whenever the set of points or a point's metadata changes: a point appearing or disappearing, or a binary sensor being reclassified. Contains metadata for every known firmware point in a single batched message. The card uses this to populate the entity list, detail panels, and search index.

The payload is plain JSON (not compressed).

```json
{
  "metadata": {
    "3945": {
      "id": 3945,
      "title": "Heating setpoint",
      "type": "number",
      "writable": true,
      "unit": "°C",
      "unit_overridden": false,
      "unit_raw": "°C",
      "min_value": 5,
      "max_value": 30,
      "category": "",
      "description": "Desired room temperature when room sensor is active.",
      "is_dynamic": false,
      "modbusRegisterID": 40123,
      "variableType": "INT_S16",
      "variableSize": 2,
      "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
      "shortUnit": "°C",
      "divisor": 10,
      "decimal": 1,
      "change": 1,
      "mapping_status": null
    }
  },
  "count": 1158,
  "last_updated": 1721825234.12
}
```

**Field notes:**
- `metadata` — object keyed by string point ID
- `unit_overridden` — `true` when `UNIT_OVERRIDES` replaced the firmware's reported unit (e.g. `%RH` → `%`)
- `unit_raw` — the original firmware unit before any override
- `divisor` — divide raw integer value by this to get the display value; `0` is treated as `1`
- `decimal` — number of decimal places to display
- `change` — the value's step in raw units: a setting moves by this much (myUplink's `stepValue` for the same point is the same number); the bridge uses it as a setting's step in Home Assistant, and the details panel shows a number's step from it. A measurement's resolution is its `divisor`
- `modbusRegisterID` — Modbus TCP register address; `null` if not a Modbus point
- `mapping_status` — how far the bridge's own value labels for this point have been checked: `confirmed`, `partial` or `inferred`; `null` when the point has none, isn't classified, or is a binary sensor (whose labels HA doesn't show). The card shows it in the details panel, with a report link for `inferred` and `partial`
- `is_dynamic` — `true` for points that only appear when a controlling switch is active

For individual point updates (a dynamic point appearing, a point returning after an absence, or a reclassification), a per-point message is published to `nibe/browser/meta/{point_id}` with the same schema as a single metadata entry (no outer `metadata`/`count` wrapper), plus one extra field not present in the batched form: `last_updated`, a per-point timestamp.

---

### `nibe/browser/point_list`

**Retained.** The authoritative list of all known point IDs. Published after initial discovery and after any dynamic change that adds or removes points. The card uses this to detect and remove stale entries without relying on per-point tombstones.

```json
{
  "points": [3, 4, 57, 599, 781, 832],
  "count": 1158,
  "last_updated": 1721825234.12
}
```

---

### `nibe/browser/enabled_state`

**Retained.** The current set of enabled point IDs. Published on startup and after every enable/disable operation. The card uses this to show which entities are active.

```json
{
  "enabled_points": [3945, 5079, 3671, 4],
  "count": 142,
  "timestamp": 1721825234.12
}
```

---

### `nibe/browser/dynamic`

**Not retained.** A real-time change-notification event, published every time a dynamic point appears or disappears (the source for the card's toast/notification UI). This is the topic the card actually subscribes to for live dynamic-point changes — see the note at the end of this section for topics that look related but the card does **not** consume.

```json
{
  "added": [3755, 3756],
  "removed": [],
  "timestamp": 1721825000.0,
  "iso_timestamp": "2025-07-24 14:03:20",
  "triggered_by": {"id": 3754, "title": "Forced control", "value": 1}
}
```

**Field notes:**
- `added` / `removed` — arrays of point IDs that appeared or disappeared in this event
- `triggered_by` — an object `{id, title, value?, changed_on?}` describing the controlling switch/select that caused the change, or `null` if unknown — **not** a bare point ID. `changed_on: "controller"` is present when the switch was changed on the controller itself rather than written through Home Assistant

This same `change_event` object (including `triggered_by`'s object shape) is what gets appended, unmodified, into `nibe/browser/changelog/history` below.

---

### `nibe/browser/applied_mode`

**Retained.** The last-applied entity mode name. Plain string — not JSON.

```
essential
```

Valid values: `essential`, `monitoring`, `advanced`, `menus`, `all`, `none`.

---

### `nibe/browser/menu_links`

**Retained.** For each point, the menus of the Nibe Menus dashboard it is shown in, so the card's **Menu** button can jump there. JSON.

```json
{
  "slug": "nibe-menus",
  "links": {
    "606": [{"menu": "3.1.12", "title": "Statistics", "path": "menu-3-1-12"}],
    "32341": [
      {"menu": "1.1", "title": "Temperature", "path": "menu-1-1"},
      {"menu": "1.3.4", "title": "Zones", "path": "menu-1-3"}
    ]
  }
}
```

- `slug` — the dashboard's URL name; the card opens `/<slug>/<path>`
- `links` — keyed by point id (a string); one entry per menu that lists the point, in menu order
- `menu` / `title` — the menu's number and name, as the dashboard shows them
- `path` — the dashboard view that holds the menu. A menu inside an unsplit menu has no view of its own, so its `path` is that of the view that holds it

Only menus the dashboard really shows are listed: the other hardware family's menus and accessories that are not added are left out, unless `debug_mode` shows everything. Published after each dashboard build, and again with the rest of the retained state when the bridge reconnects to a broker. In any other mode it is published with empty `links`, which clears what an earlier run in `menus` mode left retained; the card then shows no Menu buttons. The card ignores a slug or path with anything but letters, digits, `-` and `_`.

---

### `nibe/browser/card_version`

**Retained.** The cache key of the card file Lovelace currently serves: the `?v=` of the registered resource URL, the first 12 hex digits of the file's SHA-256. Plain string — not JSON. Published at startup once the resource registration confirms that URL.

```
c4faeaad815f
```

The card compares it with its own build, which the bridge writes into the copy of the card it serves (the same cache key, in place of a placeholder). A different value means the page still runs an older copy — the Home Assistant Companion app can keep one for days, since a page left open never re-reads the resource list. The card then reloads the page once per new value, remembering the attempt in `sessionStorage`; if the page comes back stale anyway, or the attempt can't be remembered, it shows a notice instead of reloading again. A copy that still holds the placeholder (the repository's file, loaded by hand) never acts on this topic.

---

### `nibe/browser/changelog/history`

**Retained.** The full changelog of dynamic point appearances and disappearances, and of firmware updates. Gzip-compressed JSON, prefixed with the ASCII sentinel `"gzip1:"` followed by base64-encoded gzip bytes (see [Compression](#compression) below). The card decompresses and displays this in the Changelog panel.

```json
{
  "history": [
    {
      "timestamp": 1721825000.0,
      "iso_timestamp": "2025-07-24 14:03:20",
      "added": [{"id": 3755, "title": "Forced control, heating", "type": "switch"}],
      "removed": [],
      "id": "change_1721825000000",
      "unread": true,
      "source": "firmware",
      "triggered_by": {"id": 3754, "title": "Forced control", "value": 1}
    },
    {
      "timestamp": 1721800000.0,
      "iso_timestamp": "2025-07-24 07:06:40",
      "added": [],
      "removed": [],
      "id": "change_1721800000000",
      "unread": true,
      "source": "firmware_change",
      "triggered_by": null,
      "note": "Version (EB100): 4.13 → 4.14"
    }
  ],
  "total_entries": 1,
  "unread_count": 1,
  "last_updated": 1721825234.12,
  "_seq": 5
}
```

**Field notes:**
- `added` / `removed` — the points that appeared or disappeared in this event, each `{id, title, type}`
- `source` — `"firmware"` when the controller showed or hid points (the card's "controller" badge), or `"firmware_change"` for a firmware update (the "firmware update" badge). A firmware update entry is shown even when it adds or removes no point. The card also has renderers for `"learning"` and `"ha_disabled"`, which the bridge doesn't currently send
- `note` — only on `"firmware_change"` entries: the version registers that changed, old → new
- `triggered_by` — an object `{id, title, value?, changed_on?}` describing the controlling switch/select that caused the change, or `null` if unknown — **not** a bare point ID (same shape as `nibe/browser/dynamic`'s `triggered_by` above, since this entry is built from that same event)
- `_seq` — monotonically increasing sequence number; the card uses this to skip stale retained messages after a map flush

---

### `nibe/browser/changelog/unread`

**Retained.** Lightweight unread count, published alongside `changelog/history` after every change or mark-read operation. The card uses this for the unread badge without decompressing the full history.

```json
{
  "unread_count": 3,
  "last_change": 1721825234.12
}
```

---

### `nibe/browser/snapshots`

**Retained.** The current list of saved snapshots. Published after every save, restore, or delete operation.

```json
[
  {
    "name": "Summer Profile",
    "timestamp": "2025-07-24 14:03:20",
    "point_ids": [3945, 5079, 3671],
    "point_count": 142,
    "mode": "essential"
  }
]
```

Maximum 10 snapshots. The array is ordered by creation time (most recently saved last).

---

## Other bridge-published topics (not consumed by the card)

The topics below are real, published bridge topics, but the reference Entity Manager card does not subscribe to or display any of them — they're documented here for anyone building an alternative card, dashboard, or automation, not because the card's own protocol depends on them.

---

### `nibe/browser/dynamic_point_map`

**Retained.** The serialised `DynamicPointMap` — the causal table of controlling switch/select points and the dynamic points they expose. Published after every map update. Re-subscribed to by the bridge itself on restart to restore this state; not read by the card.

Payload is gzip-compressed JSON, prefixed with the ASCII sentinel `"gzip1:"` followed by base64-encoded gzip bytes (see [Compression](#compression) below) — decode base64 first, then gunzip.

```json
{
  "3754": {
    "point_id": 3754,
    "title": "Forced control",
    "entity_type": "switch",
    "processed_values": [0, 1],
    "unprocessed_values": [],
    "outcomes": {
      "1": {
        "appeared": [3755, 3756],
        "disappeared": []
      },
      "0": {
        "appeared": [],
        "disappeared": [3755, 3756]
      }
    }
  }
}
```

---

### `nibe/browser/active_dynamic_points`

**Retained.** The set of dynamic point IDs that are currently active (present in the firmware's bulk fetch response). Published after every bulk poll that detects a change. Also re-subscribed to by the bridge itself on restart; not read by the card.

```json
[3755, 3756]
```

Plain JSON array of integers.

---

### `nibe/browser/bridge/status`

**Retained.** Consolidated bridge health snapshot. Published on every poll cycle. Contains everything needed to assess bridge health without subscribing to multiple individual sensor topics.

```json
{
  "status": "healthy",
  "timestamp": 1721825234.12,
  "iso_timestamp": "2025-07-24 14:03:20",
  "uptime_s": 3600,
  "api": {
    "healthy": true,
    "consecutive_failures": 0,
    "failure_threshold": 3,
    "last_success": "2025-07-24 14:03:20",
    "last_fetch_duration_s": 0.412
  },
  "writes": {
    "total": 15,
    "success": 14,
    "failed": 1,
    "pending": 0,
    "success_rate_pct": 93.3,
    "last_error": "HTTP 500 on point 3945"
  },
  "entities": {
    "total_known": 1158,
    "mqtt_enabled": 142,
    "known_dynamic": 6
  }
}
```

**`status` values:** `"healthy"` or `"degraded"` (degraded when consecutive API failures ≥ failure threshold).

---

### `nibe/browser/bridge/alert`

**Not retained.** Published when an alertable condition is detected. Non-retained so automations only fire on the transition edge, not on every broker reconnect.

```json
{
  "event_type": "api_unreachable",
  "alert_type": "api_unreachable",
  "severity": "error",
  "message": "API unreachable after 3 consecutive failures. Last success: 14:00:20.",
  "timestamp": 1721825234.12,
  "iso_timestamp": "2025-07-24 14:03:20",
  "context": {
    "failure_count": 3,
    "last_success": "2025-07-24 14:00:20"
  }
}
```

`event_type` repeats `alert_type`: the Bridge Alerts event entity (`homeassistant/event/nibe_bridge_alerts/config`, on the Management device) reads this topic and lists these values as its event types. The card reads `alert_type`.

**`alert_type` values:**

| Value | Meaning |
|---|---|
| `api_unreachable` | Controller not responding |
| `api_restored` | Controller responding again after failures |
| `write_failed` | A write command to the controller failed |
| `write_restored` | Writes succeeding again after failures |
| `alarm_active` | A new alarm, or a different set of active alarms; `context` holds `alarm_count` and the `alarms` (id, header, description, severity, time, equipment) |
| `alarm_cleared` | All alarms cleared, sent only for alarms this run announced |
| `main_loop_error` | The bridge's main loop failed repeatedly |

---

## Card → Bridge topics (published by card)

These topics are published by the card and consumed by the bridge. None are retained.

---

### `homeassistant/text/nibe_enable_entity/set`

Enable a single entity by point ID. Plain string payload — the integer point ID as a string.

```
3945
```

The bridge enables the entity, publishes its discovery config, and republishes `enabled_state`.

---

### `homeassistant/text/nibe_disable_entity/set`

Disable a single entity by point ID. Plain string payload — the integer point ID as a string.

```
3945
```

The bridge disables the entity, clears its discovery config, and republishes `enabled_state`.

---

### `nibe/browser/snapshots/cmd`

Snapshot commands. JSON payload.

**Save:**
```json
{"action": "save", "name": "Summer Profile"}
```

**Restore:**
```json
{"action": "restore", "name": "Summer Profile", "mode": "flush"}
```

```json
{"action": "restore", "name": "Summer Profile", "mode": "merge"}
```

- `flush` — disable all current entities, then enable the saved set
- `merge` — keep current entities and additionally enable the saved set
- Restore is blocked when the current mode is `menus` or `all` — the bridge takes no action and reports the refusal on `nibe/browser/snapshots/result`

**Delete:**
```json
{"action": "delete", "name": "Summer Profile"}
```

### `nibe/browser/snapshots/result`

**Not retained.** The bridge's outcome for each command on `nibe/browser/snapshots/cmd`, published once the command has been handled. JSON payload:

```json
{"action": "save", "name": "Summer Profile", "ok": false, "message": "Maximum of 10 snapshots reached. Delete one before saving a new snapshot."}
```

- `action` / `name` — echo the command
- `ok` — whether the bridge carried it out (a save can be refused at the snapshot limit; a restore for an unknown name or while the mode is `menus` or `all`)
- `message` — human-readable outcome, shown by the card as is

The card shows it next to the save form or in the restore panel, plus a toast. Before this topic existed the bridge only logged outcomes, so a refused command looked exactly like a successful one.

---

## Flows

The two commands above, in the order things happen. The topic sections give the payloads.

### Enabling and disabling an entity

```mermaid
sequenceDiagram
    participant Card
    participant Broker as MQTT broker
    participant Bridge
    participant HA as Home Assistant
    Card->>Broker: point ID on nibe_enable_entity/set
    Broker->>Bridge: _handle_enable
    Note over Bridge: the handler returns at once,<br/>the work runs through _submit
    Bridge->>Broker: retained discovery config for the point
    Broker->>HA: the entity appears
    Bridge->>Broker: availability online
    Bridge->>Broker: first state, if the last bulk fetch has the point<br/>(otherwise the next poll)
    Bridge->>Broker: enabled_state, retained
    Broker->>Card: the card's list updates
    Note over Card,Bridge: Disabling is the same on nibe_disable_entity/set<br/>(_handle_disable), with the discovery config cleared
```

### Snapshots

```mermaid
sequenceDiagram
    participant Card
    participant Broker as MQTT broker
    participant Bridge
    Card->>Broker: JSON command on snapshots/cmd<br/>(save, restore with flush or merge, or delete)
    Broker->>Bridge: _handle_snapshot_cmd
    Note over Bridge: the handler returns at once,<br/>the work runs through _submit
    alt save
        Bridge->>Bridge: save_snapshot
    else restore
        Bridge->>Bridge: restore_snapshot<br/>(refused in menus and all mode)
    else delete
        Bridge->>Bridge: delete_snapshot
    end
    Bridge->>Broker: snapshots/result, not retained<br/>(ok and a message)
    Broker->>Card: shown next to the form or in the restore panel, and as a toast
    Note over Bridge,Card: the retained snapshots list is republished<br/>after every save, restore or delete
```

---

## HA button press topics (card → bridge via HA)

These are standard HA button command topics. The card does not publish to them directly — the HA frontend sends `PRESS` when the user presses the corresponding HA button entity. They are listed here for completeness.

| Topic | Effect |
|---|---|
| `homeassistant/button/nibe_force_poll/press` | Immediately triggers a full bulk fetch from the controller |
| `homeassistant/button/nibe_regen_dashboard/press` | Rebuilds the Nibe Menus dashboard |
| `homeassistant/button/nibe_reset_alarms/press` | Clears all active controller alarms |
| `homeassistant/button/nibe_mark_changes_read/press` | Marks all changelog entries as read |
| `homeassistant/button/nibe_flush_dynamic_map/press` | Clears the dynamic point map (debug only) |
| `homeassistant/button/nibe_run_tests/press` | Runs the full pytest suite (debug only); result published to `nibe/browser/test_suite/state` + `/attrs` |
| `homeassistant/button/nibe_test_connection/press` | Runs a ping+curl connectivity check against the controller (debug only); result published to `nibe/browser/connectivity_check/state` + `/attrs` |

---

## Compression

Two topics use gzip compression to reduce MQTT broker load:

| Topic | Compressed |
|---|---|
| `nibe/browser/all_metadata` | No — plain JSON |
| `nibe/browser/changelog/history` | Yes — gzip, `"gzip1:"`-prefixed |
| `nibe/browser/dynamic_point_map` | Yes — gzip, `"gzip1:"`-prefixed |

The payload is not raw gzip bytes on the wire — it's an ASCII string, the sentinel `"gzip1:"` followed by base64-encoded gzip bytes. Strip the sentinel and base64-decode before gunzipping.

To decompress in JavaScript:
```javascript
const SENTINEL = 'gzip1:';
const b64 = payload.slice(SENTINEL.length);
const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));

const ds = new DecompressionStream('gzip');
const blob = new Blob([bytes]);
const stream = blob.stream().pipeThrough(ds);
const text = await new Response(stream).text();
const data = JSON.parse(text);
```

---

## Availability

The bridge publishes its availability to:

```
homeassistant/sensor/nibe_bridge/available
```

Payload: `online` or `offline`. All management entity discovery configs reference this topic as their `availability_topic`. When the bridge is offline, all management entities show as unavailable in HA.

Every data entity lists two availability topics with `availability_mode: all`: its own (`.../<entity>/available`, which the bridge sets per point) and this one. The entity is available only while both say `online`. The broker publishes `offline` here as the bridge's last will when the bridge is killed, crashes or loses power, so all data entities then turn unavailable together instead of keeping their last values.
