"""
nibe_lovelace.py
================
Lovelace UI provisioning for the Nibe S-Series MQTT Bridge.

Handles all interaction with the Home Assistant frontend:
  - Copying the Lovelace card JS file to /homeassistant/www/
  - Registering the card as a Lovelace resource via WebSocket
  - Creating and updating the Nibe Bridge and Nibe Menus dashboards
  - Debounced menu dashboard regeneration on entity enable/disable changes
  - Teardown on clean uninstall (NIBE_REMOVE_FRONTEND=1)

Public entry points called from generate_nibe_mqtt.main():
  copy_card_file()         — copy JS file on startup
  provision_lovelace_ui()  — open WebSocket, register resource, create dashboards
  schedule_menu_dashboard_regen() — wire debounced regen into entity_manager
  teardown_lovelace()      — remove dashboard/resource/card on clean uninstall
"""

import hashlib
import json
import logging
import os
import re
import threading
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import yaml
from nibe_accessory_menus import accessory_menus_not_installed, filter_menu_structure_by_accessories
from nibe_entity_detection import clean_string, clean_unit, get_value_mapping, is_writable_point
from nibe_system_detection import current_system_detection

if TYPE_CHECKING:
    from nibe_dynamic_map import DynamicPointMap
    from nibe_entity_manager import EntityManager
    from nibe_ha_integration import HAEntityRegistryWatcher
    from nibe_mqtt_publisher import MqttDiscoveryPublisher

log_startup = logging.getLogger("nibe.startup")

# menu_structure.yaml is static for the lifetime of the process — it only
# changes on an add-on update, which requires a restart — so parsing it
# (~3,700 lines via PyYAML) once per path and reusing the result avoids
# repeating that parse on every dashboard regen. Regen fires on every entity
# enable/disable (not just dynamic point changes, see publish_enabled_state()
# in nibe_entity_manager.py), so on an active session this was real repeated
# work. Keyed by path rather than a single slot so callers that intentionally
# pass a different or nonexistent path (tests, mainly) don't see stale data.
_menu_structure_cache: dict[str, list] = {}
_menu_structure_cache_lock = threading.Lock()

# One menu dashboard build at a time (_setup_menu_dashboard), and the
# fingerprint of the config it last saved (_setup_menu_dashboard_lovelace),
# read and written under that lock.
_menu_dashboard_lock = threading.Lock()
_last_saved_menu_fingerprint: str | None = None


def _reset_menu_structure_cache() -> None:
    """Clear the cached parsed menu_structure.yaml. Test-only hook."""
    with _menu_structure_cache_lock:
        _menu_structure_cache.clear()


def _load_menu_structure_yaml(yaml_path: str) -> list:
    """Load and parse menu_structure.yaml, caching the result per path.

    Raises on a missing/corrupt file exactly like a bare
    ``yaml.safe_load(open(...))`` would — callers keep their existing
    try/except handling. A failed load is never cached, so a transient
    error doesn't poison later calls with the same path.
    """
    with _menu_structure_cache_lock:
        if yaml_path not in _menu_structure_cache:
            with open(yaml_path, encoding="utf-8") as f:
                menu_data = yaml.safe_load(f)
            _menu_structure_cache[yaml_path] = menu_data.get("menus", [])
        return _menu_structure_cache[yaml_path]


_CARD_SRC = "/app/nibe-entity-manager-card.js"
_CARD_WWW_DIR = "/homeassistant/www"
# Replaced in the copy served to Home Assistant by the card's cache key, so
# the card knows its own version however the file is loaded (a classic
# script has no import.meta) — see BrowserTopic.CARD_VERSION.
_CARD_BUILD_PLACEHOLDER = b"__NIBE_CARD_BUILD__"


def _card_cache_key(data: bytes) -> str:
    """The card's cache key: the resource URL's ?v=, the first 12 hex
    digits of the SHA-256 of the card file as shipped."""
    return hashlib.sha256(data).hexdigest()[:12]


def _copy_card_file() -> bool:
    """Copy the Lovelace card JS file to the HA www directory, with its
    cache key written into it (_CARD_BUILD_PLACEHOLDER)."""
    dst = os.path.join(_CARD_WWW_DIR, "nibe-entity-manager-card.js")
    try:
        os.makedirs(_CARD_WWW_DIR, exist_ok=True)
        with open(_CARD_SRC, "rb") as f:
            data = f.read()
        with open(dst, "wb") as f:
            f.write(data.replace(_CARD_BUILD_PLACEHOLDER, _card_cache_key(data).encode()))
        log_startup.info("Card file copied to %s", dst)  # pragma: no mutate
        return True
    except OSError as e:
        log_startup.warning("Could not copy card file to %s: %s", dst, e)  # pragma: no mutate
        return False


# ============================================================================
# LOVELACE SETUP  — resource registration + dashboard provisioning
# ============================================================================
#
# Design
# ------
# Everything that touches the HA Lovelace WebSocket API is consolidated here
# into a single function that opens one connection, runs all operations, and
# closes cleanly.  Two tasks are handled:
#
#   1. Resource registration — register (or update) the card JS file as a
#      Lovelace module resource so the frontend loads it.  Already existed;
#      folded in here to avoid opening the WebSocket twice.
#
#   2. Dashboard provisioning — create a dedicated "Nibe Bridge" dashboard
#      with the card pre-installed the first time the bridge starts.
#      Idempotent: checks for the dashboard's URL slug before creating.
#      Never touches the user's existing dashboards.
#
# Failure handling
# ----------------
# Every step is individually guarded.  Failures are logged as warnings, never
# as errors — Lovelace setup is best-effort.  If the WebSocket is unavailable
# (e.g. running outside HA) the whole function is a no-op.
#
# Dashboard config schema (HA storage mode)
# ------------------------------------------
# POST lovelace/dashboards/create → {id, url_path, ...}
# POST lovelace/config/save (with urlPath) → persists the view+card layout
#
# The dashboard is created in "storage" mode (not yaml) so that
# lovelace/config/save applies.  A yaml-mode dashboard ignores save calls.

_DASHBOARD_SLUG = "nibe-bridge"
_DASHBOARD_TITLE = "Nibe Bridge"
_DASHBOARD_ICON = "mdi:heat-pump"
_CARD_TYPE = "custom:nibe-entity-manager-card"


# Colour of the headings in the menu dashboard's markdown cards. Home Assistant's
# markdown renderer drops `style` attributes and a `<font color>` takes only a
# literal colour, so one value has to read on both the light card (#ffffff) and
# the dark one (#1c1c1c): 4.2:1 and 4.1:1. NIBE's own red (#9C1924) is 8.2:1 on
# the light card and 2.1:1 on the dark one.
_HEADING_COLOR = "#DB464F"

_MENU_DASHBOARD_SLUG = "nibe-menus"
_MENU_DASHBOARD_TITLE = "Nibe Menus"
_MENU_DASHBOARD_FLAG = "/data/lovelace_menus_provisioned"
_LOVELACE_FLAG = "/data/lovelace_provisioned"


def _format_point_value(point_id: int, point: dict, int_value: int) -> str:
    """Format a raw integer register value the same way for any point,
    whether it's a factory default or a current live value — so the two
    are always directly comparable.

    A select-type point with a known value mapping (get_value_mapping —
    the manual VALUE_MAPPINGS table, or a firmware-provided enum
    description) renders its actual label (e.g. "Compressor") instead of
    the raw integer. A boolean point with no such mapping (minValue 0,
    maxValue 1) renders as "off"/"on" rather than the raw "0"/"1" —
    matching the "off/on" range every such setting already uses elsewhere,
    instead of contradicting it. Anything else renders as a divisor-scaled
    number with its unit appended.
    """
    meta = point.get("metadata", {})
    min_val = meta.get("minValue", 0)
    max_val = meta.get("maxValue", 0)
    value_mapping = get_value_mapping(point_id, point)
    if value_mapping and int_value in value_mapping:
        return value_mapping[int_value]
    if min_val == 0 and max_val == 1:
        return "on" if int_value else "off"
    divisor = meta.get("divisor") or 1
    display = f"{int_value / divisor:g}"
    unit = clean_unit(meta.get("unit") or meta.get("shortUnit"))
    return f"{display} {unit}".strip()


def _build_point_defaults(all_points_by_id: dict[int, dict]) -> dict[int, str]:
    """Build a point_id → formatted-default string map for menu annotations.

    Only includes points where the default is meaningful:
    - Writable MODBUS_HOLDING_REGISTER with a non-degenerate range
    - intDefaultValue != 0 or minValue != 0  (suppress ambiguous zeros,
      unless a value mapping makes the zero unambiguous — see below)

    The returned string is already formatted with divisor applied and unit
    appended, ready to embed in a section-divider label — see
    _format_point_value for the exact formatting rules.
    """
    defaults: dict[int, str] = {}
    for point_id, point in all_points_by_id.items():
        meta = point.get("metadata", {})
        if not is_writable_point(meta, point_id):
            continue
        if meta.get("modbusRegisterType") != "MODBUS_HOLDING_REGISTER":
            continue
        min_val = meta.get("minValue", 0)
        max_val = meta.get("maxValue", 0)
        if min_val == max_val:
            continue
        int_default = meta.get("intDefaultValue")
        if int_default is None:
            continue
        value_mapping = get_value_mapping(point_id, point)
        if value_mapping and int_default in value_mapping:
            defaults[point_id] = value_mapping[int_default]
            continue
        if int_default == 0 and min_val == 0 and max_val > 1:
            continue
        defaults[point_id] = _format_point_value(point_id, point, int_default)
    return defaults


def _step_text(point: dict) -> str:
    """A number setting's step, e.g. "0.5 °C", when it is more than one raw
    unit: the firmware's 'change' over its divisor, the step Home Assistant
    enforces. Shown on the dashboard because a phone's number field has no
    arrows, so nothing else tells the user which values are accepted."""
    if point.get("entity_type") != "number":
        return ""
    meta = point.get("metadata", {})
    change = meta.get("change")
    if not isinstance(change, int) or isinstance(change, bool) or change <= 1:
        return ""
    divisor = meta.get("divisor") or 1
    unit = clean_unit(meta.get("unit"))
    return f"{change / divisor:g}{' ' + unit if unit else ''}"


def _build_point_steps(all_points_by_id: dict[int, dict]) -> dict[int, str]:
    """point_id → _step_text for every number setting that has one."""
    return {pid: text for pid, point in all_points_by_id.items() if (text := _step_text(point))}


def _build_changed_from_default(
    bulk_data: dict[int, dict],
    point_defaults: dict[int, str],
) -> set[int]:
    """Return the point_ids whose current live value differs from their
    documented factory default.

    Only considers points that already have a computed default (from
    _build_point_defaults) — a point with no known/meaningful default is
    never flagged either way. Useful for spotting what an installer has
    already changed from stock on an unfamiliar installation.
    """
    changed: set[int] = set()
    for point_id, default_display in point_defaults.items():
        point = bulk_data.get(point_id)
        if not point:
            continue
        # entity_manager.bulk_data stores each point's live value as flat
        # "is_ok"/"raw_value" keys (see EntityManager._fetch_bulk_data's
        # in-place update) — not the nested {"value": {"isOk":...,
        # "integerValue":...}} shape used by the REST API's own point
        # objects (and by reference-dumps/all_points_*.json). Reading the
        # nested shape here previously matched nothing on any real point,
        # which is why the ✏️ changed-from-default badge never appeared —
        # confirmed on a real installation.
        if not point.get("is_ok"):
            continue
        current_display = _format_point_value(point_id, point, point["raw_value"])
        if current_display != default_display:
            changed.add(point_id)
    return changed


def _build_controller_values(
    bulk_data: dict[int, dict],
    dynamic_injection: dict[int, list[tuple[str, str, str, str]]],
) -> dict[int, str]:
    """Return controlling point_id → its current value, formatted like any
    other value on the dashboard, for every controller with dynamic points to
    inject and a trustworthy live reading (same flat bulk_data shape as
    _build_changed_from_default)."""
    values: dict[int, str] = {}
    for point_id in dynamic_injection:
        point = bulk_data.get(point_id)
        if point and point.get("is_ok"):
            values[point_id] = _format_point_value(point_id, point, point["raw_value"])
    return values


_MENU_REF_RE = re.compile(r"\bmenu\s+(\d+(?:\.\d+)*)", re.IGNORECASE)


def _resolve_view_id(ref_id: str, valid_top_level_menus: set[str]) -> str | None:
    """Resolve a menu reference id (e.g. "7.2.4") to whichever known view id
    is its longest matching dotted prefix.

    Most menus are a single unsplit view, so a reference like "7.2.4"
    resolves to "7" — the whole top-level menu 7 is one view. A menu
    tagged `split_submenus: true` (see _build_menu_dashboard_config) instead
    gives each of its immediate submenus its own view id (e.g. "7.2"), so
    the same "7.2.4" reference should resolve to the more specific "7.2"
    view rather than a "7" hub page. Checking prefixes longest-first makes
    both cases fall out of the same lookup without needing to know which
    menus are split. Returns None if no prefix at all is a known view id.
    """
    parts = ref_id.split(".")
    for i in range(len(parts), 0, -1):
        candidate = ".".join(parts[:i])
        if candidate in valid_top_level_menus:
            return candidate
    return None


