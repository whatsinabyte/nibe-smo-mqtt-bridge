# Nibe S-Series MQTT Bridge

Connects your Nibe S-series heat pump controller to Home Assistant via MQTT. Temperatures, pressures, operating states, energy data, and configurable setpoints appear as native HA entities — ready for dashboards, automations, and energy monitoring. No cloud account required.

---

## Quick Start

1. **Enable the local REST API** on your controller — go to **Menu 7.5.15** on the controller itself. Set a username and password, and make sure **"read-only" is switched off** for this user — a read-only credential lets the bridge poll data normally but silently rejects every write (enabling a switch, changing a setpoint, etc.), which otherwise looks like a device/network problem rather than a permissions one. If this menu is not visible, contact your installer.
2. **Note the controller's IP address** — assign a static IP via your router to prevent it changing after a reboot.
3. **Install the Mosquitto broker** app from the HA App Store and configure the **MQTT integration** under Settings → Devices & Services → Add Integration → MQTT.
4. **Install this app** from the App Store.
5. **Configure the required fields** under the app Configuration tab:
   - `nibe_host` — IP address of your controller
   - `nibe_username` and `nibe_password` — the credentials you set in step 1
   - If you are using the official **Mosquitto broker** app, the bridge auto-discovers its hostname, port, and credentials through the Supervisor — you do not need to fill in the MQTT fields, and with `mqtt_host: core-mosquitto` the Supervisor's Mosquitto service account takes precedence over any `mqtt_username`/`mqtt_password` you do fill in (those are only a fallback if the Supervisor can't provide the service). If you use a different MQTT broker, enter `mqtt_host`, `mqtt_port`, `mqtt_username`, and `mqtt_password` manually.
   - Leave everything else at the default to start
6. **Start the app.** The bridge fetches all available data points, creates two devices in HA (**your controller** and **Management**), and provisions the **Nibe Bridge** dashboard automatically.
7. **Open the Nibe Bridge dashboard** in the HA sidebar. Use the Entity Manager card to browse all available data points and enable the ones you want.

> 💡 Start with the default `essential` mode — it enables the most useful sensors immediately. Use the Entity Manager card to add more as you explore.

---

## Compatible Hardware

The bridge works with any Nibe S-series controller that exposes the local REST API — available on all S-series products from approximately 2019 onwards. Minimum supported firmware: **4.5.7**.

| Product group | Models | Connection | Status |
|---|---|---|---|
| Ground / water heat pumps | S1155, S1156, S1157, S1255, S1256, S1257 | Built-in (direct) | ✅ Direct |
| Ventilation heat pumps | S735, S735C | Built-in (direct) | ✅ Direct |
| Indoor units / controllers | VVM S310, S320, S325, S330, S500, SVM S332, SMO S40, SMO S50 | Built-in (direct) | ✅ Direct |
| Air / water outdoor units | S2125, S2060, F2120, F2050, F2040, F2006, AMS 10/20 | Via SMO S40 or VVM S-series | ✅ Via hub |
| Commercial ground / water heat pumps | S1457 | Via SMO S50 | ✅ Via hub |
| Legacy ground/water (F-series) | F1145, F1155, F1245, F1255 | None — ebus only | ❌ Not supported |
| Legacy ventilation (F-series) | F370, F470, F730, F750 | None — ebus only | ❌ Not supported |
| Legacy indoor units | VVM 225, VVM 310, VVM 320, VVM 325, VVM 500 | None — ebus only | ❌ Not supported |
| Legacy controllers | SMO 20, SMO 40 | None — ebus only | ❌ Not supported |

