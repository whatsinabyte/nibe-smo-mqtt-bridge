"""
nibe_entity_detection.py
========================
Pure functions and lookup tables for classifying Nibe data points as
Home Assistant entity types and device classes.

Nothing in this module performs I/O or imports from the rest of the
bridge, and its only state is two bounded module-level caches (parsed
descriptions, and a log-once set of point ids) that are harmless to race
on: a lost update costs one repeated parse or log line.  All inputs are
plain dicts / strings; all outputs are strings or None.  This makes every
function here trivially unit-testable.

Public surface
--------------
detect_entity_type(point)          → (entity_type, entity_category)
map_device_class(entity_type, unit, title) → str | None
get_value_mapping(point_id, point_data) → dict | None
get_entity_options(point_id, description)          → list[str]
mapping_status(point_id)                           → str | None
is_unitless_quantity(point_id, point)              → bool
firmware_fingerprint(metadata)                     → dict
clean_string(text)                 → str
apply_divisor(raw, divisor)        → str
reverse_divisor(display, divisor)  → int
create_entity_id(point_id)        → str
parse_description_mapping(desc)   → dict | None
"""

import logging
import math
import re

log_detection = logging.getLogger("nibe.detection")


# ============================================================================
# ENTITY MODES
# ============================================================================
#
# Named groups of point IDs. "all" uses None as sentinel (replaced at runtime
# with the full discovered point list). "none" is an empty frozenset.

ESSENTIAL_POINTS = frozenset(
    {
        4,
        57,
        599,
        781,
        832,
        834,
        993,
        994,
        997,
        2491,
        2494,
        2495,
        2496,
        2497,
        2505,
        2766,
        2767,
        2792,
        3095,
        3096,
        3098,
        3170,
        3667,
        3671,
        4603,
        4604,
        5025,
        5033,
        5034,
        5035,
        5036,
    }
)

UPLINK_POINTS = ESSENTIAL_POINTS | frozenset(
    {
        1758,
        1708,
        121,
        2695,
        54,
        4651,
        4821,
        1838,
        2471,
        2472,
        2688,
        992,
        835,
        836,
        837,
        838,
        840,
        841,
        22268,
        842,
        843,
        845,
        3097,
        3353,
        2453,
        14987,
        2509,
        2527,
        1766,
        4084,
        3825,
        6138,
        6139,
        2506,
    }
)

ADVANCED_POINTS = UPLINK_POINTS | frozenset({8034, 1021, 6984, 3846, 3706, 4969, 4970})

# Points referenced in menu_structure.yaml — the full set needed to render
# the Nibe Menus dashboard. This is the "menus" mode's point set; enabling
# happens via EntityManager.apply_mode(), same as every other mode.
#
# Set to None here as a sentinel — populated at startup from menu_structure.yaml
# by generate_nibe_mqtt.main() calling nibe_lovelace.build_menu_points() and
# storing the result into MODES['menus']. This eliminates the dual-maintenance
# problem where the frozenset and the YAML could silently diverge, causing
# dashboard cards for points that were never enabled (Spook ghosts) or
# enabled points with no corresponding dashboard card.
#
# Tests that need a concrete set patch MODES['menus'] directly.
MENU_POINTS: frozenset[int] = frozenset()  # populated at startup — do not use at import time

MODES = {
    "essential": ESSENTIAL_POINTS,
    "monitoring": UPLINK_POINTS,
    "advanced": ADVANCED_POINTS,
    "menus": MENU_POINTS,  # also gates Lovelace menu dashboard provisioning
    "all": None,  # sentinel — replaced with full point list at runtime
    "none": frozenset(),
}


# ============================================================================
# STATIC LOOKUP TABLES
# ============================================================================


def _numbered(labels: dict[int, str], lo: int, hi: int) -> dict[int, str]:
    """Every value lo..hi, with its known label or else the plain number:
    for a setting whose list of functions is only partly known, so that a
    value nobody has named yet stays a choice instead of making the select
    unavailable."""
    return {value: labels.get(value, str(value)) for value in range(lo, hi + 1)}


# Controller display languages (menu 4.9, point 3745), numbered and spelled
# as the controller's own menu shows them (checked on a live controller):
# Český, Russkiy, Ukrayinska and Bǔlgarski are NIBE's spellings, not the
# languages' usual self-names. Firmware 4.14.6 added 25–30, read on the
# controller one by one (Greek in its own letters, as the controller shows
# it). The REST
# metadata declared 0–25 when these were read and declares 0–31 in a 4.15
# dump, so the select's range comes from the values read rather than from
# the metadata.
#
# MULTI-PLACE UPDATE: the `language` option in config.yaml's schema (used to
# set the REST API's Accept-Language header, a separate feature from this
# select) is a hand-maintained BCP-47-code mirror of this list. Adding a
# language here means also adding its code there, and the other way round —
# config.yaml is static and cannot derive its dropdown from this dict.
LANGUAGES: dict[int, str] = {
    0: "English",
    1: "Svenska",
    2: "Deutsch",
    3: "Français",
    4: "Español",
    5: "Suomi",
    6: "Lietuvių",
    7: "Český",
    8: "Polski",
    9: "Nederlands",
    10: "Norsk",
    11: "Dansk",
    12: "Eesti",
    13: "Latviešu",
    14: "Russkiy",
    15: "Italiano",
    16: "Magyar",
    17: "Slovenščina",
    18: "Türkçe",
    19: "Hrvatski",
    20: "Română",
    21: "Íslenska",
    22: "Slovenčina",
    23: "Ukrayinska",
    24: "Bǔlgarski",
    25: "Srpski",
    26: "Ελληνικά",
    27: "Português",
    28: "Føroyskt",
    29: "Shqip",
    30: "Bosanski",
}


# AUX input and output functions (menu 7.4), wording and numbers as an S1155
# shows them (GitHub issue #82). The numbers agree with NIBE's own "AUX from
# Modbus" function IDs (M12676), and the output's with that document's list
# for the SMO S40's AUX relays. Which functions a controller offers depends
# on its accessories and firmware, so the lists aren't complete.
AUX_INPUT_FUNCTIONS: dict[int, str] = {
    0: "Not used",  # an input with no function, as an S1155's menu 7.4 shows it
    1: "Temp. more hot water",
    2: "External adjustment",
    3: "Block additional heat",
    4: "Block compressor",
    6: "Block heating",
    12: "Hot water top (BT7)",
    13: "Brine monitor",
    14: "Activate brine pump",
    19: "Tariff blocking (NO)",
    20: "SG ready A",
    21: "SG ready B",
    22: "External alarm (NC)",
    23: "External alarm (NO)",
    27: "Ret tmp (BT71)",
    34: "Block hot water",
    41: "Act. dmnd. mode small",
    44: "Press. switch climate syst.",
    48: "Hot water start (BT5)",
    49: "Ext. temp. sensor (BT37.1)",
    50: "Ext. temp. sensor (BT37.2)",
    56: "Level monitor brine NC",
    57: "Level monitor brine NO",
    58: "Activate heating",
    62: "Ext. temp. sensor (BT37.3)",
    63: "Ext. temp. sensor (BT37.4)",
    64: "Ext. temp. sensor (BT37.5)",
    65: "Ext. temp. sensor (BT37.6)",
    66: "External power limiting",
    67: "Flow monitor, brine NC",
    68: "Tariff blocking (NC)",
}
AUX_OUTPUT_FUNCTIONS: dict[int, str] = {
    0: "Alarm outp.",
    1: "Groundwater pump",
    3: "HW circulation",
    4: "Ext. HM pump",
    5: "Not used",
    6: "External HW div valve",
    13: "Holiday",
    18: "Away mode",
    20: "Cool. mode ind. w delay",
    31: "Modbus contr of AUX outp",
    32: "External dehumidifier",
}
# Input AUX1–9 and "AUX from Modbus" (the function its value 2741 switches).
AUX_INPUT_POINTS = (3958, 3957, 3956, 3955, 3954, 4713, 55035, 55036, 55037, 22070)