def _linkify_menu_refs(
    text: str,
    valid_top_level_menus: set[str],
    current_top_level: str | None = None,
) -> str:
    """Turn "menu X.Y.Z" mentions in annotation text into clickable links
    to that menu's own dashboard view/tab.

    Every top-level menu (X) gets its own dashboard view at a stable path
    (menu-X), so a reference normally links to that top-level view, not a
    scroll position within it — Lovelace's markdown cards have no working
    in-page anchor mechanism for that (an `id` attribute on a heading either
    gets stripped by HA's markdown sanitizer or is unreachable across the
    card's shadow DOM boundary — confirmed by testing on a real
    installation: the link rendered but clicking it did nothing). A menu
    tagged `split_submenus: true` changes the granularity: its immediate
    submenus are each their own view (path menu-X-Y), so a reference is
    resolved to the most specific known view id — see _resolve_view_id. A
    reference whose id doesn't match any known view at all (e.g. a menu
    documented for a different accessory/language) is left as plain text
    rather than becoming a dead link.

    A reference that resolves to current_top_level — the view this text is
    itself being rendered into — is also left as plain text. Such a link
    would point at the exact page already open: since the URL doesn't
    change, clicking it triggers no navigation and just looks broken,
    whether the reference names the current section itself (e.g. a "menu
    1.2" mention inside menu 1.2's own text) or a sibling submenu on the
    same view (e.g. "menu 1.5" mentioned from within menu 1.2 — both
    resolve to the same menu-1 view when menu 1 isn't split).
    """
    if not text:
        return text

    def _replace(match: "re.Match[str]") -> str:
        full_ref = match.group(0)
        resolved = _resolve_view_id(match.group(1), valid_top_level_menus)
        if resolved is None:
            return full_ref
        if current_top_level is not None and resolved == current_top_level:
            return full_ref
        path = resolved.replace(".", "-")
        return f"[{full_ref}](/{_MENU_DASHBOARD_SLUG}/menu-{path})"

    return _MENU_REF_RE.sub(_replace, text)


def _build_overview_view(menu_structure: list) -> dict:
    """Build the landing view listing every top-level menu with a one-line
    summary and a tap-to-jump link to its own dashboard view/tab.

    Placed first so opening the dashboard cold shows an index instead of
    whichever menu happens to be first in menu_structure.yaml.
    """
    lines = [
        f'<h2><font color="{_HEADING_COLOR}">Nibe Menus — Overview</font></h2>',
        "",
        "Tap a menu below to jump straight to it.",
        "",
    ]
    for menu in menu_structure:
        menu_id = menu["id"]
        title = menu["title"]
        link = f"/{_MENU_DASHBOARD_SLUG}/menu-{str(menu_id).replace('.', '-')}"
        lines.append(f"### [Menu {menu_id} – {title}]({link})")
        # Only the first paragraph — a compact one-line summary, not the
        # full multi-paragraph menu description repeated here verbatim.
        summary = (menu.get("description") or "").strip().split("\n\n")[0].strip()
        if summary:
            lines.append(summary)
        lines.append("")
    return {
        "title": "Overview",
        "path": "overview",
        "cards": [{"type": "markdown", "content": "\n".join(lines)}],
    }


def _build_hub_children_card(children: list) -> dict:
    """Build the markdown card linking a split menu's hub view to each of
    its immediate submenus' own views — see _build_view_specs."""
    lines = ["### Jump to a section:", ""]
    for child in children:
        child_id = child["id"]
        title = child["title"]
        link = f"/{_MENU_DASHBOARD_SLUG}/menu-{str(child_id).replace('.', '-')}"
        lines.append(f"- [{child_id} {title}]({link})")
    return {"type": "markdown", "content": "\n".join(lines)}


def _build_jump_out_card(menu: dict) -> dict:
    """Build the markdown card standing in for a submenu that has been
    pulled out into its own separate view — used in place of recursing
    into it, when its parent isn't itself split (see the render_submenus
    loop in _build_menu_view). Styled like _build_overview_view's own
    per-item entries: title, link, one-line summary."""
    menu_id = menu["id"]
    title = menu["title"]
    link = f"/{_MENU_DASHBOARD_SLUG}/menu-{str(menu_id).replace('.', '-')}"
    lines = [f"### [{menu_id} {title} →]({link})"]
    summary = (menu.get("description") or "").strip().split("\n\n")[0].strip()
    if summary:
        lines.append(summary)
    return {"type": "markdown", "content": "\n".join(lines)}


def _find_split_descendants(menu: dict) -> list[dict]:
    """Find every `split_submenus: true` node within menu's subtree,
    without descending into one once found — that node's own descendants
    are its own concern once it's expanded (see _build_view_specs).

    This lets a single oversized submenu deep inside an otherwise
    reasonably-sized menu (e.g. menu 3 "Info", where nearly all of its
    bulk sits in menu 3.1) be pulled out into its own view without forcing
    every one of menu 3's other, already-small children into a split too.
    """
    found = []
    for sub in menu.get("submenus") or []:
        if sub.get("split_submenus"):
            found.append(sub)
        else:
            found.extend(_find_split_descendants(sub))
    return found


def _build_view_specs(menu_structure: list) -> list[dict]:
    """Flatten menu_structure into one entry per dashboard view to build.

    Most menus produce exactly one entry (the menu itself, rendered fully
    with all its submenus recursively flattened into one view — the
    existing behaviour). A menu tagged `split_submenus: true` instead
    produces one "hub" entry for the menu itself — its own header plus a
    list of links to its children, no recursion into them here (see
    render_submenus in _build_menu_view) — and one further entry per
    immediate submenu, each rendered fully as its own separate view. This
    keeps a large menu (e.g. installer settings — hundreds of settings
    across a dozen submenus) from being flattened into a single, very long
    scrolling tab, and lets cross-references between its submenus become
    real, working links instead of same-page dead text (see
    _linkify_menu_refs).

    The flag isn't limited to top-level menus: a submenu buried inside an
    otherwise-unsplit menu can carry it too (see _find_split_descendants),
    getting pulled out into its own view while the rest of its ancestor's
    tree still flattens normally — the spot where it would have appeared
    inline instead gets a short "jump to its own view" card (see
    _build_jump_out_card in _build_menu_view's own rendering).

    A "children" value of None marks a normal, fully-recursive entry; a
    list (even empty) marks a hub entry. "subview" marks an entry that
    should render as a Lovelace subview (see _build_menu_dashboard_config)
    — true for anything reachable only via a hub's links or a jump-out
    card, which has no need to also clutter the dashboard's top tab strip.
    """
    specs: list[dict] = []

    def _expand(menu: dict, subview: bool) -> None:
        if menu.get("split_submenus"):
            children = menu.get("submenus") or []
            specs.append({"menu": menu, "children": children, "subview": subview})
            for child in children:
                _expand(child, subview=True)
        else:
            specs.append({"menu": menu, "children": None, "subview": subview})
            for descendant in _find_split_descendants(menu):
                _expand(descendant, subview=True)

    for menu in menu_structure:
        _expand(menu, subview=False)
    return specs


_MASONRY_COLUMN_CHUNKS = 3


def _card_weight(card: dict) -> int:
    """Approximate rendered height of one card, in entity rows."""
    kind = card.get("type")
    if kind == "entities":
        return len(card.get("entities", []))
    if kind == "tile":
        return 2  # name and state, then its control
    if kind == "vertical-stack":
        return sum(_card_weight(c) for c in card.get("cards", []))
    return 1


def _group_cards_for_masonry(cards: list) -> list:
    """Regroup a flat markdown/entities card sequence (as returned by
    _build_menu_view) into a handful of large sequential vertical-stacks,
    one per intended column.

    _build_menu_view emits one markdown card per section, immediately
    followed by that section's entities card when it has one. Wrapping the
    whole view's cards in a single outer vertical-stack (the original
    behaviour) forces everything into one column regardless of screen
    width. But HA's masonry view lays out cards by greedily dropping each
    one into whichever column is currently shortest — if every section
    became its own small card (an earlier version of this function did
    exactly that), sections get interleaved across columns by height
    rather than by menu number, so scrolling down one column and then the
    next reads the menu numbers out of order.

    Instead, sections are first grouped individually (a markdown card plus
    its entities card, paired), then those groups are packed in original
    order into _MASONRY_COLUMN_CHUNKS contiguous, roughly-equal-weight
    chunks — each chunk becomes one big vertical-stack. Masonry still
    balances chunks across columns by height, but because there are only a
    few large chunks instead of many small ones, each column ends up
    holding one contiguous run of sections in their original numeric
    order — like reading down the left page of a book, then the right,
    rather than jumping line by line between them.

    A chunk (or a section within a chunk that has no entities card — e.g.
    the trailing footer) that ends up holding only one card is returned
    bare rather than wrapped in a pointless single-card vertical-stack.
    """
    sections: list[list[dict]] = []
    for card in cards:
        if card.get("type") == "markdown" or not sections:
            sections.append([card])
        else:
            sections[-1].append(card)

    if not sections:
        return []

    # Approximate rendered height: a section with 40 settings counts for
    # much more than one with 2.
    weights = [sum(_card_weight(card) for card in section) for section in sections]
    target = sum(weights) / min(_MASONRY_COLUMN_CHUNKS, len(sections))

    # A section starts the next chunk when its middle lies past the chunk's
    # boundary — the boundary is then nearer its start than its end. Closing
    # a chunk only once the boundary was passed kept a light section and a
    # heavy one after it together: one column for a header and its menu.
    # The last boundary is the total weight, which no section's middle lies
    # past, so this never makes more chunks than intended.
    chunks: list[list[list[dict]]] = [[]]
    running = 0
    for section, weight in zip(sections, weights, strict=True):
        if chunks[-1] and running + weight / 2 > target * len(chunks):
            chunks.append([])
        chunks[-1].append(section)
        running += weight

    result = []
    for chunk in chunks:
        flat_cards = [card for section in chunk for card in section]
        result.append(
            flat_cards[0]
            if len(flat_cards) == 1
            else {"type": "vertical-stack", "cards": flat_cards}
        )
    return result


def _build_dynamic_injection(
    dynamic_point_map: "DynamicPointMap",
    active_dynamic_points: set[int],
    registry_watcher: "HAEntityRegistryWatcher",
    all_points_by_id: dict,
    point_defaults: dict[int, str] | None = None,
) -> dict[int, list[tuple[str, str, str, str]]]:
    """Build controlling_point_id → [(entity_id, title, range_str, default_str), ...] map.

    A controller's list also carries the active points of any of its dynamic
    points that are themselves controllers, each placed right after its own
    controller with one more "↳" on its title. _build_menu_view only injects
    below a rendered row and never renders a dynamic point as a row of its
    own, so without this a point shown by a dynamic switch/select appeared
    nowhere on the dashboard.
    """
    direct = _build_direct_dynamic_injection(
        dynamic_point_map, active_dynamic_points, registry_watcher, all_points_by_id, point_defaults
    )

    def _flatten(controller: int, depth: int, seen: set[int]) -> list[tuple[str, str, str, str]]:
        items = []
        for dyn_pid, (eid, title, rng, dflt) in direct[controller]:
            items.append((eid, "↳ " * depth + title, rng, dflt))
            # seen guards against a learned cycle (A shows B, B shows A).
            if dyn_pid in direct and dyn_pid not in seen:
                items.extend(_flatten(dyn_pid, depth + 1, seen | {dyn_pid}))
        return items

    return {controller: _flatten(controller, 0, {controller}) for controller in direct}


def _build_direct_dynamic_injection(
    dynamic_point_map: "DynamicPointMap",
    active_dynamic_points: set[int],
    registry_watcher: "HAEntityRegistryWatcher",
    all_points_by_id: dict,
    point_defaults: dict[int, str] | None,
) -> dict[int, list[tuple[int, tuple[str, str, str, str]]]]:
    """Per controller, its own active dynamic points as (point_id, row) pairs
    — one level only; _build_dynamic_injection nests them."""
    injection: dict[int, list[tuple[int, tuple[str, str, str, str]]]] = {}
    for entry in dynamic_point_map.values():
        if entry.firmware_removed:
            continue
        active_for_entry = entry.all_known_dynamic_points() & active_dynamic_points
        if not active_for_entry:
            continue
        items = []
        for dyn_pid in sorted(active_for_entry):
            eid = registry_watcher.entity_id_for(dyn_pid)
            if eid:
                point = all_points_by_id.get(dyn_pid, {})
                title = point.get("display_title") or point.get("title") or f"Point {dyn_pid}"
                meta = point.get("metadata", {})
                div = meta.get("divisor") or 1
                # `or 0` covers an absent key and an explicit null alike.
                mn = (meta.get("minValue") or 0) / div
                mx = (meta.get("maxValue") or 0) / div
                unit = clean_unit(meta.get("unit"))
                # min == max is this firmware's "no bounds declared"
                # convention (about half of all points) — "0 – 0 %" would be
                # a false range, so none is shown.
                rng = "" if mn == mx else f"{mn:g} – {mx:g}{' ' + unit if unit else ''}"
                if rng and (step := _step_text(point)):
                    rng += f", in steps of {step}"
                dflt = (point_defaults or {}).get(dyn_pid, "")
                items.append((dyn_pid, (eid, title, rng, dflt)))
        if items:
            injection[entry.point_id] = items
    return injection


