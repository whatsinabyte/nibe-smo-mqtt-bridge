"""
nibe_mqtt_publisher.py
======================
MqttDiscoveryPublisher — builds HA MQTT discovery configs and publishes them.

Responsibilities
----------------
- All MQTT topic string construction (single source of truth).
- Building and publishing HA discovery config payloads for every entity type.
- Publishing per-entity static attributes (point ID, Modbus register, etc.).
- Publishing per-point browser metadata for the frontend card.
- Publishing management-interface discovery configs.
- Publishing state updates (stats, alarm, device mode, start time, API health).

What this module does NOT do
-----------------------------
- No HTTP calls to the Nibe API.
- No entity lifecycle management (enable/disable tracking).
- No threading or concurrency primitives.
- No knowledge of the polling loop or startup sequencing.

Public surface
--------------
MqttDiscoveryPublisher(mqtt_client, device_info, device_id, device_name)
    .publish_entity_discovery(point, bulk_data, range_warnings_issued) → entity_info | None
    .publish_point_metadata(point)
    .publish_all_metadata(points)
    .publish_enabled_state(mqtt_enabled_points)
    Topic helpers (module-level):
        t_config, t_state, t_command, t_available, t_attributes, t_press
"""

import hashlib
import json
import logging
import threading
import time
from collections import deque
from collections.abc import Iterable
from enum import StrEnum
from typing import Any

import nibe_discovery_config as discovery_config
from nibe_entity_detection import (
    UNIT_OVERRIDES,
    apply_divisor,
    clean_unit,
    create_entity_id,
    get_value_mapping,
    ha_unit,
    is_unitless_quantity,
    mapping_status,
)
from nibe_system_detection import FALLBACK_MODEL
from nibe_utils import fmt_ts as _fmt_ts

# paho's MQTT_ERR_NO_CONN: the publish was refused because the client is not
# connected (the publisher takes any client, so it does not import paho).
_MQTT_ERR_NO_CONN = 4

log_mqtt = logging.getLogger("nibe.mqtt")
log_entities = logging.getLogger("nibe.entities")

# modbusRegisterType → the static `modbus_register_type` entity attribute.
_REGISTER_TYPE_ATTR: dict[str, str] = {
    "MODBUS_INPUT_REGISTER": "input",
    "MODBUS_HOLDING_REGISTER": "holding",
}

# ── Topic prefix constants ─────────────────────────────────────────────────────
_HA_BASE = "homeassistant"
# Subscriptions and prefix checks on Home Assistant's discovery topics, for the
# modules that read them. Topic strings are built only in this module.
HA_TOPIC_PREFIX = f"{_HA_BASE}/"
HA_CONFIG_WILDCARD = f"{_HA_BASE}/+/+/config"
HA_ALL_TOPICS_WILDCARD = f"{_HA_BASE}/+/+/+"
MQTT_PREFIX = "nibe/browser"


# ============================================================================
# TOPIC ENUMS  — single source of truth for every fixed MQTT topic string
# ============================================================================


# Every alert_type publish_bridge_alert is called with. The Bridge Alerts event
# entity lists them as its event_types, and Home Assistant does not say what it
# does with an event type outside that list, so a test holds the two together.
ALERT_TYPES = (
    "api_unreachable",
    "api_restored",
    "write_failed",
    "write_restored",
    "alarm_active",
    "alarm_cleared",
    "main_loop_error",
)


class MgmtTopic(StrEnum):
    """All fixed management-entity MQTT topics.

    Each member IS a plain string and can be passed directly anywhere a
    ``str`` is expected — no ``.value`` needed.  The enum prevents topic
    strings from drifting out of
    sync between ``publish_management_discovery()`` (where configs are published)
    and ``create_management_handlers()`` (where subscriptions are registered).

    Naming convention:
        <ENTITY_ID>_CONFIG   — retained discovery config topic
        <ENTITY_ID>_STATE    — retained state topic (read by HA)
        <ENTITY_ID>_SET      — command topic (HA → bridge)
        <ENTITY_ID>_PRESS    — button press topic (HA → bridge)
    """

    # ── Entity mode sensor (read-only — mode is config-level, restart-required) ──
    MODE_CONFIG = f"{_HA_BASE}/sensor/nibe_active_mode/config"
    MODE_STATE = f"{_HA_BASE}/sensor/nibe_active_mode/state"

    # ── Stats sensor ──────────────────────────────────────────────────────
    STATS_CONFIG = f"{_HA_BASE}/sensor/nibe_entity_stats/config"
    STATS_STATE = f"{_HA_BASE}/sensor/nibe_entity_stats/state"
    STATS_ATTRS = f"{_HA_BASE}/sensor/nibe_entity_stats/attributes"

    # ── Aid mode switch ───────────────────────────────────────────────────
    AID_CONFIG = f"{_HA_BASE}/switch/nibe_aid_mode/config"
    AID_STATE = f"{_HA_BASE}/switch/nibe_aid_mode/state"
    AID_SET = f"{_HA_BASE}/switch/nibe_aid_mode/set"

    # ── Smart mode select ─────────────────────────────────────────────────
    SMART_CONFIG = f"{_HA_BASE}/select/nibe_smart_mode/config"
    SMART_STATE = f"{_HA_BASE}/select/nibe_smart_mode/state"
    SMART_SET = f"{_HA_BASE}/select/nibe_smart_mode/set"

    # ── Active alarms sensor ──────────────────────────────────────────────
    ALARM_CONFIG = f"{_HA_BASE}/sensor/nibe_notifications/config"
    ALARM_STATE = f"{_HA_BASE}/sensor/nibe_notifications/state"
    ALARM_ATTRS = f"{_HA_BASE}/sensor/nibe_notifications/attributes"

    # ── Bridge alerts event entity (the BRIDGE_ALERT topic as an HA event) ──
    ALERTS_CONFIG = f"{_HA_BASE}/event/nibe_bridge_alerts/config"

    # ── Reset alarms button ───────────────────────────────────────────────
    ALARM_RESET_CONFIG = f"{_HA_BASE}/button/nibe_reset_alarms/config"
    ALARM_RESET_PRESS = f"{_HA_BASE}/button/nibe_reset_alarms/press"

    # ── Force poll button ─────────────────────────────────────────────────
    FORCE_POLL_CONFIG = f"{_HA_BASE}/button/nibe_force_poll/config"
    FORCE_POLL_PRESS = f"{_HA_BASE}/button/nibe_force_poll/press"

    # ── Regenerate dashboard button ───────────────────────────────────────
    REGEN_DASH_CONFIG = f"{_HA_BASE}/button/nibe_regen_dashboard/config"
    REGEN_DASH_PRESS = f"{_HA_BASE}/button/nibe_regen_dashboard/press"

    # ── Bridge started sensor ─────────────────────────────────────────────
    STARTED_CONFIG = f"{_HA_BASE}/sensor/nibe_bridge_started/config"
    STARTED_STATE = f"{_HA_BASE}/sensor/nibe_bridge_started/state"
    STARTED_ATTRS = f"{_HA_BASE}/sensor/nibe_bridge_started/attributes"

    # ── Detected system sensor ────────────────────────────────────────────
    SYSTEM_CONFIG = f"{_HA_BASE}/sensor/nibe_detected_system/config"
    SYSTEM_STATE = f"{_HA_BASE}/sensor/nibe_detected_system/state"
    SYSTEM_ATTRS = f"{_HA_BASE}/sensor/nibe_detected_system/attributes"

    # ── API last-fetch timestamp sensor ───────────────────────────────────
    LAST_FETCH_CONFIG = f"{_HA_BASE}/sensor/nibe_last_fetch_timestamp/config"
    LAST_FETCH_STATE = f"{_HA_BASE}/sensor/nibe_last_fetch_timestamp/state"

    # ── API fetch duration sensor ─────────────────────────────────────────
    FETCH_DUR_CONFIG = f"{_HA_BASE}/sensor/nibe_fetch_duration/config"
    FETCH_DUR_STATE = f"{_HA_BASE}/sensor/nibe_fetch_duration/state"

    # ── API reachable binary_sensor ───────────────────────────────────────
    API_OK_CONFIG = f"{_HA_BASE}/binary_sensor/nibe_api_reachable/config"
    API_OK_STATE = f"{_HA_BASE}/binary_sensor/nibe_api_reachable/state"

    # ── Bridge availability (shared LWT / online topic) ───────────────────
    AVAIL = f"{_HA_BASE}/sensor/nibe_bridge/available"
    # Home Assistant's MQTT birth/will topic ("online" when HA has started).
    HA_STATUS = f"{_HA_BASE}/status"

    # ── Enable / disable entity text inputs ──────────────────────────────
    ENABLE_SET = f"{_HA_BASE}/text/nibe_enable_entity/set"
    DISABLE_SET = f"{_HA_BASE}/text/nibe_disable_entity/set"

    # ── Changelog mark-read button ────────────────────────────────────────
    CHANGELOG_READ_PRESS = f"{_HA_BASE}/button/nibe_mark_changes_read/press"

    # ── Dynamic map flush button (debug only) ─────────────────────────────
    FLUSH_MAP_CONFIG = f"{_HA_BASE}/button/nibe_flush_dynamic_map/config"
    FLUSH_MAP_PRESS = f"{_HA_BASE}/button/nibe_flush_dynamic_map/press"

    # ── Test suite runner button (debug only) ──────────────────────────────
    RUN_TESTS_CONFIG = f"{_HA_BASE}/button/nibe_run_tests/config"
    RUN_TESTS_PRESS = f"{_HA_BASE}/button/nibe_run_tests/press"
    RUN_TESTS_STATE = "nibe/browser/test_suite/state"
    RUN_TESTS_ATTRS = "nibe/browser/test_suite/attrs"

    # ── API connectivity check button (debug only) ─────────────────────────
    TEST_CONNECTION_CONFIG = f"{_HA_BASE}/button/nibe_test_connection/config"
    TEST_CONNECTION_PRESS = f"{_HA_BASE}/button/nibe_test_connection/press"
    TEST_CONNECTION_STATE = "nibe/browser/connectivity_check/state"
    TEST_CONNECTION_ATTRS = "nibe/browser/connectivity_check/attrs"