VALUE_MAPPINGS: dict[str, dict[int, dict]] = {
    "input": {
        # ── Entries below have NO description field in the firmware ───────────
        # All other enum mappings are parsed dynamically from the firmware's
        # own description field (e.g. "0 = Off, 1 = On") by parse_description_mapping().
        # Only registers where the firmware provides no description are hardcoded here.
        # Priority / operating mode — no firmware description
        1758: {10: "Off", 20: "Hot water", 30: "Heating", 40: "Pool", 60: "Cooling"},
        1762: {10: "Off", 20: "Opening", 30: "Closing"},
        1763: {10: "Off", 20: "Opening", 30: "Closing"},
        1764: {0: "Inactive", 10: "Off", 20: "Opening", 30: "Closing"},
        # Climate system 1 read 0 for three days on an S1155 whose climate
        # system 1 has no mixing valve: 0 as 1764 labels it.
        1765: {0: "Inactive", 10: "Off", 20: "Opening", 30: "Closing"},
        # Oper. mode shunt climate system 5-8 (input registers 129-132): the
        # same codes as 1762-1764 — on an S1155 all of 2-8 read 10 / 30 and
        # switched at the same moments (73 changes each in 7 days, all in the
        # same minute as 1764), but
        # 242-245 had no labels.
        **{
            pid: {0: "Inactive", 10: "Off", 20: "Opening", 30: "Closing"}
            for pid in (242, 243, 244, 245)
        },
        1766: {10: "Off", 20: "Active", 30: "Passive", 40: "Opening", 50: "Closing"},
        # Operating mode PV panels — no firmware description. The same
        # four-state encoding as the SG Ready status (3260); labels as
        # yozik04/nibe PR #325 maps this register for an SMO S40 on 4.13.12.
        # 10 and 40 observed on hardware (issue #29: PV steering off / on);
        # 20 and 30 not yet observed.
        1021: {10: "Normal", 20: "Block", 30: "Low price", 40: "Boost"},
        # Operating mode (Smart Price Adaption) — no firmware description.
        # 10/30 confirmed empirically across two independent installations:
        # GitHub issue #35 reported 10 with SPA confirmed off (point 4789 read
        # 0), and a separate installation with SPA confirmed active (point
        # 4789 read 1) observed 30. See GitHub issue #35 and #29 for the same
        # multiple-of-ten encoding on a different register (1021/579). The
        # controller's menu 4.2.5 words them Inactive / Active; 20 reads
        # "No data" there, not observed.
        3292: {10: "Inactive", 20: "No data", 30: "Active"},
        # Frost protection heat exchanger, heat pumps 1-8 — no firmware
        # description. Mapping inferred by analogy with this same
        # manufacturer's outdoor-unit "Defrost" registers (e.g. modbus
        # registers 1763/1777/1791/1805), which share the identical 0/1/2
        # domain and are officially documented as Off/Active/Passive — not
        # independently confirmed against these specific registers. See
        # GitHub issue #35.
        632: {0: "Off", 1: "Active", 2: "Passive"},
        633: {0: "Off", 1: "Active", 2: "Passive"},
        634: {0: "Off", 1: "Active", 2: "Passive"},
        635: {0: "Off", 1: "Active", 2: "Passive"},
        636: {0: "Off", 1: "Active", 2: "Passive"},
        637: {0: "Off", 1: "Active", 2: "Passive"},
        638: {0: "Off", 1: "Active", 2: "Passive"},
        2804: {0: "Off", 1: "Active", 2: "Passive"},
        # Protection mode (EB101) — no firmware description. 0 = Off is shown
        # by the controller's menu 3.1.8.1; 1 = Active is borrowed from the
        # outdoor unit's defrost registers (3098 for EB101) and not observed
        # (the reference installation reads 0). There is no value 2: the
        # menu offers two states.
        3097: {0: "Off", 1: "Active"},
        # ACS (Active Cooling System): 3 is Passive, 5 to 7 are Active and
        # every other value up to 8 is Off (value list of firmware 4.15; an
        # SMO S40 with ACS switched off reads 0).
        2701: {
            0: "Off",
            1: "Off",
            2: "Off",
            3: "Passive",
            4: "Off",
            5: "Active",
            6: "Active",
            7: "Active",
            8: "Off",
        },
        # Status (compressor) — an S1155 reads 3, Running
        23675: {1: "Preheating", 2: "Waiting", 3: "Running", 4: "Off", 5: "Defrost", 6: "Off"},
        2702: {10: "Off", 20: "Opening", 30: "Closing"},
        2703: {10: "Off", 20: "Opening", 30: "Closing"},
        # On/Off status — no firmware description
        1838: {0: "Off", 1: "On"},
        2045: {0: "Closed to pool", 1: "Open to pool"},
        2046: {0: "Closed to pool", 1: "Open to pool"},
        3141: {0: "Off", 1: "On"},
        3146: {0: "Closed", 1: "Open"},
        3147: {0: "Off", 1: "On"},
        3149: {0: "Off", 1: "On"},
        3151: {0: "Off", 1: "On"},
        22077: {0: "Off", 1: "On"},
        # Alarm — no firmware description
        1709: {0: "No alarm", 1: "Active alarm"},
        # SG Ready operating mode, NIBE's own names for the four states. Each
        # one confirmed on an S1155 by switching its SG Ready inputs A/B
        # through open/closed (GitHub issue #82): normal 10, blocking 20,
        # low price 30, overcapacity 40. The labels used to be the yozik04/
        # nibe library's (Normal/High Price, Low Price, Free Electricity).
        3260: {10: "Normal", 20: "Blocking", 30: "Low price", 40: "Overcapacity"},
        # All sub units operating prio (an input register). Values as observed
        # on a live controller, in step with its other status entities;
        # hot water and pool weren't observable there and stay raw numbers.
        # On a standalone S1155 (ground source, own compressor EB100) it read
        # 0 for six weeks through every heating and hot water run, so it
        # does not follow a unit's own compressor there.
        56150: {0: "Idle", 1: "Heating", 2: "Cooling"},
        # Current hot water mode controlled by (input register 137) — no
        # firmware description. Observed on an S1155 over six weeks (Oct–Nov
        # 2026, 1-min samples), each value against what was happening:
        # 0 with hot water mode Large selected (5975 min), 1 with Smart
        # control (18340 min), 3 for every periodic increase — each one began
        # when "Date, periodic hot water" (2685) moved on to the next date and
        # lifted BT7 to ~57 °C —, 5 only while an AUX input set to "Temp.
        # more hot water" was closed (2459 min, never otherwise), 10 while an
        # AUX input set to "Block hot water" was closed (38361 min against 15
        # with it open). 7 and 15 were seen for 1-4 minutes and stay numbers.
        250: {
            0: "Hot water mode",
            1: "Smart control",
            3: "Periodic increase",
            5: "Temp. more hot water (AUX)",
            10: "Blocked (AUX)",
        },
        # Current hot water mode (input register 1038; the firmware's title
        # says "without SPA/SC") — no firmware description. Same S1155 data
        # as 250: 0/1/2 follow the Small/Medium/Large encoding of the hot
        # water demand setting (3697; 0/1 while Smart control picks, 2 with
        # Large), 3 during every periodic increase, -1 whenever hot water was
        # blocked through an AUX input (250 = 10).
        1777: {-1: "Blocked", 0: "Small", 1: "Medium", 2: "Large", 3: "Periodic increase"},
        # Labels from the myUplink cloud API's own option list for these
        # points (enumValues), which uses the same point ids. 10897 and
        # 14952 aren't in the reference dump: they appear only under
        # conditions not met when it was taken.
        55000: {
            10: "Off",
            20: "Hot water",
            25: "Ext. hot water",
            30: "Heating",
            40: "Pool",
            41: "Pool 2",
            50: "Transfer",
            60: "Cooling",
            71: "Energy storage",  # firmware 4.15 value list
        },  # Priority
        10897: {-1: "Calibration", 0: "Off", 1: "On"},  # Charge pump (EB101-GP12)
        14952: {
            0: "Off",
            1: "Heating",
            2: "Cooling",
            3: "Hot water",
            4: "Pool",
            5: "Pool 2",
            6: "Preheating",
        },  # Operating priority (EB101-EP14)
    },
    "holding": {
        # AUX functions (menu 7.4) — see AUX_INPUT_FUNCTIONS.
        **{pid: _numbered(AUX_INPUT_FUNCTIONS, 0, 69) for pid in AUX_INPUT_POINTS},
        3959: _numbered(AUX_OUTPUT_FUNCTIONS, 0, 33),  # Output AUX1 (relay AUX10)
        12463: _numbered(AUX_OUTPUT_FUNCTIONS, 0, 33),  # AUX relay (AUX11)
        # Language (menu 4.9) — see LANGUAGES.
        3745: _numbered(LANGUAGES, 0, 30),
        3976: {
            0: "Own setting",
            1: "Radiator",
            2: "Underfloor heating",
            3: "Radiator & Underfloor heating",
        },
        3751: {0: "Auto", 1: "Manual", 2: "Additional heat only"},
        4651: {0: "Intermittent", 1: "Auto"},
        4821: {0: "Intermittent", 1: "Auto"},
        4729: {0: "Intermittent", 1: "Auto"},
        4778: {0: "Manual", 1: "Auto"},
        # No firmware description for these either: options as the
        # controller's own menu lists them (language English), in that order,
        # verified on a live controller. Without a mapping they showed as bare
        # 0–2 numbers, and 4692 as a switch. (4085, the stepping mode, is
        # left a switch: the controller's menu shows it as one, "Binary
        # step", on meaning binary and off linear.)
        4692: {0: "Target temp", 1: "Delta temp"},  # Charging method
        # Brine pump, ground-source models (GitHub issue #82, an S1155):
        # 5482 is menu 7.1.2.7 "Pump speed brine", not 7.1.2.6 — the owner
        # saw it follow 7.1.2.7. 0 = Manual (its value while 7.1.2.7 was set
        # to Manual), 1 = Auto (the firmware default, Auto in the menu), so
        # 2 = Fixed delta. 3753 is 7.1.2.6, each value read off that menu.
        5482: {0: "Manual", 1: "Auto", 2: "Fixed delta"},  # Pump speed brine, operating mode
        # Operating mode, heating medium pump GP1 (menu 7.1.2.1): an S1155
        # offers Auto and Intermittent. 40 read while Auto was selected on the
        # display; 10 written through the API and kept (29.11.2026). The
        # older models' register for this setting (yozik04/nibe, 47138) uses
        # 10 Intermittent / 20 Continuous / 30 Economy / 40 Auto; the S1155's
        # menu shows neither 20 nor 30. It was a 10-40 number.
        3752: {10: "Intermittent", 40: "Auto"},
        # Holiday function status (menu 6.1): -1 with no holiday entered, and
        # still -1 with a future holiday entered and turned on (S1155,
        # 02.12.2026) — so it reports a holiday active now. Values while one
        # is active not yet seen.
        1948: {-1: "No active holiday"},
        3753: {
            10: "Intermittent",
            20: "Continuous",
            30: "10 days cont.",
        },  # Operating mode brine pump
        # Hot water demand (menu 2.2): each value read and written on an
        # S1155 (issue #82); the controller offers no 3.
        3697: {0: "Small", 1: "Medium", 2: "Large", 4: "Smart control"},
        # More hot water (menu 2.1): the duration, in hours. Declares a
        # degenerate range (no firmware description), so it showed as a
        # -100..100 number. Each value read off the menu on an S1155
        # (28.11.2026; 0 when switched off), and 3 and 6 written through the
        # API and kept. Only outside hot water demand Large: there the menu is
        # locked and a write is accepted but dropped (known-firmware-quirks).
        4564: {0: "Off", 3: "3 h", 6: "6 h", 12: "12 h", 24: "24 h", 48: "48 h"},
        # Blocking actions, ERS 3-8: the firmware 4.15 value list gives 0 Off,
        # 1 Blocked, 2 Level monitor. The ERS installer manuals give the same
        # order for the unit's own menu (5.3.12) and level monitor as the
        # default; the REST default of all six points is 2. The order of the
        # 7.2.11 range text ("Level monitor / Blocked / Off") is not the value
        # order.
        7022: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 3)
        7023: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 4)
        23141: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 5)
        23142: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 6)
        23143: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 7)
        23144: {0: "Off", 1: "Blocked", 2: "Level monitor"},  # Blocking actions (ERS 8)
        # Requested operating mode (SG Ready) — no firmware description; it
        # exists only while "Activate SG Ready via API" (10613) is on. It
        # requests one of the four states the SG Ready A/B contacts select,
        # so it carries their names as the installer manual's SG Ready
        # section gives them, the same labels as the status 3260. The order
        # was tested on a VVM S320 (issue #40): 0 gives status 20 (Blocking),
        # 1 gives 10 (Normal), 2 gives 30 (Low price), 3 gives 40
        # (Overcapacity).
        10614: {0: "Blocking", 1: "Normal", 2: "Low price", 3: "Overcapacity"},
        # Point 3260, the read-only SG Ready status: see the "input" table.
        # Heat pump type (point 2471): the series. The size is its own point,
        # 2472 (Compressor size), which the name adds; see nibe_system_detection.
        # The series is confirmed for 17 (S2125, read on a live system), 21
        # (two user reports of an F2050 and one of an F2040, both read as 21)
        # and 28 (F2120, one user report). S2060 (81) and S2061 (82) are
        # matched to the model name and have not been seen on a system yet.
        # Any other code shows as "unknown type N", so a report can add it.
        2471: {
            17: "S2125",
            21: "F2040/F2050",
            28: "F2120",
            81: "S2060",
            82: "S2061",
        },
        # Controller type (point 2527): the series, never the size. 40 is read
        # on a live system, 55 on an S1155's own module; 32 (VVM S320), 60
        # (S1156), 61 (S1256) and 76 (S735) come from user reports. The other
        # codes are matched to the model name and have not been seen on a system
        # yet. The heat pump codes of 2471 are not controller codes.
        2527: {
            32: "VVM S320",
            33: "VVM S325",
            40: "SMO S40",
            55: "S1155",
            56: "S1255",
            60: "S1156",
            61: "S1256",
            62: "S1157",
            63: "S1257",
            76: "S735",
            79: "VVM S330",
            80: "SVM S332",
            83: "VVM S500",
            85: "S1457",
            89: "SMO S50",
            94: "S1357",
            95: "VVM S200",
        },
        4790: {0: "Off", 1: "Comfort", 2: "Saving", 3: "Saving PLUS"},
        # Smart Price Adaption "Affect room temp cooling" (menu 4.2.5): the same
        # four choices as 4790 under other values. Every option selected on a
        # live controller (S40, 20.12.2026) and read back.
        4796: {0: "Off", 2: "Comfort", 6: "Saving", 8: "Saving PLUS"},
        # Smart Price Adaption "Area" (menu 4.2.5): the controller offers only
        # the choices of one market at a time, so no dropdown can mirror it
        # (a sensor, see ENTITY_TYPE_OVERRIDES). The code is part of a label
        # only where the firmware names two values alike (SE3, GER, PL); the
        # number is in the raw_value attribute. NL = 120 read on an SMO S40;
        # the rest is the firmware 4.15 list.
        4797: {
            10: "NO1",
            11: "NO2",
            12: "NO3",
            13: "NO4",
            14: "NO5",
            20: "SE1",
            21: "SE2",
            22: "SE3 (22)",
            23: "SE4",
            30: "FI",
            40: "DK1",
            41: "DK2",
            50: "EE",
            60: "LV",
            70: "LT",
            80: "AWAT1",
            81: "EAG1",
            82: "LINZ1",
            85: "AW1-DE",
            110: "BE",
            120: "NL",
            122: "AT",
            123: "FR",
            124: "PL (124)",
            125: "GER (125)",
            126: "DE-LU",
            127: "SE3 (127)",
            128: "PL (128)",
            129: "GER (129)",
        },
        # Smart Energy Source control method
        5269: {0: "Price per kWh", 1: "CO2"},
        # Time format
    },
}

