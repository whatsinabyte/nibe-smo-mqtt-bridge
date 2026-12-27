"""Which system is connected: the controller and heat pump named by the
controller's own type-code points, and the hardware family they imply.

Pure: no I/O, no state. The codes are read by the callers from point 2527
(the controller, "Heat pump type (EB100)") and point 2471 (the heat pump,
"Heat pump type (EB101)"); the labels come from the value tables in
nibe_entity_detection.py, which says its codes are best-effort and not
officially documented. A code that is not in them is reported back as
unknown so the user can have it added.
"""

from dataclasses import dataclass

from nibe_entity_detection import get_value_mapping

# The Model the bridge shows when the API reports no product name.
FALLBACK_MODEL = "Nibe S-series"

CONTROLLER_TYPE_POINT = 2527
HEAT_PUMP_TYPE_POINT = 2471
HEAT_PUMP_SIZE_POINT = 2472  # "Compressor size (EB101)": 12 on an S2125-12, 6 on an F2050-6

# Heat pump type codes (point 2471) of air/water units. Keep in step with the
# labels in nibe_entity_detection.VALUE_MAPPINGS. The comments name the series;
# the size comes from point 2472.
HEAT_PUMP_TYPE_FAMILY: dict[int, str] = {
    17: "air_water",  # S2125
    21: "air_water",  # F2040/F2050
    28: "air_water",  # F2120
    81: "air_water",  # S2060
    82: "air_water",  # S2061
}

# Controller type codes (point 2527) of models with the controller built in.
# An SMO S40 (40) is not here: it can sit with air/water or ground-source
# units, so the controller alone says nothing about the family.
CONTROLLER_TYPE_FAMILY: dict[int, str] = {
    55: "water_water",  # S1155
    56: "water_water",  # S1255
    60: "water_water",  # S1156
    61: "water_water",  # S1256
    62: "water_water",  # S1157
    63: "water_water",  # S1257
    76: "water_water",  # S735
}


_AIR_WATER_MODEL_PREFIXES = (
    "SMO S40",
    "VVM S310",
    "VVM S320",
    "VVM S325",
    "VVM S330",
    "VVM S500",
    "SVM S332",
)


_WATER_WATER_MODEL_PREFIXES = (
    "S1155",
    "S1156",
    "S1157",
    "S1255",
    "S1256",
    "S1257",
    "S735",
)


def family_from_model_name(model_name: str | None) -> str | None:
    """Classify the connected controller as "air_water" or "water_water"
    (ground-source, brine-circuit models with a built-in controller), from
    the product model name the REST API reports (device_info["model"], set
    from the API's own product.name field — see _build_device_info).

    This is the signal _filter_menu_structure_by_family uses to drop
    ground-source-only submenus (GP1 pump, brine circuit) from an
    air/water installation's dashboard, and vice versa.

    The recognised air/water prefixes are exactly DOCS.md's own "Indoor
    units / controllers" group (SMO S40, VVM S310/320/325/330/500, SVM
    S332) — confirmed directly against those models' own installer
    manuals, not a guess: VVM S320 and VVM S330's own menu 4.11 overviews
    both list "Fan de-icing" (menu 4.11.3), matching SMO S40 exactly,
    which single-model matching used to hide from them incorrectly.
    The recognised water/water prefixes are the ground-source models
    (S1155/S1156/S1157/S1255/S1256/S1257) and S735/S735C, which has its
    own GP1 pump.

    Any other name returns None, which means "do not filter": the
    dashboard shows both families' menus. That includes an empty name and
    the bridge's own fallback "Nibe S-series", which is what the model
    reads when the controller reports no product name — an SMO S40 does
    this, and classing it as water/water hid its fan de-icing menu. Extra
    tabs for the other family are the smaller loss than dropping menus
    that apply.
    """
    if not model_name:
        return None
    name = model_name.upper()
    if name.startswith(_AIR_WATER_MODEL_PREFIXES):
        return "air_water"
    if name.startswith(_WATER_WATER_MODEL_PREFIXES):
        return "water_water"
    return None


@dataclass(frozen=True)
class SystemDetection:
    """What the type codes say about the connected system."""

    controller_code: int | None
    heat_pump_code: int | None
    controller_label: str | None
    heat_pump_label: str | None
    family: str | None
    unknown_codes: tuple[tuple[int, int], ...]
    """(point id, code) pairs that are present but have no label."""
    heat_pump_size: int | None = None
    """The heat pump's compressor size, when it reads a size."""

    @property
    def codes_read(self) -> bool:
        """False until at least one type code has been read."""
        return self.controller_code is not None or self.heat_pump_code is not None

    @property
    def recognised(self) -> bool:
        """Every code that is present is in the tables."""
        return self.codes_read and not self.unknown_codes


