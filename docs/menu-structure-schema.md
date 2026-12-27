# menu_structure.yaml — Schema reference

`menu_structure.yaml` drives the entire **Nibe Menus** Lovelace dashboard. For a technical description of how the bridge reads and renders this file into Lovelace dashboard views, see [ARCHITECTURE.md — section 4.8](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/ARCHITECTURE.md#48-nibe_lovelacepy--lovelace-provisioning). The bridge reads this file at startup and on every dashboard regeneration, building one dashboard view per top-level menu. Adding a menu, correcting a setting, or adding a tip or warning requires only editing this file — no Python changes needed.

---

## File structure

```yaml
menus:
  - id: '1'
    title: Indoor climate
    description: ...
    tip: ...
    submenus:
      - id: '1.1'
        title: Temperature
        settings:
          - label: Heating setpoint
            point_id: 3945
            range: 5 – 30 °C
            note: ...
```

The top level is a single `menus:` list. Each entry is a menu. Menus can contain `settings` (individual data point entries) and `submenus` (nested menus, rendered as sub-sections in the same dashboard view).

---

## Menu fields

| Field | Required | Type | Description |
|---|---|---|---|
| `id` | ✅ | string | Menu number as shown on the controller display (e.g. `'1'`, `'1.1'`, `'7.5.15'`). Always quote — YAML parses bare numbers like `1.1` as floats. |
| `title` | ✅ | string | Menu title as shown on the controller display. |
| `description` | ✅ | string | Explanatory text shown at the top of the menu section. Rendered as plain Markdown in the dashboard. Aim for 2–4 sentences covering what this menu does and when to use it. |
| `settings` | — | list | List of data point entries. Omit if the menu has no data points accessible via the local REST API. |
| `submenus` | — | list | Nested menus, rendered as sub-sections within the same dashboard view. |
| `tip` | — | string | Shown as a green callout box. Use for actionable guidance — what to do, in what order, how long to wait. |
| `note` | — | string | Shown as a blue callout box. Use for context, cross-references, and things the user should be aware of. |
| `warning` | — | string | Shown as a red callout box. Use for safety-critical information — condensation risk, electricity bills, system-wide overrides. |
| `local_api` | — | boolean | Set to `false` when the menu exists on the controller display but has no data points accessible via the local REST API (e.g. alarm logs, network settings, version history). This adds a "not accessible via local API" notice in the dashboard. Omit the field entirely when the menu does have API-accessible points. |
| `family` | — | string | Set to `air_water` or `water_water` when a menu/submenu applies to only one hardware family — e.g. the GP1 heating medium pump and brine-circuit submenus under 7.1.2, which only exist on ground-source models. The bridge detects the connected system's family from the heat pump's type code, or else the reported product model (see `nibe_system_detection.py`) and drops any menu/submenu whose `family` doesn't match before rendering the dashboard (a controller whose model is not recognised, or that reports none, is not filtered: every menu shows) — the tab or section simply doesn't appear, no "not applicable" placeholder shown. Omit the field for anything that applies to every installation (the vast majority of menus — shared accessories like ERS, ACS, EME20, Pool, etc.). This only affects what appears in the dashboard; it does not change which points/entities get enabled. |
| `accessory_flags` | — | list of point ids | Set on the menu of an accessory that is added to the controller (currently the S135 and the HTS) to list the points whose value says it is added: 0 = not added, anything else = added. When every one of these points that the controller reports reads 0, the dashboard reduces the menu to the settings that are themselves one of these points (the switches, so the accessory can still be added from the dashboard) and drops it when it has none; the menu's other settings and submenus are hidden. When none of the points can be read, nothing is hidden. Only for menus that belong to a single accessory whose add switches are known: a menu shared with built-in ventilation (1.2) does not carry it, and neither does the ERS menu (7.2.11), because the ERS comes in more than one version with add switches of its own. Like `family`, this only affects what the dashboard shows, not which points are enabled; the dashboard is regenerated when a flag changes.  A single setting may carry `accessory_flags` as well, for a row of a menu that the accessory does not own (the pool 1 and pool 2 compressor rows of 3.1.12, main unit and heat pumps, flags 4538 and 4537): the setting is left out on the same rule (every readable flag reads 0), and nothing else of its menu changes; a menu this empties is dropped. See `nibe_accessory_menus.py`. |
| `split_submenus` | — | boolean | Set to `true` on a menu with enough content that flattening every submenu into one dashboard view/tab makes that tab unusably long. Instead of one view for the whole menu, the menu itself becomes a small "hub" view (its own description/warning/note/tip, plus a list of links to each immediate submenu) and each immediate submenu becomes its own separate, fully-rendered view — see `_build_view_specs` in `nibe_lovelace.py`. Currently set on menus 1, 4 and 7 (each large across several balanced-sized submenus), plus submenu 3.1 specifically rather than menu 3 itself (menu 3's own bulk sits almost entirely inside 3.1, with its other seven submenus tiny or empty — splitting menu 3 too would force those into an extra click each for no benefit). The flag isn't limited to top-level menus: a submenu buried inside an otherwise-unsplit parent can carry it, and gets pulled out into its own view while the rest of that parent's tree still flattens normally — see `_find_split_descendants`. The one spot where it would have appeared inline gets a short "jump to its own view" card instead (`_build_jump_out_card`), the same way a hub links to its own children. This also changes what counts as "the same page" for `_linkify_menu_refs`: a cross-reference between two submenus of a split menu (e.g. a "menu 7.2.4" mention written inside menu 7.1's text) becomes a real, clickable link instead of same-page dead text, since the two submenus are now genuinely different views. Omit for a menu with too little content to be worth the extra click a split adds. |

### Annotation precedence

A menu can have all three of `tip`, `note`, and `warning`. They are rendered in this order: `warning` first, then `note`, then `tip`. Use the right type for the content — do not use `warning` for general information just to make it stand out.

### `description` vs `note` vs `tip`

| Field | Purpose | Tone |
|---|---|---|
| `description` | What this menu is and what it does | Neutral, factual |
| `note` | Context, caveats, cross-references | Informational |
| `tip` | What to actually do, step by step | Actionable |
| `warning` | Safety risk, irreversible action, electricity cost | Urgent |

---

## Setting fields

Each entry in `settings` represents one firmware data point.

| Field | Required | Type | Description |
|---|---|---|---|
| `label` | ✅ | string | Human-readable name for this setting, as it appears in the controller's display menu. Used as the section divider label in the dashboard. |
| `point_id` | ✅ | integer or null | The firmware `variableId` for this data point. Must exist in the firmware's bulk fetch response. Invalid point IDs silently produce a "not enabled" placeholder in the dashboard. `null` is valid for a small number of controller-display-only settings that have no corresponding firmware register (currently 58) — these render as a label/range/annotations row with no entity attached. |
| `range` | ✅ | string | The valid value range, unit, and type — e.g. `5 – 30 °C`, `0 – 100 %`, `off/on`, `°C (read-only)`. Displayed in the section divider alongside the label. Free-form string — there is no machine parsing of this field. |
| `tip` | — | string | Green callout. Actionable guidance specific to this setting. |
| `note` | — | string | Blue callout. Context, caveats, cross-references specific to this setting. |
| `warning` | — | string | Red callout. Safety-critical information specific to this setting. |
| `accessory_flags` | — | list of point ids | For a row of a menu the accessory does not own (the pool rows of the statistics menu): the points whose value says the accessory is added. The row is hidden on the same rule as a menu with `accessory_flags`, and nothing else of its menu changes. |

### Annotation precedence for settings

A setting can have all three, and all of them are shown, stacked right above its control in this order: `note` (what the setting is and does), `tip` (what to do with it), `warning` (the risk, closest to the control). Split a text by function rather than putting everything in one field: an explanation is a `note` even when it is important, advice on what to set is a `tip`, and only a real risk — damage, a cold house, a high bill — is a `warning`. Keep developer reasoning (which manual says what, how a value was verified) out of all three: they are read by users.

---

## How the dashboard renders a setting

A setting whose HA entity is a `number`, `select`, `switch` or `button` is a **tile card** with its control as a tile feature (−/+ buttons, drop-down, toggle, press button), named by its `label` and, for a setting with a factory default, showing the live `default_status` attribute next to its value (the bridge publishes that attribute only for those; a tile asking for it on any other entity would be a dead reference, which Spook reports). Right above it, in one vertical-stack, are its boxes: the blue **info box** with `range  ·  in steps of X` as its title (the step only for a number whose firmware `change` is more than one raw unit; no range for a switch, whose "off/on" says nothing its toggle doesn't) and the setting's `note` as its text, then its `tip` (green) and its `warning` (orange). A setting with a range but no `note` gets an info box with just the title. An empty line (a frameless markdown card) closes every such setting, so a menu reads as separate settings rather than one evenly spaced block of cards.

Any other setting — a time, a read-only value, one without an enabled entity — produces two rows in an entities card, with its `note`, `tip` and `warning` right above it (the first one titled by its label):

1. **Section divider** — `[🟠 ✏️] label  ·  range  ·  default: X` (the default is looked up from live firmware metadata at build time and omitted if unavailable; the badge marks a value changed from it at that time)
2. **Entity row** — the HA entity for this point_id, resolved via the entity registry

If the entity is not enabled in the bridge, a `↳ not enabled` placeholder row appears instead of an entity row. If the entity is enabled but not yet in the HA registry (e.g. immediately after a mode change), it is also shown as not enabled — the dashboard will rebuild once the entity registers.

Dynamic points (points that only appear when a controlling switch is active) are never shown as direct setting rows. Instead, they are injected automatically below their controlling switch when active — a tile named `↳ title` (with its range as an info box) when it is a number, select, switch or button, otherwise a `↳` section divider and row. Do not add dynamic points as `settings` entries.

---

## How `local_api: false` works

When a menu or submenu has `local_api: false`, it still appears as a section in the dashboard (so the menu structure mirrors the controller display completely) but no entity rows are shown. A notice is rendered instead:

> *This menu is visible on the controller display but its settings are not accessible via the local REST API.*

Use this for menus like alarm logs (3.4), version history (3.7), network settings (5.2), and controller-display-only actions (7.6 factory settings, 7.7 start guide).

---

## Adding a new menu

1. Find the correct position in the `menus` list — `id` values follow the controller's display menu numbering
2. Add the menu entry with at minimum `id`, `title`, `description`
3. Add `settings` entries for any data points accessible via the local REST API
4. Add `local_api: false` if the menu exists on the display but has no API-accessible points
5. Verify `point_id` values against the live firmware register list — use the Entity Manager card's search to find a point by name, or check the "Unplaced settings" tab in debug mode

The dashboard rebuilds automatically on the next add-on restart. Use the **Regenerate Dashboard** button in the management card to rebuild without restarting.

---

## Finding point IDs

Three ways to find the `point_id` for a setting:

1. **Entity Manager card** — search by name. The card shows the `point_id` (variableId) in the entity metadata panel.
2. **Unplaced settings tab** — visible in the Nibe Menus dashboard when the bridge runs with `debug_mode` enabled (a separate setting from `log_level` — see DOCS.md's [Configuration](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/DOCS.md#configuration) section). Shows all firmware points not yet assigned to any menu, grouped by type.
3. **A reference firmware dump** — `reference-dumps/all_points_<lang>.json` holds a real controller's complete point list for developers with a reference installation; it's gitignored, developer-local data, not shipped in the repository. See [docs/reference-documents.md](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/reference-documents.md) for where it comes from and how to capture your own.

**The same `point_id` in several menus is normal, not an error.** Forty-odd registers appear in more than one menu here, and almost all are deliberate, because the controller itself shows them in more than one place. Three patterns account for nearly all of them: an *operating-info* menu repeats a sensor that a *settings* menu also exposes (degree minutes as a reading in 3.1.2 and as a setting in 7.1.10.3); a *user* menu and an *installer* menu offer the same control (exhaust air fan speeds in 1.2.1 and 7.1.4.1); or a value legitimately appears across sibling info menus, which is why outdoor temperature sits in 3.1.2, 3.1.3 and 3.1.5 alike. Some rows say so in a note — "Same register as menu 7.1.5.1 — see there for full context" — and a note of that kind is worth adding whenever a new duplicate is introduced.

Do not delete one side of a duplicate without establishing which menu the controller really shows it in. Deleting a legitimate one silently removes a control from a dashboard section where users expect it. The test that does justify removal is a register whose own title scopes it to something narrower than the menu holding it: point 14314 is titled "Modbus TCP/IP Ext. Available power **(Solar PV)**" and belongs with its two siblings in 7.5.12, the PV-inverter menu, so the copy that had been sitting in the general 7.5.9 Modbus menu was removed.

**Never conflate a REST API point id with a Modbus register number.** Every data point carries both, and they are unrelated — point 26703 sits at Modbus register 5217, and point 6588 at Modbus register 0. `point_id` in this file always means the REST API `variableId`; the Modbus number lives in the point's own `metadata.modbusRegisterID` and reaches users as the `modbus_register` entity attribute. The hazard is that both are four- or five-digit integers, so mistaking one for the other yields a wrong mapping that still looks plausible.

This bites hardest when working from NIBE's documentation, because the sources disagree: the **firmware changelog identifies functionality by Modbus register** ("BT1 = 5217", "activated in menu 7.5.9.2"), while the manuals and the Entity Manager card work in point ids. To turn a changelog register into a point, look the number up against each point's `modbusRegisterID` — never search for a point whose id happens to equal it. And when quoting either kind of number in prose, say which it is; a bare number is what invites the confusion later.

**Search the firmware `description` field, not just the title.** NIBE's register titles are not consistent between related settings, so title-only matching misses a great deal. Where a register has a `description`, it usually enumerates the options verbatim (`0 = Small, 1 = Medium, 2 = Large`), which matches an installer manual's documented option list far more reliably than the title does.

(Where to obtain the manuals, and which editions these observations came from, is recorded in [reference-documents.md](reference-documents.md).)

**Beware menu numbering across manuals.** The accessory installer manuals (ACS 45, AXC 30, ERS 20/30/S10, F135, HRV) were written for several controller generations and use an older numbering scheme than the SMO S40's. `MENU 5.6 — FORCED CONTROL` in those documents is the SMO S40's `7.5.3`; `MENU 1.9.6 — FAN RETURN TIME` is its `1.2.5`; `MENU 5.2.4 — SYSTEM SETTINGS` is roughly its `7.2.1`. A menu number that appears in an accessory manual and not in `menu_structure.yaml` is usually this, not a genuine gap — match on the menu's *title and documented settings*, never on its number.

**Accessory registers live in the controller's map, whether or not the accessory is fitted.** NIBE's accessories (ECS, ERS, FLM, S135, AXC, ACS, PVT…) never run standalone — they always attach to an S-series controller — so the controller carries their registers permanently and the bulk fetch returns them regardless. This dump has 196 accessory-related points, 160 of them unmapped and 96 writable with live values, including 56 ECS points with nothing mapped at all. Do not assume a point is unreachable because the hardware is absent; check the dump. (A handful of settings genuinely are accessory-gated and only materialise when connected, the way the SG Ready registers do — menu 7.2.11's ERS settings are an example — but they are the exception.)

**Verify an "alternate register" before mapping it as one.** A few settings are exposed at two register addresses, and this file already carries some marked `alt. register`. Similar titles are not sufficient evidence. Point 4651 "Op. mode charge pump (EB101)" and 4729 "Operating mode circulation pump heating heat pump 1" share a range, a size and a live value, which looks conclusive until the cooling pair is checked: 4821 reads 0 while its apparent twin 4778 reads 1, so they cannot be the same setting. They refer to different pumps — the manual documents GP12 (the charge pump inside the heat pump) and GP10 (the external heating medium pump) as separate components. Compare live values across *every* member of a suspected alias group, not just one.

**Menus known to exist but deliberately not represented.** These are named in the firmware changelog or an installer manual, but nothing available says what they contain, so adding them would mean inventing their rows: `3.1.1` and `3.1.4` (Operating info, referenced only as "improved info in menu X"), `3.1.7` (referenced once for an S1155-25 dew temperature fix), `1.3.30` Unassigned units and `7.5.6` Inverter replacement (both listing or guide screens with no settings), `4.11.5` (manual PVT defrosting, an action), `5.1.1` (myUplink Premium information), `7.1.2.9` (brine pump display for a GSHP docking), and `7.1.7.6` (an S735C extract-air selection). Menu `4.30.1` is excluded for a different reason: it belongs to VVM S330 and SVM S332, which this bridge does not support.

**Known menus not represented here.** The firmware changelog references menu `3.1.11` and two of its children — `3.1.11.8` (renamed from "EME20" to "Solar PV" in 2.13.5) and `3.1.11.13` ("Added missing sensor values in menu 3.1.11.13 for FLM", 3.0.10). The menu tree jumps straight from `3.1.10` to `3.1.12`, so that whole branch is absent. It has not been added because `3.1.x` is Operating info — read-only values — and this firmware exposes no read-only FLM registers at all; every FLM point is a writable setting, which belongs under accessory settings rather than operating info. Adding the menu would mean inventing its contents.

**Map what the firmware documents, not only what this installation exposes.** The bulk fetch returns what a *particular* controller has, and the reference dump comes from an installation with no pool, no ECS, no FLM and no ERS unit. A setting missing from that dump is not evidence it does not exist — only that this machine does not expose it. Since the add-on is used by people whose installations differ, a setting that NIBE documents conclusively belongs in this file even when the reference dump has no register for it: give it `point_id: null`, record the range and the source in a note, and it renders as a labelled row that a user with that hardware can recognise. The pool BT51 entries in 7.5.9.2, the ERS unit settings in 7.2.11 and the compressor start sequence in 7.1.6.6 are all documented this way.

**A documented setting with no register is normal.** Several menus the SMO S40 manual describes have no corresponding firmware register at all: `2.1` (More hot water), `2.2` (Hot water demand), `7.1.6.6` (Compressors, start sequence) and `7.2.11` (Vent. heat exchanger, ERS) were each checked against the full register list and none of their settings is exposed. Some are accessory-gated and only materialise when that hardware is connected, the way the SG Ready registers do. Leaving such a menu with no `point_id` is correct, not an oversight.

---

## Writing good annotations

**Tips** — be specific and actionable:

```yaml
tip: 'Always wait 24 hours after making a change before making another
  adjustment — the room temperature needs time to stabilise.'
```

```yaml
tip: 'Change by one step, wait 24 hours, reassess. Do not make multiple
  adjustments in the same day.'
```

**Notes** — add context that helps the user understand:

```yaml
note: 'Each offset step shifts the supply temperature by about 2.5°C
  at every outdoor temperature. The corresponding room temperature
  effect is roughly 1°C per step.'
```

**Warnings** — be direct about consequences:

```yaml
warning: 'This is an absolute override. Disabling permit heating prevents
  the system from heating under any circumstances, including frost
  protection. Only disable for troubleshooting with someone present.'
```

**Firmware-controlled values** — note that the firmware recalculates these:

```yaml
note: 'This value is recalculated continuously by the firmware based on
  outdoor temperature and heat demand. It cannot be set manually.'
```

---

## YAML formatting notes

- Always quote menu `id` values: `id: '1.1'` not `id: 1.1` — bare decimals are parsed as floats by YAML
- Use literal block scalars (`|`) or folded block scalars (`>`) for multi-line strings to avoid quoting issues
- Escape single quotes inside single-quoted strings by doubling them: `'don''t'`
- The file is loaded with `yaml.safe_load()` — no custom tags or anchors