# A tile card feature per HA domain a setting can be (dashboards/features):
# -/+ buttons for a number, which step by the entity's own step (a plain
# number row is a box, and a phone's box has no arrows); a drop-down for a
# select; a toggle; a press button. A time setting has none and stays a row.
_TILE_FEATURES: dict[str, dict] = {
    "number": {"type": "numeric-input", "style": "buttons"},
    "select": {"type": "select-options"},
    "switch": {"type": "toggle"},
    "button": {"type": "button"},
}


# An empty line below each setting with a tile or callouts, so a menu reads
# as separate settings rather than one evenly spaced block of cards: a
# markdown card without its own card frame (text_only), holding a
# non-breaking space so it keeps a line's height. Inside the setting's own
# vertical-stack, so _group_cards_for_masonry never takes it for a section.
_SETTING_SPACER: dict = {"type": "markdown", "text_only": True, "content": "&nbsp;"}


def _is_tile_entity(entity_id: str) -> bool:
    return entity_id.split(".", 1)[0] in _TILE_FEATURES


def _setting_tile(entity_id: str, name: str, has_default: bool) -> dict:
    """A tile card for a setting: the menu's own label as its name, its
    control as a feature, and — for a setting with a factory default — the
    live default_status attribute ("default", or "✏️ default: 20 °C") next
    to the state, unlike a section label's ✏️ badge, which is only as fresh
    as the last dashboard build. Only then: the bridge publishes that
    attribute for a setting with a meaningful_default alone (the same rule as
    point_defaults), and a tile asking for an attribute its entity never has
    is a dead reference (Spook reports them)."""
    domain = entity_id.split(".", 1)[0]
    card: dict = {"type": "tile", "entity": entity_id}
    if name:
        card["name"] = name
    if has_default and domain != "button":
        card["state_content"] = ["state", "default_status"]
    card["features"] = [_TILE_FEATURES[domain]]
    return card


def _build_menu_view(
    menu: dict,
    registry_watcher: "HAEntityRegistryWatcher",
    known_dynamic: set[int] | None = None,
    point_defaults: dict[int, str] | None = None,
    dynamic_injection: dict[int, list[tuple[str, str, str, str]]] | None = None,
    valid_top_level_menus: set[str] | None = None,
    changed_from_default: set[int] | None = None,
    render_submenus: bool = True,
    controller_values: dict[int, str] | None = None,
    point_steps: dict[int, str] | None = None,
) -> list:
    """Build a list of Lovelace cards for a single top-level menu.

    Parameters
    ----------
    menu :           Top-level menu dict from menu_structure.yaml.
    registry_watcher: HAEntityRegistryWatcher — resolves point_id → entity_id.
    known_dynamic :  Points seen at least once in a bulk fetch on this
                     installation.  A point absent from this set has never
                     appeared — hardware not installed or feature inactive.
                     Dynamic points are skipped from this view's rows
                     entirely regardless of active/absent state (below) —
                     when active they appear via dynamic_injection instead.
    point_defaults : point_id → formatted default string, from
                     _build_point_defaults().  Appended to section-divider
                     labels as "· default: X" where present.
    dynamic_injection : controlling_point_id → list of entity_ids for active
                     dynamic points controlled by that point.  These are
                     injected below the controlling entity row in the card,
                     labelled with a ↳ indent to show the relationship.
    valid_top_level_menus : top-level menu ids actually present in this
                     installation's menu_structure.yaml. Used to turn
                     "menu X.Y.Z" mentions in annotation text into clickable
                     links to that menu's view — see _linkify_menu_refs.
    changed_from_default : point_ids whose current live value differs from
                     their documented factory default, from
                     _build_changed_from_default(). Marked with a ✏️ badge
                     on the section-divider label.
    render_submenus : When False, render only `menu`'s own header (and its
                     own direct settings, if any) — skip recursing into its
                     submenus. Used to build the hub view for a menu tagged
                     `split_submenus: true`, whose immediate submenus are
                     instead each rendered as their own separate call to
                     this function — see _build_menu_dashboard_config.
    controller_values : controlling point_id → its current value, formatted,
                     for controllers with dynamic points to inject. Shown on
                     the row of a controller that has no HA entity — see the
                     injection below.
    """
    known_dynamic = known_dynamic or set()
    point_defaults = point_defaults or {}
    dynamic_injection = dynamic_injection or {}
    valid_top_level_menus = valid_top_level_menus or set()
    changed_from_default = changed_from_default or set()
    controller_values = controller_values or {}
    # The view this call is rendering into — matches the "menu-<id>" path
    # built for it in _build_menu_dashboard_config, dots included, so that a
    # split-out submenu view (e.g. id "7.2") is recognised as its own view
    # distinct from a same-numbered reference into a sibling split view
    # (e.g. "7.3") — see _resolve_view_id.
    current_top_level = str(menu["id"])
    cards = []

    def _linkify(text: str) -> str:
        return _linkify_menu_refs(text, valid_top_level_menus, current_top_level)

    def _alert(alert_type: str, title: str, text: str) -> str:
        """Render an HA native alert box (HA 2022.9+).

        alert_type: "warning", "info", "error", "success"
        Renders as a coloured box with left accent and icon in HA.
        Falls back gracefully to plain text in older HA versions.
        """
        return f'<ha-alert alert-type="{alert_type}" title="{title}">{text.strip()}</ha-alert>'

    def _render_section(m: dict, depth: int) -> None:
        # ── Description + callouts markdown card ────────────────────────────
        # Section heading embedded in the markdown using colour-coded HTML.
        # Top-level menus use larger heading; submenus use smaller heading.
        # Use HTML heading tags so colour and heading size both render correctly.
        # Markdown ## inside <font> is not parsed as a heading by HA's renderer.
        htag = "h2" if depth <= 2 else "h3" if depth == 3 else "h4"
        md_lines: list[str] = [
            f'<{htag}><font color="{_HEADING_COLOR}">Menu {m["id"]} – {m["title"]}</font></{htag}>',
            "",
        ]

        if m.get("description"):
            md_lines.append(_linkify(m["description"].strip()))
            md_lines.append("")

        # Menu-level callouts using ha-alert for native coloured boxes
        if m.get("warning"):
            md_lines.append(_alert("warning", "Warning", _linkify(m["warning"])))
            md_lines.append("")
        if m.get("note"):
            md_lines.append(_alert("info", "Note", _linkify(m["note"])))
            md_lines.append("")
        if m.get("tip"):
            md_lines.append(_alert("success", "Tip", _linkify(m["tip"])))
            md_lines.append("")

        # Items not available via local API
        if m.get("local_api") is False:
            md_lines.append(
                _alert(
                    "info",
                    "Not available via local API",
                    "This feature is configured on the controller display and has no local API register.",
                )
            )
            md_lines.append("")
            cards.append({"type": "markdown", "content": "\n".join(md_lines)})
            return

        def _callouts(s: dict) -> list[tuple[str, str]]:
            """A setting's own note, tip and warning, as (alert type, text),
            in the order they are shown: what it is, what to do, and the risk
            right above the control."""
            return [
                (kind, s[key])
                for key, kind in (("note", "info"), ("tip", "success"), ("warning", "warning"))
                if s.get(key)
            ]

        # A dynamic setting is never a row of its own (it is injected below
        # its controller), so its callouts stay in the section's card.
        for s in m.get("settings", []):
            if s.get("point_id") is not None and s["point_id"] in known_dynamic:
                for kind, text in _callouts(s):
                    md_lines.append(_alert(kind, s.get("label", ""), _linkify(text)))
                    md_lines.append("")

        # Render section heading + description as a markdown card
        cards.append({"type": "markdown", "content": "\n".join(md_lines)})

        # Settings with an HA entity a tile can control are a tile, with an
        # info box above it (range and step as its title, the setting's own
        # note as its text); the others are rows of an entities card under
        # an HA section-divider label (HA 2024.1+), with their callout just
        # above. Info box and setting go into one vertical-stack, so the
        # masonry layout can never put them in different columns, and the
        # rows before a tile close their entities card first, so the menu
        # order is kept.
        entities_rows: list[dict] = []

        def _flush_rows() -> None:
            if entities_rows:
                cards.append({"type": "entities", "entities": list(entities_rows)})  # type: ignore[dict-item]
                entities_rows.clear()

        def _with_info(card: dict, title: str, callouts: list[tuple[str, str]]) -> dict:
            """*card* under its callouts and above an empty line, in one
            vertical-stack. *title* goes on the info box, which is added for
            it alone when the setting has no note; a callout without one
            gets no title."""
            if title and not any(kind == "info" for kind, _ in callouts):
                callouts = [("info", ""), *callouts]
            alerts = [
                _alert(kind, title if kind == "info" else "", _linkify(text))
                for kind, text in callouts
            ]
            info = [{"type": "markdown", "content": "\n".join(alerts)}] if alerts else []
            return {"type": "vertical-stack", "cards": [*info, card, _SETTING_SPACER]}

        def _add_tile(
            eid: str,
            name: str,
            info_title: str,
            has_default: bool,
            callouts: list[tuple[str, str]] | None = None,
        ) -> None:
            _flush_rows()
            tile = _setting_tile(eid, name, has_default)
            cards.append(_with_info(tile, info_title, callouts or []))

        for s in m.get("settings", []):
            point_id = s.get("point_id")
            label = s.get("label", "")
            rng = s.get("range", "")

            # Dynamic points: skip entirely regardless of active state.
            # When active they appear via injection below the controlling point.
            # When inactive they should not appear at all.
            # is not None, not a truthy check — see _collect_menu_points
            # for why point_id: 0 must not be treated the same as no point.
            if point_id is not None and point_id in known_dynamic:
                continue

            entity_id = registry_watcher.entity_id_for(point_id) if point_id is not None else None
            step = (point_steps or {}).get(point_id) if point_id is not None else None
            callouts = _callouts(s)

            if entity_id and _is_tile_entity(entity_id):
                # The tile shows the factory default live (default_status),
                # so neither the default nor a ✏️ badge — only as fresh as
                # the last build — goes into its info box. A switch's
                # "off/on" range says nothing its toggle doesn't.
                if entity_id.startswith(("switch.", "button.")):
                    rng = ""
                info_title = "  ·  ".join(
                    part for part in (rng, f"in steps of {step}" if step else "") if part
                )
                _add_tile(entity_id, label, info_title, point_id in point_defaults, callouts)
            else:
                # Section divider: [🟠 ✏️] label · range · default (where
                # known). The badge flags a value already changed from its
                # documented factory default — useful when auditing an
                # unfamiliar installation to see what's been touched. Only
                # shown when the point also has a resolved, enabled entity: a
                # not-yet-enabled entity has no dashboard control to act on,
                # and its bulk-fetch value is unreliable (the firmware may not
                # be actively reporting it while disabled) — flagging it as
                # "changed" produced a wall of false positives on every
                # not-enabled row. HA's native entities card gives
                # section-divider labels no custom text color without an
                # extra custom-card dependency (e.g. card_mod), so the leading
                # colored-dot emoji is what makes this pop against the
                # surrounding text rather than relying on the pencil alone.
                changed_badge = "🟠 ✏️ " if entity_id and point_id in changed_from_default else ""
                section_label = f"{changed_badge}{label}"
                if rng:
                    section_label += f"  ·  {rng}"
                if step:
                    section_label += f"  ·  in steps of {step}"
                if point_id is not None and point_id in point_defaults:
                    section_label += f"  ·  default: {point_defaults[point_id]}"
                rows: list[dict] = [{"type": "section", "label": section_label}]
                if point_id is not None:
                    if entity_id:
                        rows.append({"entity": entity_id})
                    elif dynamic_injection.get(point_id) and point_id in controller_values:
                        # A controller the user disabled in HA still has its
                        # real setting on the device — the bulk fetch reads
                        # it every poll — so say what it is: it is why the
                        # rows below exist, and it can only be changed at
                        # the controller now.
                        rows.append(
                            {
                                "type": "section",
                                "label": (
                                    "↳ not enabled in HA  ·  current value: "
                                    f"{controller_values[point_id]}"
                                ),
                            }
                        )
                    else:
                        rows.append({"type": "section", "label": "↳ not enabled"})
                if callouts:
                    # Titled by the label, as the row's own divider is
                    # further down the card.
                    _flush_rows()
                    alerts = [
                        _alert(kind, label if i == 0 else "", _linkify(text))
                        for i, (kind, text) in enumerate(callouts)
                    ]
                    stack: dict[str, Any] = {
                        "type": "vertical-stack",
                        "cards": [
                            {"type": "markdown", "content": "\n".join(alerts)},
                            {"type": "entities", "entities": rows},
                            _SETTING_SPACER,
                        ],
                    }
                    cards.append(stack)
                else:
                    entities_rows.extend(rows)

            if point_id is not None:
                # Injected whether or not the controller has an HA entity:
                # its dynamic points are live, enabled entities of their own
                # with current values (the firmware shows them by the
                # controller's value on the device, not by whether it is
                # enabled in HA), and this is the only place on the dashboard
                # they appear. Hiding them made working entities vanish from
                # the dashboard as soon as the user disabled the controller.
                for dyn_entity_id, dyn_title, dyn_rng, dyn_dflt in dynamic_injection.get(
                    point_id, []
                ):
                    if _is_tile_entity(dyn_entity_id):
                        _add_tile(dyn_entity_id, f"↳ {dyn_title}", dyn_rng, bool(dyn_dflt))
                        continue
                    divider = f"↳ {dyn_title}  ·  {dyn_rng}" if dyn_rng else f"↳ {dyn_title}"
                    if dyn_dflt:
                        divider += f"  ·  default: {dyn_dflt}"
                    entities_rows.append({"type": "section", "label": divider})
                    entities_rows.append({"entity": dyn_entity_id})

        _flush_rows()

        # Recurse into submenus — except one flagged split_submenus itself,
        # which has been pulled out into its own separate view (see
        # _build_view_specs/_find_split_descendants) even though this
        # menu's own tree isn't otherwise split. A short "jump to its own
        # view" card stands in for it here instead.
        if render_submenus:
            for sub in m.get("submenus", []):
                if sub.get("split_submenus"):
                    cards.append(_build_jump_out_card(sub))
                else:
                    _render_section(sub, depth + 1)

    _render_section(menu, depth=2)

    # Footer
    cards.append(
        {
            "type": "markdown",
            "content": "---\n*Source: NIBE SMO S40 installer manual — Chapter 9, Control – Menus*",
        }
    )

    return cards


