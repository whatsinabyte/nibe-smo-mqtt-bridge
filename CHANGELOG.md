# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [Unreleased]

---

## [1.7.3] — 2026-12-30

The menu dashboard headings can be read on a dark card.

### Fixed

- **The headings on the Nibe Menus dashboard can be read on a dark card.** They were NIBE red, which has 2.1:1 contrast on a dark card, so in a dark theme the menu titles were hard to see. They are now a slightly lighter red that has 4.2:1 on a light card and 4.1:1 on a dark one. Home Assistant's markdown card takes only a fixed colour here, so one value has to serve both. The dashboard is rebuilt with the new colour when the add-on starts.

---

## [1.7.2] — 2026-12-29

The Management device gets a Bridge Alerts event entity and consistent entity names, the device pages show
the system and firmware, and a restart no longer puts the generic model on the devices.

### Added

- **A Bridge Alerts event entity for automations.** The Management device has an event entity that fires when an alarm appears or clears, the controller stops or starts answering, or a write fails or recovers, with the severity, a message and details such as the alarms as attributes. An automation can act on the moment instead of watching the Active Alarms sensor.

- **The device pages show more of what the bridge knows.** The controller device now shows the system the type codes name as its model (for example `SMO S40 · S2125-12`, as the Management device already did) when the controller reports no name of its own, and the firmware of the controller and of the heat pump's outdoor unit (`SMO S40 4.13 · S2125-12 3.3.1`). The Management device shows the bridge's version as its firmware and is linked to the controller device. The entities are published again once, after the first poll has read the type codes, and again after a firmware update changes a version; entity ids, history and customisations are unchanged.

### Changed

- **The Management device's entity names are consistent.** Five of them (Active Alarms, Enabled Entity Stats, Bridge Started, Detected System and the new Bridge Alerts) repeated the device name in their own, so Home Assistant showed it twice; the other entities did not. They are now named like the rest. Installs that already have these entities keep their entity IDs; new installs get the shorter ones. The five debug entities lost the "(DEBUG)" from their names, since they only exist with `debug_mode` on. Aid Mode has a radiator icon instead of an alert one.

### Fixed

- **A restart no longer puts the generic model on the devices.** Until its first poll had read the type codes, the bridge sent "Nibe S-series" as the Model of both the controller device and the Management device, so each restart briefly replaced the real model in Home Assistant, and a restart while the controller did not answer left it there. The Model is now left out until a poll has returned data, and Home Assistant keeps the one it has.
- **The `alarm_active` and `alarm_cleared` alerts that the card API documents are now sent.** `docs/card-api.md` listed both on `nibe/browser/bridge/alert`, but the bridge only showed an alarm on the Active Alarms sensor and in the notification, so an automation built on either alert never fired. They are sent on the same edges as the notification. `main_loop_error`, which was already sent, is documented now.
- **A command from the card that arrives while the bridge restores or reads its tables no longer breaks the loop that is running.** Three loops ran directly over a set or table another thread can change: the startup restore (over the enabled points), the first discovery (over the point index), and the reads of the dynamic-point table. A set or dict that changes size during a loop raises, so a disable, an enable or a Flush Dynamic Map landing in that moment could stop the step. Each loop now runs over a copy, and a test fails if one runs over such a set directly. The windows were a few milliseconds; none has been seen on a real install.

---

## [1.7.1] — 2026-12-27

Data entities now show as unavailable when the bridge is killed or loses power, and
two small races found by a check of the locks are closed.

### Fixed