class BrowserTopic(StrEnum):
    """All fixed ``nibe/browser/`` internal MQTT topics.

    These topics are used by the frontend card and internal bridge state;
    they are not HA MQTT discovery topics.
    """

    META_TEMPLATE = f"{MQTT_PREFIX}/meta/{{id}}"  # format with point id
    ALL_METADATA = f"{MQTT_PREFIX}/all_metadata"  # batched: all points in one retained message
    ENABLED_STATE = f"{MQTT_PREFIX}/enabled_state"
    DYNAMIC = f"{MQTT_PREFIX}/dynamic"
    SCAN_SENTINEL = f"{MQTT_PREFIX}/scan_sentinel"
    KNOWN_DYNAMIC = f"{MQTT_PREFIX}/known_dynamic_points"  # legacy — retained for migration
    DYNAMIC_MAP = f"{MQTT_PREFIX}/dynamic_point_map"  # DynamicPointMap table (compressed)
    ACTIVE_DYNAMIC = f"{MQTT_PREFIX}/active_dynamic_points"  # currently active dynamic point_ids
    APPLIED_MODE = f"{MQTT_PREFIX}/applied_mode"  # last-applied entity mode (plain string)
    WANTED_POINTS = (
        f"{MQTT_PREFIX}/wanted_points"  # user-enabled point_ids, catch-all re-enable set
    )
    MENU_LINKS = f"{MQTT_PREFIX}/menu_links"  # per point: the Nibe Menus views it is shown in
    RECLASSIFIED_POINTS = (
        f"{MQTT_PREFIX}/reclassified_points"  # binary_sensors observed non-0/1, now sensors
    )
    DEVICE_INFO = f"{MQTT_PREFIX}/device_info"
    POINT_LIST = f"{MQTT_PREFIX}/point_list"
    CHANGELOG_HISTORY = f"{MQTT_PREFIX}/changelog/history"
    CHANGELOG_UNREAD = f"{MQTT_PREFIX}/changelog/unread"
    SNAPSHOTS = f"{MQTT_PREFIX}/snapshots"  # retained: list of snapshots
    SNAPSHOTS_CMD = f"{MQTT_PREFIX}/snapshots/cmd"  # command topic (card → bridge)
    # not retained: outcome of each snapshot command (bridge → card)
    SNAPSHOTS_RESULT = f"{MQTT_PREFIX}/snapshots/result"
    # retained: content hash of the card file Lovelace currently loads (the
    # resource URL's ?v=); a card whose own ?v= differs is a stale copy and
    # reloads the page once
    CARD_VERSION = f"{MQTT_PREFIX}/card_version"

    # ── Observability topics ───────────────────────────────────────────────
    # BRIDGE_ALERT: non-retained, published when an alertable condition is
    #   detected (API unreachable, write failures, active alarms).  Retained
    #   would mean a stale alert persists across bridge restarts — non-retained
    #   means automations only fire on the transition edge.
    # BRIDGE_STATUS: retained, consolidated health snapshot published on every
    #   poll cycle.  Contains everything needed to diagnose the bridge state
    #   without grepping logs.
    BRIDGE_ALERT = f"{MQTT_PREFIX}/bridge/alert"
    BRIDGE_STATUS = f"{MQTT_PREFIX}/bridge/status"


# MGMT_AVAIL_TOPIC is imported by generate_nibe_mqtt.py.
MGMT_AVAIL_TOPIC = MgmtTopic.AVAIL

# ── Retired topics (entity-mode refactor) ──────────────────────────────────
# These belonged to the removed live preset selector (MgmtTopic.PRESET_*
# before this refactor). Kept as plain literals — not enum members — since
# they no longer exist as a live topic family; this list exists solely so
# publish_management_discovery() can clear any retained message left on the
# broker from a pre-refactor install. Publishing an empty retained payload
# is the standard MQTT mechanism for deleting a retained message; doing so
# on every startup is idempotent and cheap once the broker is clean.
_LEGACY_PRESET_TOPICS = (
    f"{_HA_BASE}/select/nibe_entity_preset/config",
    f"{_HA_BASE}/select/nibe_entity_preset/state",
    # Learning mode switch removed — DynamicPointMap learning is now always
    # active (permanently on). These clear the retained discovery config and
    # state from any install that had the switch entity.
    f"{_HA_BASE}/switch/nibe_learning_mode/config",
    f"{_HA_BASE}/switch/nibe_learning_mode/state",
    # "Bridge Uptime" (seconds) became "Bridge Started" (a timestamp) under a
    # new unique id: HA rejected the timestamp on the old entity, which kept
    # its unit, and left the sensor stuck. The empty config removes it.
    f"{_HA_BASE}/sensor/nibe_bridge_uptime/config",
    f"{_HA_BASE}/sensor/nibe_bridge_uptime/state",
    f"{_HA_BASE}/sensor/nibe_bridge_uptime/attributes",
)


# ============================================================================
# TOPIC BUILDERS
# ============================================================================


def t_config(entity_type: str, entity_id: str) -> str:
    return f"{_HA_BASE}/{entity_type}/{entity_id}/config"


def t_state(entity_type: str, entity_id: str) -> str:
    return f"{_HA_BASE}/{entity_type}/{entity_id}/state"


def t_command(entity_type: str, entity_id: str) -> str:
    return f"{_HA_BASE}/{entity_type}/{entity_id}/set"


def t_available(entity_type: str, entity_id: str) -> str:
    return f"{_HA_BASE}/{entity_type}/{entity_id}/available"


def _default_status_text(changed: bool, default_with_unit: str) -> str:
    """The default_status attribute's text (see update_default_status)."""
    return f"✏️ default: {default_with_unit}" if changed else "default"


def t_attributes(entity_type: str, entity_id: str) -> str:
    return f"{_HA_BASE}/{entity_type}/{entity_id}/attributes"


def t_press(entity_id: str) -> str:
    return f"{_HA_BASE}/button/{entity_id}/press"


def resolve_unit(
    point_id: int,
    raw_unit: str,
    title: str = "",
    warned: set[int] | None = None,
) -> tuple[str, bool]:
    """Resolve the unit actually used for a point, applying overrides and cleaning.

    This is the single source of truth for unit resolution — both the real
    HA discovery config (publish_entity_discovery) and the Entity Manager
    card's metadata payload (publish_point_metadata / _build_point_metadata_dict)
    must call this rather than each deriving the unit independently. Two
    previously-separate code paths drifted apart this way once already (the
    card's details modal was showing the raw, pre-override, uncleaned unit
    while the real entity correctly showed the overridden/cleaned one).

    Returns (resolved_unit, was_overridden) — the second value lets callers
    (specifically the card) show the user when a value differs from what
    the firmware itself reported, rather than silently hiding the override.

    If ``warned`` is given, logs one WARNING the first time an override
    fires for a given point_id (deduplicated via the shared set so calling
    this from multiple code paths for the same point — e.g. once for
    discovery, once for the card's metadata — only logs once). Passing no
    ``warned`` set (the default) skips logging entirely, keeping pure
    resolution callers (such as direct tests) free of side effects.
    """
    was_overridden = point_id in UNIT_OVERRIDES
    unit = UNIT_OVERRIDES.get(point_id, raw_unit)
    unit = clean_unit(unit)
    if was_overridden and warned is not None and point_id not in warned:
        # pragma: no mutate start
        log_mqtt.debug(
            "Point %d (%s): unit overridden \u2014 firmware reported %r, using %r instead.",
            point_id,
            title or f"Point {point_id}",
            raw_unit,
            unit,
        )
        # pragma: no mutate end
        warned.add(point_id)
    return unit, was_overridden