# Labels for points whose register type and unit are not known here (they
# are not in the reference dumps), taken from the firmware 4.15 value list.
# Unlike VALUE_MAPPINGS they apply only where the controller reports an input
# register without a unit: a holding register would get text published into a
# number or switch entity, and a unit or state class on a text sensor makes
# Home Assistant reject every update. Anywhere else the point stays as it was,
# and a REST description that lists values is used before any of these
# labels. See _input_only_labels and get_value_mapping.
_BLOCKED_BY = {
    1: "Operating mode",
    2: "Tariff",
    4: "Schedule / holiday",
    255: "Other",
}
INPUT_ONLY_LABELS: dict[int, dict[int, str]] = {
    # Status compressor / operating priority (EP15), as 14952 and 55000
    14953: {
        0: "Off",
        1: "Heating",
        2: "Cooling",
        3: "Hot water",
        4: "Pool",
        5: "Pool 2",
        6: "Preheating",
        7: "Energy storage",
    },
    14954: {
        0: "Off",
        1: "Heating",
        2: "Cooling",
        3: "Hot water",
        4: "Pool",
        5: "Pool 2",
        6: "Preheating",
        7: "Energy storage",
        8: "Hot water",
    },
    # Status points; the same wording as the points above where it is the same
    # word. 6719 is left out: its two last states are abbreviated in the firmware.
    23677: {1: "Preheating", 2: "Waiting", 3: "Running", 4: "Off", 6: "Off"},
    25047: {0: "Inactive", 1: "Active", 2: "Blocked"},
    25364: {0: "Off", 1: "Blocked", 2: "Alarm", 3: "Active"},
    55027: {0: "Alarm", 1: "Alarm", 2: "Active", 3: "Off", 4: "Blocked", 5: "Off", 6: "Active"},
    28599: {0: "Undefined", 1: "Standby", 2: "Charging", 3: "Discharging"},
    1772: {10: "Off", 20: "Off", 30: "Passive", 40: "Off", 50: "Active", 60: "Off", 80: "Off"},
    1045: {0: "Inactive", 1: "Activates", 2: "Active", 3: "Deactivates", 4: "Forced control"},
    1944: {0: "Not active", 10: "Not active", 20: "Active", 30: "Active"},
    29670: {
        0: "None",
        10: "EEBUS",
        20: "AUX",
        30: "Scheduling",
        40: "Holiday",
        50: "REST API",
        60: "Solar PV",
    },
    4954: {0: "--", 1: "L1", 2: "L2", 3: "L3"},
    10732: {10: "Off", 20: "Hot water", 30: "Heating", 40: "Pool", 41: "Pool 2"},
    56688: {10: "Off", 20: "Hot water", 25: "Hot water", 30: "Heating", 40: "Pool", 41: "Pool 2"},
    21058: {0: "Off", 1: "Stopping", 2: "Active", 3: "Low flow", 4: "Cancelling"},
    23835: {
        1: "Preheating",
        2: "Waiting",
        3: "Running",
        4: "Off",
        5: "Defrost",
        6: "Compressor alarm",
    },
    21004: _BLOCKED_BY,
    21005: {**_BLOCKED_BY, 5: "Filter replacement", 6: "External power limiting"},
    22416: {
        **_BLOCKED_BY,
        0: "No",
        3: "Alarms",
        5: "Filter replacement",
        6: "External power limiting",
    },
    22446: {0: "No", 1: "Low outdoor temperature", 2: "High outdoor temperature"},
    4551: {
        0: "Not carried out",
        1: "Successful",
        2: "Waiting for hot water",
        3: "Active",
        4: "Waiting for compressor stop",
        5: "Unsuccessful",
    },
    33482: {0: "Not carried out", 1: "Successful", 2: "Unsuccessful", 3: "Active"},
    61575: {0: "Not connected", 1: "Connected", 2: "Limited connection"},
}

# How far a VALUE_MAPPINGS entry has been checked, published as the static
# `mapping` entity attribute and shown in the Entity Manager card, which
# asks owners to report what their controller shows for the last two:
#   confirmed — every value matched against a live controller, or stated
#               by the firmware's own description
#   partial   — some values confirmed, the others inferred or not known yet
#               (an unknown value shows as a plain number)
#   inferred  — no value confirmed: taken by analogy, from documentation,
#               or of unrecorded origin (the initial commit kept no sources)
# Only points whose labels Home Assistant actually shows are listed — sensors
# and selects. The 0/1 mappings of binary sensors (1838, 2045, 2046, 3141,
# 3146, 3147, 3149, 3151, 22077, 1709) are left out: HA shows on/off there.
MAPPING_STATUSES = ("confirmed", "inferred", "partial")
MAPPING_STATUS: dict[int, str] = {
    # Options read off a live controller's own menu (language English).
    4692: "confirmed",
    23675: "confirmed",  # firmware 4.15 value list; 3 (Running) seen on an S1155
    # Blocking actions ERS 3-8: firmware 4.15 value list, the ERS manuals'
    # setting range and the REST default (2 = level monitor) agree.
    7022: "confirmed",
    7023: "confirmed",
    23141: "confirmed",
    23142: "confirmed",
    23143: "confirmed",
    23144: "confirmed",
    # INPUT_ONLY_LABELS: the firmware 4.15 value lists, none seen live yet.
    4551: "confirmed",
    1045: "confirmed",
    1772: "confirmed",
    1944: "confirmed",
    4954: "confirmed",
    10732: "confirmed",
    23677: "confirmed",
    25047: "confirmed",
    25364: "confirmed",
    28599: "confirmed",
    29670: "confirmed",
    55027: "confirmed",
    56688: "confirmed",
    14953: "confirmed",
    14954: "confirmed",
    21004: "confirmed",
    21005: "confirmed",
    21058: "confirmed",
    22416: "confirmed",
    22446: "confirmed",
    23835: "confirmed",
    33482: "confirmed",
    61575: "confirmed",
    # 10 and 30 observed on hardware: 3292 on two installations (issue #35);
    # 20 (No data) is not observed.
    3292: "partial",
    # SG Ready request: the 0-3 order tested on real hardware (issue #35).
    10614: "confirmed",
    # The firmware's own description gives the order (0 = price).
    5269: "confirmed",
    # 0/1/2 observed on a live controller; hot water and pool not yet.
    56150: "partial",
    # Hot water mode status, observed on an S1155 (see VALUE_MAPPINGS);
    # 250's 7 and 15 not yet explained.
    250: "partial",
    1777: "partial",
    # Read and written on an S1155's own menus (GitHub issue #82).
    3697: "confirmed",
    # 40 = Auto read on an S1155's display; 10 = Intermittent kept when
    # written, its label from the older models' identical register.
    3752: "partial",
    # -1 seen with no holiday and with a future one; the active values not yet.
    1948: "partial",
    # Read off menu 2.1 on an S1155; 3 and 6 also written and kept.
    4564: "confirmed",
    3753: "confirmed",
    # Manual (0) seen on an S1155, Auto (1) its firmware default; Fixed
    # delta (2) by elimination, not yet seen (issue #82).
    5482: "partial",
    # Labels from the myUplink cloud API (enumValues). Seen on a live
    # controller, in step with 56150 and 1758: 55000 30 (Heating) and 60
    # (Cooling), 14952 1 (Heating), 10897 1 (On, the pump running).
    55000: "partial",
    10897: "partial",
    14952: "partial",
    # PV panels operating mode: 10 and 40 observed in issue #29 (ten
    # transitions over six days); 20 and 30 from yozik04/nibe PR #325.
    1021: "partial",
    # AUX functions: the values an S1155 offers, read off its menu 7.4
    # (issue #82); the others stay numbers.
    **dict.fromkeys(AUX_INPUT_POINTS, "partial"),
    3959: "partial",
    # The reference SMO S40's AUX11 reads 5, which its menu 7.4 shows as
    # "Niet gebruikt" — the S1155's numbering holds for this relay too.
    12463: "partial",
    # Language: 0-24 read off a live controller's menu, 25-30 (firmware
    # 4.14.6) by selecting each on the controller.
    3745: "confirmed",
    # SG Ready status: all four states switched through on an S1155
    # (issue #82; issue #40 had measured 10 and 30).
    3260: "confirmed",
    # Type codes: 2471 = 17 (S2125-12) and 2527 = 40 (SMO S40) read on a live
    # controller, 2527 = 55 on an S1155's own module EB100 (GitHub issue #82);
    # 21, 32, 60, 61 and 76 come from user reports, the rest is best-effort.
    2471: "partial",
    2527: "partial",
    # Priority: Off (10), Heating (30) and Cooling (60) confirmed against
    # 56150 over a day of a live controller's history, every change in step;
    # Hot water (20) and Pool (40) not observable there. Hot water (20)
    # confirmed on an S1155 (Oct–Nov 2026): in step with the diverter valve
    # QN10 (2002) in its hot water position for ~4800 min, both here and in
    # 55000, while "Used compressors hot water" (2706) read 1. Pool (40)
    # still unobserved.
    1758: "partial",
    # Frost protection, heat pumps 1-8: labels borrowed from the outdoor
    # unit's defrost registers, which share the 0/1/2 domain (CHANGELOG
    # 1.1.5). 2 = Passive confirmed on a live controller's menu 7.3.2.1 for
    # heat pump 1 (2804); the other seven are the same register family on
    # the same firmware. Off and Active not yet observed (Active is expected
    # in frost).
    632: "partial",
    633: "partial",
    634: "partial",
    635: "partial",
    636: "partial",
    637: "partial",
    638: "partial",
    2804: "partial",
    # Settings read on a live controller, HA and the controller's menu
    # agreeing. Two-option ones are confirmed by one value: 4651 = 1 = Auto
    # and 4821 = 0 = Intermittent, the same Intermittent/Auto mapping as
    # 4729 (4778 shows Manual / Auto in menu 7.1.2.3, checked on an SMO S40
    # on firmware 4.15). The manual lists "Auto, Intermittent",
    # the reverse of the values — a manual's listing order is not the
    # value order.
    4651: "confirmed",
    4729: "confirmed",
    4778: "confirmed",
    4821: "confirmed",
    # Every option selected on a live controller and matched in HA: SPA
    # "Affect heating" and "Affect room temp cooling" (menu 4.2.5), Operating
    # mode (menu 4.1) and Flow setting climate system (menu 7.1.6.2).
    4790: "confirmed",
    4796: "confirmed",
    # Area: NL (120) read on an SMO S40, the other values from the firmware
    # 4.15 list.
    4797: "partial",
    3751: "confirmed",
    3976: "confirmed",
    # Protection mode (EB101): defrost-family labels, unobserved.
    3097: "inferred",
    # Shunt and ACS states from the initial commit, which recorded no
    # evidence.
    1762: "inferred",
    1763: "inferred",
    1764: "inferred",
    1765: "inferred",
    242: "inferred",
    243: "inferred",
    244: "inferred",
    245: "inferred",
    1766: "inferred",
    2701: "confirmed",  # the firmware 4.15 value list covers 0 to 8
    2702: "inferred",
    2703: "inferred",
}