- **Data entities no longer keep showing their last value after the bridge is killed.** A clean stop already marked every entity unavailable, but a crash, a kill or a power cut only marked the bridge's own status unavailable, and the data entities stayed "available" with stale values. Each data entity now also depends on the bridge's status topic, so the broker's last will makes all of them unavailable at once. Entities are republished once with the new availability on the first start after the update; ids, history and customisations are unchanged.
- **Every MQTT message handler now catches and logs an unexpected error and carries on.** Twelve handlers for messages from the broker (commands, the retained dynamic-point tables, the card's requests) had no guard of their own; an error in one now ends in a log line naming the handler, not in the handler failing.
- **Two small races around availability and late-arriving settings are closed.** After a broker reconnect an entity's availability could be recorded as sent while a newer republish was under way, and a period waiting for late settings could be cleared together with the one that replaced it. Both now run under a lock; no change in behaviour is expected in normal use.

### Added

- **A weekly comparison of the controller's points with the reference dump** (`dev/dump-diff.py`, developer tooling). It lists points that appeared, disappeared or changed, and readings the bridge's rules do not expect, so a firmware update shows up before it surprises anyone. Read-only; nothing is committed.
- **Structural tests and a check of the add-on image** (developer tooling). A test now holds the architecture's rules (which module may import which, where topics are built, which handlers must not raise, which state is written under which lock), and CI runs the whole suite in the layout of the add-on image so a test cannot need a file the add-on does not hold.

---

## [1.7.0] — 2026-12-26

The Entity Manager card has a Menu button that jumps to a point's place on the
Nibe Menus dashboard, and it is easier to use with a screen reader or in a bright
room. A mode or log level the bridge does not know no longer stops it from
starting, and switching a point off no longer leaves its last state on the broker.

### Added

- **Menu button in the Entity Manager card.** In `menus` mode a point that is on the Nibe Menus dashboard has a **Menu** button that jumps to its menu there, so a setting you know by name leads you to where it sits. A point in several menus shows **Menu ▾** and lists them; the details panel gets a "Found in" line with the same links. It replaces the **Details** button, which did what tapping the row already does, and frees room on a phone. Menus your system does not show get no link.

### Fixed

- **The Entity Manager card is easier to use with a screen reader or in a bright room.** An accessibility scan found the filters, the select-all box and every row's checkbox without a name, rows and cards that claimed to be a button while holding buttons and a checkbox of their own, and white text on greens, greys, blues and reds that were too pale to read comfortably (the read-only and enabled badges, the success and delete buttons, the column header bar). The controls now carry names ("Select <title>"), a row is a plain table row that still opens on Enter or Space, and the colours are darker so text reaches the 4.5:1 contrast the guidelines ask for.
- **Switching a point off no longer leaves its last state behind on the broker.** An entity's discovery config was cleared, but its retained state and availability messages stayed, so every point that was ever switched off (a mode change, the Entity Manager card) left two topics on the broker for good. They are cleared with the config now.
- **A mode or log level the bridge does not know no longer stops it from starting.** `run.sh` handed both to the bridge's argument parser, which refuses a value it does not list and ends the process, so a hand-edited options file (a standalone container, a restored backup) with a misspelled mode left the container exiting at once. Such a value is now left for the options loader, which warns that it is not valid and carries on with `essential` or `info`. Home Assistant's own add-on UI only offers valid values.
- **A broker that is away no longer fills the log with warnings.** Every state topic the bridge could not publish logged a warning on every poll, 14 lines per 15 seconds for as long as the outage lasted, on top of the one warning that the connection was lost. A publish refused because the client is not connected is a debug line now; the state is published again on reconnect, and any other failed publish still warns.
- **Starting without the controller no longer logs a "Failed to restore" warning.** With the controller unreachable every point lacks metadata, and so does a point a firmware update removed; each one is logged on its own, nothing failed and there is nothing to do, so the summary is an info line now and says what happened.
- **A Home Assistant backup no longer fails when it runs while the test suite writes its report.** The report in `www/` was written in place by pytest-html and then rewritten for phones, so a backup that read it in between got a truncated file ("unexpected end of data") and the whole backup failed. The report is now built in a private work directory and each finished file is moved into `www/` in one step.
- **The e2e harness's wait for Home Assistant** (`run.sh` and `stacks.sh`) could never fail: when curl cannot connect it prints `000` and exits non-zero, and the fallback `|| echo 000` appended a second `000`, so `000000` counted as an answer. The wait ended on its first try and its "did not come up" error was unreachable. Developer tooling only.
- **Menu notes on the Nibe Menus dashboard** no longer say that a setting or menu has no register (the diagram's heating and hot water switches, menu 7.1.4.3, EEBUS, the SMO S40's 30-85 °C hot water range) or guess why NIBE documents a wider range for the power at DOT. The reference data comes from one installation, so it cannot show that a register is absent elsewhere.
- **Odd value ranges and stored tables in the dynamic-point map** no longer stop startup or exhaust memory. A switch or select whose range was a float (`0.0`), null or text raised while the table was built, a range of billions was enumerated into memory, a retained table nested too deeply raised, and entries holding non-number point ids were kept and failed later. Ranges that cannot be used fall back to a two-value switch, and such entries are skipped.
- **A negative system type reading** (a register's "not available", -32768) is no longer reported as an unknown system type. It raised a "System type not recognised" notification asking you to open an issue with a meaningless code; it now counts as not read.
- **A failed Lovelace resource lookup** no longer registers the card again. When Home Assistant did not answer the list of resources, the bridge created a new registration anyway, which could leave two versions of the card loaded (Safari then reports "already defined"). It now skips registration and tries again at the next start.
- **Out-of-range commands from Home Assistant** are refused. A time such as `99:99` was converted to seconds and written, and a number on a point without a declared range accepted any size (for example `1e30`). Times must be 00:00–23:59 and numbers must fit in 32 bits.
- **Stopping the add-on while it starts up** now ends cleanly. The stop signal was only handled once startup had finished, so a stop during startup ended the process at once and left every entity that had already been restored showing "online" with its last value. The handler is now set before startup, and an interrupted startup publishes the restored entities and the bridge as offline.
- **A `nibe_ca_cert` that is a folder, or a file the add-on may not read, now stops the add-on with a message** naming the path, like a missing file does, instead of a traceback.
- **A point enabled while the controller doesn't answer is no longer published available for a moment.** It is unavailable from the start, like every other entity during the outage.
- **A number that is not a number in a hand-written `options.json` no longer drops the options after it.** The options are read in one block, so one bad value (`"nibe_port": "abc"`) skipped everything parsed after it, among them `nibe_ca_cert`, `mqtt_tls` and `mqtt_ca_cert`: the bridge then connected unverified and unencrypted and fell back to the default mode, with only a warning. The bad value is now ignored on its own, with a warning naming it. Home Assistant already validates the file, so this affects standalone installs.
- **A snapshot name is limited to 40 characters**, as many as the card's name field takes. The command topic is open to any MQTT client, and a name was saved, logged and published in the retained snapshot list however long it was.
- **A snapshot command with a name over 40 characters, or a field of the wrong type, is ignored cleanly.** Restore and delete logged and echoed such a name at whatever length was sent, and a number or null where text belongs raised an error with a traceback in the log.
- **A compressor size that reads as not available is no longer shown in the heat pump's name.** A reading of 0 or below (a register's -32768) would have given a name like "S2125--32768".
- **One entry with an infinite number no longer fails the whole saved dynamic-point table.** `Infinity` is valid JSON to Python, and `int()` of it raises `OverflowError`, which the per-entry guard did not catch: the table was dropped and learned again.
- **A reply cut off mid-body, or not JSON, no longer counts as a bug in the bridge.** A busy controller sometimes cuts a reply short or answers `200` with an error page. That was logged as an error with a traceback ("this is likely a bug") and not retried; it is now retried once like a dropped connection, and reported as a warning. A write reply or an alarm list of the wrong shape likewise fails the write, or reads as no alarms, instead of raising.
- **A truncated reply from Home Assistant's Supervisor no longer stops the add-on at startup.** Looking up HA's language or address caught a dropped connection but not a reply cut off at the HTTP level (`IncompleteRead`, `BadStatusLine`), which ended startup with a traceback instead of falling back to English.
- **A management command with a very long payload is no longer logged at its full length** (enable, disable, smart mode and the snapshot command).
- **A bad number in one environment variable (`NIBE_API_PORT=abc`) no longer drops the other numeric ones**, and the warning now names the variable. Each is read on its own, like the options.
- **A configured `mqtt_ca_cert` that is not found is now said so in the log.** The add-on verifies against the system CA store instead, and a broker with a private CA then failed with only a bare SSL error.
- **A controller reply whose `product` block is not an object, or whose name or serial number is not text, no longer stops startup.**
- **A command with a payload over 256 characters is ignored.** No entity takes a value that long (the longest is a 64-character text register), and every command was logged at its full length at the default log level and kept as pending.
- **A point whose value is null, text or not finite no longer stops the others.** A reply carrying such a value for one point (`integerValue` that is not a finite number) made every poll raise in the entity loop, so the entities after it were never updated. The point is now read as not ok (unavailable), also in the readback after a write.
- **A mode changed in the options is no longer lost when the controller is unreachable at startup.** With no points to work on, the startup recorded the new mode as applied without applying it; once the controller answered, the bridge found the mode already recorded and kept the old set of entities. The startup action now waits until the controller answers, as the deferred discovery was written to do.
- **Entities no longer look available while the controller is unreachable at startup.** After a power cut the host and the controller restart together, and the entities kept the "online" and the values retained from before until the controller answered. They are now marked unavailable at startup in that case.
- **The entity registry watcher no longer gives up after about 13 minutes.** When Home Assistant Core was unreachable for ten reconnect attempts in a row (an update, a slow host), the watcher ended for good, and HA-side enabling or disabling of entities went unnoticed until the add-on restarted. It now keeps trying every five minutes, logs one warning after ten failures in a row, and notes when it reconnects.
- **A damaged firmware record no longer makes every poll raise.** The record of the controller's registers (`firmware_record.json`) was only checked for its `versions`; a `points` or `dynamic` section of the wrong shape raised in each poll, once a firmware version change was seen, until the file was deleted. A record of the wrong shape is now read as no record and replaced by the next check.
- **Switching to a mode of many points no longer rewrites the wanted-points list for every point.** Applying `all` or `menus` (about 970 points) wrote the file and published the retained list 970 times, 2.8 MB in all; a snapshot restore did the same. The list is now written and published once, when the switch is done.
- **Enabling an entity no longer announces it "online" twice.** The enable and the state update right after it each published its availability; applying `all` sent 967 of these extra messages. A restore at startup and the startup reconciliation of dynamic points did the same.
- **A write of text to a point is refused instead of sent as a number.** A command to a text entity went to the controller as an `integerValue` holding the text, or, when the point had a minimum and maximum, raised an error in the write worker. Text writes aren't supported (as the point detection already says), so the write now fails with a clear log line, the entity is read back, and the notification says that writing text is not supported and nothing was sent, instead of blaming the controller.
- **A point's title, description or metadata field of the wrong type no longer breaks the poll.** A text `divisor` or `minValue`, a null `maxValue`, a non-positive divisor, or a title that is not text raised in the poll, in the point's state update or in a command to it (a description that is not text even failed the whole bulk fetch as "a bug"). Such a field is now read as not sent.
- **A hand-edited snapshots file with an entry that is not an object, or a `point_ids` that is not a list of numbers, no longer breaks saving and restoring snapshots.** Such entries are skipped, and odd ids read as none saved.

---

## [1.6.8] — 2026-12-22

The Menus dashboard follows what is added to the system: the S135 menu and the
pool compressor rows stay hidden until the accessory is added, and debug mode shows
everything. The Detected System names the heat pump from its series and its real
compressor size.

### Added

- **Troubleshooting note on the address the bridge connects from.** The controller's local API only
  accepts connections from private IPv4 addresses; DOCS now says so under "Cannot connect to Nibe API".
- **The Menus dashboard hides the pool compressor rows until a pool is added.**
  The "Compressor total time pool" and "pool 2" rows of the main unit and heat pumps 1 to 8 in
  the statistics menu (3.1.12) show only while the pool 1 or pool 2 accessory
  is switched on; the dashboard follows when you switch one. When the switch
  cannot be read, the rows stay.
- **Debug mode shows every menu on the Nibe Menus dashboard.** The menus for
  the other hardware family and for accessories that are not added are shown
  too, to check them; their points that are not enabled show as "not enabled".
- **The Menus dashboard hides the S135 menu until an S135 is added.**
  The S135 exhaust air module menu (7.2.13) shows only its activation switch
  until the accessory is added; the dashboard follows when you add or remove
  one. When the switch cannot be read, the menu stays as it was.
- **Compressor restrictions (661) names the active limits.** The sensor shows
  them in your language, for example "Inverter, High phase current", or
  "No limitations"; the number stays in `raw_value`. Limits the firmware does
  not name for every unit show as a number.

### Changed

- **The heat pump name is built from the series and the compressor size.** The
  type code (2471) gives the series and point 2472 the size, so the Detected
  System sensor and the Heat pump type sensor read "S2125-12" from the real size
  instead of a size assumed from the code. The F2040-6 and the F2050-6 share
  code 21 and both read "F2040/F2050-6". The Detected System has a new
  `heat_pump_size` attribute.
- **Detected System names more models and drops guessed codes.** The heat
  pump types 16, 18 and 30 to 33 were guesses that no system has shown (32 turned
  out to be a VVM S320 on the controller point); they now read "unknown type N", so
  a report can name them. S2060 and S2061 are named, and the controller point names
  VVM S325, VVM S330, SVM S332, VVM S500, VVM S200, SMO S50, S1255, S1157, S1257,
  S1357 and S1457. These names are matched to their code but have not been seen on
  a system yet.

### Fixed

- **Menus mode, menu 1.2.3: the note no longer ties the ERS to air/water systems.**
  The ERS installer manuals list the S1155 and S1255 as compatible besides the
  VVM S320, VVM S325 and SMO S40, so an ERS on a ground-source heat pump is a
  normal combination. The note and the FLM S45 settings now name the compatible
  models from the manuals instead of a system type.

---

## [1.6.7] — 2026-12-21

Selects and label sensors carry the number the controller reports. SPA cooling
influence, SPA area and Max step internal additional heat change type, which
gives each a **new entity id**.

### Added

- **A `raw_value` attribute on selects and on sensors that show a label** (modes,
  statuses, the status sensor 2022): the number the controller reports. A template
  or automation can read it instead of comparing labels, which change with the
  language. See DOCS.md, "Reading entity attributes in templates".

### Changed

- **SPA area (4797) is a read-only sensor** that shows the area by name,
  such as "NL". The controller offers only the areas of one market, which a
  dropdown in Home Assistant can't follow. It was a number; Home Assistant creates a
  new entity and the number goes away. Only NL (120) has been read on a controller;
  the other names come from the firmware 4.15 list.
- **SPA cooling influence (4796) is a dropdown:** Off, Comfort, Saving and Saving PLUS,
  the same choices as in menu 4.2.5. It was a number; Home Assistant creates a new
  entity and the number goes away.
- **Max step internal additional heat (4084) is a read-only sensor.** Menu 3.1.9 shows
  it as a value you can't change, and the firmware has no setting for it. It was
  a number; Home Assistant creates a new entity and the number goes away.
- **The menu note for "Cooling dump status" (2703) says what was seen on a
  system without ACS or cooling:** the value 20 (Opening) all the time, with
  its meaning there not known.

### Fixed

- **Heat pump type 28 is an F2120-12.** The Detected System sensor names it and the
  "System type not recognised" notice no longer appears for it (one user report).
- **Blocking actions for ERS 3–8 (7022, 7023, 23141–23144) had Off and Level
  monitor the wrong way round.** 0 is Off and 2 is Level monitor, which is also
  the factory default. The dropdown lists them in that order now.
- **Brine pump dT, current value (3294) and set point (3295) show °C.**
  The firmware reports no unit for them. The set point is the brine in/out
  difference (BT10 - BT11) the brine pump aims for, and the current value is
  the deviation from it (an S1155 matched (BT10 - BT11) - set point exactly).

---

## [1.6.6] — 2026-12-19

The Reset alarm register no longer shows a button that can't work.

### Changed

- **Reset alarm (3478) is a read-only sensor.** The controller answers a
  write with HTTP 400 "Bad request", also while an alarm is active (S1155),
  so the button failed on every press. Use the Management device's Reset
  Alarms button: it uses the controller's alarm service and clears active
  alarms.

### Fixed

- **No "no state_topic" warning for buttons.** A button has no state, so
  the warning "Point N (button): no state_topic — cannot publish state"
  after a press was noise.

---

## [1.6.5] — 2026-12-19

The add-on now speaks nine more languages, and a few more status labels are
translated.

### Added

- **Nine more languages** (Bosnian, Croatian, Faroese, Greek, Icelandic,
  Portuguese, Serbian, Albanian, Turkish): state labels and the add-on's
  settings page. The labels use the controller's own wording where it has one;
  the rest is translated by hand, so wording fixes are welcome.
- **The compressor status (23675) shows Preheating, Waiting, Running, Off or
  Defrost** instead of a number.

### Changed

- **Bulgarian, Estonian, Hungarian, Lithuanian, Latvian, Romanian, Russian,
  Slovak, Slovenian and Ukrainian show more status labels in their own
  language** instead of English, such as Passive, Opening, Closing, Idle and
  Calibration.

---

## [1.6.4] — 2026-12-19

Many read-only status points now show words instead of numbers, and a few
value labels follow what the controllers display. The labels are translated
into every language.

### Added

- **Many read-only status points show words instead of numbers**, for
  example the ACS status, priorities, defrosting, compressor status and the
  "blocked by" points, translated into every language.

### Changed

- **Value labels follow what the controller shows**: Slovene and Slovak in
  the language list were swapped, circulation pump GP10 cooling (4778) reads
  Manual / Auto, and Smart Price Adaption (3292) reads Inactive / Active.
  Protection mode (3097) no longer has a "Passive" label.
- **Menus mode notes** for protection mode (3097), the fan step (3354) and
  the last-defrost result (22268) say only what is known.

### Fixed

- **Detected System no longer shows a heat pump model for the controller.**
  A VVM S320 was shown as a heat pump model; it now shows the controller
  name, and heat pump codes whose size was never confirmed show the series.

---

## [1.6.3] — 2026-12-19

**Check your automations before updating.** Activate forced control (3754),
Heat pump test silent mode (22150) and Holiday function status (1948) are now
read-only sensors, so an automation or script that writes to them stops
working. Four more system type codes are recognised, which clears the
unknown-code notification for those systems.

### Added

- **Four more system type codes are recognised**, reported by users through
  the unknown-code notification: heat pump type 21 (F2050-6, air/water) and
  controller types 60 (S1156), 61 (S1256) and 76 (S735), which have the
  controller built in and are ground-source.

### Changed

- **Holiday function status (1948) is a read-only sensor; -1 reads "No
  active holiday".** It was a -100–100 number. An S1155 keeps it at -1 with
  no holiday and with a future holiday entered and turned on, so it reports
  a holiday active now; holidays themselves (mode, dates, name) are set in
  menu 6.1 and aren't API points. Values during a holiday not yet seen.

- **Activate forced control (3754) and Heat pump test silent mode (22150)
  are read-only sensors.** Service functions from menu 7.5.1.1 Test mode
  that run components regardless of demand; used wrongly they can damage the
  heat pump. Both were switches; set them on the display.

  **Check your automations:** the three entities keep their unique ids but
  become sensors, so an automation or script that writes to them stops
  working.

- **PyYAML 6.0.5**, which limits base-60 integer parsing and fixes merge-key
  regressions of 6.0.4.

---

## [1.6.2] — 2026-12-18

The Menus dashboard now works out which kind of system is connected from the
controller's own type codes. An SMO S40 that reports no product name no
longer loses its air/water menus, such as 4.11.3 Fan de-icing. A new
"Detected System" sensor on the Management device shows what was recognised,
and a notification tells you when a code is not in the bridge's table yet.

### Added

- **A "Detected System" sensor on the Management device.** It names the
  controller and heat pump from the controller's own type codes (points
  2527 and 2471), for example "SMO S40 · S2125-12".
