# Known NIBE firmware quirks

A catalog of confirmed defects, undocumented conventions, and misleading
metadata found in NIBE's own firmware and REST API — as opposed to bugs in
this bridge itself (those belong in `CHANGELOG.md` alone). NIBE has no
public bug tracker this project can file against, and no confirmation that
any of these are on their radar — this document is the only record of them
that exists anywhere, which is the reason to keep it rather than letting
each discovery live only in a changelog entry and fade from memory.

**Maintenance convention:** whenever a release fixes or discovers a
firmware-side defect (as opposed to a bug in this bridge's own code), add
or update an entry here in the same pass — mirror the finding out of the
changelog entry into its permanent, categorized home here, rather than
letting it exist only as changelog prose. Each entry should carry: what's
wrong, the evidence that confirmed it, how this bridge works around it, and
a link to the GitHub issue/PR/release where it was addressed, if any.

---

## Wrong scale or unit in a register's own metadata

The firmware's REST API reports a `unit` and `divisor` for every register,
and this bridge trusts that self-description by default — these are the
confirmed exceptions, corrected via `UNIT_OVERRIDES` /
`DIVISOR_OVERRIDES` / `RANGE_OVERRIDES` in `nibe_entity_detection.py`.

- **Point 29258 ("Production (PV Power)") — divisor wrong by 100x.**
  Declares `unit: kW`, `divisor: 1` (i.e. "the raw value is directly in
  kW"), but the real physical scale is 10 W per raw unit. Writing `17`
  (intended as 170 W) displayed as "17 kW" in Home Assistant while
  myUplink correctly read ~0.2 kW for the same PV inverter at the same
  moment. Confirmed on two independent controllers — the reporter's VVM
  S320 and this project's own SMO S40 reference dump both declare the
  identical broken `divisor: 1` — so this is firmware-wide, not specific
  to one model. Corrected divisor: 100. See
  [issue #84](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/84),
  fixed in [v1.2.1](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.2.1).
- **Point 2555 ("Low press (EB100-BP8)") — a pressure sensor declared in
  °C.** Up to firmware 4.13 its metadata gave `unit: °C`; 4.14.6 changed it
  to `bar`. No override: the firmware corrected itself, and on the
  reference SMO S40 the point reads the not-connected sentinel anyway.
- **Points 25165/25166 ("Energy log — Current power consumption[,
  components]") — used to report the wrong unit entirely.** Firmware
  used to report an energy unit (`kWh`) for what are power points,
  requiring a hardcoded `unit: kW` + `device_class: power` override.
  Firmware later started reporting `kW` correctly on its own, making the
  override dead weight (removed in
  [v1.1.9](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.1.9)).
  The one entry in this document confirming NIBE does sometimes fix these
  on their own, silently, in a later firmware version.
- **Point 3702 ("Stop temperature HW periodic increase", the
  anti-legionella setting) — minimum wrong by 10x.** Declares
  `minValue: 55` with `divisor: 10`, i.e. 5.5 °C, while the real minimum
  is 55 °C: the installer menu range is 55 – 70 °C, and the live value in
  all four reference dumps is raw `550` — that very minimum. The maximum
  (`700`, 70 °C) is right. Home Assistant's number entity therefore
  offered 5.5 – 55 °C as well. `RANGE_OVERRIDES` sets the raw minimum to
  `550`; it applies to both HA's range and the bridge's own range check
  on writes. The error is the REST API's alone: NIBE's Modbus register
  export (as collected in the yozik04/nibe library) declares `550` for
  every S-series model.
- **Point 4562 (heating medium pump manual-speed switch) — firmware
  reports `unit: '%'`** on a plain 0=auto/1=manual switch. Overridden to
  no unit.
- **Many registers report no unit at all.** The installer menus give one
  for each of these, and `UNIT_OVERRIDES` supplies it — always a unit
  Home Assistant recognises, so it also gets the matching device class:
  - 818–825, seconds of blank time left for charge pumps 1–8: `s`.
    Only pumps 1–4 used to be covered.
  - 1205–1219, the smart energy source start/stop DM values, and
    5294–5298, the DM start settings for them: `DM`. The settings used to
    be missing.
  - 995, injection pressure sensor (EB101-BP11): `bar`.
  - 849, EEV degree of opening (EB101): `%`.
  - 3282 and 3283, pool and cooling offset (SPA), and 4529 and 4685, the
    cooling/heating sensor set point and the hot water compressor step
    difference: `°C`.
  - 3861, floor drying ongoing time: `h`. 4030, more hot water minutes
    remaining: `min`.
  - 14314, available PV power reported over Modbus: `W`.
- **Wireless units' humidity points (THS-10 50827, CDS-10 50826, …) —
  firmware reports `%RH`,** which HA rejects as the unit of a humidity
  sensor (it accepts only `%`). The device class comes from `%RH` and the
  unit is published as `%` (`ha_unit`), for any slot's point id. Point 50825
  (THS-10 accessory) reports no unit at all for a plain percentage, and is
  overridden to `%`.

## Declared min/max that's a storage-width artifact, not a real limit

Several registers declare `minValue`/`maxValue` that turn out to be
nothing more than "however wide the integer type happens to be" — e.g. a
`u16` register capping at `65535` — rather than a value NIBE actually
chose to represent a real physical bound. Point 29258 above is the
clearest example: before the divisor fix, its declared max of `65535`
translated to "655.35 kW," which reads as a plausible-if-large number but
is really just 2¹⁶−1 with the (wrong) divisor applied — not a documented
NIBE statement about the largest PV array the SMO S40 supports. The same
caution applies to `minValue: 0, maxValue: 0` on read-only sensor-type
registers: this is the firmware's own convention for "no fixed bounds
declared," not evidence the register is dead or always zero — see
`nibe-ghost-register-detection` in project memory for the full reasoning
and a confirmed counter-example (point 4, a real, always-nonzero outdoor
temperature sensor, that still declares `0`/`0`). Point 12387 ("Months")
is another storage-width case: it declares `0`–`4095` (12 bits), while
the installer menu range is 1 – 24 months.

A declared maximum can also be wrong. Point 3745 ("Language") declares
`0`–`25`, i.e. 26 languages, and the installer menu even says "26 language
options". Up to firmware 4.13 the controller's own drop-down offered 25,
values 0–24, from English to Bǔlgarski, and NIBE's Modbus register export
gave maximum `24`. Firmware 4.14.6 added six languages (Bosnian, Albanian,
Faroese, Portuguese, Greek and Serbian, per its changelog) at 25–30 —
Srpski, Ελληνικά, Português, Føroyskt, Shqip and Bosanski, each read by
selecting it on the controller — while the REST metadata declared
`0`–`25` when this was first read and declares `0`–`31` in a 4.15 dump
(2026-12-15). The bridge therefore takes the Language select's range, 0–30,
from the values read, not from the metadata. Its labels are spelled as the controller's
menu shows them; four are NIBE's own transliterations rather than the
languages' usual self-names: Český, Russkiy, Ukrayinska and Bǔlgarski.

Two writable settings show the same discrepancy between the two NIBE sources:
3959 ("Output AUX1") and 12463 ("AUX relay (AUX11)"), function assignments
for the AUX outputs in menu 7.4, declare `0`–`33` in the REST API and
`0`–`32` in the Modbus register export. Which maximum is right is not yet
checked, so the bridge keeps the REST range. Neither carries an option list:
the function names come from an S1155's own menu 7.4 (GitHub issue #82), on
which 0 is alarm output and 5 "not used" — the same numbering as NIBE's
M12676 lists for the SMO S40's AUX relays. The reference SMO S40 confirms
it: its AUX11 (12463) reads 5, which its menu 7.4 shows as "Niet gebruikt"
(an earlier note here had 5 as alarm output). Both 3959 and 12463 are selects
with those names. The AUX inputs (3954–3958, 4713, 55035–55037) and "AUX from
Modbus" (22070) share one numbering, which matches M12676's "AUX from
Modbus" function IDs; their selects cover the whole 0–69 range, a function
not yet named showing as its number.

This convention isn't specific to this bridge's own reference hardware —
an independent project reading the same local REST API,
[AndiHOK91/HA-Nibe-Local-REST-API](https://github.com/AndiHOK91/HA-Nibe-Local-REST-API),
hit the identical ambiguity and reached the same conclusion by a
different route: their `metadata_limits()` helper treats a declared
`minValue`/`maxValue` of `0`/`0` as untrustworthy rather than a real
degenerate range. Independent confirmation from a differently-architected
project (a native HA integration, not an MQTT bridge) reading the same
firmware is worth more than either project's own observation alone.

## A successful HTTP status doesn't mean the write was applied

A `PATCH /points` write can return HTTP 200 while the controller silently
refused it — the real verdict is a per-point result embedded in the JSON
response body (`"modified"` on success; `"error: read only value"` or
`"error: no such param"` on rejection), never the HTTP status code alone.
`nibe_api.py`'s `write_point()` has always checked this body, but it was
never written up here until now. Independently corroborated by two other
projects hitting the identical behavior: srcfl/ftw's `nibe_local` driver
carries the same check with the comment "the pump answers HTTP 200 even
when it refuses a write," and AndiHOK91/HA-Nibe-Local-REST-API's README
notes that writes to `time`-type points are deliberately blocked because
both the REST API and Modbus "don't reliably accept" them despite
appearing to succeed. Three independently-built projects landing on the
same root cause is strong confirmation this is a real firmware behavior,
not a misreading by any one of them. A likely, related cause worth
checking first for anyone hitting this: the Local REST API itself has a
read/write vs. read-only mode, set on the controller (installer menu
7.5.15) — in read-only mode, every write is silently accepted and
discarded the same way.

## An accepted write can read back as a different value

Some writes are accepted ("modified") and applied, yet the next read
doesn't return the written value. Observed on an S1155 over 315 writes
(10.–28.11.2026); all other written points read back exactly.

- **781 "Degree minutes" keeps counting.** The controller takes the
  written value and goes on integrating from it, updating about once a
  minute, so a read only matches when it lands before the next update:
  39 of 101 writes never read back exactly, but every time the value read
  next was a few DM from the written one (−130 written, −135.8 two minutes
  later). Once (26.11) it read 0 two minutes after a write: the controller
  resets degree minutes on its own at times, whatever was written.
- **3823 "Max. internal additional heat" is rounded down to a heater
  step.** The steps depend on how the internal heater is connected; on
  this S1155 menu 7.1.5.1 offers 2, 4, 6 and 9 kW. 0 and 2 kW read back
  exactly; 5 kW read back as 4 kW all three times it was written. The
  register's own range (0–45 in 0.5 steps) doesn't show the steps.

The bridge releases its hold on such a write after about 100 s and logs
the written value with what it reads now and read before the write; only
a value that didn't change at all (4564, see "Hot water status on a
ground-source unit") is logged as not kept.

## `isWritable` doesn't reliably say whether a point can be written

Every point's metadata carries both a `modbusRegisterType` and an
`isWritable` flag. Across all four reference dumps (`en`, `de`, `nl`, `sv`,
identical in this respect) the flag follows the register type almost
everywhere: all 602 `MODBUS_INPUT_REGISTER` points are `isWritable: false`,
and 549 of the 566 `MODBUS_HOLDING_REGISTER` points are `isWritable: true`.
The other 17 holding registers are flagged `false`, and they don't read as
read-only values:

- 3478 "Reset alarm": a trigger-only register, and it does reject writes
  (HTTP 400 on an S1155, also while an alarm is active). Alarms are cleared
  with `DELETE /notifications` instead (the Management "Reset Alarms"
  button).
- 4064 "Oper. mode", with its own value mapping (Auto / Manual / Add. heat).
- 4030 "More hot water (Number of minutes)" — this one does reject
  writes (HTTP 400 on an S1155).
- 55749 "Block new compressor" (range 0–1).
- 5222 "Delay timer EME".
- 3937 "Auxiliary operation on alarm".
- 1948 "Holiday function status".
- Eleven "External reading of value BT1 / BT25 / BT71 / BT5 / BT6 / BT7 /
  BT52 / BT50 / BT68" registers (26703–26711, 29971, 33194, 33196).

The two REST-only points (`MODBUS_NO_REGISTER`), 32824 "Power limitation
activation" and 32825 "Power limitation value", the limit it applies, are
flagged `true`. 32825 is only served while 32824 is on.

**Workaround:** the bridge doesn't read `isWritable` at all
(`is_writable_point()` in `nibe_entity_detection.py`). A holding register,
or a REST-only point, is writable. An input register, or a point without
a register type, is not. The exception is `SAFETY_READ_ONLY_POINTS`, the
registers DOCS.md lists as intentionally unexposed. These are never written
and are shown as read-only sensors, whatever their register type: 55749
"Block new compressor", 55884 "Set point value power", the 24 spot
prices, 4084 (a value the controller keeps itself) and 4030 and 3478, which the controller refuses. 55884 and the
spot prices are flagged writable by the firmware all the same.
The external sensor readings among the 17 above are writable: writing
them is a firmware feature (changelog 2.21.12, activated per sensor in
menu 7.5.9.2). The controller's own per-point answer to a write
(see the previous entry) has the final word, so a register the controller does
refuse is reported as rejected, not hidden.

Before this, the bridge refused writes to the 17 flagged registers itself,
without asking the controller. It showed 4064 as a select and 3478 as a
button whose every use ended in "Write Failed", and the other 15 as
read-only sensors. Asking the controller fixed 4064; 3478 still failed,
this time with the controller's HTTP 400, so it became a read-only sensor.

Writability is judged per REST point, never per Modbus register number.
Input and holding registers have separate Modbus address spaces, and many
register numbers appear in both: 74 in `all_points_en.json` (SMO S40), 96 in
the S1155 dump. Modbus 22, for example, is input point 25
"Collector out (AZ10-BT27)" and holding point 3478 "Reset alarm".

## A restarting controller serves a partial point list

While the controller restarts, its REST API keeps answering but serves only
part of its points. During a 4.13.12 firmware update one controller served
1145 of its 1169 points for about a minute, across four polls, before the
rest returned. During the 4.14.6 update the same controller served 1146 of
its 1170 points, again for about a minute. A point missing from one bulk
response is therefore not evidence that the firmware removed it.

**Workaround:** a missing point is published unavailable straight away, and
disabled only after five continuous minutes of absence (`_ABSENT_GRACE_S`,
see ARCHITECTURE.md). The bridge used to make one exception: in the 90
seconds after any write, while it watches for points the write shows or
hides, a missing point was taken for a dynamic point the write had hidden
and disabled at once, deleting its Home Assistant entity and history. Now
only a point already known to be dynamic is treated that way. Any other
point gets the same grace period as at any other time.

## The REST API's point list lags behind the controller by up to a minute

When a switch or drop-down shows or hides settings, the controller's own
display shows the change at once, but the REST API's point list changes only
up to about a minute later. Point values in that same API keep changing from
one 5-second poll to the next. How long it takes varies with
the moment of the write: on 2026-10-27 an SMO S40 served the three points
SG Ready activation (10613) shows 64 seconds after the write, and dropped
them 65 seconds after switching it off. Each time all three arrived or left
in the same poll. Removals of about 16 seconds have also been seen (S2125).
NIBE documents none of this.

**Workaround:** the bridge watches for 90 seconds after a write to a switch
(`_POST_WRITE_SCAN_S`), and points that arrive later are still linked to
that switch during a late-arrival period (`_LATE_ARRIVAL_S`, #131). While
the bridge learns what a switch shows, another switch write waits until the
point list has changed or the 90 seconds are up, so that its points can't
be linked to the wrong switch. Setpoints and other writes don't wait.
Because values arrive before the point list, points appearing in a window
are recorded as what the switch shows only while it still reads the value
it was set to, and not at all when the window saw it set to two different
values (`recordable_value`). See ARCHITECTURE.md.

## A restarting controller can serve 0 for a lifetime counter

During the 4.14.6 firmware update's restart, a VVM S320 served 0 for its
lifetime energy counters (total consumption, total production), then their
real values again (GitHub issue #132). Other points showed out-of-range
values at the same moment. The 0 reached Home Assistant as a valid value.
Home Assistant takes any decrease of a `total_increasing` sensor for a
counter reset, so it counted the whole lifetime total again as new
consumption, in its long-term statistics, utility meters and Energy
dashboard.

**Workaround:** a running total — a point published as `total_increasing`:
energy totals, operating hours, compressor starts — that is lower than its
last published value is published unavailable instead, until it is back at
or above that value. Home Assistant skips an unavailable sensor in its
statistics. A lower value that lasts 15 minutes is accepted as a real reset.
Values are compared with the divisor applied, and the last ones are kept in
`/data/running_totals.json`, so a drop right after the bridge restarts (a
power cut restarting both) is caught too. Countdowns such as time to
defrosting are measurements, not running totals, and every value of theirs
is passed on. Only drops are caught: a value too high can't be told from
real consumption.

## Undocumented "multiple-of-ten" enum encoding

A recurring, entirely undocumented convention across several unrelated
registers: an enum-style status value encoded as `10`, `20`, `30`, `40`...
instead of the more obvious `0`, `1`, `2`, `3`. No installer manual or
changelog entry describes this — every mapping below was reverse-engineered
from real-world log evidence, one raw value at a time.

- **Point 3292 ("Operating mode, Smart Price Adaption")** — `10 = Off`,
  `30 = On`, confirmed across two independent installations (GitHub
  issue #35).
- **Point 1021 ("Operating mode PV panels")** — `10 = Off`, `40 = On`,
  same family, confirmed empirically (GitHub issue #29).
- **Point 1758 ("Priority")** — `10/20/30/40/60` mapped to
  Off/Hot water/Heating/Pool/Cooling. `20` = Hot water confirmed on an
  S1155 (ground source with a hot water tank): over six weeks of 1-minute
  samples it, and the same value of 55000, coincided with the diverter
  valve QN10 (2002) in its hot water position for ~4800 minutes, while
  "Used compressors hot water" (2706) read 1. Pool (`40`) is still
  unobserved.
- **Points 1762-1766 (shunt/pump operating-mode family)** — `10/20/30`
  (and `1766` additionally `40/50`) mapped to
  Off/Opening/Closing/Active/Passive variants.
- **Point 10614 ("Req. op. mode, SG Ready")** breaks the pattern — it
  uses a plain `0-3` range for the four states the SG Ready contacts
  select, 0 = Blocking, 1 = Normal, 2 = Low price, 3 = Overcapacity
  (requested through the API, then read back on 3260; tested on a VVM
  S320, issue #40). Two earlier guesses
  at this same point's encoding (a derived bit-encoding, and the removed
  3292 mapping applied here by mistake) were both wrong before real
  hardware testing settled it — see
  [issue #40](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/40).
  Worth remembering: a derived guess is not a substitute for someone
  testing the real value, even when the guess looks internally consistent.
- **Point 3260 ("Operating mode SG Ready")** — the read-only counterpart
  to 10614, and *does* follow the multiple-of-ten family: `10` Normal,
  `20` Blocking, `30` Low price, `40` Overcapacity, all four confirmed on
  an S1155 by switching the SG Ready contacts (issue #82) and on a VVM S320
  through 10614 (issue #40).

## Registers that exist but appear nowhere in NIBE's own documentation

Confirmed by checking not just the installer manual but the *entire*
multi-year firmware changelog and the newest published edition of every
relevant manual — absence from all of them is doing real work here, not
just "we didn't look hard enough."

- **Nine `BT39` sensors and a cluster cooling setting, added in firmware
  4.13.12.** Not mentioned in that version's own release notes, anywhere
  else in the changelog's history, in the SMO S40 installer manual, or in
  the newest published S2125 manual (IHB EN 2525-1) — which documents
  sensors BT3/12/14/15/16/17/28/84 and contains no occurrence of `BT39`
  or "liquid line" at all. See `docs/reference-documents.md` for the full
  cross-check.
- **Point 2499 ("Low pressure (EB101-BP8)"), added in firmware 4.14.6.**
  Not in that version's release notes. It has the same name as point 3095
  and, on the reference SMO S40, the same value, changing in the same polls;
  only the Modbus register differs (1483 against 1802). The Nibe Menus keep
  3095.
- More broadly: the 522-point mapping pass in
  [v1.2.0](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/releases/tag/v1.2.0)
  found that installer manuals document only a fraction of what the
  firmware actually exposes — the official Modbus register document and
  the firmware changelog's own register mentions both turned up real,
  working registers no manual anywhere names.

## Inconsistent `description` field parsing across register families

Firmware `description` fields encode dropdown/enum options as free text,
but not with one consistent separator: most registers use `key=value`,
some use `key:value`, and at least one register mixes both separators
within the same string. Affected points showed a raw number field instead
of a dropdown, or lost some option labels, until parsing was widened to
handle every separator convention found across all 4 shipped translation
dumps. The binary-sensor check counts options with the same parser: it used
to count only `=` pairs, so a 0–0 status register described
`0: A, 1: B, 2: C` would have passed as a boolean. No register in the
reference dumps hit that (22268 mixes both separators but declares 0–255).

How far each hard-coded mapping below and elsewhere has been confirmed is
recorded in `MAPPING_STATUS` and shown as the `mapping` attribute.

A manual's listing order is not the value order. The SMO S40 manual lists
the charge pump modes (menu 7.1.2.1) as "Auto, Intermittent", but on a live
controller 0 is Intermittent and 1 is Auto (4651, 4821).

Some option-based registers have no `description` at all, in any
language, so the firmware never says what their values mean. They show a
bare number until the options are hard-coded in `VALUE_MAPPINGS`, as a
live controller shows them: from its own menu (language English), or for a
status, observed alongside its other status entities:
- 7022, 7023 and 23141–23144, blocking actions (ERS 3–8): Off / Blocked /
  Level monitor (0 / 1 / 2; the default is 2). Not read off a controller: the
  firmware 4.15 value list and the ERS manuals' setting range give this order,
  and the REST default is 2. The labels for 0 and 2 used to be swapped,
  after the order of the range text in menu 7.2.11.
- 5482, operating mode: Intermittent / Continuous / 10 days cont.
- 4692, charging method: Target temp / Delta temp.
- 4085, internal additional heat stepping mode: Linear / Binary.
- 3260, operating mode SG Ready (read-only): 10 = Normal Price, 20 = High
  Price, 30 = Low Price, 40 = Free Electricity, as the yozik04/nibe library
  maps the same register. 10 and 30 were measured on a VVM S320 (issue #40);
  20 and 40 rest on that library, and its open PR #325 from an SMO S40 owner
  on 4.13.12 agrees (as Block and Boost).
- 1021, operating mode PV panels (read-only): the same four-state encoding —
  10 = Normal, 20 = Block, 30 = Low price, 40 = Boost, as PR #325 maps it.
  10 and 40 were seen on hardware (issue #29, PV steering off and on).
- 56150, all sub units operating prio (read-only): 0 = Idle, 1 = Heating,
  2 = Cooling, observed on a live controller in step with its other status
  entities. The values for hot water and pool haven't been observed yet and
  show as plain numbers. On a standalone S1155 it read 0 for six weeks
  through every heating and hot water run: there it doesn't follow the
  unit's own compressor.
- 250, current hot water mode controlled by (read-only, input register
  137), on an S1155 over six weeks (see "Hot water status on a ground-source
  unit" below): 0 = the hot water mode setting, 1 = Smart control, 3 =
  periodic increase, 5 = an AUX input set to "Temp. more hot water", 10 =
  an AUX input set to "Block hot water". 7 and 15 were seen for one to four
  minutes in total and show as plain numbers.
- 1777, current hot water mode (read-only, input register 1038, titled
  "without SPA/SC"), same data: 0/1/2 = Small/Medium/Large as in the hot
  water demand setting 3697, 3 = periodic increase, -1 = blocked (while 250
  read 10).

Without a translation for a label, the English label is shown, the same
fallback the API itself uses.

## Installer manual documents the wrong option range

- **Point 3281 ("Affect hot water")** — the installer manual documents
  this as a plain `off/on` toggle. The real firmware range is a 5-option
  select: `Small / Medium / Large / Medium / Mini`. `menu_structure.yaml`
  corrected to match the real firmware values, not the manual's claim —
  a reminder that "the manual says X" is evidence, not proof, when it
  conflicts with what the firmware itself reports.
- **Points 27294 and 10691 — manual and firmware disagree on the range,
  unresolved.** 27294 ("Auto mode start temperature for active cooling")
  is 15 – 40 °C in the installer menu and 0 – 40 °C in the firmware;
  10691 ("Factor") is 0 – 10 in the menu and 1 – 10 in the firmware.
  Which is right isn't confirmed; the bridge uses the firmware's range,
  and `menu_structure.yaml` keeps the manual's.

## Misclassified entity types (firmware gives no hint either way)

Not a metadata *error* exactly, but a repeated trap: several registers
report a multiple-of-ten operating-mode value (see above) with **no**
`description` field at all, and firmware's own metadata otherwise looks
identical to a genuine boolean — `isWritable`, `variableSize`, and
`range` give no distinguishing signal. Points 1021, 3292, 242/243/244/245,
998, and 24961 each individually triggered a fix and are now listed
explicitly in `nibe_entity_detection.py`'s `_BINARY_SENSOR_EXCLUSIONS`.
The related frost-protection-heat-exchanger family (632-638, 2804) hit
the same underlying trap but didn't need a separate exclusion-list entry
— their own 3-state `VALUE_MAPPINGS` entry (`{0: "Off", 1: "Active",
2: "Passive"}`) is enough on its own to keep them out of the
boolean-shaped auto-detection path. See also the dynamic reclassification
safety net (`EntityManager._reclassify_binary_sensor`) for hardware not
yet known about at write time.

A point with a `VALUE_MAPPINGS` entry needs no exclusion: only a mapping
of exactly the values 0 and 1 counts as binary. That covers 2701 ("Status
(ACS)", 3 = Passive / 7 = Active), which has the same boolean-looking
metadata and was never on the exclusion list.

A related size quirk: point 8060 ("Defrost Requested EB101") is a 0–1
on/off holding register like the many other flags, but declared `s8`
rather than `u8`, so the switch auto-detection (which requires `u8`)
made it a 0–1 number. Overridden to `switch` in `ENTITY_TYPE_OVERRIDES`.

The same on ground-source models: 4798, 4799 and 4800, "Automatic speed
heating medium pump" for hot water, heating and pool (menu 7.1.2.2, on/off
in the S1155 installer manual), are 0–1 holding registers declared with unit
`%`, so they too auto-detected as 0–1 numbers. Also overridden to `switch`
(GitHub issue #82, from an S1155's own dump).

Likewise 4963 and 4964, "Block freq 2 / 1 activated" (holding registers 942
/ 943): the internal compressor's blocked-frequency bands on an S1155 (menu
7.1.3.1), 0–1 holding registers that showed as 0–1 numbers. Overridden to
`switch`; the Modbus integration (yozik04/nibe, 40943 / 40944) has them as
switches too. The bands' start and stop frequencies are only served while
their band is activated, so an installation with both bands off has no
points for them: switching band 1 on through the API (4964 = 1, an S1155,
November 2026) made the controller serve 4966 "BlockFreq 1 start" and 4968
"BlockFreq 1 stop" 19 seconds later (50 and 94 Hz there; Modbus registers
40946 / 40948 became readable at the same time), and switching it off
removed them again. As a number, a write to 4964 opened no scan window —
only switch and select writes do — so the bridge indexed both as new
permanent points and created no entities for them; as a switch, the write
opens the window and links them to it as dynamic points.

## The area list depends on the market (4797)

Smart Price Adaption's "Area" (menu 4.2.5) holds a code: 120 is NL, read on an
SMO S40. That controller offers NL and no other area, so the list in the menu is
not the same on every system. The firmware 4.15 value list has 29 values, from
10 (NO1) to 129 (GER); SE3, GER and PL each occur under two values. A dropdown
with all of them would offer values the controller doesn't, and show the same
name twice.

**Workaround:** 4797 is a read-only sensor (`ENTITY_TYPE_OVERRIDES`) that shows the
area by name: "NL", "BE", "SE1". The six values with a shared name carry their
code ("SE3 (22)", "SE3 (127)"), and every label has the number in its `raw_value`
attribute. A value without a label shows as the number (255 is the factory
default). The labels other than NL are from the firmware list and unconfirmed on a
controller.

## Hot water status on a ground-source unit (S1155)

Observed on an S1155 with a hot water tank over six weeks (October–November
2026, 1-minute samples). Its AUX inputs were set to "Temp. more hot water"
(AUX4), "External adjustment" (AUX5), "Block hot water" (AUX6) and "Block
heating" (AUX7), switched by an external controller, and a weekly periodic
increase was set (2685/3706/3708, 7 days, 00:45, stop 55 °C).

- **Whether an AUX input is closed isn't served as a point**, except for
  the SG Ready inputs A and B (3263, 3264). "Blocked" (1821) and "External
  blocking" (1820) never changed while the hot water and heating blocks
  were switched hundreds of times. The hot water block and the more hot
  water input show up only as values of 250 and 1777 (see "Inconsistent
  `description` field parsing" above). External adjustment does show: the
  binary sensor "External adjustment climate system 1" followed AUX5 to
  within a few minutes. Nothing shows the heating block.
- **A periodic increase is visible only through 250 = 3** (and 1777 = 3).
  No point says one is due or running.
- **2685 "Date, periodic hot water" is the next run's date**, days since
  2010-01-01 (raw 6179, read through Modbus at the same moment, is
  2026-12-02). It moves on by the interval when a run *starts* — at the
  start time, or, when hot water is blocked then, as soon as the block
  ends — not when the run reaches its stop temperature. Runs that ended
  below the stop temperature (cut short, or stalled under a low power
  limit) moved it on all the same, so it can't tell whether the last
  increase succeeded.
- **1942 "More hot water status" is on whenever the effective mode is
  Large**: with Large selected, during an AUX more hot water request, and
  during a periodic increase. It isn't specific to the "More hot water"
  function of menu 2.1.
- **4564 "More hot water" and 4030 "More hot water (Number of minutes)"
  stayed 0** throughout, also while 250 read 5 (the AUX input) — the AUX
  request doesn't use them. Both declare a degenerate range (minimum equal
  to maximum), so the bridge falls back to ±100 around the current value
  (`nibe_discovery_config.py`); menu 2.1 in use is the next entry.
- **4564 "More hot water" is menu 2.1's duration, and only works outside
  hot water mode Large.** Menu 2.1 offers 3, 6, 12, 24 and 48 hours, and
  4564 holds the hours (3, 6, 12, 24, 48; 0 when switched off), each read
  off the display on an S1155 (28.11.2026). The bridge shows it as a select. In mode Large the display refuses the menu ("Hot water is
  controlled by higher prio function"), and the API accepts a write
  ("modified") but the value never reads back: six writes (1 and 3, with
  the AUX inputs in every combination, including both "not used") all
  read 0 again, and the bridge released its hold after 100–128 s. In mode
  Small, writes of 3 and 6 were kept; switching back to Large reset the
  value to 0. One write of 6 sent 90 s after switching to Small wasn't kept,
  the same write 20 minutes later was, so allow the controller time after a
  mode change. 4030 stayed 0 the whole
  time, also while the display had 3 h set (with the AUX hot water block
  active, so the function wasn't running).
- **4030 rejects writes outright** — HTTP 400 `{"error":"Bad request"}`,
  also with both AUX inputs unset — so a duration can't be set before
  4564. Its firmware `isWritable` flag is false as well (see below); it is
  most likely a countdown the controller fills itself. The bridge shows it
  as a read-only sensor.

## No sign of whether a number is a code, a quantity or a running total

The metadata of a unitless integer looks the same whether the value is a
code (an operating mode, an alarm number, a relay bitmask: 2502 "Relay
status") or a quantity (2472 "Compressor size", 2706 "Used compressors
hot water"). Nothing marks a running total either: 2505 "Compressor,
number of starts" and the operating-hour counters (2506 "Compressor,
oper. time, total", unit `h`) look like the countdown 2501 "Compressor,
time to start" or the per-program 3861 "Floor drying ongoing time". Home
Assistant needs the difference: a state class makes a sensor a graph with
long-term statistics, and `total_increasing` gives the increase per
period. Titles follow the language setting, so they can't decide either.
The bridge keeps both by point number in `nibe_entity_detection.py`:
`UNITLESS_QUANTITY_POINTS` (graphed, state class `measurement`) and
`TOTAL_INCREASING_POINTS`. Any other unitless sensor stays without a state
class, shown as state bars, and any other sensor with a unit stays a
`measurement`. The manual hourly prices (26817–26840) are kept out: their
format is undocumented, and "no price" is the register maximum.

## `firmwareId` isn't a firmware version

The device endpoint (`GET /api/v1/devices/{deviceId}`) returns a
`product` object whose `firmwareId` field the Local REST API document
lists only as `firmwareId: string`, with no description or example. On
this project's own SMO S40 it has always been `"nibe-n"`, across every
firmware update installed since the REST API came into use, so it doesn't
identify the installed firmware version. Version numbers are exposed as
four input-register points instead, and these are what sometimes change
with a firmware update: 802 "Version (S135)", 2453 "Version (EB101)",
2509 "Version (EB100)" and 14987 "Version, inverter (EB101)". What
`"nibe-n"` stands for isn't documented.

The version points are plain integers with no unit, and their encoding is
undocumented. Matched against myUplink on this project's own installation:

- **2509 (SMO S40):** `major << 8 | minor`. `1037` = 0x040D is 4.13;
  myUplink shows 4.13.12, so the patch level isn't in this register.
- **2453 (S2125-12):** `major << 12 | minor << 6 | patch`. `12481` is
  3.3.1, matching myUplink.
- **14987 (inverter):** a plain number. `61`, the same as myUplink.
- **802 (S135):** reads `0` on this installation, which has no S135.

The bridge decodes 2509 and 2453 into version strings and publishes 14987
and 802 as-is.

No local source has the SMO S40's patch level: no register in the dumps holds
any encoding of 4.13.12, and the local API's device information has only
`firmwareId`. myUplink shows the full version because NIBE's cloud API
reports it (`firmware.currentFwVersion`, which Home Assistant's myUplink
integration uses). So a release that only raises the patch level can't be
detected locally. In NIBE's version history that is 14 of 69 releases; the
ones since the local REST API exists (4.7.6, 4.8.7, 4.12.8) changed no
registers. The patch number isn't a count within a minor version either:
4.13 started at .12, and 4.12.6 was followed by 4.12.8.

The bridge passes the value through unchanged: it's logged at startup
(`firmware: nibe-n`) and published as the HA device's `model_id`.

## "Over the past hour" means the previous clock hour

The energy log points (25154 and 25157, produced energy for heating and
cooling; 25158, 25161 and 25162, used energy for heating, cooling and by
the additional heater) are titled "… over the past hour", which reads as
a rolling 60 minutes. Observed on this project's own installation, each
one reports the previous full clock hour instead: at 14:20 it shows
13:00–14:00, and the value changes once an hour.

The bridge publishes the values as they come. DOCS.md ("Getting More
from the Data") explains the consequences: in a graph every hour appears
one hour late, and summing the values into daily totals misses hours that
repeat the previous value. The lifetime totals (28392, 28393) are the
reliable source for anything longer than an hour.

## A register the controller no longer uses: the room setpoint

Since firmware 4.3.5 the room temperature is set per zone — one setpoint per
zone for heating and cooling alike, shown in menu 1.1.1 on the controller —
but the older per-climate-system setpoints still exist and still accept
writes: 3945 "Room sensor set point value climate system 1" (Modbus 206) and
5079, its cooling counterpart (Modbus 988). Writing them changes nothing the
controller does. Reported for an S735 on 4.13.12 (yozik04/nibe issue #327:
the written value reads back, but menu 1.1.1 and myUplink don't change), and
consistent with this project's own SMO S40: 3945 reads 20.0 °C while menu
1.1.1 shows 21.0 °C, the value of 32341 "Desired room temperature for zone
1". The Nibe Menus dashboard therefore leads menu 1.1 with the zone setpoint
and marks 3945 and 5079 as having no effect.

## Energy log power can read high under SG Ready

On a VVM S320 with an F2050 (firmware 4.7.6), "Energy log - Current power
consumption" (25165) read about 3.8 kW while an SG Ready input had raised
hot water demand, against about 2.1–2.3 kW measured by the solar inverter
and shown in myUplink (yozik04/nibe issue #290). The bridge publishes the
controller's value unchanged.

## The same quantity at two points

Some points share a title, and a few of them carry the same value. On an
S1155, "Priority" exists twice: 1758 (Modbus input 1028) and 55000
(Modbus input 3804). Over seven days their changes came within
0.01 s of each other, with one exception: once, between hot water and
heating, 55000 read Off for 29 s while 1758 went straight to Heating. So
they aren't strictly one register. The bridge publishes both, as
`sensor.nibe_s1155_priority` (55000) and `sensor.nibe_s1155_priority_2`
(1758).

Other same-title pairs on that unit — "Current power" (29291 in kW, 6002 in
W), "Power (EB105-EP15)" (2975, 2989), "Speed, circulation pump, standby
mode (EB100)" (4788, 30001) — read 0 throughout, so whether they're
duplicates can't be told there. The two "Current power" points don't show
the internal additional heat: they stayed 0 while "Power internal
additional heat" (1756) read 2 kW (10.11, 18.11 and 23.11.2026).

## Power limitation turns off at a controller restart

32824 "Power limitation activation" is off after every controller restart,
whatever it was before (S1155, 30.11 and 02.12.2026; the second time a
planned restart with nothing else writing). It is a REST-only point
(`MODBUS_NO_REGISTER`). While it is off the controller doesn't serve 32825
"Power limitation value", so that entity disappears; switched back on, 32825
returns at 4.2 kW, not the value set before. No other setting changed across
the restart (a before/after snapshot of every point). Anything that relies on
the limit has to switch 32824 back on, then write the limit.

## Hourly energy price titles read Dutch in an English capture

On a controller on firmware 4.15 whose display language (point 3745) is
Nederlands, the 24 hourly energy price points (26817–26840) read
"Energieprijs 00:00 - 01:00" to "Energieprijs 23:00 - 00:00" in a capture
made in English as well as in one made in Dutch (2026-12-15). In the
September 2026 dumps from the same controller, English and Dutch captures
alike, they read "Energy price 00:00 - 01:00" and so on. Two other titles
behave differently: 50662 and 50827 ("Temperature: ths-10", "Humidity:
ths-10") read English in the English capture and "Temperatuur" and
"Vochtigheid" in the Dutch one. Every other title in the English capture is
English, and no description changed.

The cause is not known, and it is not known whether another controller or
another display language shows the same. The Nibe Menus dashboard uses its
own labels for these points, so it reads "Energy price 00:00 - 01:00"
whatever the firmware sends; the names of the entities come from the title,
and Home Assistant shows them with the Dutch names on that system.