# Unitless sensors that are quantities — counts, sizes, speeds, raw sensor
# readings — graphed in Home Assistant as numbers (state class measurement).
# An allow-list, kept by id so it holds in every firmware language: the other
# unitless sensors are mostly codes (operating modes, statuses, alarm numbers,
# relay bitmasks), which read better as coloured state bars, and an unknown
# point keeps the bars too. The manual hourly prices (26817–26840) are left out: their
# format is undocumented and "no price" is the register maximum.
UNITLESS_QUANTITY_POINTS: frozenset[int] = frozenset(
    {
        # Available / docked / used compressors, per use.
        *range(666, 671),
        671,  # ... external control (S1155)
        2784,  # Docked compressors external control (S1155)
        1999,
        2000,
        2001,
        2059,
        2882,
        2706,
        2707,
        2708,
        2709,
        2729,
        # Active heat pumps
        2024,
        # Compressor size (EB101, EB100)
        2472,
        2528,
        # Compressor, number of starts (EB101, EB100; 1959 "Compressor
        # starter" on ground-source models, GitHub issue #82)
        2505,
        2561,
        1959,
        # BP4, unprocessed — per heat pump (EB100–EB108) and module (EP14/EP15)
        2883,
        2897,
        2911,
        2925,
        2939,
        2953,
        2967,
        2981,
        2995,
        3037,
        3051,
        3065,
        3079,
        3093,
        3107,
        3121,
        # Low-pr. sens, unprocessed
        3251,
        3254,
        3257,
        # fan speed
        3354,
        3357,
        3360,
        # Ext. add. heat active steps
        6717,
    }
)


# Running totals that only go up — operating hours and compressor starts —
# published with state class total_increasing, so a statistics graph can
# show the increase per day, week or month. Kept by id, like
# UNITLESS_QUANTITY_POINTS. Countdowns and per-program timers (time to
# start, floor drying ongoing time) are not totals and stay measurements.
TOTAL_INCREASING_POINTS: frozenset[int] = frozenset(
    {
        # Compressor, total time pool / pool 2 / cooling, per heat pump and module
        555,
        556,
        558,
        559,
        561,
        562,
        564,
        565,
        567,
        568,
        570,
        571,
        573,
        574,
        576,
        577,
        579,
        580,
        582,
        583,
        585,
        586,
        588,
        589,
        591,
        592,
        594,
        595,
        597,
        598,
        599,
        600,
        601,
        # Total op. time compr. cooling
        605,
        # Compressor, total time pool / pool 2, main unit (EP14)
        606,
        607,
        # Total run time additional heat
        1755,
        # On ground-source models (S1155, GitHub issue #82): compressor
        # starts, total and hot water run time, additional heat run time
        # for hot water.
        1959,
        1961,
        1963,
        1865,
        # Compressor, number of starts (EB101-EP14, EB100-EP14)
        2505,
        2561,
        # Compressor, oper. time, total / hot water (EB101-EP14, EB100-EP15, EB100-EP14)
        2506,
        2507,
        2544,
        2545,
        2562,
        2563,
        # Compressor, total time energy storage, main unit and heat pumps 1–8
        *range(25671, 25689),
    }
)


def is_unitless_quantity(point_id: int, point: dict) -> bool:
    """True for a UNITLESS_QUANTITY_POINTS sensor that has no value labels —
    a labelled sensor's state is text, and a state class would make HA
    reject every state as non-numeric."""
    return point_id in UNITLESS_QUANTITY_POINTS and get_value_mapping(point_id, point) is None


def mapping_status(point_id: int) -> str | None:
    """Return the MAPPING_STATUS entry for a point, or None — also for an
    entry that isn't one of MAPPING_STATUSES, so a typo in the table never
    reaches Home Assistant as an attribute value."""
    status = MAPPING_STATUS.get(point_id)
    return status if status in MAPPING_STATUSES else None


# Per-point entity type overrides — always wins over auto-detection.
# Key: point_id  Value: target HA entity type
#
# binary_sensor entries here are only needed for points that cannot be
# auto-detected by _is_auto_binary_sensor() — i.e. non-INPUT registers,
# non-u8 sizes, or writable points that happen to behave as on/off flags.
# INPUT register u8 status flags are classified automatically.
ENTITY_TYPE_OVERRIDES: dict[int, str] = {
    # ── Holding register shape corrections ────────────────────────────────────
    # Auto-detect uses register type + shape heuristics and gets these wrong:
    8052: "button",  # Start fan de-icing — trigger-only, not a number
    12392: "switch",  # Show outdoor temperature — 0/1 but auto-detects as number
    12393: "switch",  # Show indoor temperature — 0/1 but auto-detects as number
    3706: "switch",  # Periodic increase activated — persistent on/off, not a number
    8982: "switch",  # Away mode — max=0 in metadata (firmware quirk) so auto-detects as number
    8060: "switch",  # Defrost requested (EB101) — 0–1 holding register, but s8, so auto-detects as number
    # Block freq 1 / 2 activated (holding registers 943 / 942): the internal
    # compressor's blocked-frequency bands on an S1155 (menu 7.1.3.1); 0–1,
    # auto-detected as a number. The Modbus integration (yozik04/nibe,
    # registers 40944 / 40943) shows them as switches.
    4963: "switch",
    4964: "switch",
    # Automatic speed, heating medium pump GP1 (menu 7.1.2.2, on/off in the
    # S1155 manual): 0–1, but declared with unit "%", so auto-detects as a
    # 0–1 % number (ground-source models, GitHub issue #82).
    4798: "switch",  # ... hot water
    4799: "switch",  # ... heating
    4800: "switch",  # ... pool
    # Smart Price Adaption area (menu 4.2.5): which areas the controller
    # offers depends on the market, so a fixed dropdown would offer values it
    # does not. Shown by name, not written.
    4797: "sensor",
    # ── MODBUS_NO_REGISTER — would fall through to sensor/diagnostic without override ──
    32824: "switch",  # Power limitation activation
    32825: "number",  # Power limitation value — shown while 32824 is on
    # ── THS-10 accessory — auto-detects as number without override ────────────
    5110: "switch",  # Prevent condensation climate system 1
    5214: "switch",  # Limit humidity in the room, cooling climate system 1
    # ── Time-of-day registers — stored as seconds, shown as HH:MM ────────────
    3708: "time",  # Periodic increase start time
    12401: "time",  # HW circulation start time period 1
    12402: "time",  # HW circulation start time period 2
    12403: "time",  # HW circulation stop time period 1
    # ── Circulation pump (EB101) — auto-detects as switch (0/1 shape) ─────────
    4562: "switch",  # Manual heating medium pump speed (0=auto, 1=manual)
    # ── Binary sensors — values from firmware description ─────────────────────
    1820: "sensor",  # External block­ing
    1827: "sensor",  # Step controlled add. heat blocking
    2002: "sensor",  # Diver­ter valve hot water (QN10)
    # ── binary_sensor — non-INPUT or non-standard shape, cannot be auto-detected ──
    # Point 22077 is an s16 holding register, so _is_auto_binary_sensor() skips it.
    22077: "binary_sensor",  # AUX from Modbus
}

# Entity types that belong in the HA "config" category (writable controls).
CONFIG_ENTITY_TYPES: list[str] = ["switch", "number", "select", "button", "text", "time"]

# Per-point unit overrides.
# Key: point_id  Value: replacement unit string sent to HA.
UNIT_OVERRIDES: dict[int, str] = {
    4562: "",  # switch (0=auto, 1=manual) — firmware wrongly reports unit='%'
    50825: "%",  # THS-10 accessory point — firmware reports no unit but value is %
    # variableType=date registers — point 2685 ("Date, periodic hot water")
    # is the only known instance.  The raw integerValue is days since
    # 2010-01-01, and the sensor publishes it as a date (entity manager,
    # device_class date).  Confirmed on an S1155 (Nov 2026): raw 6179 read
    # through Modbus (register 31562) at the same time as 2026-12-02 here,
    # and the date is the NEXT periodic increase — it moved on by the 7-day
    # interval at the 00:45 start time each week, when the run started
    # (even when that run never reached its stop temperature).
    # variableType=time registers — formerly exposed as number with "s" unit.
    # Now exposed as HA time entities (HH:MM:SS), no unit needed.
    # Unit overrides below are intentionally removed; see ENTITY_TYPE_OVERRIDES.
    # Seconds of blank time left, charge pumps 1–8 (818–821 are pumps 8–5;
    # they used to be missing, so only pumps 1–4 showed a unit).
    818: "s",
    819: "s",
    820: "s",
    821: "s",
    822: "s",
    823: "s",
    824: "s",
    825: "s",
    1205: "DM",
    1206: "DM",
    1207: "DM",
    1208: "DM",
    1209: "DM",
    1210: "DM",
    1211: "DM",
    1212: "DM",
    1213: "DM",
    1214: "DM",
    1215: "DM",
    1216: "DM",
    1217: "DM",
    1218: "DM",
    1219: "DM",
    # DM start source, priority 1–5 smart energy source — the settings for
    # the start DM values above, which showed no unit.
    5294: "DM",
    5295: "DM",
    5296: "DM",
    5297: "DM",
    5298: "DM",
    # Firmware reports no unit; the unit is the one the installer menus give
    # (menu_structure.yaml), each one Home Assistant recognises.
    995: "bar",  # Pressure sensor, injection (EB101-BP11)
    849: "%",  # Degree of opening EEV (EB101)
    3282: "°C",  # Pool offset (SPA)
    3283: "°C",  # Cooling offset (SPA)
    4529: "°C",  # Cooling/heating sensor set point
    4685: "°C",  # Hot water compressors step difference
    3861: "h",  # Floor drying ongoing time
    4030: "min",  # More hot water, minutes remaining
    14314: "W",  # Available power (Solar PV, via Modbus)
    # Brine pump dT, current value and set point: the brine pump's own
    # temperature-difference control. The set point is the brine in/out
    # difference (BT10 - BT11) the pump aims for; the "current value" is the
    # deviation from it, (BT10 - BT11) - set point, exactly on an S1155
    # (Dec 2026, 681 samples while the pump ran). Both are temperature
    # differences; the firmware reports no unit, and °C as it reports for
    # its own brine pump delta-T setting (5481).
    3294: "°C",  # Brine pump dT, current value
    3295: "°C",  # Brine pump dT, set point value
}

# Per-point device_class overrides.
# Empty for now: its last entries (25165/25166, forced to "power") were
# removed once firmware started reporting the correct unit ('kW') itself,
# since map_device_class() already infers "power" unassisted from that
# unit via _UNIT_TO_DEVICE_CLASS. Kept as a mechanism for the next firmware
# metadata mistake that needs correcting this way.
DEVICE_CLASS_OVERRIDES: dict[int, str] = {}