- **A notification when a system type code is not in the bridge's table.**
  It names the codes and links to a prefilled GitHub issue, so the code can
  be added. Until then the Menus dashboard shows every system type's menus.
  It is dismissed once the codes are recognised.
- **The Management device's Model shows the detected system** when the
  controller reports no product name, instead of "Nibe S-series": the
  translated names, or `unknown type N` for a code that is not in the table.
- **Menus mode: menu 5.2.3 "Network usage"** is listed under 5.2 Network
  settings, as an SMO S40 on 4.15 shows it: "Primary internet access" and
  "Local control network", each Wi-Fi or Ethernet (reported by a user).
  The menu has no points in the REST API.

### Changed

- **Menus mode, menus 4.2.5, 4.2.5.2 and 3.1.8 follow what the controller shows.**
  Menu 4.2.5.2 (transfer fees) is a pop-up with a price per period; it has
  no Resolution or Factor setting, which were listed without a point and are
  removed. The Smart Price Adaption area (4797) is shown as a country code
  on the controller: 120 is NL (reported by a user). "Block new compressor"
  (55749) no longer claims a meaning; the controller has no row for it.
  "Auxiliary operation on alarm" (3937) is no longer listed under menu
  7.4.2, where it was not found on the controller; it is now an unplaced
  point.

- **Menus mode, menu 3.1.8: two notes no longer claim more than is known.**
  "Blocked compressors" (2688) is a status code, not a count of blocked
  compressors: it reads 10 on an SMO S40 with one compressor. "Fan speed
  (EB101-EP14)" (3354) is shown without the unit rpm and without
  "requested": the controller reports no unit for it, and it is a different
  point from the fan speed in rpm.

- **The Menus dashboard picks its family menus from the heat pump's type
  code**, then the model name. An S2125 (code 17) behind an SMO S40 that
  reports no product name keeps its air/water menus (4.11.3 Fan de-icing).
  A controller with the heat pump built in (S1155) is ground-source. An SMO
  S40 alone is not decisive, since it can run either kind of unit. If the
  dashboard was built before the codes were read, it is regenerated once
  when a poll names another family.

- **Menus mode, menu 4.11.3 Fan de-icing: the four switches have notes.**
  Continuous fan de-icing, Deactivate fan de-icing, Operate fan during
  defrosting and Silent mode defrosting now say what they do, from the S2125
  installer manual and the firmware changelog. The menu's note no longer
  states that these settings are absent from the local API.

### Fixed

- **Menus mode: a controller that reports no product name keeps its
  air/water menus.** The Model then reads "Nibe S-series", and the bridge
  treated that as a ground-source unit, which hid menus such as 4.11.3 Fan
  de-icing on an SMO S40. A model that is not recognised, or is empty, is
  no longer filtered by family, so both families' menus show; the
  ground-source models (S1155, S1156, S1157, S1255, S1256, S1257, S735) and
  the air/water ones (SMO S40, VVM S310/S320/S325/S330/S500, SVM S332) are
  recognised as before.

---

## [1.6.1] — 2026-12-18

The controller's own self-signed certificate can now be used in
`nibe_ca_cert`, so the connection can be verified without a certificate
authority.

**Check `nibe_ca_cert` before updating.** If the option points to a file the
add-on cannot see, it used to fall back silently to an unverified connection;
now the add-on logs the missing path as an error and does not start. The old
documentation gave `/ssl/...` as the example path, which the add-on has no
access to, so anyone who followed it is affected. Use a path under
`/homeassistant/...`, or clear the option to connect without verification.

### Added