def _build_unplaced_view(
    bulk_data: dict[int, dict],
    menu_yaml_points: set[int],
    registry_watcher: "HAEntityRegistryWatcher",
    point_defaults: dict[int, str],
) -> dict | None:
    """Build a debug-only 'Unplaced settings' view.

    Shows all HOLDING/INPUT register points from the live bulk fetch that are
    not referenced anywhere in menu_structure.yaml. Uses bulk_data (not
    all_points_by_id) so ALL firmware points are shown, including those never
    enabled by the bridge.

    Grouped into:
    - Writable singles: unique writable HOLDING points worth reviewing
    - Writable groups: repetitive CS2-8 / zone / ECS / FLM series
    - Read-only: INPUT register sensors not in YAML

    Only included when debug_mode=True.
    """
    # Patterns that indicate a multi-system series — grouped separately.
    _GROUP_PATTERNS = [
        r"climate system [2-8]",
        r"zone \d+",
        r"ECS\d+",
        r"FLM [2-4]",
        r"EB1[0-9][2-9]",
        r"ERS [5-8]",
        r"RMU",
        r"smart energy source",
        r"tariff",
        r"return time fan",
        r"filter replacement",
        r"desired room temperature for zone",
    ]

    unplaced_writable = []
    unplaced_grouped = []
    unplaced_readonly = []

    for point_id, point_data in sorted(bulk_data.items()):
        if point_id in menu_yaml_points:
            continue
        meta = point_data.get("metadata", {})
        reg = meta.get("modbusRegisterType", "")
        if reg not in ("MODBUS_HOLDING_REGISTER", "MODBUS_INPUT_REGISTER"):
            continue
        # `or 0` covers an absent key and an explicit null alike.
        mn = meta.get("minValue") or 0
        mx = meta.get("maxValue") or 0
        # min == max is this firmware's "no bounds declared" convention, not
        # a dead register. A read-only point like that (status/enum fields)
        # has nothing to adjust and stays out of this audit; a writable one
        # is exactly what it exists to surface, and used to be skipped too.
        writable_holding = is_writable_point(meta, point_id) and reg == "MODBUS_HOLDING_REGISTER"
        if mn == mx and not writable_holding:
            continue
        title = point_data.get("display_title") or point_data.get("title")
        title = clean_string(title) or f"Point {point_id}"
        unit = clean_unit(meta.get("unit"))
        div = meta.get("divisor") or 1
        if mn == mx:
            rng = f"no declared range{' (' + unit + ')' if unit else ''}"
        else:
            rng = f"{mn / div:g} – {mx / div:g}{' ' + unit if unit else ''}"
        entry = (point_id, title, rng)

        if writable_holding:
            # Check if it's part of a repetitive series
            is_grouped = any(re.search(pat, title, re.IGNORECASE) for pat in _GROUP_PATTERNS)
            if is_grouped:
                unplaced_grouped.append(entry)
            else:
                unplaced_writable.append(entry)
        else:
            unplaced_readonly.append(entry)

    if not unplaced_writable and not unplaced_grouped and not unplaced_readonly:
        return None

    cards = []

    cards.append(
        {
            "type": "markdown",
            "content": (
                f"<h2><font color='{_HEADING_COLOR}'>Unplaced settings (debug)</font></h2>\n\n"
                "Firmware points present in the bulk fetch but not yet documented "
                "in `menu_structure.yaml`. This tab is only visible in debug mode.\n\n"
                f"**{len(unplaced_writable)} writable (review)** · "
                f"**{len(unplaced_grouped)} writable (series/grouped)** · "
                f"**{len(unplaced_readonly)} read-only**"
            ),
        }
    )

    def _section_rows(entries: list[tuple], label: str) -> list:
        rows = [{"type": "section", "label": label}]
        for point_id, title, rng in entries:
            default_str = point_defaults.get(point_id)
            divider = f"{title}  ·  {rng}"
            if default_str:
                divider += f"  ·  default: {default_str}"
            rows.append({"type": "section", "label": divider})
            entity_id = registry_watcher.entity_id_for(point_id)
            if entity_id:
                rows.append({"entity": entity_id})
            else:
                rows.append({"type": "section", "label": f"↳ not enabled (point {point_id})"})
        return rows

    if unplaced_writable:
        rows = _section_rows(
            unplaced_writable, f"Writable — review for YAML ({len(unplaced_writable)} points)"
        )
        cards.append({"type": "entities", "entities": rows})  # type: ignore[dict-item]

    if unplaced_grouped:
        rows = _section_rows(
            unplaced_grouped, f"Writable — multi-system series ({len(unplaced_grouped)} points)"
        )
        cards.append({"type": "entities", "entities": rows})  # type: ignore[dict-item]

    if unplaced_readonly:
        rows = _section_rows(unplaced_readonly, f"Read-only ({len(unplaced_readonly)} points)")
        cards.append({"type": "entities", "entities": rows})  # type: ignore[dict-item]

    return {
        "title": "⚙ Unplaced (debug)",
        "path": "menu-unplaced-debug",
        "cards": [{"type": "vertical-stack", "cards": cards}],
    }


def _build_menu_dashboard_config(
    menu_structure: list,
    registry_watcher: "HAEntityRegistryWatcher",
    known_dynamic: set[int] | None = None,
    point_defaults: dict[int, str] | None = None,
    dynamic_injection: dict[int, list[tuple[str, str, str, str]]] | None = None,
    debug_mode: bool = False,
    bulk_data: dict[int, dict] | None = None,
    menu_yaml_points: set[int] | None = None,
    controller_family: str | None = None,
    point_steps: dict[int, str] | None = None,
) -> dict | None:
    """Build the full Lovelace dashboard config for the menu views.

    Each top-level menu becomes a separate view (tab) containing a
    vertical-stack card with interleaved markdown and entities cards.

    controller_family : "air_water" or "water_water" (see
                     family_from_model_name), or None to skip filtering
                     entirely (shows every menu regardless of family — used
                     when the connected model couldn't be determined).
                     Menus/submenus tagged with a `family` key that doesn't
                     match are dropped from the dashboard before rendering —
                     see _filter_menu_structure_by_family. This only affects
                     what appears in this dashboard; it does not change
                     which points/entities EntityManager enables.

    A menu with `accessory_flags` whose flags all read 0 is reduced to its
    switches, and a setting with `accessory_flags` that all read 0 is left
    out (see nibe_accessory_menus); this too only changes what the dashboard
    shows.

    debug_mode : shows every menu, whatever the system: neither filter above
                     is applied. Points a menu lists that are not enabled
                     show as "not enabled".
    """
    menu_structure = _shown_menu_structure(menu_structure, controller_family, bulk_data, debug_mode)

    views = []
    included_menus = []
    view_specs = _build_view_specs(menu_structure)
    valid_top_level_menus = {str(spec["menu"]["id"]) for spec in view_specs}
    changed_from_default = _build_changed_from_default(bulk_data or {}, point_defaults or {})
    controller_values = _build_controller_values(bulk_data or {}, dynamic_injection or {})

    for spec in view_specs:
        menu = spec["menu"]
        children = spec["children"]
        cards = _build_menu_view(
            menu,
            registry_watcher,
            known_dynamic or set(),
            point_defaults or {},
            dynamic_injection or {},
            valid_top_level_menus,
            changed_from_default,
            render_submenus=children is None,
            controller_values=controller_values,
            point_steps=point_steps,
        )
        if children is not None:
            # Header markdown card is always cards[0] — see _render_section.
            cards.insert(1, _build_hub_children_card(children))
        if not cards:
            continue

        included_menus.append(menu)

        # No icon — HA shows either icon OR title in the tab bar, not both
        # (without the user enabling a per-dashboard UI toggle). Title is
        # more useful on mobile so we omit the icon entirely.
        view: dict[str, Any] = {
            "title": f"{menu['id']} {menu['title']}",
            "path": f"menu-{str(menu['id']).replace('.', '-')}",
            "cards": _group_cards_for_masonry(cards),
        }
        if spec["subview"]:
            # Requires HA 2024.8+ (Lovelace "subview" support). A subview
            # is left out of the dashboard's top tab strip and instead
            # shows a native back-arrow in its header, using browser-back
            # navigation — reached only via the hub's own links card
            # (_build_hub_children_card) rather than doubling up as its own
            # tab too.
            view["subview"] = True
        views.append(view)

    if not views:
        return None

    views.insert(0, _build_overview_view(included_menus))

    # Debug-only: append unplaced settings view
    if debug_mode and bulk_data and menu_yaml_points is not None:
        unplaced_view = _build_unplaced_view(
            bulk_data,
            menu_yaml_points,
            registry_watcher,
            point_defaults or {},
        )
        if unplaced_view:
            views.append(unplaced_view)

    return {"views": views}


def _shown_menu_structure(
    menu_structure: list,
    controller_family: str | None,
    bulk_data: dict[int, dict] | None,
    debug_mode: bool,
) -> list:
    """The menus the dashboard shows: the structure without the menus of
    the other hardware family and without the accessories that are not
    installed. debug_mode shows everything. Shared by the dashboard and by
    _build_point_menu_links, so a link never leads to a menu that is not
    there."""
    if debug_mode:
        return menu_structure
    if controller_family is not None:
        menu_structure = _filter_menu_structure_by_family(menu_structure, controller_family)
    return filter_menu_structure_by_accessories(menu_structure, bulk_data)


def _build_point_menu_links(menus: list, view_paths: set[str]) -> dict[int, list[dict]]:
    """For each point, the menus it is listed in, each with the dashboard
    view that shows it: {point_id: [{"menu", "title", "path"}]}.

    A menu inside an unsplit menu has no view of its own; its link goes to
    the longest dotted prefix of its id that does (see _resolve_view_id),
    like the cross-references between menus do. A menu none of whose
    prefixes is a built view (view_paths) gets no link.
    """
    known = {path.removeprefix("menu-").replace("-", ".") for path in view_paths}
    links: dict[int, list[dict]] = {}

    def _walk(items: list) -> None:
        for menu in items:
            menu_id = str(menu["id"])
            view_id = _resolve_view_id(menu_id, known)
            for setting in menu.get("settings", []):
                point_id = setting.get("point_id")
                if point_id is None or view_id is None:
                    continue
                entry = links.setdefault(point_id, [])
                if all(e["menu"] != menu_id for e in entry):
                    entry.append(
                        {
                            "menu": menu_id,
                            "title": menu["title"],
                            "path": f"menu-{view_id.replace('.', '-')}",
                        }
                    )
            _walk(menu.get("submenus", []))

    _walk(menus)
    return links


def _filter_menu_structure_by_family(menus: list, controller_family: str) -> list:
    """Recursively drop any menu/submenu whose `family` tag doesn't match
    controller_family, keeping everything else (including menus with no
    `family` key at all, which apply to every installation).

    Returns a new list — the input menu_structure is never mutated, since
    callers may reuse the same in-memory structure across dashboard
    rebuilds and for other purposes (e.g. _collect_menu_points).
    """
    filtered = []
    for m in menus:
        menu_family = m.get("family")
        if menu_family is not None and menu_family != controller_family:
            continue
        m = dict(m)
        if "submenus" in m:
            m["submenus"] = _filter_menu_structure_by_family(m["submenus"], controller_family)
        filtered.append(m)
    return filtered


def _collect_menu_points(menus: list) -> set[int]:
    """Walk the full menu hierarchy and collect every point_id referenced
    in any setting, at any nesting depth. Module-level (not a nested
    closure) so this pure recursive logic can be unit tested directly
    against hand-built menu structures, independent of the real
    menu_structure.yaml or any WebSocket/registry dependency."""
    pids: set[int] = set()
    for m in menus:
        for s in m.get("settings", []):
            pid = s.get("point_id")
            # is not None, not a truthy check: the schema's documented
            # label-only-row sentinel is point_id: null, not point_id: 0 —
            # a real (if currently unseen) firmware variableId of 0 must
            # not be silently dropped and treated the same as "no point".
            if pid is not None:
                pids.add(pid)
        pids.update(_collect_menu_points(m.get("submenus", [])))
    return pids