# Device class per binary sensor point. A binary sensor's meaning can't be
# read from its metadata (a u8 0-1 input register is a pump running as much
# as a permission or a blocking), so a point is only listed once its 0/1
# meaning is confirmed. "Modbus doc" is NIBE's Modbus S-series document
# (reference-pdfs/Modbus_S-Series_TIF_EN_2608_M12676.pdf), which gives each
# register's states; "register name" is the firmware's own name for it
# (Modbus_Register_S-Series_official), for registers the document leaves out
# whose documented sibling has the same name. Any other binary sensor gets
# no class. The register number is the point's modbusRegisterID.
BINARY_SENSOR_DEVICE_CLASSES: dict[int, str] = {
    # Modbus doc: "Compressor status", register 1100, 0-off 1-on.
    1973: "running",  # Compressor status
    # Register name CompressorOnoff, as 1100's; firmware description
    # "1 = On, 0 = Off".
    2858: "running",  # Compressor status (EB100-EP15), register 1691
    2859: "running",  # Compressor status (EB100-EP14), register 1692
    # Modbus doc: "Hot water circulation (GP11)", register 1063, 0-off 1-on.
    1829: "running",  # Hot water circulation (GP11)
    # Modbus doc: "Ext. heat. medium pump (GP10)", register 1066, 0-off 1-on.
    1838: "running",  # External heating medium pump (GP10) status
    # Modbus doc (ECS): "Ext. heat. medium pump (GP10)", register 1825, 0-off
    # 1-on — register name HeatsystemVbp_1. The other climate systems'
    # registers are HeatsystemVbp_0, _2…_7.
    3141: "running",  # Climate system 2, register 1825
    3142: "running",  # Climate system 1 (HMP), register 1826
    3140: "running",  # Climate system 3, register 1824
    3139: "running",  # Climate system 4, register 1823
    304: "running",  # Climate system 5, register 159
    303: "running",  # Climate system 6, register 158
    302: "running",  # Climate system 7, register 157
    301: "running",  # Climate system 8, register 156
    # Modbus doc (Pool): "Circulation pump GP9/GP16", register 1828, 0-off
    # 1-on — register name PoolPump_0; pool 2's is PoolPump_1, firmware
    # description "1 = On, 0 = Off".
    3144: "running",  # Pool 1 pump status, register 1828
    3143: "running",  # Pool 2 pump status, register 1827
    # Modbus doc (PCS44): "Passive cooling pump (GP13)", register 1833, 0-off 1-on.
    3149: "running",  # Passive cooling pump (GP13)
    # Modbus doc (AXC): "Circulation pump GP3", register 1835, 0-off 1-on.
    3151: "running",  # Oper. mode groundwater pump
    # Modbus doc (Pool): "Diverter valve QN19", register 1134, 0-closed to
    # pool 1-open to pool — register name PoolValve_0; pool 2's is PoolValve_1.
    2046: "opening",  # Pool 1 (QN19), register 1134
    2045: "opening",  # Pool 2 (QN19), register 1133
    # Modbus doc (ACS45): "Diverter valve QN12", register 1830, 0-closed 1-open.
    3146: "opening",  # ACS EQ1-QN12
    # Modbus doc: "Active alarm", register 2195, 0-No alarm 1-Active alarm.
    1709: "problem",  # Class 1 alarm
}

# Per-point divisor overrides — corrects a firmware self-reported divisor
# confirmed physically wrong, as opposed to UNIT_OVERRIDES above (which
# only corrects a displayed unit label, not the actual scale of the value).
DIVISOR_OVERRIDES: dict[int, int] = {
    # Production (PV Power): firmware declares divisor=1 (i.e. "the raw
    # value is directly in kW"), but the real physical scale is 10 W per
    # raw unit (raw x 10 = Watts = raw / 100 kW) — confirmed on a VVM S320
    # by comparing a written value against myUplink's own display for the
    # same PV inverter (GitHub issue #84): writing 17 (intended as 170 W)
    # showed as "17 kW" in HA while myUplink correctly read ~0.2 kW for the
    # same moment. Also declared divisor=1 on this project's own SMO S40
    # reference dump, so the bug is in the firmware's self-reported
    # metadata itself, not specific to one controller model.
    29258: 100,
}


def apply_divisor_override(point_id: int, metadata: dict) -> dict:
    """Return metadata with a corrected divisor for a point in
    DIVISOR_OVERRIDES, or the same dict unchanged otherwise.

    Must be applied wherever a fresh metadata dict enters the system —
    point discovery (EntityManager._index_point) and every bulk-fetch poll
    (EntityManager._fetch_bulk_data) — since the firmware resends its own
    (wrong) divisor on every single response. There is no one place
    downstream where patching a cached copy would stick; both entry points
    call this on every metadata dict they receive instead.
    """
    override = DIVISOR_OVERRIDES.get(point_id)
    if override is None or metadata.get("divisor") == override:
        return metadata
    return _patch_metadata(metadata, {"divisor": override})


# Key under which a patched metadata dict keeps the firmware's own values of
# the fields an override replaced, so firmware_fingerprint() can still tell
# when a firmware update changes them (e.g. NIBE fixing 3702's minimum).
FIRMWARE_ORIGINAL_KEY = "firmware_original"

# The fields of a point's metadata that describe the register itself: only a
# firmware update changes them. Titles depend on the language option and
# values change all the time, so neither is part of the fingerprint.
FINGERPRINT_FIELDS = (
    "modbusRegisterType",
    "modbusRegisterID",
    "variableSize",
    "minValue",
    "maxValue",
    "divisor",
    "unit",
)


def _patch_metadata(metadata: dict, changes: dict) -> dict:
    """A copy of metadata with changes applied, recording the replaced
    firmware values under FIRMWARE_ORIGINAL_KEY (the first override of a
    field wins, so re-applying an override keeps the firmware's value)."""
    originals = dict(metadata.get(FIRMWARE_ORIGINAL_KEY) or {})
    for field in changes:
        originals.setdefault(field, metadata.get(field))
    return {**metadata, **changes, FIRMWARE_ORIGINAL_KEY: originals}


def firmware_fingerprint(metadata: dict) -> dict:
    """The firmware's own FINGERPRINT_FIELDS for a point, with any value an
    override replaced put back."""
    fingerprint = {field: metadata.get(field) for field in FINGERPRINT_FIELDS}
    fingerprint.update(metadata.get(FIRMWARE_ORIGINAL_KEY) or {})
    return fingerprint


# Per-point raw minValue/maxValue overrides (None keeps the firmware's own),
# for a declared bound confirmed wrong — same reason as DIVISOR_OVERRIDES:
# it feeds both HA's number range and write_point's own range check.
RANGE_OVERRIDES: dict[int, tuple[int | None, int | None]] = {
    # Stop temperature HW periodic increase (the anti-legionella cycle):
    # declares minValue 55 with divisor 10, i.e. 5.5 °C — a factor of ten
    # below the real 55 °C minimum (installer menu range 55 – 70 °C; the
    # live value in every reference dump is raw 550, that very minimum).
    3702: (550, None),
}


_NUMBER_FIELDS = (
    "divisor",
    "minValue",
    "maxValue",
    "change",
    "decimal",
    "intDefaultValue",
    "modbusRegisterID",
)
_TEXT_FIELDS = (
    "unit",
    "shortUnit",
    "variableSize",
    "variableType",
    "modbusRegisterType",
    "stringDefaultValue",
)


def typed_metadata(metadata: dict) -> dict:
    """``metadata`` without the fields whose value has the wrong type, as if
    the firmware hadn't sent them.

    A number that is text, null, a list, not finite, or a divisor that isn't
    positive, would raise wherever it is compared or divided — in every poll,
    for as long as it is served. The same dict is returned when nothing is
    wrong, so a clean reply costs nothing.
    """
    bad = [
        key
        for key in _NUMBER_FIELDS
        if key in metadata
        and not (
            isinstance(metadata[key], (int, float))
            and not isinstance(metadata[key], bool)
            and math.isfinite(metadata[key])
            and (key != "divisor" or metadata[key] > 0)
        )
    ] + [key for key in _TEXT_FIELDS if key in metadata and not isinstance(metadata[key], str)]
    if not bad:
        return metadata
    return {k: v for k, v in metadata.items() if k not in bad}


def apply_metadata_overrides(point_id: int, metadata: dict) -> dict:
    """typed_metadata, apply_divisor_override plus RANGE_OVERRIDES — call this
    wherever a fresh metadata dict enters the system (see
    apply_divisor_override)."""
    metadata = apply_divisor_override(point_id, typed_metadata(metadata))
    bounds = RANGE_OVERRIDES.get(point_id)
    if bounds is None:
        return metadata
    lo, hi = bounds
    if (lo is None or metadata.get("minValue") == lo) and (
        hi is None or metadata.get("maxValue") == hi
    ):
        return metadata
    changes = {}
    if lo is not None:
        changes["minValue"] = lo
    if hi is not None:
        changes["maxValue"] = hi
    return _patch_metadata(metadata, changes)


# Unit → HA device_class lookup (after _UNIT_NORMALISE has been applied).
_UNIT_TO_DEVICE_CLASS: dict[str, str] = {
    "°C": "temperature",
    "°F": "temperature",
    "K": "temperature",
    "Wh": "energy",
    "kWh": "energy",
    "MWh": "energy",
    "GWh": "energy",
    "TWh": "energy",
    "mW": "power",
    "W": "power",
    "kW": "power",
    "MW": "power",
    "GW": "power",
    "TW": "power",
    "mVA": "apparent_power",
    "VA": "apparent_power",
    "kVA": "apparent_power",
    "mvar": "reactive_power",
    "var": "reactive_power",
    "kvar": "reactive_power",
    "mA": "current",
    "A": "current",
    "µV": "voltage",
    "mV": "voltage",
    "V": "voltage",
    "kV": "voltage",
    "MV": "voltage",
    "Hz": "frequency",
    "kHz": "frequency",
    "MHz": "frequency",
    "GHz": "frequency",
    "cbar": "pressure",
    "mbar": "pressure",
    "bar": "pressure",
    "Pa": "pressure",
    "hPa": "pressure",
    "kPa": "pressure",
    "mPa": "pressure",
    "mmHg": "pressure",
    "inHg": "pressure",
    "psi": "pressure",
    "%RH": "humidity",
    "mL/s": "volume_flow_rate",
    "L/s": "volume_flow_rate",
    "L/min": "volume_flow_rate",
    "L/h": "volume_flow_rate",
    "m³/s": "volume_flow_rate",
    "m³/min": "volume_flow_rate",
    "m³/h": "volume_flow_rate",
    "s": "duration",
    "ms": "duration",
    "µs": "duration",
    "min": "duration",
    "h": "duration",
    "m/s": "wind_speed",
    "km/h": "wind_speed",
    "mph": "wind_speed",
    "kn": "wind_speed",
}

# Firmware unit variants → canonical HA unit strings.
# Units the firmware reports that Home Assistant does not accept for the device
# class they imply. Applied only when the unit is published (ha_unit), after the
# device class has been derived from the firmware's own unit: "%RH" gives
# "humidity", but HA accepts only "%" for that class. Generic, so every wireless
# unit's humidity point is covered whichever slot (point id) it occupies.
_HA_UNIT_ALIASES: dict[str, str] = {"%RH": "%"}