- **`nibe_ca_cert` accepts the controller's own self-signed certificate.**
  It names only the controller's serial number (no subjectAltName), so
  verification against it failed on the host name. A single non-CA
  certificate without a subjectAltName is now pinned: the handshake is
  verified against it and the host name check is skipped. The "Test API
  Connection" curl check verifies it under the certificate's own name
  (`--connect-to`). The verified path also keeps the TLS version and cipher
  compatibility widening the unverified path already had, for the
  controller's old TLS stack.

### Changed

- **The self-signed-certificate note in the `nibe_ca_cert` option text is
  now in all 22 languages.** Until now only English and Estonian explained
  that the controller's own certificate can be used.

### Fixed

- **A `nibe_ca_cert` file that doesn't exist stops the add-on.** The
  bridge fell back to an unverified connection with the same message as
  when the option is blank. A configured certificate asks for a verified
  connection, so the add-on now logs the missing path as an error and
  doesn't start; clear the option to connect without verification. The
  documentation and option help also gave `/ssl/...` as the example path,
  which the add-on has no access to; it is now `/homeassistant/...`, Home
  Assistant's config folder.

---

## [1.6.0] — 2026-12-16

Entities no longer show stale values when the controller stops answering,
and a batch of S1155 findings adds value labels, a unit and a menu entry.

Two entities change entity id: "Bridge Uptime" becomes "Bridge Started", and
3752 becomes a select. An automation, script or dashboard that refers to
either by its old entity id needs updating, and so does one that selects
an AUX input option "0" by name ("Not used" now). Menus mode needs a mode
off and on round trip to show the new menu 7.4.2 setting.

### Changed

- **Shunt operating mode of climate systems 5–8 (242–245) has labels**:
  Inactive / Off / Opening / Closing, the codes of systems 2–4 (on an S1155
  all of 2–8 switched between 10 and 30 at the same moments, but 5–8 showed
  bare numbers). Climate system 1 (1765) gets 0 = Inactive, which it read
  on a unit without a mixing valve there. Status `inferred`, like 1762–1764.

- **A manual hourly price never entered (26817–26840) is unavailable**
  instead of 2147483647, the register maximum the controller reports for it.

- **Operating mode heating medium pump (3752) is a select: Intermittent /
  Auto** (10 / 40), as an S1155 shows them in menu 7.1.2.1; it was a 10–40
  number. Status `partial`: older models' 47138 also had 20 and 30. As a new
  entity type it gets a **new entity id**; a dashboard or automation that
  uses the old number entity needs updating.

- **An AUX input with no function shows "Not used"** (value 0), as an
  S1155's menu 7.4 shows it, instead of "0". This applies to Input AUX1–9
  and "AUX from Modbus". An automation that selects the option "0" by name
  needs to select "Not used" instead.

- **Flow sensor (BF1) (58) is in L/min with the volume flow device class.**
  The firmware spells it "l/min", which Home Assistant's volume flow units
  don't accept, so the sensor had no device class. "l/h" becomes "L/h" too.
  Home Assistant may ask once to update the statistics' unit.

- **Entities go unavailable when the controller stops answering.** After
  `api_failure_threshold` failed polls (default 3, ~90 s) every data point
  entity is published unavailable, together with the "API Unreachable"
  notification; the first successful poll brings them back. Before, they
  kept their last values: a controller whose REST API stopped for 14 h
  looked idle (compressor "Stopped", 0 Hz) while it ran. Home Assistant
  ignores actions on unavailable entities, so a write from an automation
  during an outage is dropped without an error.

- **A failed poll is warned about once.** When the controller couldn't be
  reached, the request's own warning ("… failed: <cause> — giving up") was
  followed by "Bulk fetch returned an unexpected response type (NoneType)",
  which read like a malformed reply and hid the cause. That line is now
  debug-level for a failed request; a reply of the wrong type still warns.

- **The bridge's diagnostic sensors no longer fill Home Assistant's
  database.** "Active Alarms" and the entity statistics sensor carried a
  time attribute that changed on every poll, and "Bridge Uptime" counted
  seconds, so the recorder stored a new row for each of them on every poll
  (about 2,900 a day each at the default 30 s). They now change only when
  what they report changes (GitHub discussion #32).

- **"Bridge Uptime" is replaced by "Bridge Started"**, a timestamp sensor
  with the time the bridge started (shown by HA as "3 hours ago") instead of
  a number of seconds. It is a new entity with a new entity id; the old one
  is removed. Its `started` and `last_api_success` attributes are gone ("API
  Last Fetch" shows the latter), as are `last_updated` and `timestamp` on the
  other two sensors. A dashboard, automation or template that uses the old
  entity or these attributes needs updating.

- **The Nibe Menus dashboard shows the AUX in/output settings in menu 7.4.**
  "Input AUX1–6 function", "AUX relay (AUX11)", "Output AUX1" and "AUX from
  Modbus" were listed under 7.4.2, the menu for the external power limit; the
  S1155 manual has them in 7.4 itself, and "Power limitation activation"
  (32824) moved there with them. Menu 7.4.2 now describes only the external
  limit, 0.0–100.0 kW. No entity is added or removed.

- **Menu 7.4.2 lists External power limitation (27238)**, the limit it
  sets. The controller serves the point only while an AUX input has the
  function "External power limiting" (66). An S1155 on firmware 4.15
  declares it as holding register 6007, writable, u16 with divisor 10:
  1.1–100.0 kW in 0.1 kW steps, default 4.2 kW (the manual says 0.0–100.0).
  3 kW written through the bridge was kept, also after the input was given
  another function and back. It is a separate limit from 32824 / 32825,
  which have the same range and default.

---

## [1.5.0] — 2026-12-13

Hot water observations from an S1155 (ground source with a hot water tank):
two hot water status sensors get value labels, the priority's hot water
value is confirmed, and every entity tells input from holding registers.

Seven points change entity type: 4564 becomes a select, 4030, 257, 4908 and
4909 sensors, and 4964 and 4963 switches. The bridge removes the old
entities by itself, but an automation, script or dashboard that refers to
one of them by its old entity id needs updating. Menus mode needs a
mode off and on round trip to show the new menu 2.1 setting.

### Added

- **`modbus_register_type` attribute** (`input` or `holding`). Input and
  holding registers have overlapping numbers (74 exist in both in
  `all_points_en.json`, 96 in an S1155 dump), so
  `modbus_register` alone didn't identify a register — e.g. 1078 is input
  "More hot water status" and holding "Defrosting time FLM 3". With both,
  an entity of the Modbus integration (30001 + n / 40001 + n) maps to its
  bridge entity exactly.

### Changed

- **Menus mode, menu 2.1 More hot water** lists the setting itself (4564:
  Off, 3, 6, 12, 24 or 48 h), and "minutes remaining" (4030) is labelled
  read-only.

- **"Current hot water mode controlled by" (250) and "Current hot water
  mode" (1777) show what controls the hot water.** 250: Hot water mode,
  Smart control, Periodic increase, Temp. more hot water (AUX), Blocked
  (AUX); 1777: Blocked, Small, Medium, Large, Periodic increase. Observed
  on an S1155 over six weeks, each value against what the unit did; marked
  `partial`, as 250 also showed 7 and 15 briefly. They were plain numbers,
  and they are the only points that show a hot water block or more hot
  water request through an AUX input, or a periodic increase in progress.

- **"Block freq 1 / 2 activated" (4964 / 4963) are switches**, not 0–1
  numbers: the internal compressor's blocked-frequency bands on an S1155.
  As numbers, switching a band on opened no scan window, so the band's
  start and stop frequencies (4966 / 4968), which the controller serves
  only while the band is on, were indexed as permanent points and got no
  entities; as switches they are learned as the band's dynamic points.

- **Priority (1758, 55000): Hot water confirmed** on an S1155, in step with
  the hot water diverter valve. Pool is still unobserved, so the mapping
  stays `partial`.

- **"More hot water (Number of minutes)" (4030) is a read-only sensor.** The
  controller answers every write with HTTP 400 and the firmware flags it
  not writable; as a number it offered a control that always failed. The
  old `number` entity is replaced by a `sensor`.

- **"More hot water" (4564) is a select: Off, 3 h, 6 h, 12 h, 24 h, 48 h.**
  It holds menu 2.1's duration in hours (each value read off an S1155's
  display) and declares no range, so it was a -100–100 number. It only
  works outside hot water demand Large: there the controller locks the
  menu and drops a write it has accepted. The old `number` entity is
  replaced by a `select`.

- **Inverter fault reset (257), Initiate inverter (4908) and Force
  initiated inverter (4909) are read-only sensors.** Trigger registers with
  no declared range, so they were -100–100 numbers where a stray value could
  start an inverter action. This is a deliberate safety choice, not a
  finding that they aren't writable: no write has been tried. The old
  `number` entities are replaced by `sensor`s.

- **A write that never reads back says what the controller did.** When the
  API accepted a write but no read-back matched within the hold, the warning
  said "the write executor may be stuck". Now, with the written value and
  the value read: if the controller still reads what it read before the
  write, an INFO line says it didn't keep the value (4564 "More hot water" on
  an S1155 in hot water mode Large, where the function is unavailable); if
  it reads something else,
  an info line says the controller adjusted it or the value moved on since
  (781 "Degree minutes" counts on between write and read; 3823 "Max.
  internal additional heat" is rounded down to a heater step: 5 kW read
  back as 4). The executor
  warning stays for a write that started and never returned. A matching
  read-back ("confirmed by API") is logged at INFO, not DEBUG.