def _build_point_to_menu(menus: list, result: dict | None = None) -> dict:
    """Build the reverse lookup point_id -> (menu_id, menu_title) by
    walking the full menu hierarchy. Module-level for the same testability
    reason as _collect_menu_points above."""
    if result is None:
        result = {}
    for m in menus:
        mid = m.get("id", "")
        title = m.get("title", "")
        for s in m.get("settings", []):
            pid = s.get("point_id")
            # is not None, not a truthy check — see _collect_menu_points.
            if pid is not None:
                result[pid] = (mid, title)
        _build_point_to_menu(m.get("submenus", []), result)
    return result


def _should_attempt_dashboard_create(dashboards_response: dict, slug: str) -> bool:
    """Decide whether to call lovelace/dashboards/create, given the response
    to a prior lovelace/dashboards list call.

    Returns True only when the list call genuinely succeeded AND no
    dashboard with the given url_path was found. A failed or empty-but-
    unsuccessful list response (e.g. _ws_call returning {} after a dead
    WebSocket) must NOT be treated as "no dashboards exist" — doing so
    causes a doomed create attempt on every retry, which Home Assistant
    logs as a recurring "URL already in use" error even though the
    dashboard genuinely already exists from a prior run.

    Module-level and side-effect-free so this specific decision can be
    unit tested directly, independent of the rest of _setup_menu_dashboard.
    """
    if not dashboards_response.get("success"):
        return False
    existing = next(
        (d for d in dashboards_response.get("result", []) if d.get("url_path") == slug),
        None,
    )
    return existing is None


def _wait_for_registry_stable(
    registry_watcher: "HAEntityRegistryWatcher",
    available_menu_points: set,
    active_dynamic: set,
) -> None:
    """Poll until the HA entity registry resolves entity IDs for both:

    1. All available menu points (needed on every startup — without this
       the _unique_id_map is empty and all entities show as "not enabled")
    2. All active dynamic points (needed for injection after a controlling
       point is flipped — these arrive via registry create events)

    Polls until BOTH sets are stable, up to a 60s limit. Dynamic points get
    a shorter inner timeout (8s once menu points are stable) so a single
    disconnected accessory doesn't block indefinitely.
    """
    _step = 0.5
    _limit = 60.0
    _waited = 0.0
    _prev_count = -1
    _stable_for = 0.0
    _stable_need = 3.0
    # On a fresh start HA creates entities in batches, causing the count to
    # pause between waves — the stability check fires during a gap and exits
    # prematurely with only a fraction of entities resolved.  Require at least
    # 70% of expected menu points before accepting a stable count as "done".
    # This threshold tolerates genuinely absent conditional points (e.g. 3671,
    # 5033 absent when a room sensor is installed) and a modest HA indexing lag
    # without waiting the full 60s limit. 80% was too high in practice — on a
    # typical 280-point menu install only ~205 (~73%) resolve within the wait
    # window on a fresh mode-change restart.
    _completeness_threshold = 0.70

    while _waited < _limit:
        time.sleep(_step)
        _waited += _step

        menu_resolved = sum(1 for p in available_menu_points if registry_watcher.entity_id_for(p))
        dyn_resolved = sum(1 for p in active_dynamic if registry_watcher.entity_id_for(p))
        current_count = menu_resolved + dyn_resolved

        if current_count == _prev_count:
            _stable_for += _step
            # Don't accept stability if we're well below the expected count —
            # on a fresh start HA creates entities in waves and the count may
            # pause between waves, producing a false stable window.
            menu_complete = menu_resolved >= len(available_menu_points) * _completeness_threshold
            if _stable_for >= _stable_need and menu_resolved > 0 and menu_complete:
                # All dynamic points resolved — ideal exit
                if dyn_resolved == len(active_dynamic):
                    # pragma: no mutate start
                    log_startup.debug(
                        "Registry stable: %d/%d menu + %d/%d dynamic after %.1fs",
                        menu_resolved,
                        len(available_menu_points),
                        dyn_resolved,
                        len(active_dynamic),
                        _waited,
                    )
                    # pragma: no mutate end
                    return
                # Menu stable but dynamic still missing — wait a bit more
                # but don't hold up the retry mechanism indefinitely
                if _stable_for >= 8.0:
                    # pragma: no mutate start
                    log_startup.debug(
                        "Registry stable at %d/%d menu, %d/%d dynamic after %.1fs — proceeding",
                        menu_resolved,
                        len(available_menu_points),
                        dyn_resolved,
                        len(active_dynamic),
                        _waited,
                    )
                    # pragma: no mutate end
                    return
        else:
            _stable_for = 0.0
            _prev_count = current_count
    # pragma: no mutate start
    log_startup.warning(
        "Registry wait timed out — %d/%d menu + %d/%d dynamic resolved",
        sum(1 for p in available_menu_points if registry_watcher.entity_id_for(p)),
        len(available_menu_points),
        sum(1 for p in active_dynamic if registry_watcher.entity_id_for(p)),
        len(active_dynamic),
    )
    # pragma: no mutate end


def _setup_menu_dashboard(
    open_ws_fn: Callable, registry_watcher: "HAEntityRegistryWatcher", debug_mode: bool = False
) -> bool:
    """Build and save the Nibe Menus Lovelace dashboard config.

    One build at a time: a change can schedule a second build while the
    first is still waiting for the registry (a registry refresh, or a
    switch turned off right after it was turned on). Run side by side,
    the older build could save after the newer one; queued, each reads
    the latest state. See _setup_menu_dashboard_build for the build.
    """
    with _menu_dashboard_lock:
        return _setup_menu_dashboard_build(open_ws_fn, registry_watcher, debug_mode)


def _setup_menu_dashboard_build(
    open_ws_fn: Callable, registry_watcher: "HAEntityRegistryWatcher", debug_mode: bool
) -> bool:
    """Build the Nibe Menus Lovelace dashboard config and save it.

    Always rebuilds the full config — ensures state values are always
    current after any startup or restart. It is saved unless it is the
    same as the config this process last saved (see
    _setup_menu_dashboard_lovelace). Only skips the dashboard creation
    call if the dashboard already exists in HA (creation is a one-time
    WebSocket operation).

    Takes open_ws_fn (callable → (ws, next_id) | None) rather than a
    pre-opened ws, because the registry wait below can take up to 60s.
    A WebSocket opened before the wait would be closed by the Supervisor
    as idle before the Lovelace calls that follow it. Opening it after
    the wait (immediately before the Lovelace API calls) keeps the
    connection fresh.

    Returns True if a retry is needed (active dynamic points not yet in
    the HA entity registry), False otherwise.
    """

    # Menu points are enabled by EntityManager.apply_mode() before this
    # function ever runs (menus mode only) — this function is purely a
    # dashboard builder. It still needs the menu point set below to know
    # which entities to wait on and reference while building the config.
    entity_manager = registry_watcher._em

    # Load menu structure first so we know which points to enable
    menu_path = os.path.join(os.path.dirname(__file__), "menu_structure.yaml")
    if not os.path.exists(menu_path):
        # pragma: no mutate start
        log_startup.debug("menu_structure.yaml not found — skipping menu dashboard")
        # pragma: no mutate end
        return False

    try:
        menu_structure = _load_menu_structure_yaml(menu_path)
    except (OSError, ValueError, yaml.YAMLError, AttributeError) as e:
        # OSError: file missing/unreadable. ValueError: e.g. an embedded
        # null byte in the path, which open() rejects before it can even
        # raise OSError. yaml.YAMLError: malformed YAML. AttributeError:
        # top-level YAML document isn't a mapping.
        log_startup.warning("Could not load menu_structure.yaml: %s", e)  # pragma: no mutate
        return False

    if not menu_structure:
        log_startup.debug("menu_structure.yaml has no menus — skipping")  # pragma: no mutate
        return False

    all_menu_points = _collect_menu_points(menu_structure)

    # Build reverse lookup: point_id → (menu_id, menu_title)
    # Walk the full hierarchy so nested menus are covered.
    entity_manager.point_to_menu_map = _build_point_to_menu(menu_structure)
    # Points actually present in the bulk data. In menus mode these were
    # already enabled by EntityManager.apply_mode() before this function
    # runs (see generate_nibe_mqtt.py's startup sequence) — this function
    # only builds the dashboard, it no longer enables anything itself.
    #
    # Checked against mqtt_enabled_points, not all_points_by_id: only an
    # enabled point has an HA entity whose entity_id can ever resolve, and
    # all_points_by_id also holds points that are indexed but not enabled
    # (e.g. a menu point the user disabled from the card). It used to hold
    # firmware-removed points too, which the absence-grace disable
    # (EntityManager._update_entity_state) disabled but never deindexed —
    # checking it here made the registry-stability wait below permanently
    # expect such points to resolve, plateauing a few points short of 100%
    # forever instead of reaching a genuinely complete count.
    available_menu_points = {
        pid for pid in all_menu_points if pid in entity_manager.mqtt_enabled_points
    }

    # Wait for the registry watcher to resolve entity IDs for both available
    # menu points and active dynamic points before building the dashboard.
    active_dynamic = entity_manager.active_dynamic_points
    _wait_for_registry_stable(registry_watcher, available_menu_points, active_dynamic)

    # The wait above accepts a stable count at 70% completeness, so it can
    # exit with a just-enabled point still unresolved. HA's registry create
    # event never carries unique_id, so that point's entity_id only arrives
    # via the watcher's debounced refresh — 5s after the event plus a
    # WebSocket round-trip — while this regen reads entity_ids ~5.5s after
    # the enable (2s regen debounce + ~3.5s stability wait). Usually the
    # regen won, saving the row as "not enabled", and the retry below only
    # ever re-checks dynamic points. HA has long since created the entity by
    # now, so one synchronous refresh resolves it deterministically rather
    # than leaving it to whichever debounce fires first.
    if any(
        registry_watcher.entity_id_for(p) is None
        for p in available_menu_points | set(active_dynamic)
    ):
        registry_watcher.refresh_registry()

    # Build dashboard config
    # all_points_by_id is mutated under _em_lock by _index_point/_deindex_point
    # (e.g. from _publish_dynamic_changes when new dynamic points appear), so
    # taking the lock here does serialize against that writer. But per the
    # _em_lock caveat in EntityManager.__init__, _fetch_bulk_data also mutates
    # all_points_by_id and bulk_data directly from the poll thread WITHOUT
    # acquiring this lock — so the lock is real but partial protection: it
    # closes the race against _index_point-based writers, not against
    # _fetch_bulk_data. The pair of snapshots can still be mutually
    # inconsistent if a poll cycle's unlocked mutation lands between the two
    # dict() copies below; that residual, bounded staleness is accepted for a
    # dashboard rebuild rather than a correctness guarantee.
    with entity_manager._em_lock:
        all_points_snapshot = dict(entity_manager.all_points_by_id)
        bulk_data_snapshot = dict(entity_manager.bulk_data)

    known_dynamic = entity_manager.dynamic_point_map.all_known_dynamic_point_ids()
    point_defaults = _build_point_defaults(all_points_snapshot)
    dynamic_injection = _build_dynamic_injection(
        entity_manager.dynamic_point_map,
        entity_manager.active_dynamic_points,
        registry_watcher,
        all_points_snapshot,
        point_defaults,
    )
    # The type codes in the bulk data name the system, which settles the
    # family when the API reported no model name (see nibe_system_detection).
    controller_family = current_system_detection(
        entity_manager.device_info.get("model"), bulk_data_snapshot
    ).family
    entity_manager.menu_dashboard_family = (controller_family,)
    entity_manager.menu_dashboard_structure = menu_structure
    entity_manager.menu_dashboard_accessories = accessory_menus_not_installed(
        menu_structure, bulk_data_snapshot
    )
    dashboard_config = _build_menu_dashboard_config(
        menu_structure,
        registry_watcher,
        known_dynamic,
        point_defaults,
        dynamic_injection,
        debug_mode=debug_mode,
        bulk_data=bulk_data_snapshot,
        menu_yaml_points=all_menu_points,
        controller_family=controller_family,
        point_steps=_build_point_steps(all_points_snapshot),
    )
    if not dashboard_config or not dashboard_config.get("views"):
        # pragma: no mutate start
        log_startup.warning("Menu dashboard: no views generated — check menu_structure.yaml")
        # pragma: no mutate end
        return False

    # Tell the Entity Manager card where each point is shown, so its Menu
    # button can jump there. The dashboard is saved either way: a failure
    # here costs the card its Menu buttons until the next build, not the
    # dashboard.
    try:
        entity_manager._pub.publish_menu_links(
            _MENU_DASHBOARD_SLUG,
            _build_point_menu_links(
                _shown_menu_structure(
                    menu_structure, controller_family, bulk_data_snapshot, debug_mode
                ),
                {view["path"] for view in dashboard_config["views"] if view.get("path")},
            ),
        )
    except Exception as e:  # noqa: BLE001 — best-effort; logged, the dashboard must still be saved
        # pragma: no mutate start
        log_startup.warning("Could not publish the menu links for the card: %s", e)
        # pragma: no mutate end

    # Open a fresh WebSocket NOW — after the registry wait — so the connection
    # is live when the Lovelace API calls below use it. Opening it before the
    # wait caused the Supervisor to close it as idle during the wait period,
    # resulting in every subsequent _ws_call returning {} ("returned no result").
    ws_result = open_ws_fn()
    if ws_result is None:
        # pragma: no mutate start
        log_startup.warning("Menu dashboard: could not open WebSocket for Lovelace API calls")
        # pragma: no mutate end
        return True  # signal retry
    ws, next_id = ws_result

    try:
        return _setup_menu_dashboard_lovelace(
            ws,
            next_id,
            dashboard_config,
            entity_manager,
            registry_watcher,
            available_menu_points,
            active_dynamic,
        )
    finally:
        try:  # noqa: SIM105 — deliberately broad, documented on the except line below
            ws.close()
        except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
            pass