_UNIT_NORMALISE: dict[str, str] = {
    "days": "d",
    # Firmware mojibake: Latin-1 '°' mis-decoded as UTF-8 produces 'Â°'
    "Â°C": "°C",
    "Â°F": "°F",
    "Â°": "°",
    # Home Assistant's volume flow units spell litres with a capital L; the
    # firmware's "l/min" (58 "Flow sensor (BF1)") got no device class.
    "l/min": "L/min",
    "l/h": "L/h",
}

# Unit strings for which HA has no valid device_class.
_UNCLASSIFIABLE_UNITS: frozenset[str] = frozenset({"%", "DM", "rpm"})

# Title keyword → device_class rules (language-agnostic hardware codes only).
_SENSOR_KEYWORD_RULES: list[tuple] = [
    (
        (
            "bt1",
            "bt2",
            "bt3",
            "bt4",
            "bt6",
            "bt7",
            "bt10",
            "bt11",
            "bt12",
            "bt14",
            "bt16",
            "bt17",
            "bt20",
            "bt21",
            "bt22",
            "bt23",
            "bt24",
            "bt25",
            "bt26",
            "bt27",
            "bt28",
            "bt29",
            "bt50",
            "bt51",
            "bt57",
            "bt64",
            "bt65",
            "bt70",
            "bt71",
            "bt75",
            "bt76",
            "bt77",
            "bt81",
            "bt82",
            "bt83",
            "bt84",
        ),
        "temperature",
    ),
    (("bp1", "bp2", "bp3", "bp4", "bp5", "bp6", "bp7", "bp8", "bp9", "bp10", "bp11"), "pressure"),
]

# Cache for parse_description_mapping — firmware description strings are
# static for the bridge's lifetime.  Capped at 2000 entries to prevent
# unbounded growth on installations with very large register sets.
_description_mapping_cache: dict[str, dict | None] = {}
_DESCRIPTION_CACHE_MAX = 2000

# Point IDs for which an ENTITY_TYPE_OVERRIDES warning has already been
# logged this process lifetime.  Same one-shot-per-startup pattern as
# MqttDiscoveryPublisher._range_warnings_issued / _unit_override_warnings_issued
# in nibe_mqtt_publisher.py — detect_entity_type() is a pure module-level
# function with no instance to hold this state, so it lives at module level
# instead.  Capped defensively, though a real installation has at most a
# few thousand distinct points so this is unlikely to matter in practice.
_entity_type_override_warnings_issued: set = set()
_ENTITY_TYPE_WARNING_CACHE_MAX = 2000


# ============================================================================
# STRING / VALUE UTILITIES
# ============================================================================


def clean_string(text: object) -> str | None:
    """Normalise a Nibe API string for use as an HA entity title.

    Strips stray quotes, non-breaking spaces, and UTF-8 mojibake bytes that
    appear in some firmware versions, then collapses internal whitespace.
    """
    if not text or not isinstance(text, str):
        # Deliberate passthrough for a falsy/non-str input (e.g. None) — the
        # caller relies on getting back exactly what it passed in rather than
        # a coerced value, so the declared `str | None` return type is a
        # best-effort description of the common case, not a hard guarantee.
        return text  # type: ignore[return-value]
    cleaned = text.strip()
    # Case variants of these two characters are the same characters.
    # pragma: no mutate start
    cleaned = cleaned.replace("\u00c2", "").replace("\u00a0", " ")
    # pragma: no mutate end
    # U+00AD is the soft-hyphen inserted by Nibe firmware as an invisible
    # line-break hint.  It does not display but breaks substring search:
    # "exter\u00adn" does not match "extern".  Strip it entirely.
    cleaned = cleaned.replace("\u00ad", "")  # pragma: no mutate
    # Quote-stripping must run after mojibake removal above: a stray quote
    # next to a mojibake byte (e.g. '0"\u00c2') is not at the true string edge
    # until that byte is gone, so stripping quotes first can leave a
    # dangling quote that only a second clean_string() call would remove.
    cleaned = cleaned.strip().strip('"').strip("'")
    return " ".join(cleaned.split())


def clean_unit(unit: object) -> str:
    """Normalise a Nibe API unit string for display.

    Strips the same UTF-8 mojibake byte handled by clean_string (e.g.
    'Â°C' -> '°C' from a Latin-1 '°' mis-decoded as UTF-8), then applies
    _UNIT_NORMALISE for known full-string substitutions (e.g. 'days' ->
    'd'). This is the single source of truth for unit cleaning — earlier
    revisions had three independent ad-hoc implementations scattered
    across generate_nibe_mqtt.py (a direct '\\u00c2' strip in two places)  # pragma: no mutate
    and this module (a _UNIT_NORMALISE table lookup with no stripping),
    which could silently drift out of sync with each other. Always
    returns a string, never None, since an empty/missing unit is valid
    (many points are dimensionless).
    """
    if not unit or not isinstance(unit, str):
        return ""
    # Case variants of these two characters are the same characters.
    # pragma: no mutate start
    cleaned = unit.strip().replace("\u00c2", "").replace("\u00a0", " ")
    # pragma: no mutate end
    cleaned = " ".join(cleaned.split())
    return _UNIT_NORMALISE.get(cleaned, cleaned)


def ha_unit(unit: str) -> str:
    """The unit string to publish to Home Assistant for a resolved unit.

    Maps a firmware unit HA rejects for its device class to the one it accepts
    ("%RH" -> "%"); any other unit is returned unchanged. The device class is
    derived from the unmapped unit, so call this only for the published
    ``unit_of_measurement``.
    """
    return _HA_UNIT_ALIASES.get(unit, unit)


def apply_divisor(raw_value: int, divisor: int) -> str:
    """Convert a raw Nibe integer to its display string by applying the divisor.

    If divisor is 1 (or 0, treated as 1) the raw integer is returned as-is.
    Otherwise the result is rounded to the number of decimal places implied
    by the divisor (divisor=10 → 1 dp, divisor=100 → 2 dp, etc.) to avoid
    floating-point representation noise like 20.000000000000004.

    ``divisor=0`` is treated as ``divisor=1`` (no scaling) rather than raising
    ZeroDivisionError.  The Nibe API spec defines divisor as an integer with no
    documented minimum; firmware versions have been observed to emit 0 for
    dimensionless registers.  Treating 0 as 1 is the correct defensive default:
    it preserves the raw integer value and never silently corrupts data.
    """
    effective = divisor or 1
    if effective == 1:
        return str(raw_value)
    decimal_places = max(0, math.ceil(math.log10(effective)))
    return f"{raw_value / effective:.{decimal_places}f}".rstrip("0").rstrip(".")


def reverse_divisor(display_value: float, divisor: int) -> int:
    """Convert a user-supplied display value back to a raw Nibe integer.

    HA number entities send the human-readable (post-divisor) value.
    Multiply back by divisor and round to int before writing to the API.
    ``divisor=0`` is treated as ``divisor=1`` — see ``apply_divisor`` for
    the full rationale.
    """
    effective = divisor or 1
    return round(display_value * effective)


def create_entity_id(point_id: int) -> str:
    """Return the stable MQTT entity ID for a Nibe point.

    Uses only the numeric point ID so topic paths are language-agnostic
    and permanent regardless of firmware title changes.
    """
    return f"nibe_{point_id}"


# ============================================================================
# DESCRIPTION / VALUE MAPPING
# ============================================================================


def _split_mapping_part(part: str) -> tuple[str, str] | None:
    """Split one comma-separated segment of a firmware enum description on
    its key/value separator.

    Real firmware descriptions are not consistent about which separator a
    given register family uses: most use '=' ("0 = Off, 1 = Active"), but
    some (observed across all 4 shipped language dumps — en/de/nl/sv) use
    ':' instead ("0: Zones, 1: Climate system, 2: Profile"), and at least
    one register (point 22268, "Successful pump run" result code) mixes
    both separators within the *same* description string:
    "0 = Successful, 1: Low supply, 2: Low return, ...". '=' is tried
    first per-segment (not per-whole-string) so a mixed description like
    that one parses every pair correctly instead of silently dropping the
    ':'-separated ones. Returns None if the segment has neither separator
    (e.g. free text like "Bit position for zone", which carries no enum
    mapping at all).
    """
    sep = "=" if "=" in part else ":" if ":" in part else None
    if sep is None:
        return None
    left, right = part.split(sep, 1)
    return left.strip(), right.strip()


_PLAIN_INT = re.compile(r"-?[0-9]+")


def _plain_int(text: str) -> int | None:
    """The integer a description key spells, or None. Only a plain decimal
    integer counts, as the firmware writes keys ("0 = Off", "-1 = ..."):
    int() also accepts "+5", "1_0" and non-ASCII digits, which made a label
    like "+5" in "+5 = 5" read as the key."""
    return int(text) if _PLAIN_INT.fullmatch(text) else None


def parse_description_mapping(description: str | None) -> dict | None:
    """Parse a Nibe firmware enum description string into a {int: str} mapping.

    Handles both orderings used by different register families:
      "0 = Off, 1 = Active"   (integer on the left)
      "Auto = 0, Manual = 1"  (label on the left)
    and both key/value separators seen in the wild ('=' and ':' — see
    _split_mapping_part).

    Returns None if no parseable pairs are found.
    Results are cached — firmware descriptions are static for the bridge's lifetime.
    """
    if not description or ("=" not in description and ":" not in description):
        return None

    if description in _description_mapping_cache:
        return _description_mapping_cache[description]

    mapping = {}
    for part in description.split(","):
        pair = _split_mapping_part(part.strip())
        if pair is None:
            continue
        left, right = pair
        key = _plain_int(left)
        if key is not None:
            mapping[key] = right
        elif (key := _plain_int(right)) is not None:
            mapping[key] = left

    result = mapping if mapping else None
    if len(_description_mapping_cache) < _DESCRIPTION_CACHE_MAX:
        _description_mapping_cache[description] = result
    return result


def _lookup_manual_mapping(point_id: int) -> dict | None:
    """Return VALUE_MAPPINGS[<any register type>][point_id], or None.

    Checks *every* register-type sub-table, not just a single one named by
    a caller-derived register_type — that value can come back None or wrong
    when the caller's metadata dict is momentarily incomplete (e.g. a
    dynamic point's very first poll), and callers may cache whatever they
    get back on the first non-None result. If an incomplete register_type
    were allowed to skip straight to an inferior fallback, that inferior
    result (e.g. literal "price"/"co2" instead of the manual table's "Price
    per kWh"/"CO2") could get permanently cached and never reconsidered even
    once full metadata becomes available on a later poll. point_id is
    unique across VALUE_MAPPINGS's register-type sub-tables, so checking all
    of them is unambiguous regardless of what register_type resolves to.
    """
    for table in VALUE_MAPPINGS.values():
        manual = table.get(point_id)
        if manual:
            return manual
    return None


def _input_only_labels(point_id: int, point_data: dict) -> dict[int, str] | None:
    """INPUT_ONLY_LABELS[point_id] where it is safe to use, else None.

    Safe means the metadata does not say holding register and gives no unit.
    Metadata that is missing altogether (a first poll, a caller without the
    point) counts as safe: it is the same as for the other tables, and a
    later full poll never needs to undo a label.
    """
    labels = INPUT_ONLY_LABELS.get(point_id)
    if not labels:
        return None
    metadata = point_data.get("metadata") or {}
    if metadata.get("modbusRegisterType") == "MODBUS_HOLDING_REGISTER" or metadata.get("unit"):
        return None
    return labels