---

## [1.4.7] — 2026-12-12

A wireless unit's humidity now reaches Home Assistant with a unit it accepts,
whichever slot the unit has, and the MQTT client library moves to 2.2.

### Changed

- **The MQTT client library is paho-mqtt 2.2 (was 2.1), and PyYAML is at
  least 6.0.4.** paho 2.2 fixes a keepalive disconnect on large payloads,
  the inflight counter for QoS 2 messages, and several cases of corrupted or
  malformed packets. Its one possible breaking change, some exceptions turning
  from `ValueError` into `TypeError`, doesn't touch this code: the bridge only
  calls `max_queued_messages_set` with a valid integer. Development and CI
  dependencies are updated as well.

### Fixed

- **A wireless unit's humidity in any slot now gets a unit Home Assistant
  accepts.** The firmware reports it as `%RH`, which HA rejects for a humidity
  sensor. Only the THS-10's 50827 was fixed, by point id, so a CDS-10's 50826
  (and any other slot) kept `%RH`. The bridge now publishes `%` for every
  sensor that reports `%RH` and keeps the humidity device class. The THS-10's
  50827 gains the class it lacked; its unit stays `%`.

---

## [1.4.6] — 2026-11-03

A full mutation-testing run across all modules found test gaps and a number
of real bugs. All are fixed here: concurrent-access races on `bulk_data` and
the dynamic map, message-handling crashes from oddly shaped payloads or
network errors, a markup-injection path in the Entity Manager card, and a
missing version check in the publish workflow. Binary sensors now show
Running, Open or Problem where NIBE's Modbus documentation describes their
meaning.

### Changed

- **Binary sensors read Running, Open or Problem where NIBE documents their
  meaning.** The compressor, the circulation and heating medium pumps, the
  pool and ACS diverter valves and the active alarm now have a Home
  Assistant device class, so they show Running/Not running, Open/Closed or
  Problem/OK instead of On/Off. Only points whose on and off NIBE's Modbus
  documentation describes, register by register or through an identical
  documented sibling, get one; the others stay On/Off. Entity ids don't
  change.

### Fixed

- **A firmware update after a failed read of the version register is
  recorded.** When the controller's version register couldn't be read on
  the poll that renewed the firmware record, the record lost the version,
  and the update that followed got no changelog entry.

- **An alarm without a title reads "Unknown alarm" in the notification**,
  instead of an empty line.

- **The "API unreachable" notification shows the network error itself.** A
  DNS or socket failure used to read `<urlopen error ...>`, or nothing at all
  for an error without text; it now shows the error's own text, or "could
  not resolve host or reach network".

- **A failed test run that names no failing test shows the end of its output.**
  When the Run Tests button's run crashed or stopped during collection, the
  notification showed only the output's last line, twice; it now shows the
  last 1500 characters.

- **Reconnecting to the broker while the bridge learns a new switch can no
  longer cut the republish of its retained state short.** After a broker
  restart, or when Home Assistant announced itself, the bridge writes its
  retained state again. If a new switch was being added to its learning
  table at that very moment, the write stopped with `dictionary changed size
  during iteration` and the rest stayed unpublished until the next reconnect.

- **Test API Connection allows as long as the bridge does.** It gave up
  after 10 seconds where the bridge itself waits 30, so a controller slow to
  send its points could be reported as timed out while the bridge read it fine.

- **The add-on no longer waits forever at start when the Supervisor doesn't
  answer the MQTT lookup.** `run.sh` asked the Supervisor for the broker's
  details without a time limit. It now gives up after 10 seconds and uses the
  configured MQTT settings, as it does when the Supervisor refuses.

- **A controller that answers 401, 403 or 404 on its first contact after
  startup is handled like any other API failure.** After a start with the
  controller unreachable, the retry's device-info request raised into the main
  loop, which logged a traceback and backed off every time; it now goes
  through the usual failure accounting and notification.

- **A controller that refuses the alarm list no longer fills the log.** When
  `/notifications` answered 401, 403 or 404 while the points were fine, the
  error reached the main loop, which logged a traceback and backed off, again
  and again. The alarm poll now skips quietly, as it already did for other
  errors.

- **A message from another MQTT client can no longer inject markup into the
  Entity Manager card.** The card put the point ids of the retained point
  list, and a snapshot's entity count, into its HTML without escaping them. A
  client that could publish to `nibe/browser/point_list` could run script in the
  Home Assistant dashboard of whoever opened the card. Point ids are now whole
  numbers only, and the count is escaped.

- **A wrongly shaped message from Home Assistant can no longer end the
  entity registry watcher.** A registry entry that wasn't an object made
  every connection attempt fail; after 10 failures (about 13 minutes of
  backoff) the watcher gave up until the add-on restarted, and entities
  disabled or enabled in Home Assistant went unnoticed. Such entries are now
  skipped, and a frame that isn't an object is discarded instead of dropping
  the connection.

- **A number command of `inf` or `1e999` is dropped with the usual warning.**
  It was logged as an unhandled error with a traceback. The command was
  dropped either way.

- **One oddly shaped point no longer makes the bridge report the API as
  unreachable.** When the controller sent a point, or its value or metadata,
  as anything but an object (a list or a string, say), the whole poll failed:
  nothing updated, and after `api_failure_threshold` polls the "API
  Unreachable" notification appeared although the controller answered. That
  point alone is now skipped, or read as having no value.

- **Another integration's discovery message can't stop the bridge's MQTT
  connection.** At startup the bridge reads every retained config under
  `homeassistant/`. One that wasn't a JSON object, or whose `unique_id` wasn't
  text, stopped the bridge's MQTT thread: no commands or reconnects until a
  restart, and the retained message did the same again at the next start.

- **A Nibe Menus view with a short header and one long section uses two
  columns.** Sections are split over the columns at the boundary nearest
  each section, so a light section followed by a heavy one no longer ends
  up in one column.

- **Uninstall cleanup says when it couldn't check for the dashboards.** With
  `remove_frontend`, a failed request for the list of dashboards or
  resources was logged as "already removed"; it is now a warning that they
  may still be there, and where to remove them.

[1.4.6]: https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/compare/v1.4.5...v1.4.6

---

## [1.4.5] — 2026-10-29

Learning which settings a switch or drop-down shows was rebuilt, and no
longer goes wrong when a switch is turned on and straight off again, when
another switch is changed on the controller meanwhile, or when the
controller restarts. Switches no longer jump back after being switched,
setpoints and buttons no longer wait while a switch is learned, settings
that went away also leave Home Assistant when it was reconnecting, and the
Nibe Menus dashboard reloads once per change.

### Changed

- **Setpoints and buttons no longer wait while a switch is being learned.**
  After a switch or drop-down is changed for the first time, the bridge
  spends up to a minute and a half learning which settings it shows. Every
  write sent in that time used to wait for it, including setpoints and
  button presses, which can't show anything. Now only a write to another
  switch or drop-down waits, and only until the controller has shown the
  first one's effect.

### Fixed

- **The Nibe Menus dashboard reloads once after a setting appears or goes
  away, not twice.** Each save of the dashboard reloads it in every open
  browser, and one change used to save the same dashboard two or three
  times within seconds. The bridge now skips a save when nothing in the
  dashboard changed.

- **Settings that went away no longer stay in Home Assistant when it was
  reconnecting at that moment.** When a switch is turned off, the bridge
  removes the settings it showed. If Home Assistant's connection to the MQTT
  broker was down just then, it never heard of the removal and kept those
  entities until it restarted. The bridge now sends the removal again when
  Home Assistant comes back online and when the bridge starts.

- **A switch changed on the controller while the bridge learns another no
  longer gets its settings credited to that other switch.** If, during the
  minute and a half the bridge watches a switch it has just changed,
  another switch was changed on the controller's display, the settings that
  one showed were recorded as shown by the first. Nothing is recorded from
  such a window now; both switches are learned on a later change.

- **Switches no longer jump back and forth after being switched.** Home
  Assistant flips a switch back when its state hasn't followed within two
  seconds, and the controller sometimes takes longer than that to accept a
  write, so a switch could go on, off and on again. The bridge now shows the
  requested state at once, and puts the controller's own value back if the
  write fails. The same goes for drop-downs and numbers.

- **Two switches changed shortly after each other each get their own
  "Dashboard updated" notification.** Both used to share one notification,
  so the second replaced the first and the settings the first switch showed
  went unmentioned. Changing the same switch again still replaces its own
  notification, so it always shows that switch's latest state.

- **Switching a setting on and straight off again no longer teaches the
  bridge that "off" shows the settings "on" does.** Home Assistant gets the
  new value of a switch within seconds, but the list of settings the
  controller offers takes up to a minute to follow. Settings shown by "on"
  could therefore first turn up when the switch already read "off", and were
  recorded as shown by "off" too. They then stayed on the dashboard under
  "off" and were expected back after a restart. Now nothing is recorded when
  a switch was set to two different values within the same minute and a half,
  or when it no longer reads the value it was set to.