def _setup_menu_dashboard_lovelace(
    ws: Any,
    next_id: Callable[[], int],
    dashboard_config: dict,
    entity_manager: "EntityManager",
    registry_watcher: "HAEntityRegistryWatcher",
    available_menu_points: set,
    active_dynamic: set,
) -> bool:
    """Perform the Lovelace API calls for the menu dashboard.

    Separated from _setup_menu_dashboard so it can run on a freshly-opened
    WebSocket (after the registry wait) rather than one opened before the
    wait that may have been closed by the Supervisor as idle.

    Returns True if a retry is needed, False if the dashboard was saved
    successfully (or failed fatally and should not be retried).

    A config identical to the one this process last saved isn't saved
    again when the dashboard already exists. Each save fires
    lovelace_updated, which reloads the dashboard in every open browser,
    and one change used to save the same config twice: the build it
    scheduled, then the one the registry watcher schedules when its
    refresh maps the new entities. The first save after a start always
    happens, and so does any save that creates the dashboard.
    """
    global _last_saved_menu_fingerprint
    existed = False
    dashboards = _ws_call(ws, next_id(), {"type": "lovelace/dashboards/list"})
    if _should_attempt_dashboard_create(dashboards, _MENU_DASHBOARD_SLUG):
        resp = _ws_call(
            ws,
            next_id(),
            {
                "type": "lovelace/dashboards/create",
                "url_path": _MENU_DASHBOARD_SLUG,
                "mode": "storage",
                "title": _MENU_DASHBOARD_TITLE,
                "icon": "mdi:book-open-outline",
                "show_in_sidebar": True,
            },
        )
        if not resp.get("success"):
            error_msg = str(resp.get("error", {}))
            if "url_already_exists" not in error_msg and "already in use" not in error_msg:
                # pragma: no mutate start
                log_startup.warning("Could not create Nibe Menus dashboard: %s", resp)
                # pragma: no mutate end
                return False
            # pragma: no mutate start
            log_startup.debug("Nibe Menus dashboard already exists — proceeding to update config")
            # pragma: no mutate end
    elif not dashboards.get("success"):
        # pragma: no mutate start
        log_startup.warning("lovelace/dashboards/list call returned no result — will retry.")
        # pragma: no mutate end
        return True
    else:
        existed = True
        # pragma: no mutate start
        log_startup.debug("Nibe Menus dashboard already exists — skipping create")
        # pragma: no mutate end

    fingerprint = hashlib.sha256(
        json.dumps(dashboard_config, sort_keys=True).encode("utf-8")
    ).hexdigest()
    if existed and fingerprint == _last_saved_menu_fingerprint:
        log_startup.debug("Nibe Menus dashboard unchanged — not saved again")  # pragma: no mutate
        return _menu_dashboard_needs_retry(entity_manager, registry_watcher, available_menu_points)

    # Save the dashboard config (views + cards)
    resp = _ws_call(
        ws,
        next_id(),
        {
            "type": "lovelace/config/save",
            "url_path": _MENU_DASHBOARD_SLUG,
            "config": dashboard_config,
        },
    )

    log_startup.debug("lovelace/config/save response: %s", resp)  # pragma: no mutate
    if resp.get("success"):
        _last_saved_menu_fingerprint = fingerprint
        view_count = len(dashboard_config["views"])
        # pragma: no mutate start
        log_startup.info(
            "Nibe Menus dashboard provisioned with %d menu view(s). "
            "Find it in your HA sidebar under '%s'.",
            view_count,
            _MENU_DASHBOARD_TITLE,
        )
        # pragma: no mutate end
        # Fire lovelace_updated event so connected browsers reload.
        _ws_call(
            ws,
            next_id(),
            {
                "type": "fire_event",
                "event_type": "lovelace_updated",
                "event_data": {"url_path": _MENU_DASHBOARD_SLUG},
            },
        )

        return _menu_dashboard_needs_retry(entity_manager, registry_watcher, available_menu_points)
    else:
        log_startup.warning("Menu dashboard config save failed: %s", resp)  # pragma: no mutate
        return False


def _menu_dashboard_needs_retry(
    entity_manager: "EntityManager",
    registry_watcher: "HAEntityRegistryWatcher",
    available_menu_points: set,
) -> bool:
    """Whether the dashboard just saved (or found unchanged) needs another
    build: active dynamic points still missing from the registry while menu
    entities did resolve (so the registry is up)."""
    menu_resolved = any(registry_watcher.entity_id_for(p) for p in available_menu_points)
    missing_dynamic = [
        p for p in entity_manager.active_dynamic_points if not registry_watcher.entity_id_for(p)
    ]
    if missing_dynamic and menu_resolved:
        # pragma: no mutate start
        log_startup.debug(
            "Dashboard saved but %d dynamic point(s) not yet in registry — retry needed: %s",
            len(missing_dynamic),
            missing_dynamic,
        )
        # pragma: no mutate end
        return True  # needs retry
    return False  # all good


def _open_ha_websocket() -> tuple[Any, Callable[[], int]] | None:
    """Open and authenticate a WebSocket connection to the HA Supervisor.

    Returns (ws, next_id_callable) on success, or None if the connection
    cannot be established (no token, import error, auth failure).
    """
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        return None

    try:
        import websocket

        ws = websocket.create_connection("ws://supervisor/core/websocket", timeout=10)
    except ImportError:
        # pragma: no mutate start
        log_startup.warning("websocket-client not installed — WebSocket unavailable")
        # pragma: no mutate end
        return None
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.warning("Could not connect to HA WebSocket: %s", e)  # pragma: no mutate
        return None

    _mid: int = 0

    def _next_id() -> int:
        nonlocal _mid
        _mid += 1
        return _mid

    try:
        greeting = json.loads(ws.recv())
        if greeting.get("type") != "auth_required":
            # pragma: no mutate start
            log_startup.warning("Unexpected HA WebSocket greeting: %s", greeting.get("type"))
            # pragma: no mutate end
            ws.close()
            return None
        ws.send(json.dumps({"type": "auth", "access_token": supervisor_token}))
        auth_result = json.loads(ws.recv())
        if auth_result.get("type") != "auth_ok":
            log_startup.warning("HA WebSocket auth failed")  # pragma: no mutate
            ws.close()
            return None
        return ws, _next_id
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.warning("HA WebSocket auth error: %s", e)  # pragma: no mutate
        try:  # noqa: SIM105 — deliberately broad, documented on the except line below
            ws.close()
        except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
            pass
        return None


def _setup_lovelace(
    version: str,
    device_name: str,
    registry_watcher: "HAEntityRegistryWatcher | None" = None,
    debug_mode: bool = False,
    mode: str = "menus",
    on_card_version: Callable[[str], None] | None = None,
) -> None:
    """Register the card JS resource and provision the Nibe Bridge dashboard.

    Opens a single WebSocket connection to the HA supervisor for steps 1–2.
      1. Resource registration / update (versioned URL with content hash).
      2. Main dashboard provisioning.
      3. Menu dashboard build and save — menus mode only, via
         _regen_menu_dashboard (its own independent WebSocket connection,
         since it must be able to retry after this function returns — a
         bare single-attempt call here has no way to retry if the entity
         registry hasn't caught up yet, e.g. right after a mode change
         enabled a large batch of points). In any other mode no menu
         points are enabled and there is nothing for it to render; the
         caller (generate_nibe_mqtt.py) is responsible for tearing down a
         menu dashboard left over from a previous menus-mode run via
         remove_menu_dashboard().

    Steps 1–2 (card resource + Bridge dashboard) run in every mode — they
    are the management surface and remain the only way to enable entities
    in "none" mode.

    Once Lovelace serves the current card URL, on_card_version (if given)
    is called with its cache key, the URL's ?v= — the caller publishes it
    so an open card can tell it is a stale copy (BrowserTopic.CARD_VERSION).

    Safe to call on every startup — all operations are idempotent.
    No-op when running outside the HA add-on environment (no SUPERVISOR_TOKEN).

    Default mode="menus" preserves prior behaviour for any caller (tests
    included) that doesn't pass mode explicitly.
    """
    _FLAG_FILE = _LOVELACE_FLAG

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        # pragma: no mutate start
        log_startup.debug(
            "No SUPERVISOR_TOKEN — skipping Lovelace setup (running outside HA add-on environment)"
        )
        # pragma: no mutate end
        return

    # ── Build versioned resource URL ──────────────────────────────────────────
    try:
        with open(_CARD_SRC, "rb") as f:
            cache_key = _card_cache_key(f.read())
    except OSError:
        cache_key = version
    versioned_url = f"/local/nibe-entity-manager-card.js?v={cache_key}"

    # ── Open WebSocket and authenticate ─────────────────────────────────────────
    result = _open_ha_websocket()
    if result is None:
        # pragma: no mutate start
        log_startup.debug(
            "Could not open HA WebSocket — Lovelace setup skipped "
            "(no SUPERVISOR_TOKEN or connection failed)"
        )
        # pragma: no mutate end
        return
    ws, _next_id = result

    try:
        # ── Step 1: Resource registration ─────────────────────────────────────
        if _setup_lovelace_resource(ws, _next_id, versioned_url) and on_card_version:
            on_card_version(cache_key)

        # ── Step 2: Dashboard provisioning ────────────────────────────────────
        _setup_lovelace_dashboard(ws, _next_id, device_name, _FLAG_FILE)

        # ── Step 3: Menu dashboard provisioning — menus mode only ────────────────
        # Uses _regen_menu_dashboard (not a bare _setup_menu_dashboard call) so
        # the initial startup build gets the same retry/backoff coverage as a
        # later regen. A large batch of newly enabled points (e.g. a mode
        # change into "menus") is exactly the case where the registry needs
        # more than one 60s wait window to catch up — a bare single-attempt
        # call here previously had no way to retry, so the dashboard would
        # simply never appear if that first attempt didn't finish in time.
        # This opens its own WebSocket connection (independent of ws/_next_id
        # above) since it must be able to retry after this function returns.
        if registry_watcher is not None and mode == "menus":
            _regen_menu_dashboard(registry_watcher, debug_mode, attempt=1)

    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.warning("Lovelace setup failed: %s", e)  # pragma: no mutate
    finally:
        try:  # noqa: SIM105 — deliberately broad, documented on the except line below
            ws.close()
        except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
            pass


def _setup_lovelace_resource(ws: Any, next_id: Callable[[], int], versioned_url: str) -> bool:
    """Register or update the card JS file as a Lovelace module resource.

    Called from _setup_lovelace with an already-authenticated WebSocket.
    Returns whether Lovelace now serves versioned_url.
    """
    resp = _ws_call(ws, next_id(), {"type": "lovelace/resources/list"})
    if not resp.get("success"):
        # Without the list there is no telling whether the card is already
        # registered; creating one anyway would add a duplicate (which is
        # what breaks Safari). The next start tries again.
        # pragma: no mutate start
        log_startup.warning("Lovelace resource list failed — not registering the card: %s", resp)
        # pragma: no mutate end
        return False
    resources = resp.get("result", [])

    # Find all existing registrations for this card (duplicates cause
    # "already defined" errors in Safari when two versions are loaded).
    matching = [r for r in resources if "nibe-entity-manager-card.js" in r.get("url", "")]

    # Delete any duplicates beyond the first
    for dup in matching[1:]:
        _ws_call(
            ws,
            next_id(),
            {
                "type": "lovelace/resources/delete",
                "resource_id": dup.get("id"),
            },
        )
        # pragma: no mutate start
        log_startup.info("Removed duplicate Lovelace resource: %s", dup.get("url"))
        # pragma: no mutate end

    existing = matching[0] if matching else None

    if existing is not None:
        if existing.get("url") == versioned_url:
            # pragma: no mutate start
            log_startup.debug(
                "Lovelace resource already current (%s) — no update needed", versioned_url
            )
            # pragma: no mutate end
            return True
        resp = _ws_call(
            ws,
            next_id(),
            {
                "type": "lovelace/resources/update",
                "resource_id": existing.get("id"),
                "res_type": "module",
                "url": versioned_url,
            },
        )
        action = "Updated"
    else:
        resp = _ws_call(
            ws,
            next_id(),
            {
                "type": "lovelace/resources/create",
                "res_type": "module",
                "url": versioned_url,
            },
        )
        action = "Registered"

    if resp.get("success"):
        log_startup.info("%s Lovelace resource: %s", action, versioned_url)  # pragma: no mutate
        return True
    # pragma: no mutate start
    log_startup.warning("Lovelace resource %s failed: %s", action.lower(), resp)
    # pragma: no mutate end
    return False