def _present(code: object) -> int | None:
    """The code as an int, or None when the point is absent, reads 0 or is
    negative: a type code is a positive number, and a register's "not
    available" reading (-32768) is not a type to report as unknown."""
    if isinstance(code, bool) or not isinstance(code, int) or code <= 0:
        return None
    return code


def _size(size: object) -> int | None:
    """The compressor size as an int, or None when it is absent, 0 or
    negative: a size is a positive number, and a register's "not available"
    reading (-32768) must not end up in a name."""
    present = _present(size)
    return present if present is not None and present > 0 else None


def _label(point_id: int, code: int | None) -> str | None:
    if code is None:
        return None
    return (get_value_mapping(point_id, {}) or {}).get(code)


def with_size(label: str, size: object) -> str:
    """The label with the compressor size added, "S2125" and 12 giving
    "S2125-12"; the label alone when no size is read."""
    present = _size(size)
    return f"{label}-{present}" if present is not None else label


def detect_system(
    controller_code: object,
    heat_pump_code: object,
    name_family: str | None = None,
    heat_pump_size: object = None,
) -> SystemDetection:
    """Name the system from its type codes and work out its family.

    The heat pump code decides the family when it is a known air/water unit;
    otherwise a controller with the heat pump built in does; otherwise
    name_family (from the model name the API reports) stands, which may be
    None. None means "not known", and menus are then not filtered.
    """
    ctrl = _present(controller_code)
    hp = _present(heat_pump_code)
    ctrl_label = _label(CONTROLLER_TYPE_POINT, ctrl)
    hp_label = _label(HEAT_PUMP_TYPE_POINT, hp)
    hp_size = _size(heat_pump_size)
    if hp_label is not None:
        hp_label = with_size(hp_label, hp_size)

    unknown: list[tuple[int, int]] = []
    if ctrl is not None and ctrl_label is None:
        unknown.append((CONTROLLER_TYPE_POINT, ctrl))
    if hp is not None and hp_label is None:
        unknown.append((HEAT_PUMP_TYPE_POINT, hp))

    family = HEAT_PUMP_TYPE_FAMILY.get(hp) if hp is not None else None
    if family is None and ctrl is not None:
        family = CONTROLLER_TYPE_FAMILY.get(ctrl)
    if family is None:
        family = name_family

    return SystemDetection(
        controller_code=ctrl,
        heat_pump_code=hp,
        controller_label=ctrl_label,
        heat_pump_label=hp_label,
        family=family,
        unknown_codes=tuple(unknown),
        heat_pump_size=hp_size,
    )


def codes_from_bulk_data(bulk_data: object) -> tuple[object, object]:
    """(controller code, heat pump code) from the bridge's bulk_data
    ({point id: {"raw_value": ...}}); None for a point not read yet."""
    if not isinstance(bulk_data, dict):
        return None, None

    def raw(point_id: int) -> object:
        entry = bulk_data.get(point_id)
        return entry.get("raw_value") if isinstance(entry, dict) else None

    return raw(CONTROLLER_TYPE_POINT), raw(HEAT_PUMP_TYPE_POINT)


def heat_pump_size_from_bulk_data(bulk_data: object) -> object:
    """The heat pump's compressor size from the bulk data; None when the
    point is not read."""
    if not isinstance(bulk_data, dict):
        return None
    entry = bulk_data.get(HEAT_PUMP_SIZE_POINT)
    return entry.get("raw_value") if isinstance(entry, dict) else None


def describe(detection: SystemDetection) -> str:
    """One line for the sensor state, 255 characters at most."""
    if not detection.codes_read:
        return "Not read yet"
    parts: list[str] = []
    for label, code in (
        (detection.controller_label, detection.controller_code),
        (detection.heat_pump_label, detection.heat_pump_code),
    ):
        if code is None:
            continue
        parts.append(label if label else f"unknown type {code}")
    return " · ".join(parts)[:255]


def firmware_label(detection: SystemDetection, versions: dict[int, str]) -> str | None:
    """The firmware of the units the type codes name, for the device card:
    "SMO S40 4.13 · S2125-12 3.3.1". ``versions`` holds the decoded version of
    the controller (point 2509) and of the heat pump's outdoor unit (2453);
    one that isn't read is left out, and None says neither is."""
    parts: list[str] = []
    for point_id, label, fallback in (
        (2509, detection.controller_label, "Controller"),
        (2453, detection.heat_pump_label, "Heat pump"),
    ):
        version = versions.get(point_id)
        if version:
            parts.append(f"{label or fallback} {version}")
    return " · ".join(parts)[:255] or None


def current_system_detection(model_name: str | None, bulk_data: object) -> SystemDetection:
    """The detection for the model the API reported and the type codes in
    the latest bulk data."""
    controller_code, heat_pump_code = codes_from_bulk_data(bulk_data)
    return detect_system(
        controller_code,
        heat_pump_code,
        family_from_model_name(model_name),
        heat_pump_size_from_bulk_data(bulk_data),
    )