# ============================================================================
# DISCOVERY PUBLISHER
# ============================================================================


class MqttDiscoveryPublisher:
    """Builds and publishes HA MQTT discovery configs and state payloads.

    Parameters
    ----------
    mqtt_client :
        A connected paho MQTT client.
    device_info : dict
        The HA device object embedded in every discovery config payload.
    device_id : str
        The bridge's stable device identifier (e.g. ``"nibe_heatpump_001"``).
    device_name : str
        Human-readable device name (e.g. ``"Nibe SMO S40"``).
    """

    def __init__(
        self,
        mqtt_client: Any,
        device_info: dict,
        device_id: str,
        device_name: str,
        value_translations: dict[str, str] | None = None,
        bridge_version: str = "",
    ) -> None:
        self.mqtt = mqtt_client
        self.device_info = device_info
        # The menu links as last published, kept to publish them again when
        # the broker loses its retained messages (republish_menu_links).
        self._menu_links_payload: str | None = None
        # What the type codes name, e.g. "SMO S40 · S2125-12"; shown as the
        # Management device's Model while the API reports no product name.
        self.detected_system: str | None = None
        # False until the first poll has had its say on the system: until then
        # the Model is left out, so a restart does not put the generic one on
        # the devices, over the one Home Assistant already holds.
        self.system_checked: bool = False
        # The firmware of those units, e.g. "SMO S40 4.13 · S2125-12 3.3.1";
        # the data entities' device shows it as Firmware.
        self.firmware_label: str | None = None
        # The bridge's own version, shown as the Management device's Firmware.
        self.bridge_version = bridge_version
        self.device_id = device_id
        self.device_name = device_name
        # {english_label: translated_label} for select entities' options
        # list — must be the exact same dict EntityManager uses for its
        # state-value translation, or a select's published state and its
        # published options disagree. See
        # nibe_entity_manager._load_value_mapping_translations's docstring.
        # Defaults to {} (English passthrough) so every existing direct
        # MqttDiscoveryPublisher(...) construction in tests keeps working
        # unmodified.
        self._value_translations: dict[str, str] = value_translations or {}
        # Per-session set of point IDs for which a firmware range inconsistency
        # warning has already been logged.  Prevents repeat warnings every poll.
        self._range_warnings_issued: set[int] = set()
        # Per-session set of point IDs for which a unit-override warning has
        # already been logged.  Same one-shot-per-startup pattern as
        # _range_warnings_issued, kept separate so the two warning categories
        # can be reasoned about and tested independently.
        self._unit_override_warnings_issued: set[int] = set()
        # publish_entity_discovery() can run concurrently for the same point_id
        # from more than one thread (the HA registry watcher thread and
        # mgmt_executor command workers both call enable_entity() for the same
        # point). The two sets above use a check-then-add pattern, so without
        # this lock two threads can both pass the "not yet warned" check before
        # either adds the point_id, duplicating the one-shot warning.
        self._warnings_lock = threading.Lock()
        # Hash of the last published discovery config per point_id.
        # Used by publish_entity_discovery to skip redundant MQTT publishes
        # when the config has not changed since the last restart.
        self._config_hashes: dict[int, str] = {}
        # entity_type last published per point_id — t_config() embeds
        # entity_type in the topic path, so if a point's entity_type is
        # ever re-derived to something different (e.g. metadata changes
        # its classification), the old topic must be explicitly cleared
        # or its retained discovery config would linger in HA forever as
        # a ghost/duplicate entity that nothing ever removes.
        self._point_entity_types: dict[int, str] = {}
        # Every entity_type domain seen retained on the broker for a point_id
        # at startup (see seed_entity_type_from_retained). A point can have
        # more than one stale domain retained simultaneously — e.g. right
        # after this cleanup logic itself first ships, an install may still
        # have an old binary_sensor config lingering alongside the already-
        # correct sensor one. A single "first-seen" value (previously stored
        # via setdefault on _point_entity_types) depends on the arbitrary
        # order retained messages arrive from the broker across *different*
        # topics, and so isn't reliable — this accumulates the full set
        # instead so every stale domain can be cleared regardless of arrival
        # order. Consumed (and cleared) by publish_entity_discovery.
        self._point_retained_domains: dict[int, set[str]] = {}
        # Hash of the last published static-attributes JSON per point_id.
        # Independent of _config_hashes: description/intDefaultValue feed
        # the attributes payload but are NOT part of the hashed discovery
        # config for most entity types (build_sensor_config/build_number_
        # config/etc. don't consume them), so gating the attributes
        # republish on config_hash alone would let a firmware description/
        # default-value change go unpublished indefinitely whenever nothing
        # else about the point changed.
        self._attributes_hashes: dict[int, str] = {}
        # A number setting's live "changed from default" status, shown on
        # its Nibe Menus tile (update_default_status), and the last static
        # attributes per point, so the status can be republished alone.
        self._default_changed: dict[int, bool] = {}
        self._default_text: dict[int, str] = {}
        self._static_attributes: dict[int, tuple[str, dict]] = {}
        # The raw number behind a state that shows a label (update_raw_value).
        self._raw_values: dict[int, int] = {}

        # (point_id, old_domain, new_domain, title) for every entity type
        # change publish_entity_discovery clears an old domain for — a new
        # domain means a new entity id in Home Assistant. Drained by
        # EntityManager._report_entity_id_changes, which notifies the user.
        # A deque: appended on whichever thread publishes, drained on the
        # poll thread.
        self.type_changes: deque[tuple[int, str, str, str]] = deque()

    # ------------------------------------------------------------------ #
    # Config hash management                                               #
    # ------------------------------------------------------------------ #

    def invalidate_config_hash(self, point_id: int) -> None:
        """Remove the cached discovery config hash for a point.

        Call this whenever a dynamic point disappears so that when it
        reappears the discovery config is unconditionally republished —
        even if the config bytes are identical to the previous publication.
        Without this, the hash-equality check in publish_entity_discovery
        suppresses the republish and HA never learns the entity is back.
        """
        self._config_hashes.pop(point_id, None)
        self._point_entity_types.pop(point_id, None)
        self._point_retained_domains.pop(point_id, None)
        self._attributes_hashes.pop(point_id, None)

    def forget_published_hashes(self, point_id: int) -> None:
        """Make the next publish_entity_discovery for this point send its
        config and attributes even if unchanged — for republishing to a broker
        that lost its retained messages. Unlike invalidate_config_hash, keeps
        the point's last-published type/domain, which type-change cleanup
        still needs."""
        self._config_hashes.pop(point_id, None)
        self._attributes_hashes.pop(point_id, None)

    def seed_config_hash_from_retained(self, point_id: int, payload: bytes) -> None:
        """Pre-seed the dedup cache from a retained discovery config found
        on the broker at startup (see EntityManager.scan_mqtt_discovery).

        This publisher instance is reconstructed fresh on every process
        restart, so _config_hashes always starts empty — without this,
        restore_from_mqtt()'s claim of skipping unchanged configs on
        restart would never actually happen, and every point's discovery
        config would be unconditionally republished on every restart
        regardless of whether it changed. *payload* must be the exact
        retained MQTT payload bytes, since that is what was actually
        published last time (and therefore hashes identically to what a
        fresh, unchanged publish_entity_discovery() call would produce).
        """
        payload_hash = hashlib.md5(payload, usedforsecurity=False).hexdigest()  # pragma: no mutate
        self._config_hashes[point_id] = payload_hash

    def seed_entity_type_from_retained(self, point_id: int, entity_type: str) -> None:
        """Record a retained discovery config's own domain, found on the
        broker at startup (see EntityManager.scan_mqtt_discovery), as a
        possibly-stale entity_type for this point_id.

        Without this, _point_retained_domains always starts empty on a fresh
        process, so publish_entity_discovery's entity_type-change cleanup
        can never fire on the very restart where a point's classification
        changes — the old retained config topic for the point's previous
        entity_type is left behind as an orphaned ghost entity in HA. Adds
        to a set (not a single overwritten value) because more than one
        stale domain can legitimately be retained for the same point_id at
        once — e.g. transitional state before this cleanup mechanism has had
        a chance to clear an old one — and the broker gives no ordering
        guarantee across messages on different topics, so remembering only
        the first- or last-seen domain would non-deterministically miss one.
        """
        self._point_retained_domains.setdefault(point_id, set()).add(entity_type)

    def mark_retained_unavailable(self, point_ids: Iterable[int]) -> int:
        """Publish "offline" on the availability topic of each point whose
        retained discovery config the startup scan found; returns how many.

        For a bridge that starts while the controller is unreachable (a power
        cut restarts both): its entities keep the "online" and the values
        retained from before, which only a clean shutdown clears, and would
        show as available until the controller answers.
        """
        count = 0
        for point_id in point_ids:
            for domain in sorted(self._point_retained_domains.get(point_id, ())):
                self.mqtt.publish(
                    t_available(domain, create_entity_id(point_id)), "offline", retain=True
                )
                count += 1
        return count

    # ------------------------------------------------------------------ #
    # Internal helpers                                                     #
    # ------------------------------------------------------------------ #

    def _pub_state(self, topic: str, payload: str) -> None:
        """Publish a retained state message and log a warning on failure.

        All management state publishers use this instead of bare mqtt.publish()
        so silent failures surface in the log rather than leaving HA sensors
        showing stale values with no indication of why.
        """
        result = self.mqtt.publish(topic, payload, retain=True)
        if result.rc == _MQTT_ERR_NO_CONN:
            # The broker is away: its disconnect was logged once when it
            # happened, and the retained state is published again on
            # reconnect. A line per topic per poll for as long as the outage
            # lasts (14 of them every 15 s) said nothing more.
            # pragma: no mutate start
            log_mqtt.debug("State not published, MQTT is disconnected: %s", topic)
            # pragma: no mutate end
        elif result.rc != 0:
            # pragma: no mutate start
            log_mqtt.warning("State publish failed for topic %s (rc=%d)", topic, result.rc)
            # pragma: no mutate end

    # ------------------------------------------------------------------ #
    # Per-entity discovery                                                 #
    # ------------------------------------------------------------------ #

    def publish_entity_discovery(
        self,
        point: dict,
        bulk_data: dict,
    ) -> dict | None:
        """Build and publish the HA MQTT discovery config for one point.

        Returns the ``entity_info`` dict on success (containing topic strings
        needed for state updates and command handling), or None if the MQTT
        publish failed.
        """
        point_id = point["variableId"]
        metadata = point.get("metadata", {})
        entity_type = point["entity_type"]
        category = point["entity_category"]
        title = point["display_title"]
        is_writable = point.get("is_writable", False)
        description = point.get("description", "")

        with self._warnings_lock:
            unit, _ = resolve_unit(
                point_id, metadata.get("unit", ""), title, self._unit_override_warnings_issued
            )

        entity_id = create_entity_id(point_id)

        config: dict = {
            "name": title,
            "unique_id": f"nibe_{point_id}",
            "device": self._entity_device(),
            # Available only while BOTH the entity's own topic and the bridge's
            # status topic say "online". The own topic carries the per-point
            # state (an API outage, a sentinel, a dropped running total); the
            # bridge topic carries the broker's last will, so a bridge that
            # is killed or loses power turns every entity unavailable at once
            # instead of leaving its last values looking live.
            "availability": [
                {
                    "topic": t_available(entity_type, entity_id),
                    "payload_available": "online",
                    "payload_not_available": "offline",
                },
                {
                    "topic": MgmtTopic.AVAIL,
                    "payload_available": "online",
                    "payload_not_available": "offline",
                },
            ],
            "availability_mode": "all",
        }
        if category:
            config["entity_category"] = category

        if entity_type == "button":
            discovery_config.build_button_config(config, t_press(entity_id))
        elif entity_type == "switch":
            discovery_config.build_switch_config(
                config, t_state("switch", entity_id), t_command("switch", entity_id)
            )
        elif entity_type == "number":
            with self._warnings_lock:
                discovery_config.build_number_config(
                    config,
                    t_state("number", entity_id),
                    t_command("number", entity_id),
                    point_id,
                    title,
                    unit,
                    metadata,
                    bulk_data,
                    self._range_warnings_issued,
                )
        elif entity_type == "select":
            discovery_config.build_select_config(
                config,
                t_state("select", entity_id),
                t_command("select", entity_id),
                point_id,
                description,
                self._value_translations,
            )
        elif entity_type == "time":
            config["state_topic"] = t_state("time", entity_id)
            config["command_topic"] = t_command("time", entity_id)
            config["optimistic"] = False
        elif entity_type == "text":
            config["state_topic"] = t_state("text", entity_id)
            config["command_topic"] = t_command("text", entity_id)
            config["optimistic"] = False
            config["max"] = 64  # matches Nibe string register size; also enforced server-side
        elif entity_type == "binary_sensor":
            discovery_config.build_binary_sensor_config(
                config, t_state("binary_sensor", entity_id), point_id
            )
        elif entity_type == "sensor":
            discovery_config.build_sensor_config(
                config,
                t_state("sensor", entity_id),
                point_id,
                unit,
                title,
                metadata,
                numeric=is_unitless_quantity(point_id, point),
            )
        else:
            # Unknown entity type — fall back to sensor so the point is still
            # visible in HA rather than silently broken.
            # pragma: no mutate start
            log_mqtt.warning(
                "Point %d: unhandled entity type %r — falling back to sensor",
                point_id,
                entity_type,
            )
            # pragma: no mutate end
            discovery_config.build_sensor_config(
                config, t_state("sensor", entity_id), point_id, unit, title, metadata
            )

        static_attributes = self._publish_static_attributes(
            entity_type,
            entity_id,
            point_id,
            unit,
            is_writable,
            description,
            metadata,
            config,
            publish=False,
        )

        config_topic = t_config(entity_type, entity_id)
        publish_config = {k: v for k, v in config.items() if not k.startswith("_")}
        config_json = json.dumps(publish_config, sort_keys=True)
        # The flag has no effect on hexdigest() output.
        # pragma: no mutate start
        config_hash = hashlib.md5(config_json.encode(), usedforsecurity=False).hexdigest()
        # pragma: no mutate end

        # Union of every domain this point_id is known to have been published
        # under: this session's own last publish (_point_entity_types), plus
        # every domain seen retained on the broker at startup
        # (_point_retained_domains — can hold more than one entry; see
        # seed_entity_type_from_retained). Any of those that isn't the
        # entity_type we're about to publish now is stale and must be
        # cleared, not just a single remembered "previous" value — a point
        # can have more than one leftover domain retained simultaneously.
        # Read, don't consume: this record is seeded once at startup from the
        # broker's retained configs and is never rebuilt during the session.
        # Popping it here would discard it even when the publish below fails
        # and returns early, leaving those domains retained forever with
        # nothing left that knows to clear them — the exact ghost entity this
        # is here to prevent. It is dropped only once the publish succeeds.
        stale_domains = set(self._point_retained_domains.get(point_id, set()))
        prev_entity_type = self._point_entity_types.get(point_id)
        if prev_entity_type is not None:
            stale_domains.add(prev_entity_type)
        stale_domains.discard(entity_type)

        if stale_domains:
            # entity_type changed since the last publish (this session or a
            # prior one) — clear every stale domain's retained discovery
            # config so HA doesn't keep showing a ghost/duplicate entity
            # that nothing else would ever remove. Sorted for deterministic
            # ordering (log output, test assertions) — the broker publish
            # order doesn't matter functionally.
            for stale_domain in sorted(stale_domains):
                old_topic = t_config(stale_domain, entity_id)
                self.mqtt.publish(old_topic, "", retain=True)
                # The old domain's other retained topics would otherwise sit
                # on the broker forever too.
                self.mqtt.publish(t_attributes(stale_domain, entity_id), "", retain=True)
                self.mqtt.publish(t_available(stale_domain, entity_id), "", retain=True)
                # pragma: no mutate start
                log_mqtt.info(
                    "Point %d: entity_type changed %s -> %s — cleared old discovery topic %s",
                    point_id,
                    stale_domain,
                    entity_type,
                    old_topic,
                )
                # pragma: no mutate end
                self.type_changes.append((point_id, stale_domain, entity_type, title))
            # Force a fresh publish below even if the new config's hash
            # happens to collide with whatever was last stored.
            self._config_hashes.pop(point_id, None)
            # Same for the attributes: the topic moved with the domain, but
            # the payload is identical, so the hash check below would treat
            # the new domain's attributes as already published and the
            # entity would reach HA without any (point_id included) — seen
            # for real on a binary_sensor reclassified to sensor.
            self._attributes_hashes.pop(point_id, None)

        if self._config_hashes.get(point_id) == config_hash:
            # pragma: no mutate start
            log_mqtt.debug("Discovery config unchanged for point %d — skipping publish", point_id)
            # pragma: no mutate end
        else:
            # pragma: no mutate start
            log_mqtt.debug(
                "Publishing discovery for point %d (%s) as %s (category=%s)",
                point_id,
                title,
                entity_type,
                category,
            )
            # pragma: no mutate end
            result = self.mqtt.publish(config_topic, config_json, retain=True)
            if result.rc != 0:
                # pragma: no mutate start
                log_mqtt.error(
                    "Failed to publish discovery for point %d: MQTT error %d",
                    point_id,
                    result.rc,
                )
                # pragma: no mutate end
                return None
            self._config_hashes[point_id] = config_hash
            self._point_entity_types[point_id] = entity_type
            # Only now is the startup-seeded record safe to drop: the stale
            # domains above were cleared and the replacement config is live.
            # _point_entity_types carries the same information from here on.
            self._point_retained_domains.pop(point_id, None)

        # Gated on its own hash, independent of config_hash: description and
        # intDefaultValue feed this payload but are NOT part of the hashed
        # discovery config for most entity types, so a firmware description/
        # default-value change with nothing else different about the point
        # would never republish if this were still gated on config_hash
        # alone (see _attributes_hashes' declaration in __init__).
        if static_attributes is not None:
            attributes_topic, attributes_json = static_attributes
            # pragma: no mutate start
            attributes_hash = hashlib.md5(
                attributes_json.encode(), usedforsecurity=False
            ).hexdigest()
            # pragma: no mutate end
            if self._attributes_hashes.get(point_id) != attributes_hash:
                attributes_result = self.mqtt.publish(
                    attributes_topic, attributes_json, retain=True
                )
                # Record the hash only once the publish actually succeeded,
                # matching the config publish above. Storing it regardless
                # would mark a failed publish as done, and since this is
                # gated purely on hash equality the payload would then never
                # be retried — the attributes would stay missing in HA until
                # something else happened to change them.
                if attributes_result.rc == 0:
                    self._attributes_hashes[point_id] = attributes_hash
                else:
                    # pragma: no mutate start
                    log_mqtt.warning(
                        "Failed to publish attributes for point %d: MQTT error %d — "
                        "will retry on the next discovery publish",
                        point_id,
                        attributes_result.rc,
                    )
                    # pragma: no mutate end

        return {
            "point_id": point_id,
            "entity_id": entity_id,
            "entity_type": entity_type,
            "state_topic": config.get("state_topic"),
            "command_topic": config.get("command_topic"),
            "availability_topic": config["availability"][0]["topic"],
            "attributes_topic": config.get("json_attributes_topic"),
            "metadata": metadata,
            "is_writable": is_writable,
            "point_data": point,
            "is_degenerate_range": config.get("_degenerate_range", False),
            # A drop below its last value is published unavailable — see
            # EntityManager._running_total_dropped.
            "is_running_total": config.get("state_class") == "total_increasing",
            # Resolved once at discovery time — avoids repeated get_value_mapping()
            # calls on every poll for select/sensor entities with enum descriptions.
            "value_mapping": get_value_mapping(point_id, point),
        }

    def _publish_static_attributes(
        self,
        entity_type: str,
        entity_id: str,
        point_id: int,
        unit: str,
        is_writable: bool,
        description: str,
        metadata: dict,
        config: dict,
        publish: bool = True,
    ) -> tuple[str, str] | None:
        """Publish static HA JSON attributes for an entity (once, retained).

        Exposes firmware metadata — point ID, Modbus register, default value,
        description, writability — as HA entity attributes.
        Wires ``json_attributes_topic`` into *config* so the discovery payload
        references the correct topic, regardless of *publish*.  Skipped for
        button entities (returns None).

        *publish* defaults to True (publish immediately, matching every
        caller's expectation and every existing test of this method). Pass
        ``publish=False`` to only build the payload and wire ``config``
        without publishing — the caller then gets back (attributes_topic,
        attributes_json) to publish itself, conditionally (see
        publish_entity_discovery, which only republishes this retained topic
        when the discovery config itself actually changed, rather than
        rewriting an identical retained payload on every poll cycle).
        """
        if entity_type == "button":
            return None

        attributes_topic = t_attributes(entity_type, entity_id)
        config["json_attributes_topic"] = attributes_topic

        attr_divisor = metadata.get("divisor") or 1
        int_default = metadata.get("intDefaultValue")
        default_with_unit = None
        if int_default is not None:
            default_display = apply_divisor(int_default, attr_divisor)
            default_with_unit = f"{default_display} {unit}".strip()

        attributes: dict = {
            "point_id": str(point_id),
            "modbus_register": (
                str(metadata["modbusRegisterID"])
                if metadata.get("modbusRegisterID") is not None
                else None
            ),
            "writable": is_writable,
        }
        # Input and holding registers have separate address spaces and many
        # numbers exist in both (docs/known-firmware-quirks.md), so the number
        # alone doesn't identify a register — e.g. 1078 is input "More hot
        # water status" and holding "Defrosting time FLM 3". With the type,
        # a Modbus-integration entity (30001 + n / 40001 + n) maps exactly.
        register_type = _REGISTER_TYPE_ATTR.get(str(metadata.get("modbusRegisterType")))
        if register_type is not None:
            attributes["modbus_register_type"] = register_type
        if default_with_unit is not None:
            attributes["default_value"] = default_with_unit
        if description:
            attributes["description"] = description
        status = mapping_status(point_id)
        if status:
            attributes["mapping"] = status
        default_text = self._readable_default(
            entity_type, point_id, int_default, default_with_unit, description
        )
        if default_text is not None:
            self._default_text[point_id] = default_text
            changed = self._default_changed.get(point_id)
            if changed is not None:
                attributes["default_status"] = _default_status_text(changed, default_text)
        raw_value = self._raw_values.get(point_id)
        if raw_value is not None:
            attributes["raw_value"] = raw_value
        self._static_attributes[point_id] = (attributes_topic, attributes)

        attributes_json = json.dumps(attributes)
        if publish:
            self.mqtt.publish(attributes_topic, attributes_json, retain=True)
        return attributes_topic, attributes_json

    def _readable_default(
        self,
        entity_type: str,
        point_id: int,
        int_default: int | None,
        default_with_unit: str | None,
        description: str,
    ) -> str | None:
        """A setting's factory default as the user reads it, for
        default_status: "20 °C" for a number, on/off for a switch, the
        option label for a select — translated like their states."""
        if int_default is None:
            return None
        if entity_type == "number":
            return default_with_unit
        if entity_type == "switch":
            word = "On" if int_default else "Off"
            return self._value_translations.get(word, word)
        if entity_type == "select":
            mapping = get_value_mapping(point_id, {"description": description})
            if mapping and int_default in mapping:
                label = mapping[int_default]
                return self._value_translations.get(label, label)
        return None

    def update_default_status(self, point_id: int, changed: bool) -> None:
        """Set a setting's default_status attribute: "default", or
        "✏️ default: 20 °C" once its value differs from the factory default.
        Republished only when that flips, so the Nibe Menus tile shows it
        live without a dashboard rebuild."""
        if self._default_changed.get(point_id) == changed:
            return
        self._default_changed[point_id] = changed
        stored = self._static_attributes.get(point_id)
        default_text = self._default_text.get(point_id)
        if stored is None or default_text is None:
            return
        topic, attributes = stored
        attributes = {**attributes, "default_status": _default_status_text(changed, default_text)}
        self._static_attributes[point_id] = (topic, attributes)
        attributes_json = json.dumps(attributes)
        if self.mqtt.publish(topic, attributes_json, retain=True).rc == 0:
            # pragma: no mutate start
            self._attributes_hashes[point_id] = hashlib.md5(
                attributes_json.encode(), usedforsecurity=False
            ).hexdigest()
            # pragma: no mutate end

    def update_raw_value(self, point_id: int, raw_value: int) -> None:
        """Set the raw_value attribute of an entity whose state shows a label
        (a select, a mapped sensor), so a template or automation can read the
        number whatever the language. Republished only when the number
        changes; a discovery rebuild keeps it (_publish_static_attributes)."""
        if self._raw_values.get(point_id) == raw_value:
            return
        self._raw_values[point_id] = raw_value
        stored = self._static_attributes.get(point_id)
        if stored is None:
            return
        topic, attributes = stored
        attributes = {**attributes, "raw_value": raw_value}
        self._static_attributes[point_id] = (topic, attributes)
        attributes_json = json.dumps(attributes)
        if self.mqtt.publish(topic, attributes_json, retain=True).rc == 0:
            # pragma: no mutate start
            self._attributes_hashes[point_id] = hashlib.md5(
                attributes_json.encode(), usedforsecurity=False
            ).hexdigest()
            # pragma: no mutate end

    # ------------------------------------------------------------------ #
    # Frontend metadata                                                    #
    # ------------------------------------------------------------------ #

    def publish_point_metadata(self, point: dict) -> None:
        """Publish a single point's metadata to the per-point browser topic (retained).

        Called for individual point updates (e.g. after a dynamic point appears
        or disappears). For startup bulk publishing use ``publish_all_metadata``
        which sends a single batched message instead of one message per point.
        """
        point_id = point["variableId"]
        metadata = self._build_point_metadata_dict(point)
        metadata["last_updated"] = time.time()
        topic = BrowserTopic.META_TEMPLATE.format(id=point_id)
        self.mqtt.publish(topic, json.dumps(metadata), retain=True)

    def _build_point_metadata_dict(self, point: dict) -> dict:
        """Return the metadata dict for a single point (shared by both publish paths).

        Unit resolution goes through resolve_unit() — the same override and
        cleaning logic used to build the real HA discovery config — so the
        Entity Manager card's details modal always reflects what was actually
        published to HA, never a stale pre-override value. ``unit_overridden``
        lets the card show the user explicitly when firmware's reported unit
        was replaced (e.g. a switch firmware mislabels with '%').
        """
        metadata_dict = point.get("metadata", {})
        point_id = point["variableId"]
        unit, unit_overridden = resolve_unit(point_id, metadata_dict.get("unit", ""))
        return {
            "id": point_id,
            "title": point["display_title"],
            "type": point["entity_type"],
            "writable": point.get("is_writable", False),
            "unit": ha_unit(unit),
            "unit_overridden": unit_overridden,
            "unit_raw": metadata_dict.get("unit", ""),
            "min_value": metadata_dict.get("minValue"),
            "max_value": metadata_dict.get("maxValue"),
            "category": point.get("entity_category", ""),
            "description": point.get("description", ""),
            "is_dynamic": point.get("is_dynamic", False),
            "modbusRegisterID": metadata_dict.get("modbusRegisterID"),
            "variableType": metadata_dict.get("variableType", ""),
            "variableSize": metadata_dict.get("variableSize", ""),
            "modbusRegisterType": metadata_dict.get("modbusRegisterType", ""),
            "shortUnit": metadata_dict.get("shortUnit", ""),
            "divisor": metadata_dict.get("divisor", 1),
            "decimal": metadata_dict.get("decimal", 0),
            "change": metadata_dict.get("change", 0),
            "mapping_status": mapping_status(point_id),
        }

    def publish_all_metadata(self, points: Iterable[dict]) -> None:
        """Publish browser metadata for all known points in a single batched message.

        Replaces the previous approach of 1063 individual per-point MQTT publishes
        with one retained ``nibe/browser/all_metadata`` message keyed by point ID.
        This reduces startup broker I/O by ~1063× for this operation (Finding 8).

        The per-point ``nibe/browser/meta/{id}`` topics are no longer published
        at bulk startup — the frontend card should subscribe to ``all_metadata``
        instead.  ``publish_point_metadata`` is still used for individual updates
        (e.g. after a dynamic point appears or disappears).
        """
        points_list = list(points)
        batch = {str(p["variableId"]): self._build_point_metadata_dict(p) for p in points_list}
        payload = json.dumps(
            {
                "metadata": batch,
                "count": len(batch),
                "last_updated": time.time(),
            }
        )
        # pragma: no mutate start
        log_mqtt.debug("Publishing batched metadata for %d points", len(points_list))
        # pragma: no mutate end
        self.mqtt.publish(BrowserTopic.ALL_METADATA, payload, retain=True)

    def publish_menu_links(self, slug: str, links: dict[int, list[dict]]) -> None:
        """Publish, per point, the menus of the Nibe Menus dashboard it is shown in.

        Published retained to ``nibe/browser/menu_links`` for the frontend
        card's Menu button: ``{"slug": "nibe-menus", "links": {"606":
        [{"menu": "3.1.12", "title": "...", "path": "menu-3"}]}}``. Empty
        ``links`` means there is no dashboard (any other mode), and the card
        shows no Menu buttons.
        """
        payload = json.dumps(
            {
                "slug": slug,
                "links": {str(pid): menus for pid, menus in sorted(links.items())},
            }
        )
        self._menu_links_payload = payload
        self.mqtt.publish(BrowserTopic.MENU_LINKS, payload, retain=True)
        log_mqtt.debug("Published menu links: %d points", len(links))  # pragma: no mutate

    def republish_menu_links(self) -> None:
        """Publish the menu links again, as last published, for a broker that
        lost its retained messages (see EntityManager.republish_retained_state).
        Nothing before the first publish_menu_links."""
        if self._menu_links_payload is not None:
            self.mqtt.publish(BrowserTopic.MENU_LINKS, self._menu_links_payload, retain=True)

    def publish_point_list(self, all_points_by_id: dict) -> None:
        """Publish the authoritative list of all known point IDs to MQTT.

        Published retained to ``nibe/browser/point_list``.  The frontend card
        subscribes to this topic to get the ground-truth set of points —
        allowing it to detect and remove stale entries when points disappear,
        without relying on empty-payload per-point tombstones which can be
        missed if the card subscribes after the tombstone was sent.

        Called after initial discovery and after every dynamic change that
        adds or removes points.
        """
        point_ids = sorted(all_points_by_id.keys())
        payload = json.dumps(
            {
                "points": point_ids,
                "count": len(point_ids),
                "last_updated": time.time(),
            }
        )
        self.mqtt.publish(BrowserTopic.POINT_LIST, payload, retain=True)
        log_mqtt.debug("Published point list: %d points", len(point_ids))  # pragma: no mutate

    def publish_enabled_state(self, mqtt_enabled_points: set) -> None:
        """Publish the current enabled-point list to MQTT for the frontend card."""
        enabled = list(mqtt_enabled_points)
        payload = json.dumps(
            {
                "enabled_points": enabled,
                "count": len(enabled),
                "timestamp": time.time(),
            }
        )
        # pragma: no mutate start
        log_mqtt.debug("Publishing enabled state: %d enabled points", len(enabled))
        # pragma: no mutate end
        self.mqtt.publish(BrowserTopic.ENABLED_STATE, payload, retain=True)

    # ------------------------------------------------------------------ #
    # State publishers — called by the poll loop                           #
    # ------------------------------------------------------------------ #

    def publish_stats(
        self,
        all_points_count: int,
        mqtt_enabled_count: int,
        active_count: int,
        type_counts: dict,
        category_counts: dict,
        writable_count: int,
        write_total: int = 0,
        write_success: int = 0,
        write_failed: int = 0,
    ) -> None:
        """Publish entity count statistics to the HA stats sensor."""
        enabled_pct = (
            round((mqtt_enabled_count / all_points_count) * 100, 1) if all_points_count > 0 else 0
        )
        self._pub_state(MgmtTopic.STATS_STATE, str(mqtt_enabled_count))
        self._pub_state(
            MgmtTopic.STATS_ATTRS,
            json.dumps(
                {
                    "total": all_points_count,
                    "mqtt_enabled": mqtt_enabled_count,
                    "actually_active": active_count,
                    "discrepancy": mqtt_enabled_count - active_count,
                    "enabled_percentage": enabled_pct,
                    "writable_count": writable_count,
                    "by_type": type_counts,
                    "by_category": category_counts,
                    "writes_total": write_total,
                    "writes_success": write_success,
                    "writes_failed": write_failed,
                    "write_success_rate": round(write_success / write_total * 100, 1)
                    if write_total > 0
                    else 100.0,
                    "note": "Counts based on MQTT retained discovery messages",
                }
            ),
        )

    def publish_bridge_started(
        self,
        bridge_start_time: float,
        api_consecutive_failures: int,
    ) -> None:
        """Publish when the bridge started, and the API failure count.

        The state is the start time, not the seconds since: a counting state
        (or any attribute that changes on every poll) makes HA's recorder
        store a new row on every poll (GitHub discussion #32).
        """
        started = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(bridge_start_time))
        self._pub_state(MgmtTopic.STARTED_STATE, started)
        self._pub_state(
            MgmtTopic.STARTED_ATTRS,
            json.dumps({"consecutive_failures": api_consecutive_failures}),
        )

    def _entity_device(self) -> dict:
        """The device block of the data entities: the API's device information
        with the Model the Management device shows, and the firmware of the
        units the type codes name."""
        device = dict(self.device_info)
        if "model" in device:
            device["model"] = self._management_model()
            if not device["model"]:
                del device["model"]
        if self.firmware_label:
            device["sw_version"] = self.firmware_label
        return device

    def _management_model(self) -> str:
        """The API's product name; when it sent none, the system the type
        codes name (or the raw code if it is not in the table). Empty before
        the first poll when there is neither: a device block without a Model
        leaves the one Home Assistant already has."""
        model = str(self.device_info.get("model", FALLBACK_MODEL))
        if model == FALLBACK_MODEL:
            if self.detected_system:
                return self.detected_system
            if not self.system_checked:
                return ""
        return model

    def publish_detected_system(self, state: str, attributes: dict) -> None:
        """Publish which controller and heat pump the type codes name."""
        self._pub_state(MgmtTopic.SYSTEM_STATE, state)
        self._pub_state(MgmtTopic.SYSTEM_ATTRS, json.dumps(attributes))

    def publish_api_reachability(
        self,
        api_consecutive_failures: int,
        api_failure_threshold: int,
        api_last_success_time: float,
        last_fetch_duration: float,
    ) -> None:
        """Publish API reachability binary_sensor and fetch-time sensors."""
        api_state = "OFF" if api_consecutive_failures >= api_failure_threshold else "ON"
        self._pub_state(MgmtTopic.API_OK_STATE, api_state)
        if api_last_success_time > 0:
            last_fetch_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(api_last_success_time))
            self._pub_state(MgmtTopic.LAST_FETCH_STATE, last_fetch_iso)
        self._pub_state(MgmtTopic.FETCH_DUR_STATE, f"{last_fetch_duration:.2f}")

    def publish_device_modes(
        self,
        aid_mode: str,
        smart_mode: str,
    ) -> None:
        """Publish aid mode switch state and smart mode select state."""
        self._pub_state(MgmtTopic.AID_STATE, "ON" if aid_mode == "on" else "OFF")
        self._pub_state(MgmtTopic.SMART_STATE, smart_mode)

    def publish_initial_device_modes(self, device_info: dict) -> None:
        """Pre-publish AID and SMART mode initial states from device info.

        Called once at startup right after publish_management_discovery(),
        using the device info already fetched by the API client. Without this,
        the Aid Mode switch and Smart Mode select show 'Unknown' in HA for
        the entire first poll cycle (~30s at default interval).

        Uses the same state values as publish_device_modes() so HA sees a
        consistent retained state from the moment discovery configs land.
        """
        aid_on = str(device_info.get("aidMode", "off")).lower() == "on"
        smart_val = str(device_info.get("smartMode", "normal")).lower()
        self.mqtt.publish(MgmtTopic.AID_STATE, "ON" if aid_on else "OFF", retain=True)
        self.mqtt.publish(MgmtTopic.SMART_STATE, smart_val, retain=True)
        # pragma: no mutate start
        log_mqtt.debug(
            "Pre-published initial device modes: aid=%s smart=%s",
            "ON" if aid_on else "OFF",
            smart_val,
        )
        # pragma: no mutate end

    def publish_alarm_state(
        self,
        alarm_count: int,
        clean_alarms: list,
    ) -> None:
        """Publish active alarm count and detail attributes."""
        self._pub_state(MgmtTopic.ALARM_STATE, str(alarm_count))
        self._pub_state(
            MgmtTopic.ALARM_ATTRS,
            json.dumps({"alarms": clean_alarms}),
        )

    def publish_bridge_alert(
        self,
        alert_type: str,
        severity: str,
        message: str,
        context: dict | None = None,
    ) -> None:
        """Publish a non-retained alert event to nibe/browser/bridge/alert.

        Non-retained so automations fire on the transition edge only — a
        stale retained alert would re-trigger every time HA reconnects to
        the broker.

        Parameters
        ----------
        alert_type:
            Machine-readable category: "api_unreachable", "write_failed",
            "alarm_active", "api_restored", "write_restored", "alarm_cleared".
        severity:
            "info" | "warning" | "error"
        message:
            Human-readable description suitable for an HA notification body.
        context:
            Optional dict of structured key/value pairs for additional context
            (e.g. point_id, failure_count, last_success).
        """
        payload = json.dumps(
            {
                # The Bridge Alerts event entity reads this one; the card
                # reads alert_type.
                "event_type": alert_type,
                "alert_type": alert_type,
                "severity": severity,
                "message": message,
                "timestamp": time.time(),
                "iso_timestamp": _fmt_ts(),
                "context": context or {},
            }
        )
        # retain=False — alert fires on edge, not on every broker reconnect.
        # pragma: no mutate start
        log_mqtt.debug("Publishing bridge alert: type=%s, severity=%s", alert_type, severity)
        # pragma: no mutate end
        self.mqtt.publish(BrowserTopic.BRIDGE_ALERT, payload, retain=False)

    def publish_bridge_status(
        self,
        bridge_start_time: float,
        api_consecutive_failures: int,
        api_failure_threshold: int,
        api_last_success_time: float,
        last_fetch_duration: float,
        write_total: int,
        write_success: int,
        write_failed: int,
        last_write_error: str | None,
        pending_write_count: int,
        mqtt_enabled_count: int,
        all_points_count: int,
        known_dynamic_count: int,
    ) -> None:
        """Publish a retained consolidated health snapshot to nibe/browser/bridge/status.

        This single topic gives an external monitor or automation everything
        it needs to assess bridge health without subscribing to multiple
        individual sensor topics or grepping logs.  Retained so the current
        state is immediately available to any new subscriber.
        """
        uptime_s = int(time.time() - bridge_start_time)
        api_healthy = api_consecutive_failures < api_failure_threshold

        payload = json.dumps(
            {
                # Overall state
                "status": "healthy" if api_healthy else "degraded",
                "timestamp": time.time(),
                "iso_timestamp": _fmt_ts(),
                "uptime_s": uptime_s,
                # API health
                "api": {
                    "healthy": api_healthy,
                    "consecutive_failures": api_consecutive_failures,
                    "failure_threshold": api_failure_threshold,
                    "last_success": _fmt_ts(api_last_success_time)
                    if api_last_success_time > 0
                    else None,
                    "last_fetch_duration_s": round(last_fetch_duration, 3),
                },
                # Write metrics
                "writes": {
                    "total": write_total,
                    "success": write_success,
                    "failed": write_failed,
                    "pending": pending_write_count,
                    "success_rate_pct": round(write_success / write_total * 100, 1)
                    if write_total > 0
                    else 100.0,
                    "last_error": last_write_error,
                },
                # Entity counts
                "entities": {
                    "total_known": all_points_count,
                    "mqtt_enabled": mqtt_enabled_count,
                    "known_dynamic": known_dynamic_count,
                },
            }
        )
        self.mqtt.publish(BrowserTopic.BRIDGE_STATUS, payload, retain=True)

    # ------------------------------------------------------------------ #
    # Management interface discovery configs                               #
    # ------------------------------------------------------------------ #

    def publish_management_discovery(self, mode: str, debug_mode: bool = False) -> None:
        """Publish HA discovery configs for all bridge management entities.

        These appear under a separate "{device_name} Management" device in HA
        and expose bridge controls rather than heat-pump data points.
        All topic strings are sourced from MgmtTopic and BrowserTopic enums —
        no literals here.

        Parameters
        ----------
        mode :
            The configured entity mode (minimal/uplink/advanced/menus/all/none).
            Only affects whether the "Regenerate Dashboard" button is
            published — it only makes sense in menus mode, where a Nibe
            Menus dashboard actually exists to regenerate.
        debug_mode :
            When True, additional debug-only entities are published — currently
            the "Flush Dynamic Map" button.  Pass True only when the bridge
            log level is DEBUG.
        """
        mgmt_device = {
            "identifiers": [f"{self.device_id}_management"],
            "name": f"{self.device_name} Management",
            "manufacturer": self.device_info.get("manufacturer", "NIBE"),
            "model": self._management_model(),
            "serial_number": self.device_info.get("serial_number", ""),
            "sw_version": self.bridge_version,
            # Listed under the data entities' device, which routes them.
            "via_device": self.device_id,
        }
        mgmt_device = {k: v for k, v in mgmt_device.items() if v != ""}
        avail = MgmtTopic.AVAIL

        def _pub(topic: str, payload: dict) -> None:
            log_mqtt.debug("Publishing management discovery for %s", topic)  # pragma: no mutate
            self.mqtt.publish(topic, json.dumps(payload), retain=True)

        # One-time (idempotent) cleanup of the pre-refactor preset selector's
        # retained messages — see _LEGACY_PRESET_TOPICS.
        for _topic in _LEGACY_PRESET_TOPICS:
            self.mqtt.publish(_topic, "", retain=True)

        # KNOWN_DYNAMIC (nibe/browser/known_dynamic_points) was replaced by
        # DynamicPointMap (BrowserTopic.DYNAMIC_MAP) — clear any retained
        # message left over from a pre-DynamicPointMap install. The enum
        # member itself is kept (not moved into _LEGACY_PRESET_TOPICS) since
        # it documents what topic is being retired, not a removed family.
        self.mqtt.publish(BrowserTopic.KNOWN_DYNAMIC, "", retain=True)

        _pub(
            MgmtTopic.MODE_CONFIG,
            {
                "name": "Entity Mode",
                "unique_id": "nibe_active_mode",
                "state_topic": MgmtTopic.MODE_STATE,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:tune",
                "entity_category": "diagnostic",
            },
        )
        # Read-only diagnostic — mode is config-level and restart-required
        # (see config.yaml / en.yaml), unlike the removed live preset
        # selector. Publish the current value immediately so it isn't
        # "Unknown" until the next reconciliation; EntityManager republishes
        # this whenever the applied mode actually changes.
        self.mqtt.publish(MgmtTopic.MODE_STATE, mode, retain=True)
        _pub(
            MgmtTopic.STATS_CONFIG,
            {
                "name": "Enabled Entity Stats",
                "unique_id": "nibe_entity_stats",
                "state_topic": MgmtTopic.STATS_STATE,
                "json_attributes_topic": MgmtTopic.STATS_ATTRS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:chart-box",
                "entity_category": "diagnostic",
                "state_class": "measurement",
                "unit_of_measurement": "entities",
            },
        )
        _pub(
            MgmtTopic.AID_CONFIG,
            {
                "name": "Aid Mode",
                "unique_id": "nibe_aid_mode",
                "state_topic": MgmtTopic.AID_STATE,
                "command_topic": MgmtTopic.AID_SET,
                "availability_topic": avail,
                "payload_on": "ON",
                "payload_off": "OFF",
                "device": mgmt_device,
                "icon": "mdi:radiator",
                "optimistic": False,
                "entity_category": "config",
            },
        )
        _pub(
            MgmtTopic.SMART_CONFIG,
            {
                "name": "Smart Mode",
                "unique_id": "nibe_smart_mode",
                "state_topic": MgmtTopic.SMART_STATE,
                "command_topic": MgmtTopic.SMART_SET,
                "availability_topic": avail,
                "options": ["normal", "away"],
                "optimistic": False,
                "device": mgmt_device,
                "icon": "mdi:home-account",
                "entity_category": "config",
            },
        )
        _pub(
            MgmtTopic.ALARM_CONFIG,
            {
                "name": "Active Alarms",
                "unique_id": "nibe_notifications",
                "state_topic": MgmtTopic.ALARM_STATE,
                "json_attributes_topic": MgmtTopic.ALARM_ATTRS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:bell-alert",
                "entity_category": "diagnostic",
                "state_class": "measurement",
                "unit_of_measurement": "alarms",
            },
        )
        _pub(
            MgmtTopic.ALARM_RESET_CONFIG,
            {
                "name": "Reset Alarms",
                "unique_id": "nibe_reset_alarms",
                "command_topic": MgmtTopic.ALARM_RESET_PRESS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:bell-off",
                "entity_category": "config",
            },
        )
        _pub(
            MgmtTopic.ALERTS_CONFIG,
            {
                "name": "Bridge Alerts",
                "unique_id": "nibe_bridge_alerts",
                "state_topic": BrowserTopic.BRIDGE_ALERT,
                "event_types": list(ALERT_TYPES),
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:bell-alert-outline",
                "entity_category": "diagnostic",
            },
        )
        _pub(
            MgmtTopic.FORCE_POLL_CONFIG,
            {
                "name": "Force Poll",
                "unique_id": "nibe_force_poll",
                "command_topic": MgmtTopic.FORCE_POLL_PRESS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:refresh",
                "entity_category": "config",
            },
        )
        if mode == "menus":
            # Only makes sense when a Nibe Menus dashboard actually exists
            # to regenerate — see publish_management_discovery docstring.
            _pub(
                MgmtTopic.REGEN_DASH_CONFIG,
                {
                    "name": "Regenerate Dashboard",
                    "unique_id": "nibe_regen_dashboard",
                    "command_topic": MgmtTopic.REGEN_DASH_PRESS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:view-dashboard-edit",
                    "entity_category": "config",
                },
            )
        else:
            # Clear any retained config left over from a previous menus-mode
            # run — otherwise HA keeps showing the button as a ghost entity
            # pointing at a regen action that no longer applies.
            self.mqtt.publish(MgmtTopic.REGEN_DASH_CONFIG, "", retain=True)
        _pub(
            MgmtTopic.STARTED_CONFIG,
            {
                "name": "Bridge Started",
                "unique_id": "nibe_bridge_started",
                "state_topic": MgmtTopic.STARTED_STATE,
                "json_attributes_topic": MgmtTopic.STARTED_ATTRS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:clock-outline",
                "entity_category": "diagnostic",
                "device_class": "timestamp",
            },
        )
        _pub(
            MgmtTopic.SYSTEM_CONFIG,
            {
                "name": "Detected System",
                "unique_id": "nibe_detected_system",
                "state_topic": MgmtTopic.SYSTEM_STATE,
                "json_attributes_topic": MgmtTopic.SYSTEM_ATTRS,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:heat-pump-outline",
                "entity_category": "diagnostic",
            },
        )
        _pub(
            MgmtTopic.LAST_FETCH_CONFIG,
            {
                "name": "API Last Fetch",
                "unique_id": "nibe_last_fetch_timestamp",
                "state_topic": MgmtTopic.LAST_FETCH_STATE,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:clock-check",
                "entity_category": "diagnostic",
                "device_class": "timestamp",
            },
        )
        _pub(
            MgmtTopic.FETCH_DUR_CONFIG,
            {
                "name": "API Fetch Duration",
                "unique_id": "nibe_fetch_duration",
                "state_topic": MgmtTopic.FETCH_DUR_STATE,
                "availability_topic": avail,
                "device": mgmt_device,
                "icon": "mdi:timer-sand",
                "entity_category": "diagnostic",
                "unit_of_measurement": "s",
                "device_class": "duration",
                "state_class": "measurement",
            },
        )
        _pub(
            MgmtTopic.API_OK_CONFIG,
            {
                "name": "API Reachable",
                "unique_id": "nibe_api_reachable",
                "state_topic": MgmtTopic.API_OK_STATE,
                "availability_topic": avail,
                "payload_on": "ON",
                "payload_off": "OFF",
                "device_class": "connectivity",
                "device": mgmt_device,
                "icon": "mdi:api",
                "entity_category": "diagnostic",
            },
        )

        if debug_mode:
            _pub(
                MgmtTopic.FLUSH_MAP_CONFIG,
                {
                    "name": "Flush Dynamic Map",
                    "unique_id": "nibe_flush_dynamic_map",
                    "command_topic": MgmtTopic.FLUSH_MAP_PRESS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:table-refresh",
                    "entity_category": "config",
                },
            )
            _pub(
                MgmtTopic.RUN_TESTS_CONFIG,
                {
                    "name": "Run Test Suite",
                    "unique_id": "nibe_run_tests",
                    "command_topic": MgmtTopic.RUN_TESTS_PRESS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:test-tube",
                    "entity_category": "config",
                },
            )
            # Sensor that shows last test run result
            _pub(
                f"{_HA_BASE}/sensor/nibe_test_suite_result/config",
                {
                    "name": "Test Suite Result",
                    "unique_id": "nibe_test_suite_result",
                    "state_topic": MgmtTopic.RUN_TESTS_STATE,
                    "json_attributes_topic": MgmtTopic.RUN_TESTS_ATTRS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:test-tube",
                    "entity_category": "diagnostic",
                },
            )
            _pub(
                MgmtTopic.TEST_CONNECTION_CONFIG,
                {
                    "name": "Test API Connection",
                    "unique_id": "nibe_test_connection",
                    "command_topic": MgmtTopic.TEST_CONNECTION_PRESS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:lan-connect",
                    "entity_category": "config",
                },
            )
            # Sensor that shows last connectivity check result
            _pub(
                f"{_HA_BASE}/sensor/nibe_connectivity_check_result/config",
                {
                    "name": "Connectivity Check Result",
                    "unique_id": "nibe_connectivity_check_result",
                    "state_topic": MgmtTopic.TEST_CONNECTION_STATE,
                    "json_attributes_topic": MgmtTopic.TEST_CONNECTION_ATTRS,
                    "availability_topic": avail,
                    "device": mgmt_device,
                    "icon": "mdi:lan-connect",
                    "entity_category": "diagnostic",
                },
            )
        else:
            # Clear any retained debug-entity configs left over from a
            # previous debug-mode run — otherwise HA keeps showing them as
            # ghost entities pointing at debug actions that are unavailable.
            self.mqtt.publish(MgmtTopic.FLUSH_MAP_CONFIG, "", retain=True)
            self.mqtt.publish(MgmtTopic.RUN_TESTS_CONFIG, "", retain=True)
            self.mqtt.publish(f"{_HA_BASE}/sensor/nibe_test_suite_result/config", "", retain=True)
            self.mqtt.publish(MgmtTopic.TEST_CONNECTION_CONFIG, "", retain=True)
            self.mqtt.publish(
                f"{_HA_BASE}/sensor/nibe_connectivity_check_result/config", "", retain=True
            )

        # Initial sensor states
        self.mqtt.publish(MgmtTopic.API_OK_STATE, "ON", retain=True)
        self.mqtt.publish(MgmtTopic.FETCH_DUR_STATE, "0.00", retain=True)
        start_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        self.mqtt.publish(MgmtTopic.LAST_FETCH_STATE, start_iso, retain=True)

        # Reset test suite state on every startup so a 'running' state left by
        # an interrupted run (e.g. add-on rebuild mid-test) does not persist.
        if debug_mode:
            self.mqtt.publish(MgmtTopic.RUN_TESTS_STATE, "unknown", retain=True)
            self.mqtt.publish(
                MgmtTopic.RUN_TESTS_ATTRS,
                json.dumps(
                    {
                        "status": "unknown",
                        "note": "Reset at startup — previous run may have been interrupted.",
                    }
                ),
                retain=True,
            )

        # Mark management interface online
        self.mqtt.publish(MgmtTopic.AVAIL, "online", retain=True)

        # Publish device info for the frontend card
        self.mqtt.publish(
            BrowserTopic.DEVICE_INFO,
            json.dumps(
                {
                    "model": self.device_info.get("model", "Nibe S-series"),
                    "name": self.device_info.get("name", self.device_name),
                    "manufacturer": self.device_info.get("manufacturer", "NIBE"),
                    "serial": self.device_info.get("serial_number", ""),
                }
            ),
            retain=True,
        )