def _setup_lovelace_dashboard(
    ws: Any, next_id: Callable[[], int], device_name: str, flag_file: str
) -> None:
    """Create the Nibe Bridge dashboard if it does not already exist.

    Called from _setup_lovelace with an already-authenticated WebSocket.

    Idempotent — lists HA's dashboards first and only creates this one when
    it is missing, so there is no spurious "already exists" error on every
    restart, and a dashboard the user deleted comes back on the next one.
    flag_file is still written after creation (or when the dashboard turns
    out to exist already); the uninstall teardown removes it.
    """
    # Deliberately no early return on flag_file: the flag outlives the
    # dashboard (only an uninstall teardown removes it), so skipping on it
    # meant a dashboard the user deleted was never recreated — though this is
    # the documented way to get it back, and in "none" mode its Entity
    # Manager card is the only place to enable entities. The list call below
    # already avoids the spurious error the flag was added to prevent.

    # Check if dashboard already exists before attempting create — avoids HA
    # logging a system-log error for "URL already in use" on every restart
    # after a container rebuild that wiped the flag file.
    dashboards = _ws_call(ws, next_id(), {"type": "lovelace/dashboards/list"})
    if not _should_attempt_dashboard_create(dashboards, _DASHBOARD_SLUG):
        if not dashboards.get("success"):
            # Genuine list failure (e.g. _ws_call returning {} after a dead
            # WebSocket) — do NOT write the flag file here. Unlike the
            # "dashboard confirmed to exist" case below, we don't actually
            # know whether it exists; writing the flag would permanently
            # skip creation on a fresh install if this happened to fail on
            # the very first startup. Leave flag_file absent so this is
            # retried on the next restart, matching the menu dashboard
            # path's equivalent branch.
            # pragma: no mutate start
            log_startup.warning(
                "lovelace/dashboards/list call failed — will retry creating "
                "the Nibe Bridge dashboard on next restart."
            )
            # pragma: no mutate end
            return
        # Existing does not mean configured: if a previous startup's create
        # succeeded but its config save failed (dropped socket, _ws_call
        # deadline), the dashboard was left with no card, and returning here
        # meant it never got one. HA reports exactly that state as
        # config_not_found (confirmed against HA 2026.9.1); anything else —
        # including a config the user has customised, or a failed call — is
        # left alone.
        current = _ws_call(ws, next_id(), {"type": "lovelace/config", "url_path": _DASHBOARD_SLUG})
        if (current.get("error") or {}).get("code") == "config_not_found":
            # pragma: no mutate start
            log_startup.info(
                "Nibe Bridge dashboard exists (/%s) but has no saved config — writing it",
                _DASHBOARD_SLUG,
            )
            # pragma: no mutate end
            _save_bridge_dashboard_config(ws, next_id, device_name, flag_file)
            return
        # pragma: no mutate start
        log_startup.info(
            "Nibe Bridge dashboard already exists (/%s) — writing flag to skip future attempts",
            _DASHBOARD_SLUG,
        )
        # pragma: no mutate end
        try:
            with open(flag_file, "w") as f:
                f.write("provisioned\n")
        except OSError as e:
            # pragma: no mutate start
            log_startup.warning("Could not write lovelace provisioned flag: %s", e)
            # pragma: no mutate end
        return

    resp = _ws_call(
        ws,
        next_id(),
        {
            "type": "lovelace/dashboards/create",
            "url_path": _DASHBOARD_SLUG,
            "mode": "storage",
            "title": _DASHBOARD_TITLE,
            "icon": _DASHBOARD_ICON,
            "show_in_sidebar": True,
            "require_admin": False,
        },
    )

    if not resp.get("success"):
        error = resp.get("error", {})
        error_code = error.get("translation_key") or error.get("code", "")
        error_msg = error.get("message", "")
        if error_code == "url_already_exists" or "already in use" in error_msg.lower():
            # pragma: no mutate start
            log_startup.info(
                "Nibe Bridge dashboard already exists (/%s) — writing flag to skip future attempts",
                _DASHBOARD_SLUG,
            )
            # pragma: no mutate end
            try:
                with open(flag_file, "w") as f:
                    f.write("provisioned\n")
            except OSError as e:
                # pragma: no mutate start
                log_startup.warning("Could not write lovelace provisioned flag: %s", e)
                # pragma: no mutate end
        else:
            # pragma: no mutate start
            log_startup.warning("Could not create Nibe Bridge dashboard: %s", resp)
            # pragma: no mutate end
        return

    dashboard_id = resp.get("result", {}).get("id")
    # pragma: no mutate start
    log_startup.info(
        "Created Nibe Bridge dashboard (id=%s, url_path=/%s)",
        dashboard_id,
        _DASHBOARD_SLUG,
    )
    # pragma: no mutate end
    _save_bridge_dashboard_config(ws, next_id, device_name, flag_file)


def _save_bridge_dashboard_config(
    ws: Any, next_id: Callable[[], int], device_name: str, flag_file: str
) -> None:
    """Write the Nibe Bridge dashboard's card config, and the provisioned
    flag on success. Used right after creating the dashboard, and when an
    existing one turns out to have no saved config — see
    _setup_lovelace_dashboard."""
    view_title = device_name
    dashboard_config = {
        "views": [
            {
                "title": view_title,
                "path": "home",
                "icon": _DASHBOARD_ICON,
                "type": "panel",
                "cards": [
                    {
                        "type": _CARD_TYPE,
                        "title": "",
                        "pageSize": 50,
                        "suppressInitialToasts": True,
                    }
                ],
            }
        ]
    }

    resp = _ws_call(
        ws,
        next_id(),
        {
            "type": "lovelace/config/save",
            "url_path": _DASHBOARD_SLUG,
            "config": dashboard_config,
        },
    )

    if resp.get("success"):
        # pragma: no mutate start
        log_startup.info(
            "Nibe Bridge dashboard configured with '%s' card. "
            "Find it in your HA sidebar under '%s'.",
            _CARD_TYPE,
            _DASHBOARD_TITLE,
        )
        # pragma: no mutate end
        try:
            with open(flag_file, "w") as f:
                f.write("provisioned\n")
        except OSError as e:
            # pragma: no mutate start
            log_startup.warning("Could not write lovelace provisioned flag: %s", e)
            # pragma: no mutate end
    else:
        # pragma: no mutate start
        log_startup.warning(
            "Dashboard created but card config could not be written: %s. "
            "You can add the '%s' card manually.",
            resp,
            _CARD_TYPE,
        )
        # pragma: no mutate end


def _ws_call(ws: Any, msg_id: int, payload: dict, timeout: int = 10) -> dict:
    """Send a single WebSocket message and return the parsed response.

    Attaches the message ID, sends, and reads messages until it finds the
    result matching msg_id.  Intermediate event messages (e.g. from active
    subscriptions) are discarded so they do not corrupt command/response pairs.
    Returns an empty dict on timeout or error, including if the connection
    has already failed (e.g. BrokenPipeError on send) — callers should treat
    an empty dict as "this call did not succeed" regardless of cause.

    ``timeout`` is an overall budget for the whole call, not a per-recv
    budget: the socket timeout is recomputed from the remaining time before
    every recv(), so a stream of interleaved irrelevant messages (each
    arriving just under its own recv timeout) can't extend the total wait
    past ``timeout`` seconds — a single ``ws.settimeout(timeout)`` before
    the loop would let each recv() get its own fresh `timeout`-second
    window, regardless of how much wall-clock time earlier iterations
    already used.
    """
    try:
        ws.send(json.dumps({**payload, "id": msg_id}))
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.debug("_ws_call: send failed (id=%s): %s", msg_id, e)  # pragma: no mutate
        return {}
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            ws.settimeout(remaining)
            raw = ws.recv()
            if not raw:
                break
            msg: dict = json.loads(raw)
            if msg.get("id") == msg_id and msg.get("type") == "result":
                return msg
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.debug("_ws_call: recv failed (id=%s): %s", msg_id, e)  # pragma: no mutate
    finally:
        ws.settimeout(None)
    return {}


def _teardown_lovelace(remove_frontend: bool) -> None:
    """Remove the Nibe Bridge dashboard, its Lovelace resource registration,
    and the card file from /homeassistant/www/ on clean shutdown when the
    remove_frontend option is set to true.

    This is intentionally opt-in rather than running on every restart:
    - Normal restarts and add-on updates must NOT touch the dashboard.
    - Only a deliberate uninstall / data-removal flow should clean up.

    All steps are individually guarded — partial failures are logged as
    warnings so a broken WebSocket connection does not prevent the card
    file from being removed (or vice versa).
    """
    if not remove_frontend:
        return

    # pragma: no mutate start
    log_startup.info("remove_frontend=true — removing Lovelace dashboard and resources")
    # pragma: no mutate end

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")

    # ── Remove card file from /homeassistant/www/ ────────────────────────────
    card_dst = "/homeassistant/www/nibe-entity-manager-card.js"
    try:
        if os.path.exists(card_dst):
            os.remove(card_dst)
            log_startup.info("Removed card file: %s", card_dst)  # pragma: no mutate
        else:
            # pragma: no mutate start
            log_startup.debug("Card file not found at %s — already removed", card_dst)
            # pragma: no mutate end
    except OSError as e:
        log_startup.warning("Could not remove card file %s: %s", card_dst, e)  # pragma: no mutate

    # The debug "Run Test Suite" report sits next to it, served at /local/
    # (unauthenticated) — it used to be left behind by an uninstall.
    report_dst = "/homeassistant/www/nibe_test_report.html"
    try:
        if os.path.exists(report_dst):
            os.remove(report_dst)
            log_startup.info("Removed test report: %s", report_dst)  # pragma: no mutate
    except OSError as e:
        # pragma: no mutate start
        log_startup.warning("Could not remove test report %s: %s", report_dst, e)
        # pragma: no mutate end

    if not supervisor_token:
        # pragma: no mutate start
        log_startup.warning(
            "No SUPERVISOR_TOKEN — cannot remove Lovelace dashboard or resource "
            "(running outside HA add-on environment)"
        )
        # pragma: no mutate end
        return

    # ── Open WebSocket ────────────────────────────────────────────────────────
    result = _open_ha_websocket()
    if result is None:
        # pragma: no mutate start
        log_startup.warning(
            "Could not open HA WebSocket for Lovelace teardown — "
            "dashboard and resource will not be removed"
        )
        # pragma: no mutate end
        return
    ws, _next_id = result

    try:
        try:
            resp = _ws_call(ws, _next_id(), {"type": "lovelace/dashboards/list"})
            list_ok = bool(resp.get("success"))
            dashboards = resp.get("result", [])
            existing = next(
                (d for d in dashboards if d.get("url_path") == _DASHBOARD_SLUG),
                None,
            )
            if existing is not None:
                resp = _ws_call(
                    ws,
                    _next_id(),
                    {
                        "type": "lovelace/dashboards/delete",
                        "dashboard_id": existing.get("id"),
                    },
                )
                if resp.get("success"):
                    # pragma: no mutate start
                    log_startup.info("Removed Nibe Bridge dashboard (id=%s)", existing.get("id"))
                    # pragma: no mutate end
                else:
                    log_startup.warning("Could not remove dashboard: %s", resp)  # pragma: no mutate
            elif not list_ok:
                # pragma: no mutate start
                log_startup.warning(
                    "Could not list the Lovelace dashboards — the Nibe Bridge dashboard may "
                    "still be there; remove it from Settings → Dashboards if it is"
                )
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_startup.debug("Nibe Bridge dashboard not found — already removed")
                # pragma: no mutate end
        except Exception as e:  # noqa: BLE001 — best-effort teardown; logged and degrades gracefully
            log_startup.warning("Dashboard removal failed: %s", e)  # pragma: no mutate

        # ── Remove Lovelace resource registration ─────────────────────────────
        try:
            resp = _ws_call(ws, _next_id(), {"type": "lovelace/resources/list"})
            list_ok = bool(resp.get("success"))
            resources = resp.get("result", [])
            existing = next(
                (r for r in resources if "nibe-entity-manager-card.js" in r.get("url", "")),
                None,
            )
            if existing is not None:
                resp = _ws_call(
                    ws,
                    _next_id(),
                    {
                        "type": "lovelace/resources/delete",
                        "resource_id": existing.get("id"),
                    },
                )
                if resp.get("success"):
                    log_startup.info("Removed Lovelace resource registration")  # pragma: no mutate
                else:
                    # pragma: no mutate start
                    log_startup.warning("Could not remove Lovelace resource: %s", resp)
                    # pragma: no mutate end
            elif not list_ok:
                # pragma: no mutate start
                log_startup.warning(
                    "Could not list the Lovelace resources — the card's resource may still "
                    "be registered; remove it from Settings → Dashboards → Resources if it is"
                )
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_startup.debug("Lovelace resource not found — already removed")
                # pragma: no mutate end
        except Exception as e:  # noqa: BLE001 — best-effort teardown; logged and degrades gracefully
            log_startup.warning("Resource removal failed: %s", e)  # pragma: no mutate

    finally:
        try:  # noqa: SIM105 — deliberately broad, documented on the except line below
            ws.close()
        except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
            pass

    # The Nibe Menus dashboard too — DOCS.md's uninstall section lists it
    # among what this cleanup removes, and without it a menus-mode uninstall
    # left a dashboard of entities that no longer exist (the retained
    # discovery configs are cleared at the same shutdown). Uses its own
    # connection; a no-op when the dashboard isn't there.
    _remove_menu_dashboard()

    # Remove the provisioned flag so the dashboard is recreated if the
    # add-on is reinstalled after a clean removal.
    try:
        os.remove(_LOVELACE_FLAG)
        log_startup.debug("Lovelace provisioned flag file removed")  # pragma: no mutate
    except OSError:
        pass

    log_startup.info("Lovelace teardown complete")  # pragma: no mutate


