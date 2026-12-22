"""The menus that belong to an accessory, and whether it is added.

Pure: no I/O, no state. A menu in menu_structure.yaml with `accessory_flags`
lists the points whose value says the accessory is added (0 = not added,
anything else = added). When every flag the controller reports reads 0 the
menu is reduced to those switches, so the accessory can still be added from
the dashboard; when no flag can be read, nothing is hidden.
"""


def _accessory_flags_read(menu: dict, bulk_data: dict | None) -> list[int]:
    """The values of a menu's `accessory_flags` points that the latest bulk
    data has; points it has not read (yet) are left out."""
    values: list[int] = []
    for point_id in menu.get("accessory_flags") or []:
        entry = (bulk_data or {}).get(point_id)
        raw = entry.get("raw_value") if isinstance(entry, dict) else None
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            values.append(int(raw))
    return values


def _accessory_not_installed(menu: dict, bulk_data: dict | None) -> bool:
    """Whether every readable `accessory_flags` point of the menu reads 0.
    A menu without the field, or whose flags cannot be read, is never
    reported as not installed: an unreadable flag shows the menu."""
    values = _accessory_flags_read(menu, bulk_data)
    return bool(values) and all(v == 0 for v in values)


def filter_menu_structure_by_accessories(menus: list, bulk_data: dict | None) -> list:
    """Recursively reduce each menu with `accessory_flags` whose flags all
    read 0 (the accessory is not added) to its own flag settings, so the
    activation switch stays on the dashboard; a menu left with no setting is
    dropped. Everything else, and every menu whose flags cannot be read,
    is kept as is. Returns a new list; the input is never mutated, and a menu that is not
    changed is the same object."""
    filtered = []
    for m in menus:
        if _accessory_not_installed(m, bulk_data):
            flags = set(m["accessory_flags"])
            reduced = dict(m)
            reduced["settings"] = [s for s in m.get("settings") or [] if s.get("point_id") in flags]
            reduced["submenus"] = []
            if reduced["settings"]:
                filtered.append(reduced)
            continue
        submenus = m.get("submenus")
        if submenus:
            kept = filter_menu_structure_by_accessories(submenus, bulk_data)
            if len(kept) != len(submenus) or any(
                a is not b for a, b in zip(kept, submenus, strict=True)
            ):
                m = {**m, "submenus": kept}
        filtered.append(m)
    return filtered


def accessory_menus_not_installed(menus: list, bulk_data: dict | None) -> tuple[str, ...]:
    """Ids of the menus the accessory filter reduces, in menu order. Compared
    between builds to see that an accessory was added or removed."""
    found: list[str] = []
    for m in menus:
        if _accessory_not_installed(m, bulk_data):
            found.append(str(m["id"]))
        else:
            found.extend(accessory_menus_not_installed(m.get("submenus") or [], bulk_data))
    return tuple(found)