- **A controller restart while the bridge is learning a switch no longer
  teaches it that the switch shows nothing.** The bridge learns which points
  a switch or drop-down shows by watching what appears after it is changed.
  If the controller restarted or stopped answering during that minute and a
  half, the bridge could conclude that the switch shows nothing — and, for an
  on/off switch, that its other position shows nothing either — so the points
  it does show were later added as ordinary entities. Such a window now
  teaches nothing, and the switch is learned the next time it is changed.

## [1.4.4] — 2026-10-27

Points a switch shows are now learned when it is changed on the
controller itself or when they arrive late, lifetime counters no longer
count double after a controller restart, and the power limitation value
can be set. SG Ready request, time format, binary stepping, AUX11 and the
power limitation value now match the controller's own menus — the last
four as a new entity type, with **new entity ids**.

### Added

- **Points a switch shows are also learned when the switch is changed on the
  controller itself.** Until now only a change made through Home Assistant
  taught the bridge which points a switch or drop-down shows; changed on the
  controller's display, those points were added as ordinary entities, not
  tied to the switch, and became unavailable when it was switched off again.
  The bridge now notices such a change and learns the points the same way.
  It only watches: nothing is written to the heat pump. The changelog shows
  these as "set on the controller to".

### Fixed

- **Points a switch shows are learned even when they come late.** After a
  switch is changed through Home Assistant the bridge watches 90 seconds for
  the points it shows. When the controller took longer, the switch was taken
  for one that shows nothing and never looked at again, and its points were
  added as ordinary entities whenever they came. Points that arrive in the
  few minutes after those 90 seconds are now still linked to the switch, and
  a switch learned wrongly this way before is corrected the next time it is
  switched and its points come — unless the controller restarts or updates
  its firmware meanwhile, whose new points are its own.