def _remove_menu_dashboard() -> None:
    """Remove the Nibe Menus dashboard if it exists. Idempotent — a no-op
    when the dashboard is absent.

    Unlike _teardown_lovelace (opt-in, uninstall-only), this runs on every
    startup in a non-menus mode. Leaving the mode disables its points via
    EntityManager.apply_mode(), so an orphaned menu dashboard would show a
    wall of unavailable entities until manually deleted — this keeps that
    self-healing rather than requiring manual cleanup.

    Does not touch the Bridge dashboard, the card resource registration,
    or the card file — those remain provisioned in every mode.
    """
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        # pragma: no mutate start
        log_startup.debug(
            "No SUPERVISOR_TOKEN — skipping menu dashboard teardown "
            "(running outside HA add-on environment)"
        )
        # pragma: no mutate end
        return

    result = _open_ha_websocket()
    if result is None:
        # pragma: no mutate start
        log_startup.debug(
            "Could not open HA WebSocket for menu dashboard teardown — will retry on next startup"
        )
        # pragma: no mutate end
        return
    ws, _next_id = result

    try:
        resp = _ws_call(ws, _next_id(), {"type": "lovelace/dashboards/list"})
        dashboards = resp.get("result", [])
        list_succeeded = resp.get("success", False)
        existing = next(
            (d for d in dashboards if d.get("url_path") == _MENU_DASHBOARD_SLUG),
            None,
        )
        if existing is not None:
            resp = _ws_call(
                ws,
                _next_id(),
                {
                    "type": "lovelace/dashboards/delete",
                    "dashboard_id": existing.get("id"),
                },
            )
            if resp.get("success"):
                # pragma: no mutate start
                log_startup.info("Removed Nibe Menus dashboard (id=%s)", existing.get("id"))
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_startup.warning("Could not remove Nibe Menus dashboard: %s", resp)
                # pragma: no mutate end
                list_succeeded = False  # suppress flag removal — retry next startup
        elif not list_succeeded:
            # pragma: no mutate start
            log_startup.debug(
                "Nibe Menus dashboard list call returned no result — will retry on next startup"
            )
            # pragma: no mutate end
        else:
            # pragma: no mutate start
            log_startup.debug("Nibe Menus dashboard not found — nothing to remove")
            # pragma: no mutate end
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        log_startup.warning("Menu dashboard teardown failed: %s", e)  # pragma: no mutate
        list_succeeded = False
    finally:
        try:  # noqa: SIM105 — deliberately broad, documented on the except line below
            ws.close()
        except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
            pass

    # Remove the flag only when we know the list call succeeded — if the call
    # returned {} (stale connection), we don't know whether the dashboard still
    # exists, so keep the flag so the next startup retries.
    if list_succeeded:
        try:
            os.remove(_MENU_DASHBOARD_FLAG)
            log_startup.debug("Menu dashboard provisioned flag file removed")  # pragma: no mutate
        except OSError:
            pass


# ============================================================================
# MAIN
# ============================================================================


def _regen_menu_dashboard(
    registry_watcher: "HAEntityRegistryWatcher",
    debug_mode: bool,
    attempt: int = 1,
    max_attempts: int = 3,
    retry_delay: float = 3.0,
    open_ws_fn: Callable | None = None,
    setup_dashboard_fn: Callable | None = None,
    schedule_retry_fn: Callable | None = None,
) -> None:
    """Perform one menu dashboard regeneration attempt, retrying on failure.

    Extracted to module level (rather than a closure inside main()) so the
    retry/exception-handling logic can be unit tested directly with mocked
    dependencies, without needing a real WebSocket, MQTT broker, or thread.

    open_ws_fn / setup_dashboard_fn / schedule_retry_fn default to the real
    _open_ha_websocket / _setup_menu_dashboard / threading.Timer-based
    scheduling, but can be overridden by tests.

    The WebSocket is opened INSIDE _setup_menu_dashboard, after the registry
    wait — NOT before it. The registry wait can take up to 60s; if the ws
    were opened here before calling _setup_menu_dashboard, the Supervisor
    would close it as idle before the Lovelace dashboard calls (which happen
    after the wait) could use it. This was the root cause of the
    'lovelace/dashboards/list call returned no result' error.

    A failure at any stage (cannot open WebSocket, exception during setup,
    or needs_retry returned True) schedules another attempt up to
    max_attempts, mirroring the original behavior — this function never lets
    an exception from setup_dashboard_fn propagate to its caller, since that
    was the original bug (an uncaught exception silently killed the regen
    thread and skipped the retry mechanism entirely).
    """
    open_ws_fn = open_ws_fn or _open_ha_websocket
    setup_dashboard_fn = setup_dashboard_fn or _setup_menu_dashboard

    def _default_schedule_retry() -> None:
        registry_watcher.refresh_registry()
        t = threading.Timer(
            retry_delay,
            _regen_menu_dashboard,
            kwargs={
                "registry_watcher": registry_watcher,
                "debug_mode": debug_mode,
                "attempt": attempt + 1,
                "max_attempts": max_attempts,
                "retry_delay": retry_delay,
                "open_ws_fn": open_ws_fn,
                "setup_dashboard_fn": setup_dashboard_fn,
                "schedule_retry_fn": schedule_retry_fn,
            },
        )
        t.daemon = True
        t.name = "nibe_menu_regen_retry"
        t.start()

    schedule_retry_fn = schedule_retry_fn or _default_schedule_retry

    log_startup.debug("Menu dashboard regen starting (attempt %d)...", attempt)  # pragma: no mutate
    try:
        needs_retry = setup_dashboard_fn(
            open_ws_fn,
            registry_watcher,
            debug_mode=debug_mode,
        )
    except Exception as e:  # noqa: BLE001 — best-effort I/O/network op; logged and degrades gracefully
        # pragma: no mutate start
        log_startup.warning(
            "Menu dashboard regen attempt %d failed unexpectedly: %s",
            attempt,
            e,
        )
        # pragma: no mutate end
        needs_retry = True

    if needs_retry and attempt < max_attempts:
        # pragma: no mutate start
        log_startup.debug(
            "Dashboard regen attempt %d: dynamic points not yet in registry — "
            "refreshing registry and retrying in %ss (attempt %d of %d)",
            attempt,
            retry_delay,
            attempt + 1,
            max_attempts,
        )
        # pragma: no mutate end
        schedule_retry_fn()
    elif needs_retry:
        # pragma: no mutate start
        log_startup.warning(
            "Dashboard regen: dynamic points still missing after %d attempts — giving up",
            max_attempts,
        )
        # pragma: no mutate end


def _on_enabled_state_change_factory(
    registry_watcher: "HAEntityRegistryWatcher",
    debug_mode: bool,
    lovelace_thread: threading.Thread | None = None,
) -> Callable:
    """Build the debounced on-enabled-state-change handler used by main().

    Extracted alongside _regen_menu_dashboard so the debounce wiring itself
    (cancel-and-reschedule) can be exercised in isolation from main()'s
    broader setup.

    If *lovelace_thread* is provided and still alive when the handler fires,
    the regen is skipped — the Lovelace setup thread is about to call
    _setup_menu_dashboard itself, so a second concurrent regen is redundant.
    This eliminates the double dashboard build on fresh starts where the
    initial menu auto-enable fires _on_enabled_state_change while the
    Lovelace setup thread is still running.

    publish_enabled_state() (which invokes this handler) is called from many
    places across the write executor, management executor, watcher thread,
    and poll thread — so this handler can genuinely be entered concurrently.
    _regen_timer_lock protects the cancel-and-reschedule sequence below;
    without it, two concurrent callers can each create their own Timer and
    overwrite _regen_timer[0], orphaning one of the two Timers (never
    cancelled) and defeating the debounce — the same failure mode
    _schedule_refresh_registry's lock in nibe_ha_integration.py exists to
    prevent.
    """
    _regen_timer: list[threading.Timer | None] = [None]  # mutable cell holding the pending Timer
    _regen_timer_lock = threading.Lock()

    def _on_enabled_state_change() -> None:
        if lovelace_thread is not None and lovelace_thread.is_alive():
            # pragma: no mutate start
            log_startup.debug("Menu dashboard regen skipped — Lovelace setup thread still running")
            # pragma: no mutate end
            return
        log_startup.debug("Menu dashboard regen scheduled (2s debounce)")  # pragma: no mutate

        def _fire(attempt: int = 1) -> None:
            with _regen_timer_lock:
                _regen_timer[0] = None
            _regen_menu_dashboard(registry_watcher, debug_mode, attempt=attempt)

        with _regen_timer_lock:
            if _regen_timer[0] is not None:
                _regen_timer[0].cancel()
            t = threading.Timer(2.0, _fire)
            t.daemon = True
            t.name = "nibe_menu_regen"
            _regen_timer[0] = t
            t.start()

    return _on_enabled_state_change


def _wire_menu_dashboard_regen(
    entity_manager: "EntityManager",
    registry_watcher: "HAEntityRegistryWatcher",
    debug_mode: bool,
    lovelace_thread: threading.Thread | None = None,
) -> None:
    """Wire the debounced regen handler into entity_manager. Thin glue
    between entity_manager's callback slot and the implementations in
    _on_enabled_state_change_factory / _regen_menu_dashboard above, both
    extracted for testability."""
    handler = _on_enabled_state_change_factory(
        registry_watcher,
        debug_mode,
        lovelace_thread=lovelace_thread,
    )
    entity_manager.set_on_enabled_state_change(handler)


# ============================================================================
# PUBLIC ENTRY POINTS
# ============================================================================


def copy_card_file() -> bool:
    """Copy the Lovelace card JS file to /homeassistant/www/. Called on startup."""
    return _copy_card_file()


def build_menu_points(yaml_path: str, controller_family: str | None = None) -> frozenset[int]:
    """Read menu_structure.yaml and return every point_id referenced anywhere
    in the menu hierarchy as a frozenset.

    This is the single source of truth for the "menus" mode's point set.
    Called once at startup by generate_nibe_mqtt.main() and stored into
    nibe_entity_detection.MODES['menus'] before apply_mode() runs —
    so the enabled set and the dashboard cards are always derived from the
    same source and can never silently diverge.

    controller_family : same meaning as in _build_menu_dashboard_config —
                     "air_water" or "water_water" (see
                     family_from_model_name), or None to skip filtering
                     entirely. Passing the detected family here is what
                     keeps "menus" mode from enabling ground-source-only
                     points (GP1, brine circuit) on an air/water
                     installation and vice versa — without this, entity
                     enablement and the dashboard's own family filtering
                     would silently diverge, defeating the point of the
                     "single source of truth" comment above.

    Returns an empty frozenset if the file cannot be read or parsed,
    so a missing YAML degrades gracefully rather than crashing startup.
    """
    try:
        menu_structure = _load_menu_structure_yaml(yaml_path)
        if controller_family is not None:
            menu_structure = _filter_menu_structure_by_family(menu_structure, controller_family)
        points = _collect_menu_points(menu_structure)
        # pragma: no mutate start
        log_startup.debug("Built MENU_POINTS from YAML: %d unique point_ids", len(points))
        # pragma: no mutate end
        return frozenset(points)
    except (OSError, ValueError, yaml.YAMLError, AttributeError, TypeError) as e:
        # OSError/ValueError/yaml.YAMLError: see _load_menu_structure_yaml.
        # AttributeError/TypeError: a menu/setting/submenu entry isn't a
        # dict, so _collect_menu_points' .get() calls fail.
        # pragma: no mutate start
        log_startup.warning("Could not build MENU_POINTS from %s: %s", yaml_path, e)
        # pragma: no mutate end
        return frozenset()


def provision_lovelace_ui(
    version: str,
    device_name: str,
    registry_watcher: "HAEntityRegistryWatcher",
    debug_mode: bool = False,
    mode: str = "menus",
    on_card_version: Callable[[str], None] | None = None,
) -> None:
    """Open a WebSocket, register the card resource, and create/update dashboards.

    The Bridge dashboard and card resource are provisioned in every mode.
    The Nibe Menus dashboard is only built when mode == "menus" — see
    _setup_lovelace. Default mode="menus" preserves prior behaviour for
    any caller that doesn't pass it explicitly.

    Safe to call on every startup — all steps are idempotent.
    """
    _setup_lovelace(
        version,
        device_name,
        registry_watcher,
        debug_mode,
        mode=mode,
        on_card_version=on_card_version,
    )


def schedule_menu_dashboard_regen(
    entity_manager: "EntityManager",
    registry_watcher: "HAEntityRegistryWatcher",
    debug_mode: bool,
    lovelace_thread: threading.Thread | None = None,
) -> None:
    """Wire the debounced menu dashboard regeneration callback into entity_manager."""
    _wire_menu_dashboard_regen(
        entity_manager, registry_watcher, debug_mode, lovelace_thread=lovelace_thread
    )


def teardown_lovelace(remove_frontend: bool) -> None:
    """Remove dashboard, resource registration, and card file on clean uninstall."""
    _teardown_lovelace(remove_frontend)


def remove_menu_dashboard(publisher: "MqttDiscoveryPublisher | None" = None) -> None:
    """Remove the Nibe Menus dashboard if present. Idempotent; safe to call
    on every non-menus-mode startup — see _remove_menu_dashboard().

    With a publisher, also clears the menu links a run in menus mode left
    retained: with no dashboard the card has no Menu buttons to show."""
    _remove_menu_dashboard()
    if publisher is not None:
        publisher.publish_menu_links("", {})