# Compressor restrictions (point 661, a read-only u32): a bitmask of the reasons
# the compressor is limited, one named bit each, from the firmware 4.15 value
# list. Bits 8, 64 and 512 are named in some variants of that list and read
# "No limitations" in another, so they have no name here and show as a number.
COMPRESSOR_RESTRICTIONS_POINT = 661
COMPRESSOR_NO_LIMITS_LABEL = "No limitations"
COMPRESSOR_LIMIT_BITS: dict[int, str] = {
    1: "Inverter",
    2: "Low brine temperature",
    4: "High phase current",
    16: "High discharge temperature",
    32: "Low evaporator temperature",
    128: "Brine flow",
    256: "Low pressure BP8",
    1024: "Low brine inlet temperature",
    2048: "Low pressure frost protection",
    16384: "External power limiting",
}


def decode_compressor_limits(raw_value: int) -> tuple[list[str], int]:
    """The named limits set in a compressor restrictions value, lowest bit
    first, and the bits that have no name (0 when every set bit is named)."""
    names = [label for bit, label in COMPRESSOR_LIMIT_BITS.items() if raw_value & bit]
    unnamed = raw_value & ~sum(COMPRESSOR_LIMIT_BITS)
    return names, unnamed


def get_value_mapping(point_id: int, point_data: dict) -> dict[int, str] | None:
    """Return a {raw_int: label_str} mapping for a point, or None.

    Lookup order:
      1. _lookup_manual_mapping(point_id) — manual table (takes precedence).
      2. parse_description_mapping(point_data['description']) — firmware-provided enum.
      3. INPUT_ONLY_LABELS — only for an input register without a unit.
    """
    manual = _lookup_manual_mapping(point_id)
    if manual:
        return manual

    # The controller's own description lists the values in the language it was
    # asked for, which a table of ours cannot; INPUT_ONLY_LABELS is the
    # fallback for a point whose description lists none.
    described = parse_description_mapping(point_data.get("description"))
    if described:
        return described

    return _input_only_labels(point_id, point_data)


def get_entity_options(
    point_id: int,
    description: str,
) -> list[str]:
    """Return the ordered list of option labels for a select entity.

    Returns an empty list when no options can be determined.
    """
    mapping = _lookup_manual_mapping(point_id)

    if mapping:
        # A label may stand for several values (2471 shows the series for
        # codes whose size is unconfirmed); an option list names each once.
        labels = list(dict.fromkeys(text for _, text in sorted(mapping.items())))
        # One label (1948 knows only "No active holiday") is no dropdown.
        return labels if len(labels) >= 2 else []

    # Pairs separated by commas, each "value = label" or "value: label" (see
    # _split_mapping_part for why both); fewer than two is no option list.
    options: list[str] = []
    for part in description.split(","):
        pair = _split_mapping_part(part.strip())
        if pair is None:
            continue
        left, right = pair
        text = right if _plain_int(left) is not None else left
        if text and text not in options:
            options.append(text)
    return options if len(options) >= 2 else []


# ============================================================================
# ENTITY TYPE DETECTION
# ============================================================================


# Registers the bridge never writes, whatever their register type — DOCS.md
# "Intentionally Unexposed Registers" explains each group. Exposed as
# read-only sensors. This used to rest on the firmware's isWritable flag,
# which is not relied on (see is_writable_point) and never covered 55884 or
# the manual hourly prices at all.
SAFETY_READ_ONLY_POINTS: frozenset[int] = frozenset(
    {
        # Block new compressor — responds only during an active system event.
        55749,
        # More hot water, minutes remaining — the controller answers every
        # write with HTTP 400 (S1155, 28.11.2026); isWritable is false too.
        4030,
        # Reset alarm — the controller answers a write of 1 with HTTP 400
        # "Bad request" while an alarm is active (S1155, 18.12.2026);
        # isWritable is false too. The Management "Reset Alarms" button (the
        # controller's alarm service) clears alarms instead.
        3478,
        # Inverter fault reset, Initiate inverter, Force initiated inverter —
        # trigger registers with no declared range (shown as -100..100
        # numbers). A deliberate safety choice, not a finding that they aren't
        # writable: what a write starts is undocumented and untested, and a
        # stray slider value could start an inverter action.
        257,
        4908,
        4909,
        # Activate forced control and Heat pump test silent mode (EB101), menu
        # 7.5.1.1 Test mode — service functions that run components regardless
        # of demand; misuse can damage the heat pump, so they stay on the
        # display (S1155 owner's call, 30.11.2026). 3754 was a switch.
        3754,
        22150,
        # Holiday function status — a status, not a setting: holidays (mode,
        # dates, name, on/off) are entered in menu 6.1 and none of that is an
        # API point (S1155, 02.12.2026). It was a -100..100 number.
        1948,
        # Max step internal additional heat — the controller's own maximum
        # step, shown as an info row in menu 3.1.9 that can't be changed (S40,
        # 20.12.2026, reads 3 as the API does); no setting for it in the firmware
        # menus.
        4084,
        # Set point value power — a direct compressor power request with no
        # firmware timeout, kept across power cycles.
        55884,
        # Manual electricity price per hour, 00:00–24:00 (menu 4.2.5.1) — value
        # format undocumented.
        *range(26817, 26841),
    }
)


# Points where the register's own maximum means "never set": the manual
# hourly prices (menu 4.2.5.1) read 2147483647 for an hour nobody entered
# (DOCS.md, "Manual electricity price registers"). The size-based sentinels
# in the entity manager only cover the other end (-2147483648 for s32).
UNSET_AT_MAX_POINTS: frozenset[int] = frozenset(range(26817, 26841))
UNSET_MAX_VALUE = 2147483647


def is_writable_point(metadata: dict, point_id: int | None = None) -> bool:
    """Whether a point accepts writes, judged by its register type alone.

    The firmware's own isWritable flag isn't relied on: it follows the
    register type everywhere except 17 holding registers flagged false —
    among them 4064 "Oper. mode", which has a value mapping — so a control
    the user could see was refused by the bridge before the controller was
    even asked. (3478 "Reset alarm" is flagged too, and the controller does
    refuse it: it is in SAFETY_READ_ONLY_POINTS.)
    Input registers are read-only by definition; a holding register is
    writable, and the controller's own per-point write verdict ("modified"
    / "error: read only value", see write_point) has the final word. The
    REST-only points (MODBUS_NO_REGISTER: 32824, power limitation on/off,
    and 32825, its limit) are treated as writable too; a point without a
    register type is not. Judged
    per REST point: an input and a holding register can share a Modbus
    register number.
    """
    if point_id in SAFETY_READ_ONLY_POINTS:
        return False
    return metadata.get("modbusRegisterType") in ("MODBUS_HOLDING_REGISTER", "MODBUS_NO_REGISTER")


def meaningful_default(
    metadata: dict, point_id: int | None = None, mapping: dict | None = None
) -> int | None:
    """A writable holding setting's factory default (raw), or None when it
    has none worth comparing against: no default, no declared range
    (min == max), or a 0 default at a 0 minimum with a wider range — the
    firmware's placeholder, not a documented default — unless *mapping*
    (a select's options) names 0. The same rule the Nibe Menus dashboard
    uses for "default: X" (_build_point_defaults)."""
    if not is_writable_point(metadata, point_id):
        return None
    if metadata.get("modbusRegisterType") != "MODBUS_HOLDING_REGISTER":
        return None
    min_val = metadata.get("minValue", 0)
    max_val = metadata.get("maxValue", 0)
    default = metadata.get("intDefaultValue")
    if min_val == max_val or not isinstance(default, int) or isinstance(default, bool):
        return None
    if mapping and default in mapping:
        return default
    if default == 0 and min_val == 0 and max_val > 1:
        return None
    return default


def is_switch_candidate(metadata: dict) -> bool:
    """Return True if a holding register has the signature of a boolean on/off switch."""
    return all(
        [
            metadata.get("modbusRegisterType") == "MODBUS_HOLDING_REGISTER",
            metadata.get("unit", "") == "",
            metadata.get("variableSize") == "u8",
            metadata.get("minValue", 0) == 0,
            metadata.get("maxValue", 0) == 1,
            metadata.get("divisor", 1) == 1,
        ]
    )


def is_number_candidate(metadata: dict) -> bool:
    """Return True if the register has a physical unit, implying a numeric measurement."""
    # `or ''` covers an absent key and an explicit "unit": null alike.
    return bool((metadata.get("unit") or "").strip())


# ── Auto-detection support for binary_sensor (INPUT registers only) ───────────
#
# INPUT register u8 points with min=0, max≤1 and no unit are
# almost always on/off status flags. We auto-detect them as binary_sensor rather
# than requiring every flag to be listed in ENTITY_TYPE_OVERRIDES.
#
# Points that match the shape but are NOT binary sensors are listed explicitly
# in _BINARY_SENSOR_EXCLUSIONS by point ID. This is unambiguous and immune to
# soft-hyphen or title-translation quirks.

_BINARY_SENSOR_EXCLUSIONS: frozenset[int] = frozenset(
    {
        # Fan / pump speed registers — numeric RPM values, not flags
        765,
        766,
        1495,
        3354,
        3357,
        3360,
        # Time-count registers
        818,
        819,
        820,
        821,
        822,
        823,
        824,
        825,
        # Numeric codes and indices
        832,  # Alarm number from outdoor air heat pump (EB101)
        1511,  # Serial index (EB101)
        # Equipment type / size — numeric enum values
        2471,
        2472,  # Heat pump type + compressor size (EB101)
        2527,
        2528,  # Heat pump type + compressor size (EB100)
        # Step count
        6717,  # Ext. add. heat active steps
        # Firmware version register (a version number, not a flag)
        14987,  # Version, inverter (EB101)
        # Compressor count registers — value is 0..N, not a binary flag
        666,
        667,
        668,
        669,
        670,  # Available compressors (heating/HW/pool/cooling)
        671,  # Available compressors external control (S1155, issue #82)
        2784,  # Docked compressors external control (S1155, issue #82)
        1999,
        2000,
        2001,
        2059,
        2882,  # Docked compressors
        2706,
        2707,
        2708,
        2709,
        2729,  # Used compressors
        # Multi-state registers that happen to share the binary shape
        1758,
        55000,  # Priority (8-state)
        55335,  # EEV Control Mode (EB101) — multi-state valve control
        1760,  # Operating mode internal add. heat (4-state: off/step1/step2/step3)
        # Operating mode PV panels — 2-state {10,40} value domain, so the
        # VALUE_MAPPINGS length check alone can't tell it apart from a real
        # boolean; excluded explicitly. See GitHub issue #29.
        1021,
        # Operating mode (Smart Price Adaption) — 2-state {10,30} value
        # domain, same shape as 1021 above; excluded explicitly for the same
        # reason. See GitHub issue #35.
        3292,
        # Oper. mode shunt climate system 5-8 — same multiple-of-ten
        # operating-mode encoding as 1758/1762-1766/3292, but the firmware
        # gives no description text and no confirmed value domain, so no
        # VALUE_MAPPINGS entry is added; published as a plain sensor with the
        # raw integer value. See GitHub issue #35.
        242,
        243,
        244,
        245,
        # Fan status (EB101-EP14) — same undocumented multiple-of-ten shape.
        998,
        # Relay status — a bitmask of individual relay on/off states packed
        # into one integer (this manufacturer's step-controlled additional
        # heat can combine relays in on/off patterns for "binary stepping" —
        # see menu_structure.yaml), not a single boolean flag. modbusRegisterID
        # is 0 (unlike every other point), suggesting this is a synthetic
        # aggregate rather than one real Modbus register. Published as a
        # plain sensor with the raw integer; splitting it into individual
        # relay states is left to an HA-side template, since the bridge has
        # no way to know how many relays exist or what each bit means on a
        # given installation. See GitHub issue #35.
        24961,
    }
)