- **Energy totals, operating hours and compressor starts no longer count
  double after a controller restart** (issue #132). A restarting controller
  can report 0 for a lifetime counter for a moment; Home Assistant took the
  return to the real value for a counter reset and counted the whole
  lifetime total again — in the Energy dashboard, utility meters and
  statistics. A running total lower than its last value is now shown as
  unavailable until it is back; a lower value that lasts 15 minutes is
  accepted as a real reset. Countdowns, such as time to defrosting, are not
  affected.
- **The power limitation value (32825) can be set from Home Assistant.**
  Shown while power limitation (32824) is on, it is the fixed limit for the
  compressor and immersion heater, 1.1–100.0 kW. It was a
  read-only diagnostic sensor; it is now a number in 0.1 kW steps (issue
  #82, confirmed on an S1155). As a new entity type it gets a **new entity
  id**.
- **The Nibe Menus dashboard follows an entity whose type changed.** When a
  point changes entity type — a drop-down becoming a switch, as time format
  and binary stepping do in this release — Home Assistant gives it a new
  entity id, and the dashboard kept showing the old, deleted one until
  "Regenerate Dashboard" was pressed. It now rebuilds itself as soon as Home
  Assistant registers the new id.

### Changed

- **The SG Ready request (10614) uses the same names as the SG Ready
  status (3260)**: Blocking / Normal / Low price / Overcapacity, the
  installer manual's names for the four states — in Dutch Blokkering /
  Normaal / Lage prijs / Overcapaciteit — instead of Cut off / Standard /
  Encouraged / Ordered. 10614 has no firmware description and no menu of
  its own; it requests exactly those states (issue #40). Automations that
  select an option by its text need the new names.
- **Time format (3933) and the internal additional heat's stepping mode
  (4085) are switches again**, as the controller's menus show them:
  "24-hour format" (on = 24-hour clock, off = 12-hour) and "Binary step"
  (on = binary, off = linear). They had been drop-downs ("12h/24h",
  "Linear/Binary"). As a new entity type they get **new entity ids**.
- **AUX11 (12463) becomes a drop-down naming its function**, like Output
  AUX1: the reference SMO S40 reads 5 there, which its menu 7.4 shows as
  "Niet gebruikt" — the same numbering as on an S1155. As a new entity
  type it gets a **new entity id**: repoint automations that use the old
  `number.` id. Dutch shows "Not used" as the controller does ("Niet
  gebruikt").

---

## [1.4.3] — 2026-10-25

Translations from NIBE's own installer manuals — French and Spanish
checked for the first time, ten new languages, every label as the
controller's menus word it — and two fixes: a firmware update's versions
now survive a restart, and an outdated Entity Manager card refreshes
itself.

### Changed

- **Translations checked against NIBE's installer manuals** (SMO S40 or
  VVM S320) in Swedish, Norwegian, Danish, Finnish, German, Dutch,
  Italian, Polish and Czech:
  - SG Ready operating mode (3260) is now translated in those languages,
    in the manuals' names for the four states (Dutch Normaal / Blokkering
    / Lage prijs / Overcapaciteit, German Normalbetrieb / Blockierung /
    Niedriger Preis / Überkapazität, …). The mapping is now also confirmed on
    a VVM S320 (issue #40).
  - "Additional heat only" follows the manuals' operating mode menu
    (e.g. Swedish "Endast tillsats", Italian "Solo risc. suppl."),
    "Intermittent" the pump menus in Dutch, Norwegian and Polish, and
    "Price per kWh" menu 4.6 in Norwegian and Finnish.
  - Newly translated from the same manuals: hot water demand (Small /
    Medium / Large) and the hot water charging method (Target temp /
    Delta temp, where the manual has that menu).
  - French and Spanish now too, from the manuals on NIBE's own French and
    Spanish product pages: SG Ready, hot water demand, operating mode and
    flow setting (e.g. French "Appt uniq.", "Planch. ch.").
  - Brine pump operating modes (Continuous, 10 days cont., Fixed delta)
    in French, German, Finnish, Swedish, Dutch, Danish, Norwegian,
    Italian, Polish, Spanish, Czech, Slovak and Romanian, from NIBE's
    S1155 manuals.
  - Danish and Norwegian "Manual" as their 2025 manuals word it
    ("Manuelt"); Danish hot water demand "Middelstort".
  - Output AUX1's "Holiday", "Away mode", "HW circulation", "Ext. HM
    pump" and "Cool. mode ind. w delay" as the 2025 manuals print their
    screen labels — in most languages; Holiday and Away mode in every one.
  - Smart Price Adaption's Comfort / Saving / Saving PLUS as the 2025
    manuals word them, now also in Russian, Ukrainian, Slovenian,
    Romanian, Slovak and Estonian; German "Einsparung", Norwegian
    "Besparelse" and Dutch "Opslaan" as NIBE's screens say.
- **New translations: Romanian, Estonian, Russian, Hungarian, Slovak,
  Lithuanian, Latvian, Slovenian, Bulgarian and Ukrainian** (`language:
  ro`, `et`, `ru`, `hu`, `sk`, `lt`, `lv`, `sl`, `bg`, `uk`): the add-on
  settings screen, and the value labels NIBE's installer manuals in those
  languages name — operating mode, SG Ready, hot water demand, flow setting
  and the like. Other labels stay English.
- **Labels taken from the controller's menus read exactly as the menus
  do, abbreviations included** (e.g. Dutch "Alleen bijverw", French
  "Rad. + pl. chauff."): the screen abbreviates because the full words
  don't fit, and Home Assistant now shows the same text. Hot water
  demand's "Smart control" is translated where the menu translates it.

### Fixed

- **A firmware update's versions survive a bridge restart.** The changelog
  entry of a firmware update lost its versions ("Version (EB100): 4.13 →
  4.14") and its list of changed points at the next restart: reading the
  saved changelog back left both out. An entry already stripped this way
  stays without them.
- **An outdated Entity Manager card now refreshes itself.** The Home
  Assistant Companion app could keep running an older copy of the card
  after an update — for example one whose changelog left out the firmware
  versions of an update. The bridge now publishes the current card version,
  and a card that finds itself outdated reloads the page once; if that
  doesn't help, it shows how to reset the app's frontend cache.

---

## [1.4.2] — 2026-10-24

AUX functions by name and SG Ready under NIBE's own names, both from an
S1155 owner's tests on his controller (issue #82), and the Language
setting for the six languages NIBE firmware 4.14.6 adds.

### Changed

- **AUX inputs and Output AUX1 become drop-downs naming their function**
  (menu 7.4): Input AUX1–9 (3958, 3957, 3956, 3955, 3954, 4713,
  55035–55037), "AUX from Modbus" (22070) and Output AUX1 (3959). As a new
  entity type they get **new entity ids**: repoint automations that use
  the old `number.` ids. A function whose name isn't known yet shows as its
  number, so every value stays selectable. AUX11 (12463) stays a number for
  now.
- **SG Ready operating mode (3260) uses NIBE's names** — Normal, Blocking,
  Low price, Overcapacity — instead of "Normal Price", "High Price", "Low
  Price" and "Free Electricity". All four states are now confirmed on a
  controller (issue #40).
- **Language (3745) covers the six languages of firmware 4.14.6**: Srpski,
  Ελληνικά, Português, Føroyskt, Shqip and Bosanski, values 25–30, while
  the metadata still declares 0–25. Before, selecting one made the select
  unavailable, so it could no longer be set back from Home Assistant. Their
  codes (`sr`, `el`, `pt`, `fo`, `sq`, `bs`) added to the `language` option.

### Fixed

- AUX notes in the menus no longer claim 0 = no function and 5 = alarm
  output for the AUX outputs; on an S1155, 0 is alarm output and 5 "not
  used". Menu 3.1.14 no longer claims the AUX assignments are unavailable
  through the local API.

---

## [1.4.1] — 2026-10-18

Ground-source and hot water follow-up, from an S1155 owner checking the
1.4.0 mappings on his own controller (issue #82).

### Fixed

- **Brine pump operating mode (5482) had the wrong options.** It is menu
  7.1.2.7 "Pump speed brine" — Manual / Auto / Fixed delta — not 7.1.2.6,
  whose Intermittent / Continuous / 10 days labels it carried: choosing
  "Continuous" in Home Assistant set the pump to Auto. Menu 7.1.2.6 now
  uses its own register (3753).

### Added

- **Hot water demand** (menu 2.2): Small / Medium / Large / Smart control,
  read and written from Home Assistant.
- **Start and stop temperatures per demand mode** (menu 7.1.1.1).
- **Maximum permitted speed** of the GP1 pump (menu 7.1.2.2).

In `menus` mode, newly mapped settings are not switched on by an update:
enable them in the Entity Manager card.

---

## [1.4.0] — 2026-10-17

A release about using the controller from Home Assistant: the Nibe Menus
dashboard gets real controls, settings say whether they still have their
factory value, and the first ground-source mappings arrive. Read
**Changed** before upgrading.

### Added

- **Nibe Menus dashboard: settings are tiles with their control** — −/+
  buttons for a number, in the setting's own step (0.5 °C for a room
  setpoint), a drop-down for a select, a toggle for a switch, a press
  button for a button. Above each, an info box gives its range, step and
  explanation; tips and warnings are shown too, and an empty line
  separates the settings. Time settings and read-only values stay rows.
- **Live "changed from default" status**: a number, select or switch with
  a factory default gets a `default_status` attribute — `default`, or
  `✏️ default: 20 °C` once it differs — shown on its tile. It follows the
  value, unlike the old ✏️ badge, which only updated with the dashboard.
- **A setting's step comes from the firmware** (`change` metadata) and is
  shown in the Entity Manager card's details panel.
- **Graphs and statistics for unitless counts**: compressor starts and
  sizes, compressor counts, fan speeds and similar get a state class, and
  running totals (compressor starts, operating hours) count up, so a
  statistics graph shows them per day, week or month. Codes keep their
  state bars.
- **A firmware update gets a changelog entry**, naming the version change
  and the registers it added, removed or redescribed.
- **A notification when entity ids change** after an update changed an
  entity's type, listing old id → new id.
- **Value label status**: a `mapping` attribute (`confirmed`, `partial`,
  `inferred`) on labels the bridge supplies itself, with a report link in
  the card for the unconfirmed ones.
- **Labels**: Priority (55000), charge pump (10897) and operating priority
  (14952) from NIBE's own option lists; SG Ready status (3260), PV panels
  operating mode (1021), frost protection (3097) and all sub units
  operating prio (56150); heat pump type 55 reads "S1155".
- **Ground-source (water/water) mappings** from an S1155's own dump (issue
  #82): GP1 pump speeds (menu 7.1.2.2), the brine pump's fixed delta
  (7.1.2.7) and the brine alarm settings (7.1.2.8).
- **Log lines carry the date.**
- DOCS.md: a section on getting more from the data (COP, energy log).

### Changed

- **Translations follow NIBE's own wording** where NIBE has one (e.g.
  Dutch "Verwarming", "Koeling", "Warmtapwater").
- **Menu explanations are split by purpose** — what a setting is, what to
  do with it, and the risk — for 65 settings, and menu 1.1 now starts with
  the zone 1 room setpoint (the older room sensor setpoints have no
  effect, as noted there).
- **Statistics**: sensors that gain a state class start long-term
  statistics, and the operating-hour counters change from `measurement`
  to `total_increasing`; Home Assistant may show a repair notice for the
  latter's existing statistics.
- On ground-source models, 4798–4800 (automatic GP1 speed) become
  switches and 671/2784 (compressor counts) sensors: new entity ids there.

### Fixed

- **CPU spikes every poll**: availability and unchanged states were sent
  again each poll — about 1,150 messages a poll in menus mode. Now only
  changes are sent (176 messages in three minutes against 13,859).
- The built-in test suite no longer sends notifications to Home Assistant
  or writes the installation's own `/data` files.
- Max brine in (menu 7.1.2.8) has the documented 10–30 °C range.
- Dashboard tiles no longer reference a `default_status` attribute their
  entity doesn't have (reported by Spook).

---

## [1.3.0] — 2026-10-06

A broad bug-hunting release. Most of it is fixes, but some entities change
type, so read **Changed** before upgrading.

### Changed

- **Some entities get a new entity id.** A changed entity type means Home
  Assistant creates a new entity: repoint automations and dashboards that
  use the old id, and expect its history to restart.
  - Option settings become dropdowns (`select`): blocking actions ERS 3–8
    (7022, 7023, 23141–23144), operating mode (5482), charging method
    (4692) and internal additional heat stepping mode (4085).
  - 4969/4970 (block freq 1/2, EB101) and 8060 (defrost requested, EB101)
    become switches.
  - The spot price registers (26817–26840), 55749 (block new compressor)
    and 55884 (set point value power) become read-only sensors. DOCS.md
    lists them as not meant to be written; that used to rest on a firmware
    flag that didn't cover all of them.
  - 2701 (ACS status) is a sensor from the start, instead of a
    binary_sensor that changed into one at the first real value.
- **Writability follows the register type**, not the firmware's
  `isWritable` flag, which is wrong for 17 holding registers. "Reset alarm"
  (3478) and operating mode (4064), among others, could never be written.
- **Log levels mean something:** WARNING and ERROR are only used for
  something to look at; expected behaviour (an applied override, a
  firmware convention) logs at DEBUG or INFO.

### Fixed

- **Values and units**
  - Inverter version (14987) shows `61` instead of `0.0.61`.
  - "All sub units operating prio" (56150) shows Idle / Heating / Cooling
    instead of a bare number.
  - The minimum of the periodic hot water stop temperature (3702) is
    55 °C; the firmware declares 5.5 °C.
  - Units added for registers the firmware reports without one (bar, °C,
    %, h, min, s, W, DM).
  - Switches and buttons that declare a 0–0 range (Activate forced
    control, Away mode, Reset alarm, …) can be switched on again.
  - A select reporting a value that is none of its options shows
    unavailable instead of keeping a stale option.
- **Entities that disappeared or came back wrong**
  - A sensor briefly missing from a poll right after a write is no longer
    deleted; it gets the same 5-minute grace as anywhere else.
  - An enabled point missing at startup is kept for 5 minutes instead of
    staying unavailable forever.
  - A wanted point that returns after an absence is re-enabled again.
  - Dynamic points of a dynamic select are no longer removed at startup,
    and a point shown by several of a select's options is kept.
  - Gone dynamic points no longer leave ghost entities after a restart.
  - A reclassified binary sensor stays a sensor across restarts.
  - Entities keep their attributes after a type change.
  - After a broker loses its retained messages, the bridge republishes
    everything instead of losing all entities.
- **Home Assistant integration**
  - A dynamic entity disabled in HA, also while the add-on was stopped or
    the controller was down, is really re-enabled; no false "re-enabled"
    notification.
  - An entity disabled in HA while the add-on was stopped is shown as
    disabled in the card.
  - The active alarms notification updates when the set of alarms
    changes; alarm and "API unreachable" notifications left from before a
    restart are cleared.
  - Aid/smart mode changed on the controller reaches HA within 5 minutes.
- **Dashboards and the Entity Manager card**
  - The Nibe Bridge dashboard is recreated when deleted, and gets its card
    if the first save failed.
  - Nibe Menus: dynamic points of dynamic points are shown, and so are
    points below a controller that isn't enabled in HA; renamed entities
    no longer leave "not available" rows; empty "0 – 0" ranges are hidden.
  - Uninstalling removes the Nibe Menus dashboard and the test report too.
  - Card: search no longer bypasses the filters (so "Select All" can't
    pick hidden entities); column sorting, the mobile filter toggle and
    Enable/Disable no longer fire twice; the card survives Lovelace
    re-applying its config; the point list and changelog stay current
    after a bridge restart.
- **Snapshots and modes**
  - Saving or restoring a snapshot reports its outcome in the card, so a
    refusal (the 10-snapshot limit) no longer looks like success.
  - Snapshots record the right mode after a reinstall, and the restore
    guard in menus/all mode works again.
  - A flush restore or replace-mode switch is no longer undone by points
    it excluded.
- **Configuration and connection**
  - Nibe credentials entered in the add-on UI take precedence over
    `secrets.yaml`, as documented.
  - A `# comment` after a value in `secrets.yaml` is no longer read as
    part of it.
  - `language: auto` handles regional variants (`en-GB`) and Norwegian
    (`nb`/`nn`).
  - Writes and management actions wait for the poll instead of sending
    requests to the controller at the same time.
  - The connectivity check no longer puts the controller credentials on
    the process list.
  - The built-in test suite no longer fails falsely, and a failure
    notification names a test that broke in setup.

### Added

- DOCS.md: external sensor readings (menu 7.5.9.2), Mosquitto credential
  precedence, and why a number or select can show unavailable.
- [docs/known-firmware-quirks.md](docs/known-firmware-quirks.md): new
  entries, including `isWritable`, version encodings, ranges and units.

### Internal

- The end-to-end suite runs on parallel stacks (about 14 instead of 26+
  minutes) with many new scenarios; property tests now always sample
  every specially treated point.

## [1.2.6] — 2026-10-02

### Fixed

- "Current status" (2022) now follows the configured `language` instead of
  always showing English
  ([#101](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/101)).

## [1.2.5] — 2026-09-26

### Fixed

- An unconfigured zone temperature no longer makes Home Assistant log
  "Invalid value" after every restart: the stale value kept on the MQTT
  broker is now cleared when the entity is marked unavailable.

## [1.2.4] — 2026-09-24

### Fixed

- A rejected write (HTTP 403) now logs the controller's own error text
  instead of always blaming a wrong device id
  ([#95](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/95)).

### Added

- DOCS.md warns that the REST API user (menu 7.5.15) must not be
  read-only, or every write is silently rejected.

## [1.2.3] — 2026-09-24

### Fixed

- Switching something on and quickly back off could drop the second
  command, leaving it on.

### Added

- Documented running the bridge as a standalone Docker container for HA
  Container installations.

### Internal

- Fixed two flaky tests and a login race in the e2e harness.

## [1.2.2] — 2026-09-17

### Fixed

- A disconnected `u8`/`s8` sensor shows unavailable instead of `255` or
  `-128`.

### Added

- A write is skipped when the controller already has that value (an
  automation re-asserting it, or a re-delivered MQTT command). Buttons
  always go through.

## [1.2.1] — 2026-09-17

### Fixed

- "Production (PV Power)" (29258) showed values 100 times too large; the
  firmware declares the wrong divisor
  ([#84](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/84)).

---

## [1.2.0] — 2026-09-15

### Added

- 522 more settings and sensors placed in the Nibe Menus dashboard,
  cross-checked against the firmware, NIBE's Modbus register document and
  the firmware changelog.
- Large menus (1, 4, 7 and 3.1) split into a summary page with links to
  their sections (HA 2024.8+).

### Fixed

- A number showing an out-of-range value (such as an unconfigured zone's
  `0` °C) is unavailable instead, so HA no longer logs a warning every
  poll.
- Removed menu notes claiming a register doesn't exist "in this
  firmware", which was only known for one installation
  ([#82](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/82)).

---

## [1.1.9] — 2026-09-13

### Changed

- The AppArmor profile is enforced instead of only logging; the gaps that
  surfaced (directory entries, `/translations`, the pytest cache) are
  fixed.

### Fixed

- Points 25165/25166 no longer log "unit overridden" on every start; the
  firmware reports their unit correctly now.

---

## [1.1.8] — 2026-09-11

### Fixed

- A point missing from a poll, as during a firmware update, deleted its
  entity. It now shows unavailable and is only removed after 5 minutes of
  absence.
- Points that return are re-enabled again after a restart; the list of
  wanted points used to be empty after every restart.

### Upgrading

- Entities already lost this way can't be restored by the update: restore
  a snapshot or re-enable them in the card. Search the log for
  `absent from bulk data` to find them.

---

## [1.1.7] — 2026-09-09

### Fixed

- Switching several things quickly no longer makes a toggle flip back on
  its own.
- The add-on stops cleanly instead of being killed during shutdown.
- An unexpected error can no longer leave the bridge deaf to Home
  Assistant while looking healthy.
- State files in `/data` can no longer be left empty by a crash mid-write.
- Ghost entities and missing attributes after a broker hiccup are gone.
- A snapshot name with a double quote no longer breaks the restore dialog.
- "Run Test Suite" no longer writes test data into the add-on's own
  state.
- A test run can always be stopped.

### Changed

- Clearer post-write scan logging, and log lines appear in real time.
- An unrecognised applied-mode record is ignored instead of treated as a
  mode change that disables hand-enabled entities.

### Upgrading

- If you ever pressed "Run Test Suite" on a live installation, nothing is
  needed: the stored mode repairs itself on the next restart.

---

## [1.1.6] — 2026-09-07

### Added

- "Req. op. mode (SG Ready)" (10614) is a dropdown: Cut off / Standard /
  Encouraged / Ordered
  ([#35](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/35)).
  Its entity id changes from `number.` to `select.`.
- Built-in value labels (Off/On/Active/Passive, …) are translated for the
  12 supported languages
  ([#39](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/39)).

## [1.1.5] — 2026-09-05

### Fixed

- 15 points that were shown as always-on binary sensors are sensors now:
  242–245, 632–638, 998, 2804, 3292 and 24961
  ([#35](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/35)).
  Their entity ids change from `binary_sensor.` to `sensor.`.
- Removed a wrong value mapping on point 3292.

### Added

- A binary sensor that reports a value other than 0/1 is turned into a
  sensor automatically, with a warning in the log.

## [1.1.4] — 2026-09-04

### Fixed

- "Operating mode PV panels" (1021) was shown as an always-on binary
  sensor.
- Card search on an id or register matches exactly or by prefix, so
  `1021` no longer finds `11021`.

## [1.1.3] — 2026-09-02

### Fixed

- The card no longer crashes on a malformed snapshots or changelog
  message.
- "Run Test Suite" no longer fails four tests on real hardware.

### Changed

- Removed the card's controller model text, which never updated.

---

## [1.1.2] — 2026-09-02

### Fixed

- Wrong MQTT credentials stop the add-on with a clear error instead of
  retrying forever.
- The bridge's availability comes back after a reconnect with no entities
  enabled.

## [1.1.1] — 2026-08-26

### Fixed

- A point whose entity type changed no longer leaves a dead duplicate
  entity behind
  ([#23](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/23)).

## [1.1.0] — 2026-08-24

### Added

- A point you enabled is re-enabled automatically when it returns after
  disappearing
  ([#21](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/21)).

### Fixed

- A point that first appeared outside a post-write scan can still be
  linked to its controller later.
- The dynamic points notification points at the right dashboard in every
  mode.
- Option descriptions using `:` instead of `=` are parsed, so those points
  get their dropdown.
- Corrected the documented range of "Affect hot water" (3281).

### Changed

- Mutation-testing pass over all modules; dependency updates; documentation
  fixes.

---

## [1.0.7] — 2026-08-20

### Fixed

- Only one request at a time is sent to the controller, which fixes
  connection drops on some controllers.

---

## [1.0.6] — 2026-08-20

### Added

- `language` option: entity names in the controller's language (`auto`
  follows Home Assistant).
- `mode_switch_behavior` option: `replace` or `merge` the enabled entities
  when changing `mode`.
- Configuration UI translations for French, Spanish, Italian, Czech and
  Finnish.

### Fixed

- "Operating mode internal add. heat" (1760) was a binary sensor instead
  of a 4-state sensor.
- A select no longer drops a command after a language change.
- DOCS.md had the `secrets.yaml` priority backwards.
- "Test API Connection" uses the same TLS settings as the real connection,
  and reports combined failures correctly.
- Unchanged attributes are no longer republished every poll.
- A point with id 0 is no longer dropped from the dashboards.
- A failed check no longer stops the dashboard from ever being created.
- A killed test run no longer reports a misleading error.

---

## [1.0.5] — 2026-08-18

### Added

- "Test API Connection" button and result sensor, to tell network, TLS
  and credential problems apart.
- The "API Unreachable" notification shows the actual error.

### Fixed

- A controller unreachable at startup no longer creates a duplicate HA
  device.
- A select's state could disagree with its option list.
- Several thread-safety gaps.
- "Run Test Suite" could fail on permissions, run twice, or send real
  alarm notifications from test data.
- Debug entities follow `debug_mode` alone.
- The self-signed TLS fallback no longer weakens TLS beyond accepting the
  certificate.
- The test report link always shows the latest run.

### Changed

- Option values are validated in the bridge as well as by HA's schema.

---

## [1.0.4] — 2026-08-16

### Fixed

- Discovery configs are no longer all republished on every restart.
- `NIBE_LOG_LEVEL`/`NIBE_MODE` are honoured when running the container
  directly.
- "Mark all read" in the changelog can no longer be undone by a reconnect.

---

## [1.0.3] — 2026-08-15

### Fixed

- A configured `mqtt_host` is no longer replaced by `core-mosquitto`
  when the Mosquitto add-on is installed.
- Several thread-safety fixes, including "Flush Dynamic Map".
- "Run Test Suite" can be stopped cleanly, finds Python on Alpine, and
  runs on its own executor.

### Added

- Dependabot and CI.

[1.0.3]: https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.0.3

---

## [1.0.2] — 2026-08-14

### Fixed

- Stopping the add-on during a test run no longer gets it killed, and an
  aborted run is no longer reported as failed.

[1.0.2]: https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.0.2

---

## [1.0.1] — 2026-08-14

### Fixed

- The Entity Manager card file is copied to the right `www` folder.

### Changed

- Code split into smaller modules; relicensed under `LICENSE.md`.

[1.0.1]: https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.0.1

---

## [1.0.0] — 2026-07-23

Initial public release.

[1.0.0]: https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.0.0