> ℹ️ **This table tracks the S-series range, not a per-model hardware test.** Every model listed runs the same S-series firmware — NIBE publishes one [version history](https://www.nibe.eu/webdav/files/myuplink_changelog/nibe-n.pdf) covering all of them — and the local REST API is a property of that firmware rather than of an individual product. NIBE documents the API in a standalone specification that names no products at all, and no product's installer manual mentions it, so there is no per-model list to check against. S1157, S1257, S735C, VVM S330, SVM S332, S1457 and SMO S50 (both added in firmware 4.14.6) are listed because the firmware changelog covers them alongside the rest; if you run one and something does not work, please open an issue. The S1457 has no controller of its own and is run from an SMO S50, according to the product page of a NIBE distributor (the changelog says only "S1457 heat pump").

> ℹ️ **Ground/water and ventilation heat pumps** (S1155, S1255, S1156, S1256, S735) have the controller built directly into the unit — no separate SMO S40 is needed. The SMO S40 is only required for air/water outdoor units (S2125, F2120, F2040) that have no integrated controller.

> ℹ️ **Air/water outdoor units** connect via the internal bus to an S-series controller. The bridge talks to the controller, which exposes the outdoor unit's data transparently — compressor frequency, outdoor temperature, and operating state all appear as if the unit were directly connected.

> ℹ️ **Legacy F-series** indoor units and older VVM controllers use an ebus architecture without a REST API and are not compatible with this bridge.

---

## Supported Accessories

When an accessory is physically connected to the controller's communication bus, its registers appear automatically in the REST API — and therefore automatically in HA. No configuration needed.

| Category | Accessory | What can appear in HA |
|---|---|---|
| Climate / extra zones | AXC 30/40 zone modules | Up to 8 independent climate systems — supply temperature, room temperature, pump status |
| Domestic hot water | VST 11/20, extra boiler sensors | Hot water temperature (top/bottom), three-way valve status, legionella prevention setpoints |
| Ventilation | ERS 10/20/30, ALT 30 | Air flow rates, filter status, CO₂ levels, humidity, heat recovery efficiency |
| Exhaust air module | FLM S45 (ground-source heat pumps, up to four units) | Cooling, pump, pump speed and defrosting time settings, and the collector in and out temperatures. Mapped from NIBE's manuals and firmware dumps, not yet verified on a real FLM |
| PV solar | EME 20 | Whether surplus solar power raises heating, hot water, pool temperature or cooling (menu 4.2.2), the PV panel operating mode and its delay timer |
| Solar thermal | Solar 40/42 | Collector pump control, collector and tank temperatures |
| Energy metering | EMK 500 / EMK S | Thermal energy and flow measurement |
| Wireless room sensors | THS 10 | Temperature and humidity per room |
| Wireless CO₂ sensors | CDS 10 | CO₂, temperature, and humidity per room |
| Swimming pool | POOL 40 | Pool water temperature, heating pump status, pool valve position |
| Active cooling | ACS 45 | Dew point calculation, cooling capacity, passive vs active cooling status |
| Buffer tanks | VPA / VPB / VPAS | Tank temperature sensors and connection status |
| External heat source | AXC 30 (boiler) | Bivalent operation — boiler enable/disable, degree-minute threshold registers |

> ℹ️ **Which points an accessory adds depends on the accessory and on the controller's firmware.** The entries for the ERS, VST, EMK, POOL 40, VPA / VPB / VPAS, Solar 40/42, THS 10, CDS 10 and ACS 45 describe what such an accessory is for. They are not checked against a controller with that accessory connected, so a point named there may not exist on your unit. If you have one of these connected, a copy of your controller's point list (step 5 under *An accessory or a point behaves unexpectedly* in Troubleshooting) helps to correct this table.

> ℹ️ **S-series air/water heat pumps** (S2125, F2120, F2040) have reversible cooling built directly into the unit — no ACS 45 is needed. The ACS 45 is only relevant for ground/water heat pumps (S1155, S1255, S1156, S1256).

> ℹ️ **Wireless sensors** (THS 10, CDS 10) connect via the controller's internal RF. They appear in the API as soon as the controller pairs with them.

> 💡 **Dynamic accessories** — registers that only appear while a feature is active are handled automatically. When you switch to manual mode, the manual setpoint registers appear in HA within ~60 seconds. When you switch back, they disappear. The Changelog in the Entity Manager card records every such change.

---

## Configuration

### Essential settings

These are the only fields you need to get started.

| Field | Description | Default |
|---|---|---|
| `nibe_host` | IP address of your controller | `192.168.1.100` |
| `nibe_username` | Local API username | — |
| `nibe_password` | Local API password | — |
| `device_name` | How the controller appears in HA. **Set a distinct, location-specific name if you run multiple controllers** — e.g. `"Nibe Garage"` or `"Heat Pump North"`. This becomes the prefix on every entity name. Changing it after initial discovery orphans the old entities. | `Nibe SMO S40` |

### All settings

| Field | Description | Default |
|---|---|---|
| `nibe_host` | IP address of your controller | `192.168.1.100` |
| `nibe_port` | HTTPS port of the local REST API | `8443` |
| `nibe_username` | Local API username | — |
| `nibe_password` | Local API password | — |
| `mqtt_host` | MQTT broker hostname | `core-mosquitto` |
| `mqtt_port` | Broker port — use `1883` for plaintext (default) or `8883` for TLS | `1883` |
| `mqtt_username` | MQTT username (leave blank if no authentication). With `core-mosquitto` the Supervisor's service account takes precedence | — |
| `mqtt_password` | MQTT password (leave blank if no authentication). With `core-mosquitto` the Supervisor's service account takes precedence | — |
| `device_name` | How the controller appears in HA | `Nibe SMO S40` |
| `language` | Query language for the Nibe REST API. Dropdown listing every language the SMO S40's own "Language" select entity supports; only nl, de, and sv are confirmed working against a live controller, the rest are untested but expected to fail safely. `auto` detects Home Assistant's own configured language (a regional variant such as `en-GB` counts as its language, and Norwegian `nb`/`nn` as `no`); any other value overrides auto-detection. An unrecognised code silently falls back to English, never an error. Does not translate the "Nibe Menus" Lovelace dashboard, which is static English content. Restart required. | `auto` |
| `poll_interval` | Fetch interval in seconds. Recommended: `15`, `30`, `60`, `120`, or `300`. Other values are snapped to the nearest. | `30` |
| `mode` | Which entities the bridge exposes at startup. See [Entity Modes](#entity-modes). | `essential` |
| `mode_switch_behavior` | What happens to already-enabled entities when you switch to a different `mode`. `replace` reconciles the enabled set to exactly the new mode's points — anything enabled that isn't part of it, including entities you enabled manually via the Entity Manager card, gets disabled. `merge` only ever adds the new mode's points on top of what's already enabled; nothing is ever disabled by a mode change. Applies to every mode switch. No effect on a fresh install or restarting with the same mode. | `replace` |
| `log_level` | Log verbosity. Does not affect which entities are exposed — see `debug_mode` below for diagnostic entities. Restart required. | `info` |
| `debug_mode` | Unlocks diagnostic entities on the Management device (Flush Dynamic Map, Run Test Suite, Test Suite Result, Test API Connection, Connectivity Check Result) and, in `menus` mode, shows every menu on the Nibe Menus dashboard — including the menus of the other hardware family and of accessories that are not added; points of those menus that are not enabled show as "not enabled" — a separate setting from `log_level`. Restart required. | `false` |
| `api_failure_threshold` | Consecutive failed polls before an HA notification appears | `3` |
| `changelog_retention_days` | Days to retain Entity Manager changelog entries. Minimum 50 entries always kept, and firmware update entries are kept regardless of age. | `90` |
| `remove_frontend` | Set to `true` before stopping the app to clean up Lovelace resources on shutdown. See [Uninstalling](#uninstalling). | `false` |
| `mqtt_tls` | Enable TLS for broker traffic. Requires broker to be configured for TLS. | `false` |
| `mqtt_ca_cert` | Path to PEM CA certificate for the MQTT broker. Only needed for self-signed broker certificates. Example: `/homeassistant/mqtt-ca.pem` (the file `/config/mqtt-ca.pem` in Home Assistant; the add-on has no access to `/ssl`) | — |
| `nibe_ca_cert` | Path to PEM CA certificate for the Nibe controller. Example: `/homeassistant/nibe-ca.pem` (the file `/config/nibe-ca.pem` in Home Assistant). Leave blank to accept the controller's built-in self-signed certificate. | — |

> ⚠️ **Poll interval** — the controller is an embedded device; its REST API is secondary to managing your heat pump. The default of 30 seconds is recommended. A restart is required after changing this setting.

### Persistent notifications

The bridge surfaces important events in the HA notification bell.

| Notification | Trigger | Clears automatically |
|---|---|---|
| **Active Alarm(s)** | One or more alarms on the controller | Yes — when all alarms clear |
| **API Unreachable** | `api_failure_threshold` consecutive fetch failures | Yes — on next successful fetch |
| **Write Failed** | A register write was rejected or timed out | Yes — on next successful write |
| **Started Without Device** | Controller unreachable at bridge startup | Yes — on first successful poll |
| **Dynamic entity disabled in HA** | User disabled a dynamic entity; bridge re-enabled it | No — replaced on each occurrence |
| **Entity disabled in HA** | User disabled a static entity via HA settings | No — replaced on each occurrence |
| **Nibe Menus — Dashboard updated** | Dynamic point appeared/disappeared in `menus` mode | No — dismissed manually. One per switch that caused it, replaced when that switch changes again |
| **System type not recognised** | The controller reports a controller or heat pump type code the bridge does not know | Yes — when every code is recognised |
| **No Entities Enabled** | `mode` is `none`, so no entity is enabled at startup | No — dismissed manually |
| **Connectivity Check** and **Test Suite** results | A run of the debug-mode buttons Test API Connection and Run Test Suite has finished | No — dismissed manually |
| **Entity ids changed** | An entity changed type (after an update, or a binary sensor reclassified to a sensor), so Home Assistant gave it a new entity id; lists old → new | No — dismissed manually, replaced on the next occurrence |

Alarms are polled every 10 seconds, regardless of `poll_interval` — an alarm condition appears in HA within 10 seconds of occurring.

### Alerts for automations

The **Bridge Alerts** event entity on the Management device fires once per change, so an automation can act on the moment instead of watching a sensor. Its event types are `alarm_active` (a new alarm, or a different set of alarms; the attributes list them), `alarm_cleared`, `api_unreachable`, `api_restored`, `write_failed`, `write_restored` and `main_loop_error`. Each event carries `severity`, `message` and `context` as attributes. Events are not stored: an alarm that is already active when the bridge starts raises `alarm_active` once at that start, as it does the notification. The same alerts are published, not retained, on the topic `nibe/browser/bridge/alert`.

### Credentials via secrets.yaml

As an alternative to entering credentials in the app UI, you can supply them via `secrets.yaml` — useful if you share your HA configuration in a repository.

**Nibe API credentials** — supply a pre-encoded Basic auth token:

```yaml
# secrets.yaml
nibe_basic_auth: "dXNlcjpwYXNzd29yZA=="   # base64 of "user:password"
```

Generate the token:
```
echo -n "username:password" | base64
```

On Windows (PowerShell):
```
[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes("username:password"))
```

**MQTT credentials:**
```yaml
# secrets.yaml
mqtt_user: "my_mqtt_user"
mqtt_password: "my_mqtt_password"
```

The bridge checks `/config/secrets.yaml` and `/homeassistant/secrets.yaml` automatically. This is the lowest-priority source — it only fills in credential fields left blank in the app configuration UI. Any value entered in the UI (options.json) always overrides `secrets.yaml` for that same field.

> ℹ️ Passwords containing special characters including `#` are supported when the value is quoted in `secrets.yaml`. As in any YAML file, a `#` after a space starts a comment: `mqtt_password: s3cret  # broker login` is read as `s3cret`.

### Changing credentials

Credential changes — whether in the app UI or in `secrets.yaml` — take effect on the next app restart. There is no live re-authentication flow. If the bridge is running and credentials change on the controller side, the bridge will log an authentication error and stop fetching data. Restart the app after updating the credentials in the configuration.

### TLS configuration

By default both connections — to the Nibe controller and to the MQTT broker — use unverified TLS or plaintext. This is acceptable on a trusted home network. If you want to strengthen either connection:

**MQTT broker TLS** — encrypts all traffic between the bridge and the broker.

Before enabling `mqtt_tls`, configure Mosquitto for TLS by adding to its configuration:
```yaml
certfile: fullchain.pem
keyfile: privkey.pem
```
These are the same certificate files used by the HA frontend. Then in the bridge:
1. Set `mqtt_tls` to `true`
2. Change `mqtt_port` to `8883`
3. Leave `mqtt_ca_cert` blank for Let's Encrypt or publicly-signed certificates
4. Set `mqtt_ca_cert` only for self-signed broker certificates

> ⚠️ Port 8883 will refuse connections until Mosquitto is configured for TLS.

**Nibe controller TLS** — the controller uses a self-signed certificate (`O=NIBE`, `CN=<serial number>`, no subject alternative name). The bridge accepts it without verification by default, which is acceptable on a trusted home network.

To verify it instead, save the controller's certificate in Home Assistant's config folder, for example from the Terminal & SSH add-on:

```sh
openssl s_client -connect <controller>:8443 -showcerts </dev/null | openssl x509 > /config/nibe-ca.pem
```

Then set `nibe_ca_cert` to `/homeassistant/nibe-ca.pem`: the bridge sees the config folder as `/homeassistant`. It has no access to `/ssl`. At startup the log says "verification enabled, pinned to the device certificate". If the file isn't found, the log says that `nibe_ca_cert` was not found and the add-on stops: it doesn't fall back to an unverified connection. The same happens when the path can't be read, for example a folder. Correct the path, or clear the option to connect without verification.

Check the fingerprint (`openssl x509 -in /config/nibe-ca.pem -noout -fingerprint -sha256`) against one taken from a second machine or a known-good moment. The bridge then pins that exact certificate: any other certificate fails the handshake. The hostname check is skipped, because the certificate names neither the host name nor the IP address. The "Test API Connection" button verifies it the same way. If the controller makes a new certificate (for example after a factory reset, or when the old one expires), the bridge stops reaching the API until you save the new one. A CA certificate, or a certificate that does carry a subject alternative name, keeps full hostname checking.

---

## How Data Gets to HA

### Polling

The bridge fetches all data points from the Nibe controller in a single bulk HTTP request on every poll cycle. The default interval is 30 seconds — every entity updates at most once per cycle, and only when its value changed: an unchanged value isn't sent again, so a quiet system causes almost no MQTT traffic, even with the 900+ entities of `menus` mode.

This means:
- **The value you see in HA is always up to one poll interval old.** If the compressor starts, it will appear in HA within 30 seconds (default), not instantly.
- **There is no push notification from the controller.** The bridge polls; the controller does not call home.
- **Alarms are an exception** — the bridge polls the alarm endpoint every 10 seconds regardless of `poll_interval`, so an alarm appears in HA within 10 seconds of occurring.

Use the **Force Poll** button on the Management device to trigger an immediate fetch after making a change on the controller itself.

### MQTT retained messages

All entity discovery configs and state values are published to the MQTT broker as **retained messages**. This means:
- When HA restarts, the MQTT integration reads all retained values from the broker immediately — entities appear with their last-known values before the first poll completes.
- When the bridge restarts, it reconnects and restores its entity list from the broker's retained messages rather than rediscovering from scratch.
- The broker is the bridge's main state store. The bridge itself keeps only a few small files in its `/data` volume: your snapshots, the learned dynamic-point relationships, the applied mode, the points you enabled and similar bookkeeping.

### Startup window

After the bridge starts, there is a window of approximately 30 seconds before the first poll completes and all entity states are populated. During this window, newly registered entities may appear as `unavailable` in HA. This is normal — they will update on the first successful poll.

If entities remain `unavailable` for more than a minute, check the app log and the **API Reachable** binary sensor on the Management device.

### No historical backfill

The bridge only provides current values. If the bridge is stopped for any period — planned or unplanned — data from that window is not collected and cannot be recovered. For long-term data retention, the HA Recorder or an external database (InfluxDB, MariaDB) is recommended.

---

## Entity Modes

The `mode` option controls which data points are enabled as HA entities at startup. Changing mode requires an app restart — by default it disables entities not in the new set, including any extras you enabled manually via the Entity Manager card. Set `mode_switch_behavior` to `merge` if you'd rather a mode change only ever add entities, never disable any.

| Mode | Description |
|---|---|
| `essential` | A small starting set of 31 points: outdoor and return line temperatures, the outdoor unit's refrigerant circuit, fan and compressor figures, degree minutes and the heating and cooling curve points — recommended starting point |
| `monitoring` | A broader view similar to the Nibe Uplink cloud service |
| `advanced` | Monitoring plus diagnostic and tuning registers (PV panel mode, compressor tuning, periodic hot water increase, manual power settings) |
| `menus` | All points referenced in the Nibe controller's menu structure, plus a dedicated **Nibe Menus** dashboard that mirrors the controller's physical menu hierarchy — recommended for users familiar with the Nibe installer menus |
| `all` | Every available data point — see warning below |
| `none` | Nothing enabled — manage everything manually via the Entity Manager card |

> ⚠️ **`all` mode** can create over a thousand HA entities on a fully equipped installation. This will noticeably affect dashboard performance and database size. Use `advanced` instead — it covers almost every register a typical user would want.

The Management device's **Entity Mode** sensor confirms which mode is currently active.

---

## Entities in Home Assistant

After starting, two devices appear under **Settings → Devices & Services → MQTT**:

- **Your controller device** (named after your hardware — e.g. **SMO S40**, **VVM S320**) — all discovered sensors and controls. Its page shows the model (the controller and heat pump the type codes name, for example `SMO S40 · S2125-12`, unless the controller reports a name of its own), the serial number, and the firmware of the controller and of the heat pump's outdoor unit, for example `SMO S40 4.13 · S2125-12 3.3.1`. The controller's patch level is not available locally, so the controller shows major and minor only.
- **Management device** — controls for the bridge itself. Its page shows the same model and serial number, the bridge's version as its firmware, and a link to the controller device it belongs to.

### Entity types

The bridge creates the following HA entity types from the controller's data points:

| Type | Examples | Writable |
|---|---|---|
| `sensor` | Outdoor temperature, supply temperature, degree minutes, energy counters, compressor frequency | No |
| `binary_sensor` | Compressor running, pump active, alarm present, AUX relay state | No |
| `number` | Heating curve offset and slope, hot water setpoint, DM start/stop thresholds | Yes |
| `switch` | Operating mode overrides, auxiliary heat enable, holiday mode | Yes |
| `select` | Smart Mode (Normal/Away), heating system type, language | Yes |
| `button` | Alarm reset, fan de-icing start | Yes (trigger-only) |
| `time` | Periodic increase start time, hot water circulation start times | Yes |

Where NIBE documents what a binary sensor's on and off mean, it has a Home Assistant device class, so it reads **Running**/**Not running** (the compressor, circulation and heating medium pumps), **Open**/**Closed** (the pool and ACS diverter valves) or **Problem**/**OK** (the active alarm) instead of On/Off, in Home Assistant's own language. The other binary sensors read On/Off.

On a fully equipped S-series installation the bridge typically creates 900–1,200 entities. The `essential` mode enables around 30 of the most useful ones at startup; the rest are available via the Entity Manager card.

Home Assistant draws a sensor's history as a line graph when it has a unit, and as coloured bars, one colour per value, when it has none. Most unitless sensors are codes, such as operating modes, statuses, alarm numbers and relay states, and those keep the bars. A small set of unitless quantities is graphed and kept in long-term statistics: compressor counts and sizes, compressor starts, the number of active heat pumps, fan speeds, the raw pressure sensor readings and the active external additional heat steps. Running totals, such as compressor starts and operating hours, count up, so a statistics graph set to the **change** statistic shows the starts or hours per day, week or month. The bridge picks all of these by point number, so the choice is the same in every language.

Entities fall into two categories:
- **Diagnostic** — read-only sensors: temperatures, pressures, flow rates, operating states
- **Config** — writable settings: setpoints, operating modes, schedules

> ⚠️ **Config entities write directly to the controller.** Changes in HA are sent to the controller immediately. If you are exploring unfamiliar registers, observe their current values before writing. The Entity Manager card shows a **Writable** badge on any entity that accepts commands.

> ℹ️ **Entity names follow the `language` setting, not the controller's own on-screen language.** Set `language` to translate entity titles/descriptions (see [Configuration](#configuration)); leave it at `auto` (default) or pick `en` for English. Titles/descriptions come entirely from the controller's own REST API, translated via its `Accept-Language` header. Separately, the app ships its own small hand-maintained translation table for a handful of enum-style state *values* (e.g. "Auto", "Heating", "Cooling") that the controller doesn't translate on its own — this covers bg, cs, da, de, es, et, fi, fr, hu, it, lt, lv, nl, no, pl, ro, ru, sk, sl, sv and uk; any other `language` falls back to English for these specific values, even though titles/descriptions still translate via the API as normal. The dropdown lists every language the controller's own "Language" select entity supports, hand-verified against real firmware since NIBE documents none of this. Only nl, de, and sv have been confirmed against a live controller; the rest are expected to work the same way but are untested — none is known to fail outright, and an unrecognised code falls back to English silently, never an error.

### Dynamic data points

Some data points only appear when a related feature is active. These **dynamic data points** are added and removed automatically as the controller's state changes.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/nibe-dynamic-points-dark.svg">
  <img alt="Dynamic points lifecycle" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/nibe-dynamic-points.svg">
</picture>

**First-time discovery** — when you flip a switch for the first time, the bridge runs a one-time learning scan:
- It watches for new data points to appear for up to 90 seconds after your write
- If new points appear, the relationship is recorded permanently — future flips open the same scan window
- If no new points appear, the switch is recorded as non-controlling and future writes execute immediately

**Changes made on the controller** — a switch or drop-down changed on the controller's own display is noticed too, and the points it shows are learned the same way. The Changelog lists these as "set on the controller to". The bridge only watches; nothing is written to the heat pump.

**After learning** — the bridge immediately opens the 90-second scan window when you flip a known controlling switch. Dynamic entities appear or disappear when the REST API's point list catches up: anywhere from a few seconds to about a minute after the write, either way, even though the controller's own display shows the change at once. The values of existing points keep updating every poll.

**Firmware updates** — if a firmware update changes which points a switch shows, the next flip records the new outcome in place of the old one; the points appearing or disappearing show in the Changelog as usual.

A firmware update gets its own Changelog entry, marked **firmware update**: the version that changed (for example `Version (EB100): 4.13 → 4.14`), the points the update added or removed, and the points whose register description it changed, such as a new range or unit (`min 55 → 550`). The bridge recognises an update by a changed version register, and only compares once the controller has served the same point list for five minutes, since a controller restarting after an update briefly serves an incomplete one. Dynamic points are checked each time they appear, against what was recorded when they were last shown: a setting can show or hide them but not change their description, so a difference is reported as a firmware change. Which dynamic points are shown counts at an update too: the update keeps your settings, so one shown before the update but not after was removed by it, and one newly shown was added. Between updates, a dynamic point appearing or disappearing is a setting and not reported as an update. The record is kept in `/data`; after a change of the `language` option it is renewed silently, since units follow the language.

> ℹ️ **This is not watertight.** The controller's version register shows only major and minor (4.13, not 4.13.12), so an update that only raises the patch level isn't recognised; its changes simply become the new reference. In NIBE's version history that was 14 of 69 releases, and the ones since the local REST API exists (4.7.6, 4.8.7 and 4.12.8) changed no registers. Points that appear or change without a version change can't be told apart from a setting or newly connected hardware, so they aren't reported as an update. myUplink shows the full version, but only through NIBE's cloud.

> ⚠️ **Disabling a dynamic entity via HA (cog icon) is not supported.** Dynamic points exist because the firmware exposes them — their lifecycle is firmware-controlled. The bridge re-enables any dynamic entity disabled via HA. To permanently stop seeing a dynamic entity, change the value of the register that controls it.

> ℹ️ When two switches are flipped in quick succession, the Changelog's **Triggered by** field shows the most recent write at the time of detection — this attribution is approximate. The point appearances and disappearances themselves are always detected correctly.

Use the **Flush Dynamic Map** button to clear all learned relationships and start fresh. Only visible when **Debug mode** is enabled.

### Management entities

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/management-device-dark.png">
  <img alt="The Management device" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/management-device-light.png">
</picture>

| Entity | Type | Category | Description |
|---|---|---|---|
| Entity Mode | Sensor | Diagnostic | Currently applied entity mode — read-only |
| Smart Mode | Select | Config | Switch between Normal and Away mode |
| Aid Mode | Switch | Config | Auxiliary-heat-only mode — readable and writable |
| Reset Alarms | Button | Config | Clear all active alarms on the controller (the controller's alarm service; the Reset alarm register 3478 refuses writes) |
| Force Poll | Button | Config | Trigger an immediate data fetch |
| Regenerate Dashboard | Button | Config | Rebuild the Nibe Menus dashboard (only in `menus` mode) |
| Enabled Entity Stats | Sensor | Diagnostic | Number of entities enabled in HA; the attributes hold the total number of points, how many are active, the difference between the two, the percentage enabled, the writable count, the breakdown by type and category, and the write totals |
| Active Alarms | Sensor | Diagnostic | Number of active alarms; attributes contain full alarm detail |
| Bridge Alerts | Event | Diagnostic | Fires when something needs attention: an alarm appears or clears, the controller stops or starts answering, a write fails or recovers. The event type says which; the attributes carry the severity, a message and details such as the alarms |
| API Reachable | Binary sensor | Diagnostic | ON when the last bulk fetch succeeded |
| Bridge Started | Sensor | Diagnostic | When the bridge started |
| Detected System | Sensor | Diagnostic | The controller and heat pump named by the controller's own type codes, for example `SMO S40 · S2125-12`: the series from the heat pump type, the size from its compressor size. The attributes hold both codes and the size. A code the bridge does not know shows as `unknown type 99`. One code is shared by the F2040-6 and the F2050-6, so both read `F2040/F2050-6` |
| API Last Fetch | Sensor | Diagnostic | Timestamp of the last successful bulk data fetch |
| API Fetch Duration | Sensor | Diagnostic | Duration of the last bulk fetch in seconds |

The following entities are only visible when `debug_mode` is enabled (a separate setting from `log_level` — see [Configuration](#configuration) above):

| Entity | Type | Description |
|---|---|---|
| Flush Dynamic Map | Button | Clear all learned dynamic point relationships |
| Run Test Suite | Button | Trigger the built-in test suite — takes roughly 30 minutes on an ODROID-M1 for the current suite size; the sensor stays `running` until it finishes |
| Test Suite Result | Sensor | Last test suite outcome — full detail in the Attributes tab |
| Test API Connection | Button | Run an independent ping + curl check against the configured Nibe controller — useful for diagnosing "can't reach the device" issues without SSH/terminal access to the HA host |
| Connectivity Check Result | Sensor | Last connectivity check outcome — ping and curl detail (including HTTP status and whether credentials were accepted) in the Attributes tab |

> 💡 **Force Poll** is useful after making a change on the controller — it updates HA immediately rather than waiting for the next scheduled poll.

> 💡 **API Reachable** can be used in an automation to alert you if the bridge loses contact with the controller while still running. **Bridge Started** changes when the bridge has restarted.

### Entity attributes

Every entity exposes static attributes from the firmware metadata, visible in the entity detail panel and accessible in templates and automations.

| Attribute | Description |
|---|---|
| `default_value` | Factory default value in display units — e.g. `20 °C`. Useful for restoring after experimentation. |
| `default_status` | Number, select and switch settings with a factory default only: `default` while the value equals it, and once it differs `✏️ default: 20 °C` — on/off for a switch, the option for a select, in your language. Follows the value live; the Nibe Menus tiles show it next to the value. |
| `raw_value` | Selects, sensors whose states are labels (modes, statuses) and the status sensor 2022 and the compressor restrictions 661 only: the number the controller reports, as the state shows its label or text. Use it in templates and automations, since the labels change with your language. Follows the state; it may arrive a moment after it. |
| `point_id` | The numeric register ID used internally by the bridge and the REST API. |
| `modbus_register` | The Modbus register address — for cross-referencing with installer documentation. |
| `modbus_register_type` | `input` or `holding`. Input and holding registers are numbered separately and some numbers exist in both, so a register is identified by the two together. With the Modbus integration (nibe_heatpump), input register *n* is its entity `…_3xxxx` with 30001 + *n*, holding register *n* `…_4xxxx` with 40001 + *n*. Absent for points without a Modbus register. |
| `writable` | `true` if the register accepts write commands. |
| `description` | The firmware's own description string, where provided. Sometimes contains enum value meanings. |
| `mapping` | Only on sensors and selects whose value labels come from the bridge rather than the firmware: `confirmed` (checked against a live controller), `partial` (some values confirmed; an unknown value shows as a plain number) or `inferred` (not confirmed on a controller yet). |

Most attributes are published once when an entity is enabled. `default_status` and `raw_value` are the exceptions: they follow the value and are republished when it changes.

> 💡 **Help confirm value labels.** For an entity marked `inferred` or `partial`, the Entity Manager card's details panel has a **Report what your controller shows** link. It opens a GitHub issue asking for what Home Assistant shows and what the controller display or myUplink shows at the same moment. No programming needed, and it's how labels for hardware the project can't test get confirmed.

```yaml
# Example: show deviation from factory default
{{ states('number.nibe_smo_s40_room_sensor_setpoint') }} vs default {{ state_attr('number.nibe_smo_s40_room_sensor_setpoint', 'default_value') }}
```

An entity's attributes show in its details panel in Home Assistant, here those of a select with `default_status`, `raw_value` and `mapping`:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/entity-attributes-dark.png">
  <img alt="Attributes of the SPA cooling influence select" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/entity-attributes-light.png">
</picture>

### Aid Mode

Aid Mode is the controller's auxiliary operation, a type of emergency mode. The installation tries to produce heat and hot water despite a fault; when the compressor is not running, any electric additional heat produces the heat. On the controller it is offered on the alarm screen as "Start auxiliary mode", and only when an alarm action has been selected in menu 7.1.8.1.

> ⚠️ **A heat pump delivers roughly 3–5× more heat per unit of electricity than a resistive heater. Running in Aid Mode unexpectedly will significantly increase your energy bill.**

Aid Mode is readable and writable — you can turn it off from HA.

> 💡 **Create an automation** to alert you when Aid Mode activates: Settings → Automations → New → Trigger: State → Entity: Aid Mode → To: On → Action: Notify → "Heat pump is running in Aid Mode — check for faults"

### Energy dashboard

The bridge exposes energy and power data points compatible with HA's built-in Energy dashboard under **Settings → Dashboard → Energy**.

> 💡 Search for `kWh` in the Entity Manager card to find all energy registers on your installation. Lifetime accumulator registers (`total_increasing`) are suitable for energy dashboard tracking; instantaneous power registers (`measurement`) for power monitoring.

**Tot. consumption** (28393) is the lifetime electricity use the controller reports and can be added to the Energy dashboard as an individual device. Together with **Tot. production** (28392) it is also the basis for the efficiency (COP) figures in [Getting More from the Data](#getting-more-from-the-data). Both totals have been available through the Local REST API since firmware 4.7.5.

> 💡 If the heat pump already has its own kWh meter, add only one of the two to the Energy dashboard as the heat pump's device, or its use is shown twice. Comparing the two over a few days is worthwhile: NIBE's counter is the controller's own figure, and on an SMO S40 whether the immersion heater is counted can depend on its energy log settings (firmware 2.25.6 added the option).

---

## Using the Bridge in Automations

All entities created by the bridge are standard HA entities — they work in automations, scripts, templates, and the Energy dashboard exactly like any other HA entity.

### Entities as triggers

Any sensor or binary_sensor can trigger an automation. Common trigger patterns:

**Alert when Aid Mode activates:**
```yaml
trigger:
  - platform: state
    entity_id: switch.nibe_smo_s40_aid_mode
    to: "on"
action:
  - action: notify.persistent_notification
    data:
      message: "Heat pump switched to Aid Mode — compressor is off. Check for faults."
      title: "Heat pump alert"
```

**Alert when the bridge loses contact with the controller:**
```yaml
trigger:
  - platform: state
    entity_id: binary_sensor.nibe_smo_s40_api_reachable
    to: "off"
    for:
      minutes: 5
action:
  - action: notify.persistent_notification
    data:
      message: "Nibe bridge cannot reach the controller. Check network and controller."
      title: "Heat pump unreachable"
```

**Adjust hot water temperature at night:**
```yaml
trigger:
  - platform: time
    at: "22:00:00"
action:
  - action: number.set_value
    target:
      entity_id: number.nibe_smo_s40_hot_water_comfort_mode_start_temperature
    data:
      value: 45
```

### Write commands as actions

Writable entities (marked with the **Writable** badge in the Entity Manager card) accept standard HA service calls:

| Entity type | Service | Notes |
|---|---|---|
| `switch` | `switch.turn_on`, `switch.turn_off`, `switch.toggle` | Aid Mode, operating mode overrides |
| `number` | `number.set_value` | Setpoints, temperature targets, curve settings |
| `select` | `select.select_option` | Operating mode, heating system type |
| `button` | `button.press` | Alarm reset, force poll, dashboard regen |

> ⚠️ Write commands go directly to the controller. The bridge confirms the write was accepted by the firmware but does not verify the controller acted on it — some values are overridden by the firmware's own logic. See [Firmware-controlled values](#firmware-controlled-values--what-you-can-and-cannot-change).

### Switching to Away mode when you leave

```yaml
trigger:
  - platform: zone
    entity_id: person.your_name
    zone: zone.home
    event: leave
action:
  - action: select.select_option
    target:
      entity_id: select.nibe_smo_s40_smart_mode
    data:
      option: Away
```

### Reading entity attributes in templates

Every entity exposes `point_id`, `modbus_register`, `modbus_register_type`, `writable`, and `default_value` as attributes. These are accessible in templates:

```yaml
# Show current heating curve offset vs factory default
{{ states('number.nibe_curve_offset') }}
(default: {{ state_attr('number.nibe_curve_offset', 'default_value') }})
```

A select or a status sensor shows a label in your language, so a template that needs the number reads `raw_value` instead of comparing labels:

```yaml
# 0 = Off, 2 = Comfort, 6 = Saving, 8 = Saving PLUS, whatever the language
{{ state_attr('select.nibe_smo_s40_spa_cooling_influence', 'raw_value') }}
```

---

## Getting More from the Data

The bridge publishes what the controller reports. Some of the most useful figures, such as the heat pump's efficiency per day, take a little combining in Home Assistant. Everything below uses HA's own helpers; no extra add-ons or integrations are needed.

The entity ids below are from an installation whose device is named "Nibe SMO S40". Yours may differ: search the Entity Manager card for the point number to find the entity.

### Heat pump efficiency (COP)

The coefficient of performance (COP) is the heat produced divided by the electricity used. A COP of 4 means 4 kWh of heat from 1 kWh of electricity. It can be looked at over three time spans:

| COP over | Built from | Good for |
|---|---|---|
| A day, week or month | The lifetime totals, through utility meters | Comparing periods, seeing the effect of cold weather or a changed setting |
| The heat pump's lifetime | The lifetime totals directly | One overall figure; it barely moves after the first year |
| The previous hour | The energy log | A rough look at the last hour |

The lifetime totals are **Tot. production** (28392) and **Tot. consumption** (28393), both in kWh.

**COP per day (or week, or month).** Create two **Utility Meter** helpers (Settings → Devices & services → Helpers → Create helper), one with Tot. production and one with Tot. consumption as input sensor, both with a daily reset cycle. Then create a **Template** sensor helper that divides them, with state class *Measurement*. In YAML the same setup is:

```yaml
utility_meter:
  nibe_production_daily:
    source: sensor.nibe_smo_s40_tot_production
    cycle: daily
  nibe_consumption_daily:
    source: sensor.nibe_smo_s40_tot_consumption
    cycle: daily

template:
  - sensor:
      - name: "Nibe COP today"
        state_class: measurement
        state: >
          {% set used = states('sensor.nibe_consumption_daily') | float(0) %}
          {{ (states('sensor.nibe_production_daily') | float(0) / used) | round(2) if used > 0 else none }}
```

Add a second pair with `cycle: monthly` for a monthly COP.

**COP over the lifetime.** The same template, using the two totals directly:

```yaml
{% set used = states('sensor.nibe_smo_s40_tot_consumption') | float(0) %}
{{ (states('sensor.nibe_smo_s40_tot_production') | float(0) / used) | round(2) if used > 0 else none }}
```

The `if used > 0` check matters: without it, the template fails with a division by zero whenever consumption reads 0 or is unavailable, for example right after a restart.

**COP for the previous hour.** The energy log reports produced energy for heating (25154) and cooling (25157), and used energy for heating (25158), cooling (25161) and by the additional heater (25162). Divide the produced energy by the used energy. Counting the additional heater gives the efficiency of the whole system, which is what the electricity bill reflects; leaving it out gives the heat pump's own. The values come in steps of 0.01 kWh, and an hour without heating reads 0, so treat this figure as rough.

### Reading the energy log correctly

The energy log points are titled "over the past hour", but each one covers the **previous full clock hour**, not the last 60 minutes: at 14:20 it shows what happened between 13:00 and 14:00. The value changes once an hour, and Home Assistant records it when it arrives, so in a graph every hour appears one hour late.

Don't add up energy log values into daily totals. Home Assistant only records a new state when the value changes, so two hours in a row with the same value (easy at low load, given the 0.01 kWh steps) count as one. For anything longer than an hour, use the lifetime totals with a utility meter, as above.

### Statistics graphs and ratios

A statistics graph shows, for each period, the mean, minimum or maximum of a sensor's values within that period. For a ratio such as the lifetime COP, that is the average of the lifetime figure during the period, not the COP of the period itself. After a few years of history it hardly moves: a week with a COP of 3 can show up as 5.6, the same as every other week.

To see the COP per period in a statistics graph, graph the per-period sensor (such as "Nibe COP today" above), not the lifetime one. A statistics graph set to the **change** statistic shows how much a lifetime total grew per period, so graphing Tot. production and Tot. consumption that way shows the energy produced and used per day, side by side.

---

## Entity Manager Card

The bridge exposes over a thousand data points. The companion Lovelace card is the practical way to manage which are enabled — without it, the default HA device page is impractical at this scale.

On every startup the bridge automatically copies the card file, registers it as a Lovelace resource, and creates the **Nibe Bridge** dashboard. The dashboard is created once and never overwritten — it is yours to customise. In `menus` mode, a **Nibe Menus** dashboard is also created and rebuilt on every startup to reflect your current enabled entities.

> ℹ️ The card file in `/config/www/` is replaced on every app start. Do not edit it directly.

If you manually delete the Nibe Bridge dashboard, restart the app — it recreates missing dashboards automatically.

### Features

- **Search** — fuzzy search across all point names as you type; also searches by unit (`°C`, `kWh`, `Hz`, `%`), point ID, and Modbus register number. Best matches appear first. Queries under 3 characters use exact matching; longer queries are typo-tolerant (typing `"temprature"` still finds temperature sensors). Requires a network connection on first load to fetch the Fuse.js search library from cdnjs; falls back to exact substring matching if unavailable.
- **Filters** — by type, status (enabled/disabled), and access (writable/read-only)
- **Sorting** — click any column header; click again to reverse
- **Enable / disable** — individually or in bulk via checkboxes
- **Entity details** — tap a row (or card on a phone) for the full metadata: Modbus register, unit, value range, divisor, factory default, and last metadata update time
- **Menu button** — in `menus` mode, a point that is on the Nibe Menus dashboard has a **Menu** button that jumps to its menu there. A point in several menus (about one in twenty) shows **Menu ▾**, which lists them; the details also say where it is found. Handy when you know a setting but not which menu it is in: search for it by name, then tap Menu. A menu your system does not show (the other hardware family, an accessory that is not added) gets no link. Points the dashboard adds below a controlling switch have no Menu button
- **Writable badge** — entities that accept write commands are marked; changes go directly to the controller
- **Changelog** — badge shows unread events: points the controller showed or hid (each identifying the controlling register that caused the change, where known), and firmware updates
- **Mobile layout** — card-based view with larger touch targets on small screens

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-search-dark.png">
  <img alt="Entity Manager card searching for &quot;degree&quot;" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-search-light.png">
</picture>

In `menus` mode each row has a **Menu** button. A point that is in several menus shows **Menu ▾**, and tapping it lists them:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-menu-list-dark.png">
  <img alt="The Menu button of Degree minutes, listing the three menus it is in" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-menu-list-light.png">
</picture>

Tapping a row opens the full metadata of a data point, with the menus it is found in:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-details-dark.png">
  <img alt="Entity details of the outdoor temperature" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/card-details-light.png">
</picture>

### Nibe Menus dashboard

When `mode` is set to `menus`, the bridge creates a second dashboard — **Nibe Menus** — that mirrors the physical menu structure of the Nibe controller. The same hierarchy an installer navigates on the controller touchscreen appears as HA dashboard views: 186 menus, organised exactly as Nibe structures them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/menus-plus-functions-dark.png">
  <img alt="Nibe Menus dashboard, menu 4.2 Plus functions" src="https://raw.githubusercontent.com/whatsinabyte/nibe-smo-mqtt-bridge/main/docs/img/menus-plus-functions-light.png">
</picture>

This makes `menus` mode the natural choice for users who already know the Nibe controller interface and want that same structure in HA — every setting is where you would expect it to be.

A few of the largest menus (currently "Indoor climate," "My system," "Installer settings & accessories," and the "Operating info" submenu under "Info") are too large to read comfortably as one long tab, so they appear differently: opening one shows a short summary plus a list of links to its own sub-sections, each of which is its own separate view reached by tapping through — rather than one continuously scrolling page. These sub-section views don't clutter the dashboard's own tab bar; you navigate to them from the summary page and back again with your browser's own back button.

A few menus apply to only one kind of system: the ground-source ones (GP1 pump, brine circuit, collector defrost) and 4.11.3 Fan de-icing. The bridge shows a tab only when it matches your system, which it works out from the heat pump's type code (and the model name the API reports). The **Detected System** sensor on the Management device shows what it found. When the controller reports no product name, the same text is the **Model** on the Management device's card, next to the serial number. If it reads `unknown type N`, the code is not in the bridge's table: open the issue the notification links to (or report the number on GitHub) and say which model your system is. If a type code is not in the bridge's table, every system type's menus are shown, and a notification gives the codes and a link to report them so they can be added. Nothing else is affected.

A few things to know about the Nibe Menus dashboard:

- **It is rebuilt on every startup** — unlike the Nibe Bridge dashboard which is created once and left alone, the Nibe Menus dashboard is regenerated each time the app starts to reflect which entities you currently have enabled. Do not customise its layout — changes will be overwritten on the next restart.
- **Dynamic points slot in automatically** — when a controlling switch exposes new registers, they appear in the correct menu location in the dashboard. Reload the dashboard in your browser when you see the "Nibe Menus — Dashboard updated" notification.
- **Use Regenerate Dashboard** on the Management device to rebuild it manually without restarting the app — useful after enabling or disabling a batch of entities.
- **Switching away from `menus` mode** removes the Nibe Menus dashboard automatically on the next restart.
- **Settings are tiles with their control** — a number has − and + buttons that move the value by the setting's own step, the same step as on the controller (0.5 °C for a room setpoint); a select has a drop-down, a switch a toggle, a button a press button. The tile is named as in the controller's menu and shows next to its value *default*, or *✏️ default: 20 °C* once the value differs from the factory default — live, so it clears as soon as a setting is put back. Right above each tile an info box gives its range, its step when that is more than the smallest unit (*in steps of 0.5 °C*), and the setting's own explanation; a warning shows in orange. Home Assistant refuses a typed value between steps, and the number field on a device's own page has no arrows on a phone, so the dashboard is the easy place to change settings. Time settings and read-only values stay rows under a label with their range and default, with their explanation just above. The Entity Manager card's details panel shows a number's step too.



To add the card to an existing dashboard:

```yaml
type: custom:nibe-entity-manager-card
```

Optional configuration:

```yaml
type: custom:nibe-entity-manager-card
title: "My Heat Pump"         # optional; default: no header
pageSize: 250                 # optional; default: 50
suppressInitialToasts: true   # optional; default: true
```

**`title`** — shown in the card header. Leave empty when using a panel view where the view title already identifies the content.

**`pageSize`** — length of the data points table. Larger values mean fewer page turns when browsing.

**`suppressInitialToasts`** — suppresses toasts shown when the card first loads. With the default of `true`, only real-time dynamic entity changes produce toasts.

---

## Snapshots

A snapshot saves your current set of enabled entities under a name. Restore it later with one click to get back exactly that selection — useful for switching between profiles, recovering from an accidental mode change, or sharing a curated set with someone on the same hardware.

### Saving a snapshot

Open the Entity Manager card and click **Snapshots** in the toolbar. Enter a name (up to 40 characters) and click **Save**. The bridge stores the current enabled point IDs, the timestamp, and the applied mode at save time. Up to 10 snapshots can be saved; saving with an existing name replaces that snapshot.

### Restoring a snapshot

Click **Restore** next to a snapshot, then choose how to apply it:

| Option | What it does |
|---|---|
| **Replace current selection** | Disables everything currently enabled, then enables exactly the saved points — a clean slate |
| **Add to current selection** | Keeps everything currently enabled and additionally enables the saved points |

> ⚠️ **Restore is not available in `menus` or `all` mode.** Both modes manage the entity selection automatically — the mode re-applies on every restart and would overwrite any restored selection. Switch to `essential`, `monitoring`, `advanced`, or `none` first.

Dynamic points (firmware-controlled entities) are always protected during a flush restore — they are never disabled regardless of what the snapshot contains.

If a snapshot was saved on a different firmware version and some point IDs no longer exist, those points are silently skipped. The restore message tells you how many were skipped.

### Deleting a snapshot

Click **Delete** next to a snapshot and confirm. Deleted snapshots cannot be recovered.

### Persistence

Snapshots are stored in `/data/snapshots.json` inside the app's data volume. They survive app restarts, app updates/rebuilds, host reboots, and MQTT broker restarts. They are included in HA backups. The app itself never deletes this file — not even when **Remove frontend** is enabled, which only clears the dashboard, card file, and retained MQTT messages.

The one thing that does remove snapshots is **fully uninstalling the app** — Home Assistant's Supervisor deletes the entire `/data` volume as part of removing an app, before the app's own code runs again, so this happens regardless of any app setting. If you need to uninstall and reinstall (for example, to resolve a version-mismatch issue after local development), note the contents of your snapshots first if you want to recreate them afterward — an uninstall/reinstall is not the same as a normal restart or update, and snapshots do not survive it.

---

## Understanding Your Heat Pump

This section explains concepts that help you use the bridge and the Nibe Menus dashboard effectively. Nibe's documentation covers these topics partially at best.

### Degree minutes — how the controller decides when to heat

The controller does not use a simple on/off thermostat. It works with **degree minutes (DM)**, which NIBE's manuals describe as a measurement of the current heating or cooling demand in the house, and which determine when the compressor or the additional heat starts and stops.

The compressor starts when the degree minutes fall to the **Start compressor** value (menu 7.1.10.3, default −60 DM, range −1,000 to −30). The additional heat starts at a further **Relative DM start additional heat** below that (default 400, range 100 to 2,000). A higher Start compressor value gives more compressor starts and so more wear. If the supply temperature exceeds the calculated one by the **Max diff compressor** setting (menu 7.1.6.1), the controller sets the degree minutes to +1, and the compressor stops when there is only a heating demand.

The DM counter is visible in HA and is one of the most useful values for understanding why the heat pump is or is not running.

### Heating curve — slope versus offset

The heating curve determines the **supply temperature** — how hot the water going into the heating system should be — as a function of outdoor temperature.

**Offset** — shifts the entire curve up or down. If the house is consistently too cold or too warm by the same amount at all outdoor temperatures, adjust the offset only. This is the most common adjustment.

**Slope** — changes how aggressively supply temperature rises as outdoor temperature falls. Only adjust the slope if the house is comfortable at moderate outdoor temperatures but consistently too cold in very cold weather (or too warm in mild weather). The offset and slope interact: changing the slope requires rechecking the offset.

> ⚠️ **Room sensor changes the meaning of the temperature setting.** If a room sensor is installed and activated, menu 1.1 shows a desired room temperature in °C (5–30 °C for heating). Without one it shows a curve offset from −10 to +10. Installing or removing a room sensor changes the scale and interpretation of this setting — always verify the value after any room sensor hardware change.

### Auto mode and the averaging paradox

The controller uses an **averaged** outdoor temperature (filtered over a time you can set) to decide when to switch between heating and cooling seasons — not the current instantaneous reading. This prevents the system from switching modes on a single warm afternoon only to switch back that evening.

The practical effect is counterintuitive: on a warm spring day with 20°C outside, the system may still be in heating mode because the average, 24 hours by default, is still below the **Stop heating** temperature. This is not a fault. The filtering time can be set from 0 to 48 hours in menu 7.1.10.2; with 0 the current outdoor temperature is used.

### Firmware-controlled values — what you can and cannot change

Not all writable registers behave like typical HA controls. Some hold a value the controller works out itself, such as the degree minutes or the calculated supply temperature. The controller keeps updating them, so a value written to one is not a setting and is not expected to last. The settings, such as the heating curve and the thresholds in the menus, are the values the controller reads and keeps. The Nibe Menus dashboard lists those.

### SPA and SG Ready

Both **SG Ready** (menu 4.2.3) and **Smart Price Adaption** (menu 4.2.5) can change the heating and hot water, and the manual does not say which one wins when both are active. SG Ready works from two switch inputs: with a low price signal the indoor temperature offset goes up by 1 (or the room temperature by 1 °C), with an overcapacity signal by 2, and a blocking signal blocks the compressor and the additional heat like a tariff block. Smart Price Adaption adjusts by its own degree of effect from 1 to 10. Test the two together on your installation before relying on either for demand response.

### Aid mode and electricity bills

Aid Mode is what NIBE's manuals call auxiliary operation, a type of emergency mode: the installation keeps producing heat and hot water although something is wrong, which can mean the compressor is not running. Any electric additional heat then produces the heat. A heat pump in normal operation delivers roughly 3–5 kWh of heat per kWh of electricity; electric additional heat delivers 1:1, so electricity consumption can triple or quadruple while Aid Mode runs.

The bridge shows this through the Aid Mode switch entity. Create an automation to alert you immediately when Aid Mode activates.

### External sensor readings (menu 7.5.9.2)

The "External reading of value BT1 / BT25 / BT71 / BT5 / BT6 / BT7 / BT52 / BT50 / BT68 / BT69" registers let another system supply a temperature in place of a physical sensor. The first seven were added in firmware 2.21.12 and BT50 in 4.2.4. Each sensor has its own activation flag in menu 7.5.9.2. With the flag set, the controller uses the supplied value instead of its own sensor input, and the bridge exposes these registers as writable numbers.

A value written here is what the controller acts on, so only write one while its flag is set, and keep it current, for example from an automation. According to the firmware changelog (2.22.6), the controller raises a sensor alarm when no temperature data arrives for a while.

---

## Intentionally Unexposed Registers

Several registers that appear in the Nibe firmware are deliberately not exposed as controllable entities. This section explains which ones and why.

### How the list is made

The registers below are ones the bridge never writes: it shows each one as a read-only sensor, from an explicit list in the code. It doesn't go by the firmware's own `isWritable` flag, which is unreliable (it marks the operating mode 4064 read-only, for one) and which marks several of these registers writable anyway.

### Register 55884 — Set point value power (Modbus 5997)

The firmware lists it as a writable holding register, range 0–60 kW. It is not in NIBE's published Modbus register list, so what a written value does, and whether the controller clears it by itself, is not documented. A value left in place could keep the compressor at a power that the degree-minute control did not choose, so the bridge does not write it.

### Manual electricity price registers 26817–26840

24 registers holding the hourly electricity prices of menu 4.2.5.1, *Manual electricity price input*: prices entered by hand **instead of** downloaded through myUplink, for Smart Price Adaption and Smart Energy Source. They are not where the myUplink spot prices go — with SPA on myUplink prices they keep whatever was entered by hand, often nothing (an hour never set reads 2147483647, the register maximum, which the bridge shows as unavailable, or 0), so they don't show the price SPA is acting on. The firmware 3.5.5 release notes say the input "can also be configured via Modbus TCP"; that is the only write path. Nibe does not document the expected value format in any publicly available manual — the exact scaling and interaction with the controller's SPA logic are unconfirmed.

### Register 55749 — Block new compressor (Modbus 5551)

A holding register with a range of 0–1, which the REST API marks `isWritable: false`. It is not in NIBE's published Modbus register list, and neither the manuals nor the firmware changelog say what it does or when it accepts a write, so there is no basis for writing it. Shown as a read-only sensor.

### Register 4030 — More hot water, number of minutes

Flagged `isWritable: false` by the firmware, and on an S1155 the controller answers every write with HTTP 400 "Bad request". It most likely counts down the minutes left of a running "More hot water" (menu 2.1), filled in by the controller itself, so it is shown as a read-only sensor.

### Register 3478 — Reset alarm

Flagged `isWritable: false` by the firmware, and on an S1155 the controller answers a write of 1 with HTTP 400 "Bad request", also while an alarm is active. Shown as a read-only sensor. To clear alarms, use the **Reset Alarms** button on the Management device: it uses the controller's alarm service (`DELETE /notifications`), and on an S1155 it cleared an active alarm within one poll.

### Registers 257, 4908, 4909 — Inverter fault reset, Initiate inverter, Force initiated inverter

Trigger registers for the compressor's inverter. The firmware declares no range for them (minimum equals maximum), so as numbers they would get the bridge's ±100 fallback slider, and what a written value starts is undocumented. Showing them as read-only sensors is a deliberate safety choice, not a finding that they aren't writable: they are holding registers, the firmware flags 257 as writable, and no write has been tried on a live unit. An inverter fault can be reset at the display.

### Registers 3754, 22150 — Activate forced control, Heat pump test silent mode (EB101)

Service functions from menu 7.5.1.1 Test mode: forced control runs components regardless of demand, and the test mode runs the heat pump outside its normal control. Used wrongly they can damage the heat pump, and they are only needed for troubleshooting at the unit. Shown as read-only sensors; set them on the display.

### Register 4084 — Max step internal additional heat

The controller's own maximum additional heat step: menu 3.1.9 shows it as an info row that can't be changed, and the firmware has no setting for it. It reads 3 on an S40. Shown as a read-only sensor; it was a number before.

### Register 4797 — SPA area

The area for Smart Price Adaption, shown by name, such as "NL". It is a read-only sensor, because the controller offers only the areas of one market: an SMO S40 has been seen offering NL and nothing else, so a dropdown with every area would offer values the controller doesn't. Only NL (120) has been read on a controller; the other names are from the firmware 4.15 list. SE3, GER and PL each occur under two values there (22 and 127, 125 and 129, 124 and 128), so those six carry the code in the label ("SE3 (22)", "SE3 (127)"). The number is also in the `raw_value` attribute. A value without a name shows as the number; 255 is the factory default. It was a number before.

### Register 1948 — Holiday function status

A status, not a setting. Holidays are entered in menu 6.1 (a predefined heating and/or hot water mode, dates, a name, on/off), and none of that is an API point. 1948 reads -1 ("No active holiday") with no holiday and with a future holiday entered and turned on (S1155); its values while a holiday is active haven't been seen yet and show as numbers. Shown as a read-only sensor.

---

## Known Limitations

These are design constraints, not bugs. Understanding them helps set the right expectations.

**Poll lag** — entity values update on each poll cycle, not in real time. The default 30-second interval means any change on the controller appears in HA up to 30 seconds later. Reducing `poll_interval` reduces the lag at the cost of more API load on the controller — the controller is an embedded device and its REST API is secondary to its core function.

**No historical backfill** — if the bridge is offline for any period, data from that window is not collected. There is no mechanism to retrieve historical values from the controller.

**Dynamic entities re-enable themselves** — dynamic data points are firmware-controlled. If you disable a dynamic entity via the HA settings cog, the bridge detects this and re-enables it, because the firmware continues to report that point. To stop a dynamic entity from appearing, change the register value that controls it (e.g. switch the controlling switch off). See [Dynamic data points](#dynamic-data-points).

**One controller per bridge instance** — the bridge connects to one Nibe controller. To monitor two or more controllers, install the app multiple times — one instance per controller. Each instance connects to a different IP address and runs independently.

> ⚠️ **Choose distinct `device_name` values before starting.** The bridge derives a unique internal identifier from the controller's serial number, so there is no risk of MQTT topic collision between instances. However, all Nibe controllers expose the same ~1,200 data points with identical names — "Outdoor temperature", "Supply temperature", "Degree minutes", and so on. If you leave both instances at the default device name, HA will suffix the second instance's entities with `_2`, `_3`, and so on to avoid collisions. The result is two sets of identically-named entities that are impossible to tell apart at a glance.
>
> Use names that reflect the physical installation — `"Nibe Garage"` and `"Nibe Main House"`, or `"Heat Pump North"` and `"Heat Pump South"`. The device name becomes the prefix on every entity name, so `"Nibe Garage"` produces `sensor.nibe_garage_outdoor_temperature`, which is immediately clear. Set this before the first start — changing `device_name` after initial discovery orphans the old entities in HA and creates new ones under the new name.

**Write confirmation is not state verification** — when you write a value, the bridge confirms the firmware accepted the write, but does not verify the controller's actual state changed. Some registers are recalculated by the firmware's own control logic and may not hold the written value. See [Firmware-controlled values](#firmware-controlled-values--what-you-can-and-cannot-change).

**An unreachable controller makes every entity unavailable** — after `api_failure_threshold` failed polls in a row (default 3, about 90 seconds), together with the "API Unreachable" notification, every data point entity is published unavailable rather than left showing its last value. The first successful poll brings them back. Home Assistant ignores actions on unavailable entities, so a write from an automation is dropped without an error. A command published directly over MQTT fails and is logged. An automation that has to act during an outage needs another path to the controller.

**No write rate limiting** — the bridge does not throttle write commands. Rapidly writing to the same register in an automation loop is technically possible but not recommended — the controller may queue or reject rapid writes.

**Restart required for configuration changes** — changing any option, for example `nibe_host`, credentials, `poll_interval`, `mode`, `mode_switch_behavior`, `log_level`, `debug_mode` or `language`, requires an app restart. There is no live reconfiguration path.

**Entity name translation covers the API, not the Lovelace dashboard, and its quality is mostly NIBE's, not this bridge's** — the `language` setting translates entity titles/descriptions as reported by the controller's own REST API via its `Accept-Language` header, independent of whatever display language the controller's own on-screen UI is set to — those are two separate translation layers on Nibe's side. It does **not** translate the "Nibe Menus" Lovelace dashboard: that dashboard's section headings and labels are static content defined in the app itself, not sourced from the API, and remain in English regardless of `language`.

The dropdown's options mirror the controller's own hand-verified "Language" select entity, not a REST API capability list NIBE has never published — NIBE documents no such list. Only nl, de, and sv have actually been verified against a real controller by requesting them and checking what came back translated; the other listed languages are expected to behave the same way but are untested. None is known to fail outright. An unsupported value simply falls back to English with no warning or error, matching the behaviour of `language: auto` when Home Assistant's own language isn't one the controller recognises either.

Translation coverage at the individual title/description level is entirely NIBE's own responsibility — the bridge only ever forwards whatever text the controller's REST API returns for a given point and language. In practice this means the result may be less than a native speaker would call complete or correct, and occasionally a point returns English text under a non-English `language` even while every point around it translates (observed, for example, on point 24492 under `de`).

This is a gap in NIBE's own translation catalog for that specific point under whichever language was requested — it is safe to assume NIBE is responsible for every point's translation in every language, and any point that comes back untranslated is a firmware-side omission the bridge cannot detect or work around. In every one of these cases — an unsupported `language` value, a controller that doesn't recognise the requested language at all, or a single point missing a translation while others succeed — English is always what comes back.

This is the controller's own fallback, not a special case the bridge has to implement or detect: whatever isn't translated stays in, or reverts to, English by default.

One layer of translation *is* the bridge's own: a handful of enum-style state values (e.g. "Auto", "Heating", "Cooling", "Manual") that the controller's own API doesn't localize on its own are translated via a small hand-maintained table in `translations/<lang>.yaml`, covering every language the `language` option accepts. A label without a translation in your language stays English, even while titles/descriptions still translate normally via the API.

**Intermittent REST API connection drops on some controllers** — some users have observed the controller stop responding to REST API requests after a period (TCP `SYN` sent, no `SYN,ACK` returned), even though the network path itself is healthy (ARP, cabling, switch port, and firewall rules all check out) and a parallel Modbus TCP connection stays stable throughout.

In at least one confirmed case, the actual cause was **another Home Assistant integration port-scanning the local network** — specifically the built-in **nmap Tracker** device-presence integration — hitting the controller's limited embedded TCP stack hard enough to make it stop accepting new connections. Other network-discovery integrations (e.g. UniFi's device tracker) that periodically scan the local subnet could plausibly cause the same thing, since it's the scan traffic itself, not the bridge's own polling, that overwhelms the device.

If you use nmap Tracker, UniFi, or a similar scanning integration, try excluding the controller's IP address from its scan range — one user's connection went from failing within minutes to stable for hours after doing exactly this. If that doesn't apply to your setup, check that your controller is on the latest firmware regardless (Nibe has shipped several REST API stability fixes since its introduction in 4.4.7), and consider placing a lightweight reverse proxy between the bridge and the controller's REST API as a fallback — this masked the symptom for one user even before the actual cause was identified.

See [discussion #2](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/discussions/2) for the full diagnostic trail.

---

## Troubleshooting

**No entities appear after starting**
The MQTT integration must be configured in HA (Settings → Devices & Services → Add Integration → MQTT) and connected to the same broker as this app.

**Cannot connect to Nibe API**
- Verify `nibe_host` is the correct IP address of your controller
- Confirm the local API is enabled in Menu 7.5.15 on the controller
- Test reachability: open `https://<nibe_host>:8443` in a browser — a certificate warning is normal
- Check the address the bridge connects from: the controller's local API only accepts connections from private IPv4 addresses (`10.x.x.x`, `172.16.x.x` to `172.31.x.x`, `192.168.x.x` and `169.254.x.x`). A connection from any other range (a VPN overlay such as Tailscale, or a public address) or over IPv6 is refused, which looks like a network fault: the connection opens and is closed again. Run the bridge on the same private network as the controller, or route between the two with a private address on the bridge's side

**Credentials error on startup**
`nibe_username` and `nibe_password` must match the local API settings exactly. Passwords are case-sensitive.

**Cannot connect to MQTT broker**
- The Mosquitto app must be installed and running before this app starts
- `core-mosquitto` only works with the official Mosquitto app — use an IP address or hostname for other brokers
- For a broker other than the Mosquitto app with authentication enabled, fill in `mqtt_username` and `mqtt_password` (with `core-mosquitto` the Supervisor provides the account, which takes precedence over these fields)

**Entities unavailable after restart**
Normal for the first 30 seconds while the bridge fetches current values. If still unavailable after a minute, check the app log for errors.

**Aid Mode on but heat pump appears to be working**
It may have been started on the controller's alarm screen. Turn it off directly from the **Aid Mode** switch on the Management device, or check the controller itself.

**API Reachable shows OFF**
The bridge is running but cannot reach the Nibe REST API. Check that the controller is reachable (`https://<nibe_host>:8443` in a browser) and has not rebooted and changed its IP. Assigning a static IP to the controller is recommended. The bridge recovers automatically once the API responds.

**Active Alarms is non-zero**
A persistent notification has appeared in the HA notification bell with full alarm detail. Use the **Reset Alarms** button to clear alarms once the underlying issue is resolved. The notification dismisses automatically when all alarms clear.

**Entity Manager card not appearing**
Try reloading browser resources: **Settings → Dashboard → ⠇ → Reload resources**. If the dashboard itself is missing, restart the app — it recreates missing dashboards automatically.

**A number or select entity shows as unavailable**
The firmware occasionally reports a value outside the range it declares for that setting, or one that's none of a select's options. Rather than show a misleading value, the bridge marks the entity unavailable until a valid value comes back.
- **A value of 0:** this firmware's "not configured" convention, logged at INFO level. Nothing to do.
- **Any other value:** logs a warning containing `outside firmware range`, or for a select `is not one of its select options`. Worth a look on the controller.

**A dynamic point keeps reappearing after I disable it in HA**
By design — dynamic points are firmware-controlled. The bridge re-enables any dynamic entity disabled via HA. To permanently stop seeing a dynamic entity, change the value of the register that controls it. The Changelog identifies which register write triggered each dynamic point to appear.

**I disabled a static entity via the HA cog but the bridge still polls it**
When you disable a static entity via Settings → Devices → entity cog → Disable, the bridge detects this in real time and removes the entity from its active list. Use the Entity Manager card to re-enable it.

**An accessory or a point behaves unexpectedly**
Before opening an issue, these help to tell the bridge, the installation and the controller apart:
1. **What does the controller's own display show?** An alarm, an info message, or a menu that disappears. Note the exact wording.
2. **Does it also happen with the app stopped?** If you can, stop the app for a day. A problem that continues is in the installation or the controller, not in the bridge.
3. **Is the API user read-only?** In Menu 7.5.15, a read-only user lets the bridge poll but not write. Switching to read-only for a while shows whether the bridge's writes are involved. Switch it back afterwards, since changes made in Home Assistant do not reach the controller while the user is read-only.
4. **Which entities does the bridge show for it, and with which values?** Include their point ids (shown in the Entity Manager card).
5. **A copy of the controller's point list**, plus the controller model and firmware version (Menu 3.7). On a computer on the same network:
   ```
   curl -k -u USERNAME:PASSWORD https://CONTROLLER_IP:8443/api/v1/devices/0/points > points.json
   ```
   The file contains your controller's serial number and live values, so remove what you do not want to share before attaching it to an issue.

---

## Deployment Notes

### Requirements

The primary, fully-supported way to run this bridge is inside the Home Assistant app environment (HA OS or HA Supervised) — install it as an app and configure it through the HA UI as described in Quick Start above.

It also runs standalone, outside Supervisor entirely, as a plain Docker container — see below. This is the path for HA Container installations, where apps aren't available at all. Nothing about the bridge's core function (polling, MQTT publishing, entity dynamics) depends on Supervisor; only a handful of convenience features do, and they degrade gracefully when Supervisor isn't there — see [The SUPERVISOR_TOKEN](#the-supervisor_token) below for exactly what you lose.

### Standalone Docker (no HA Supervisor)

There is no published standalone image yet — build it yourself from source:

```bash
git clone https://github.com/whatsinabyte/nibe-smo-mqtt-bridge.git
cd nibe-smo-mqtt-bridge
docker build -t nibe-smo-mqtt-bridge .
```

Then create an `options.json` — this is the same file the HA app UI writes for you in a normal install, so every key documented under [Configuration](#configuration) works here too. At minimum, override `nibe_host` and `mqtt_host` — their defaults (`192.168.1.100` and `core-mosquitto`) only make sense inside Supervisor:

```json
{
  "device_name": "Nibe MQTT",
  "nibe_host": "192.168.1.50",
  "nibe_username": "",
  "nibe_password": "",
  "mqtt_host": "192.168.1.10",
  "mqtt_port": 1883,
  "mqtt_username": "",
  "mqtt_password": "",
  "language": "en",
  "log_level": "info",
  "mode": "essential"
}
```

`language` is called out explicitly here: its `auto` default normally asks Supervisor for HA's own configured language, which is unavailable standalone — leave it unset/`auto` and it falls back to English, or set a BCP-47 code (`nl`, `de`, `sv`, ...) directly.

Run it with `docker-compose`, mounting your HA Container instance's own config directory (the same host path you already mount to `/config` on the `homeassistant` container itself) to `/homeassistant` here:

```yaml
services:
  nibe-bridge:
    image: nibe-smo-mqtt-bridge
    container_name: nibe-smo-mqtt-bridge
    restart: unless-stopped
    volumes:
      - ./options.json:/data/options.json:ro
      - /PATH_TO_YOUR_HA_CONFIG:/homeassistant
```

That last mount matters more than it looks: the bridge always copies the Entity Manager card's JS file to `/homeassistant/www/` at startup — that's a plain filesystem write, not gated on `SUPERVISOR_TOKEN` at all. With this volume mounted it lands directly in your real HA config's `www/` folder, served at `/local/nibe-entity-manager-card.js`, with no manual copy step. Skip the mount and the bridge still starts fine — it just writes the file nowhere useful, since there's nothing else to write it to standalone.

No ports need publishing — the bridge only ever makes outbound connections (to the Nibe controller and the MQTT broker); it doesn't serve anything itself.

**What doesn't work standalone:** only the parts gated on `SUPERVISOR_TOKEN` — the Lovelace dashboard isn't auto-provisioned, HA's notification bell doesn't get bridge alerts, and enable/disable state doesn't sync with HA's entity registry in real time. The card file itself is already in place (see above); you only need to tell HA about it, which depends on your Lovelace mode:

- **Storage mode** (the default, unless you've set `lovelace:` in `configuration.yaml`): Settings → Dashboards → ⠇ → Resources → add `/local/nibe-entity-manager-card.js` as a JavaScript Module, then add a Manual card with `type: custom:nibe-entity-manager-card` to any dashboard.
- **YAML mode**: add the resource to `configuration.yaml` directly —
  ```yaml
  lovelace:
    resources:
      - url: /local/nibe-entity-manager-card.js
        type: module
  ```
  then reference `type: custom:nibe-entity-manager-card` from one of your YAML-defined views.

See [The SUPERVISOR_TOKEN](#the-supervisor_token) below for the full list of what's affected. (This split — card file copied for real via the shared volume, Lovelace registration seeded outside the bridge — is exactly how `dev/e2e/` proves the bridge works without a Supervisor at all; see `dev/e2e/README.md` if you want the fully-automated real-stack version of this.)

### Restart behaviour

**HA Core restart** — apps keep running. The bridge keeps polling, MQTT messages keep flowing, and when HA Core comes back up it reads all retained discovery configs and state topics from the broker. Entities don't go unavailable — they show the last retained value until the next poll.

**The bridge stops unexpectedly** (a crash, a kill, a power cut) — the broker announces that the bridge is gone, and every data entity turns unavailable until the bridge is back, rather than showing its last value as if it were current.

**Full supervisor restart or host reboot** — apps are stopped and restarted in dependency order. There is a window where the bridge is down; data from that period is not collected. The bridge has no local cache — it relies on the broker as its state store.

**App update** — stops and restarts just that app. During the restart window (~5–30 seconds) no polling happens. On restart the bridge reconnects, restores its entity list from the broker's retained messages, and resumes polling.

### The SUPERVISOR_TOKEN

The HA Supervisor automatically injects a `SUPERVISOR_TOKEN` into every running app. The bridge uses it for Lovelace setup, persistent notifications, and entity registry sync. If absent, those features are skipped — everything else continues normally.

| Feature | Without token |
|---|---|
| Heat pump data in HA | ✅ Full |
| Write commands | ✅ Full |
| Entity Manager card | ✅ Full |
| Bridge health diagnostics | ✅ Full |
| Lovelace dashboard | ❌ Not provisioned — add the card manually |
| HA notification bell alerts | ❌ Not sent — check app log instead |
| HA settings enable/disable sync | ❌ Not real-time — use the card |

In a normal HA OS or Supervised installation you will never see `No SUPERVISOR_TOKEN` in the log. If you do, restarting the Supervisor or the host usually resolves it.

### Configuration file locations

| Path | Purpose |
|---|---|
| `/data/options.json` | App configuration (written by the HA UI) |
| `/config/secrets.yaml` or `/homeassistant/secrets.yaml` | Optional credential override |
| `/config/www/` | Destination for the Lovelace card file |

There is no separate config file option — `/data/options.json` is written automatically by the HA app UI. Environment variables are not used for configuration (other than `SUPERVISOR_TOKEN`, injected automatically by the Supervisor).

### Uninstalling

Removing the app through the HA Supervisor — even with **Remove app data** checked — does not automatically clean up items the bridge created outside its data volume.

| Item | Location |
|---|---|
| Card file | `/config/www/nibe-entity-manager-card.js` |
| Lovelace resource | Settings → Dashboards → ⠇ → Resources |
| Nibe Bridge dashboard | HA sidebar → Nibe Bridge |
| Nibe Menus dashboard | HA sidebar → Nibe Menus |

**Option A — Automatic cleanup (recommended)**

1. Go to **Settings → Apps → Nibe S-Series MQTT Bridge → Configuration**
2. Set `remove_frontend` to `true` and save
3. **Stop** the app cleanly — do not force-kill it. Cleanup runs during the normal shutdown sequence.
4. Remove the app from the App Store

The bridge also clears all its MQTT retained messages at shutdown — every topic under `homeassistant/*/nibe_*/*` and `nibe/browser/#`.

> ⚠️ `remove_frontend` is only evaluated at shutdown. Normal restarts and updates are not affected.

**Option B — Manual cleanup**

If you have already removed the app without running the automatic cleanup:

1. **Card file** — delete `/config/www/nibe-entity-manager-card.js` via the HA file editor or SSH
2. **Lovelace resource** — Settings → Dashboards → ⠇ → Resources → find `nibe-entity-manager-card.js` → delete
3. **Nibe Bridge dashboard** — Settings → Dashboards → Nibe Bridge → ⠇ → Delete
4. **Nibe Menus dashboard** — Settings → Dashboards → Nibe Menus → ⠇ → Delete

To clear retained MQTT messages manually, use an MQTT client such as [MQTT Explorer](https://mqtt-explorer.com/) — connect to your broker and delete the entries under the `homeassistant` and `nibe` trees. Avoid wiping the entire broker persistence file as that removes messages from all other integrations.