def _is_auto_binary_sensor(point: dict, metadata: dict) -> bool:
    """Return True if this INPUT register point should be auto-classified as
    binary_sensor based on its firmware shape and point ID.

    Criteria (all must hold):
      - variableSize == 'u8'
      - minValue == 0, maxValue <= 1
      - no unit
      - not writable (an input register — see is_writable_point)
      - point ID not in _BINARY_SENSOR_EXCLUSIONS
      - if in VALUE_MAPPINGS['input'], its values must be exactly 0 and 1
      - description (if present) has at most 2 enum pairs
    """
    if (
        metadata.get("variableSize") != "u8"
        or metadata.get("minValue") != 0
        or metadata.get("maxValue", 99) > 1
        or metadata.get("unit")
        or is_writable_point(metadata)
    ):
        return False

    point_id = point.get("variableId")
    if point_id in _BINARY_SENSOR_EXCLUSIONS:
        return False

    # If the point has a VALUE_MAPPINGS entry, it is ground truth: only a
    # mapping of exactly the values 0 and 1 is binary. 3+ states is a
    # multi-state sensor, and so is a 2-state mapping on other values (e.g.
    # 2701 ACS status, 3 = Passive / 7 = Active) — published as a
    # binary_sensor, its first real value would only get it reclassified.
    if point_id is not None:
        mapping = VALUE_MAPPINGS["input"].get(point_id) or _input_only_labels(
            point_id, {"metadata": metadata}
        )
        if mapping is not None and set(mapping) != {0, 1}:
            return False

    # More than two described options is an enum, not a boolean. Counted by
    # parse_description_mapping, which reads both separators the firmware
    # uses ('=' and ':', mixed within one string on 22268) — counting only
    # '=' let a 0–0 register described '0: A, 1: B, 2: C' pass as binary.
    return len(parse_description_mapping(point.get("description")) or {}) <= 2


def detect_entity_type(point: dict) -> tuple[str, str]:
    """Determine the HA entity type and category for a Nibe data point.

    Returns a (entity_type, entity_category) tuple.

    Resolution order:
      1. SAFETY_READ_ONLY_POINTS — never written: a read-only sensor.
      2. ENTITY_TYPE_OVERRIDES — explicit manual assignments win over the rest.
      3. _detect_holding_entity() — for MODBUS_HOLDING_REGISTER points.
      4. _detect_input_entity()   — for MODBUS_INPUT_REGISTER points.
      5. ("sensor", "diagnostic") — safe fallback for unknown register types.
    """
    metadata = point.get("metadata", {})
    point_id = point["variableId"]
    modbus_type = metadata.get("modbusRegisterType", "")

    if point_id in SAFETY_READ_ONLY_POINTS:
        return "sensor", "diagnostic"

    if point_id in ENTITY_TYPE_OVERRIDES:
        to_type = ENTITY_TYPE_OVERRIDES[point_id]
        category = "config" if to_type in CONFIG_ENTITY_TYPES else "diagnostic"
        if point_id not in _entity_type_override_warnings_issued:
            auto_type = _detect_type_without_override(point, metadata, modbus_type)[0]
            title = point.get("title") or f"Point {point_id}"
            # pragma: no mutate start
            log_detection.debug(
                "Point %d (%s): entity type overridden \u2014 auto-detect would use %r, using %r instead.",
                point_id,
                title,
                auto_type,
                to_type,
            )
            # pragma: no mutate end
            if len(_entity_type_override_warnings_issued) < _ENTITY_TYPE_WARNING_CACHE_MAX:
                _entity_type_override_warnings_issued.add(point_id)
        return to_type, category

    return _detect_type_without_override(point, metadata, modbus_type)


def _detect_type_without_override(point: dict, metadata: dict, modbus_type: str) -> tuple[str, str]:
    """The non-override branch of detect_entity_type, factored out so the
    override branch can compute 'what would auto-detect have said' (for the
    warning log) using the exact same dispatch logic, instead of a second,
    independently-maintained copy of it that could silently drift out of
    sync — the same class of bug the resolve_unit() consolidation fixed
    for unit handling.
    """
    if modbus_type == "MODBUS_HOLDING_REGISTER":
        return _detect_holding_entity(point, metadata)
    if modbus_type == "MODBUS_INPUT_REGISTER":
        return _detect_input_entity(point, metadata)
    return "sensor", "diagnostic"


def _detect_holding_entity(point: dict, metadata: dict) -> tuple[str, str]:
    """Classify a MODBUS_HOLDING_REGISTER point as a config entity.

    Detection priority:
      1. Special variableType (time/date/string) → dedicated HA types.
         NOTE: floating-point and binary variableType are in the API spec but
         not supported by this bridge — Nibe firmware uses integerValue+divisor
         for all numeric registers and no text or float writes are known.
      2. Manual VALUE_MAPPINGS entry → select.
      3. Firmware description with enum syntax → select.
      4. Switch shape (u8, 0–1, no unit) → switch.
      5. Has a physical unit → number.
      6. Default → number.
    """
    point_id = point["variableId"]
    var_type = metadata.get("variableType", "")

    # HA MQTT time/date entities require ISO strings; Nibe firmware
    # stores these as raw integers (seconds / packed date).  Map to
    # number so the values are usable in HA without format conversion.
    if var_type == "time":
        return "number", "config"
    if var_type == "date":
        return "number", "config"
    if var_type == "string":
        # pragma: no mutate start
        log_detection.debug(
            "Point %d has variableType='string' — text entities are not supported "
            "by this bridge. The point will be exposed as a text entity but "
            "write commands will not reach the controller.",
            point_id,
        )
        # pragma: no mutate end
        return "text", "config"
    # pragma: no mutate start
    var_size = metadata.get("variableSize", "")
    if var_type == "floating-point" or var_size in ("f4", "f8"):
        log_detection.debug(
            "Point %d has variableType='floating-point' / variableSize='%s' — "
            "native float registers are not supported by this bridge. "
            "Nibe firmware uses integerValue + divisor for all numeric values; "
            "if this point reads as zero or garbage, please report it.",
            point_id,
            var_size,
        )
        # Fall through — treat as a number using the integer+divisor path.
        # If the firmware genuinely returns a float here the value will be wrong,
        # but this is better than crashing or silently dropping the point.
    if var_type == "binary":
        log_detection.debug(
            "Point %d has variableType='binary' — binary_sensor classification "
            "cannot be determined from metadata alone; defaulting to switch. "
            "Add to ENTITY_TYPE_OVERRIDES if the correct type is known.",
            point_id,
        )
    # pragma: no mutate end

    if point_id in VALUE_MAPPINGS["holding"]:
        return "select", "config"

    # >=2 to match get_entity_options()'s own minimum — a single-pair
    # description would otherwise classify as "select" but then render
    # zero dropdown options (get_entity_options requires >=2 to return
    # anything), producing a genuinely empty select entity.
    if len(parse_description_mapping(point.get("description")) or {}) >= 2:
        return "select", "config"

    if is_switch_candidate(metadata):
        return "switch", "config"

    # pragma: no mutate start
    log_detection.debug(
        "Holding register %d: no explicit mapping or switch shape, defaulting to number", point_id
    )
    # pragma: no mutate end
    return "number", "config"


def _detect_input_entity(point: dict, metadata: dict) -> tuple[str, str]:
    """Classify a MODBUS_INPUT_REGISTER point as a diagnostic entity.

    binary_sensor is auto-detected for u8 INPUT registers that look like
    on/off status flags — see _is_auto_binary_sensor() for the full criteria.
    Points that cannot be auto-detected must be listed in ENTITY_TYPE_OVERRIDES.

    NOTE: floating-point and text variableType are not supported — see
    _detect_holding_entity for the full explanation.
    """
    point_id = point.get("variableId")
    var_type = metadata.get("variableType", "")

    # Read-only time/date registers — expose as sensor (raw integer).
    if var_type == "time":
        return "sensor", "diagnostic"
    if var_type == "date":
        return "sensor", "diagnostic"
    if var_type == "string":
        # pragma: no mutate start
        log_detection.debug(
            "Point %d has variableType='string' (input register) — "
            "Nibe firmware does not use text registers in practice. "
            "Exposing as a read-only sensor showing the raw integer value.",
            point_id,
        )
        # pragma: no mutate end
        return "sensor", "diagnostic"
    # pragma: no mutate start
    var_size = metadata.get("variableSize", "")
    if var_type == "floating-point" or var_size in ("f4", "f8"):
        log_detection.debug(
            "Point %d has variableType='floating-point' / variableSize='%s' "
            "(input register) — native float registers are not supported. "
            "Reading as integer+divisor; value may be incorrect.",
            point_id,
            var_size,
        )
        # Fall through to normal sensor path.
    # pragma: no mutate end

    if is_number_candidate(metadata):
        return "sensor", "diagnostic"

    # Auto-detect binary_sensor before VALUE_MAPPINGS and description checks —
    # a 2-state VALUE_MAPPINGS entry or a 2-pair description is still binary.
    if _is_auto_binary_sensor(point, metadata):
        # pragma: no mutate start
        log_detection.debug(
            "Input register %d: auto-classified as binary_sensor (u8, 0-1, no unit)", point_id
        )
        # pragma: no mutate end
        return "binary_sensor", "diagnostic"

    # Anything else — a mapped or described multi-state register too — is a
    # sensor; its labels come from get_value_mapping.
    # pragma: no mutate start
    log_detection.debug(
        "Input register %d: classified as sensor (no further classification)", point_id
    )
    # pragma: no mutate end
    return "sensor", "diagnostic"


# ============================================================================
# DEVICE CLASS MAPPING
# ============================================================================


def map_device_class(
    entity_type: str,
    unit: str,
    title: str | None,
) -> str | None:
    """Return the most appropriate HA device_class for an entity, or None.

    Only a sensor's class is derived (number always returns None by policy —
    HA unit validation is strict and assignment without a matching unit
    causes errors). A binary sensor's comes from BINARY_SENSOR_DEVICE_CLASSES,
    by point.

    Resolution for sensor:
      Pass 1 — unambiguous unit lookup via _UNIT_TO_DEVICE_CLASS.
      Pass 2 — keyword scan via _SENSOR_KEYWORD_RULES.
      When both resolve, the unit wins (ground truth for physical dimension).
    """
    if entity_type != "sensor":
        return None

    unit_clean = clean_unit(unit)
    title_lower = (title or "").lower()

    unit_class: str | None = None
    if unit_clean and unit_clean not in _UNCLASSIFIABLE_UNITS:
        unit_class = _UNIT_TO_DEVICE_CLASS.get(unit_clean)

    keyword_class: str | None = None
    for keywords, device_class in _SENSOR_KEYWORD_RULES:
        if any(kw in title_lower for kw in keywords):
            keyword_class = device_class
            break

    if unit_class:
        return unit_class  # unit is ground truth; wins over keyword
    if keyword_class:
        _UNITLESS_CLASSES = {"aqi", "date", "enum", "ph", "timestamp"}  # pragma: no mutate
        if not unit_clean and keyword_class not in _UNITLESS_CLASSES:
            return None  # class mandates a unit but none is present
        return keyword_class

    return None
