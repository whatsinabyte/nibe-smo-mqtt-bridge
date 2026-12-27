"""
Nibe SMO S40 → Home Assistant MQTT bridge.

Architecture overview
---------------------
The bridge polls the SMO S40 local REST API and publishes Home Assistant
MQTT discovery configs so that heat-pump data points appear automatically
as HA entities without any manual YAML configuration.

Module structure
----------------
generate_nibe_mqtt.py   ← this file: config, startup, poll loop only
nibe_api.py             ← NibeApiClient: all HTTP to the Nibe device
nibe_entity_detection.py← pure classification functions and lookup tables
nibe_mqtt_publisher.py  ← MqttDiscoveryPublisher: all MQTT topic/publish logic
nibe_entity_manager.py  ← EntityManager: point registry, enable/disable, polling
nibe_ha_integration.py  ← notifications, registry watcher, management handlers

Design decisions
----------------
MQTT-first state
    Retained discovery configs in the broker are the single source of truth
    for which entities are enabled.  On restart the bridge reads these back
    via scan_mqtt_discovery() rather than keeping a separate state file.

Entity type detection strategy
    The Nibe firmware metadata is too ambiguous for reliable auto-detection
    of entity types.  ENTITY_TYPE_OVERRIDES (in nibe_entity_detection.py) is
    the authoritative override table.  binary_sensor in particular CANNOT be
    auto-detected — a point is only classified as binary_sensor after the
    developer has confirmed it in the HA UI.

Dynamic points
    Some Nibe operating modes expose extra data points only while active.
    The bridge detects these by comparing each bulk-fetch response to a
    baseline set captured at startup and auto-enables them.

Threading model
    The main thread runs a sleep loop that fires update_all_states() every
    bulk_interval seconds.  MQTT callbacks run on paho's network thread.
    Write commands are dispatched to a single-worker ThreadPoolExecutor.
    A dedicated daemon thread (HAEntityRegistryWatcher) holds a long-lived
    WebSocket to the HA Core API.
"""

import argparse
import atexit
import base64
import concurrent.futures
import datetime
import faulthandler
import json
import logging
import os
import re
import signal
import ssl
import sys
import threading
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import yaml

try:
    import paho.mqtt.client as mqtt
except ImportError:
    # Use proper logging instead of print
    logging.getLogger("nibe.startup").error(
        "paho-mqtt library not found. Install with: pip install paho-mqtt"
    )
    sys.exit(1)


import contextlib

from nibe_api import NibeApiClient
from nibe_entity_detection import MODES
from nibe_entity_manager import (
    EntityManager,
    _build_device_info,
    _load_value_mapping_translations,
    decide_startup_action,
)
from nibe_ha_integration import (
    HAEntityRegistryWatcher,
    ManagementCommandHandler,
    _get_ha_language,
    dismiss_ha,
    notify_ha,
    update_alarm_state,
    update_device_modes,
    update_stats_and_health,
)
from nibe_lovelace import (
    _build_point_to_menu,
    _load_menu_structure_yaml,
    build_menu_points,
    copy_card_file,
    provision_lovelace_ui,
    remove_menu_dashboard,
    schedule_menu_dashboard_regen,
    teardown_lovelace,
)
from nibe_mqtt_publisher import (
    HA_ALL_TOPICS_WILDCARD,
    HA_TOPIC_PREFIX,
    MGMT_AVAIL_TOPIC,
    MQTT_PREFIX,
    BrowserTopic,
    MgmtTopic,
    MqttDiscoveryPublisher,
)
from nibe_system_detection import family_from_model_name
from nibe_test_runner import abort_test_suite
from nibe_utils import (
    TLS_COMPAT_CIPHERS,
    as_object,
    atomic_write_text,
    device_cert_name,
    never_raises,
)

# ============================================================================
# BRIDGE VERSION
# ============================================================================


def _load_bridge_version() -> str:
    """Read the version: field from config.yaml — the single source of truth
    for the add-on version (matches the HA add-on store listing and the
    GitHub release tag). Never hardcode a duplicate version string here; a
    prior hardcoded literal silently drifted from config.yaml with no test
    catching it — see test_bridge_version_matches_config_yaml, which now
    guards against that regression.

    Tries /config.yaml first (the path config.yaml is copied to in the
    Docker image, see Dockerfile), then falls back to repo-relative paths
    for local/dev runs and sandboxed test environments outside the container.
    """
    candidates = [
        "/config.yaml",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config.yaml"),
    ]
    for path in candidates:
        try:
            with open(path, encoding="utf-8") as f:
                version: str = yaml.safe_load(f)["version"]
                return version
        except (OSError, KeyError, TypeError, yaml.YAMLError):
            continue
    raise RuntimeError(
        "Could not determine BRIDGE_VERSION: config.yaml not found at any known path"
    )


BRIDGE_VERSION = _load_bridge_version()

# ============================================================================
# CONFIGURATION
# ============================================================================


@dataclass
class BridgeConfig:
    """Fully resolved bridge configuration.

    Constructed by ``load_config()`` after merging all sources in priority order
    (CLI > env > options.json > secrets.yaml > defaults).  Using a dataclass
    rather than a raw dict gives:

    * Type-checked fields — typos in field names are caught at construction time.
    * IDE auto-complete and jump-to-definition for every config field.
    * Easy unit testing — construct ``BridgeConfig(api_host="10.0.0.1", ...)``
      directly in tests without touching the filesystem or env vars.
    * ``__repr__`` for free (useful in logs; credentials are Optional so they
      show as ``None`` when absent rather than leaking).
    """

    # Connection
    api_host: str = "192.168.2.201"
    api_port: int = 8443
    mqtt_broker: str = "core-mosquitto"
    mqtt_port: int = 1883

    # Credentials
    mqtt_username: str | None = None
    mqtt_password: str | None = None
    nibe_username: str | None = None
    nibe_password: str | None = None
    nibe_basic_auth: str | None = None

    # Identity
    device_name: str = "Nibe SMO S40"
    device_id: str = "nibe_heatpump_001"

    # Query language for the Nibe REST API (BCP-47 tag, e.g. "nl"). "auto"
    # (config.yaml's default) means "not explicitly set" — load_config()
    # resolves this to HA's own configured language via the Supervisor API
    # in that case; any other value here always wins over auto-detection.
    language: str = "auto"

    # Behaviour
    poll_interval: int = 30
    log_level: str = "info"
    mode: str = "essential"
    mode_switch_behavior: str = "replace"
    debug_mode: bool = False
    api_failure_threshold: int = 3
    changelog_retention_days: int = 90

    # Lifecycle — remove the Lovelace dashboard/resources and card file on
    # clean uninstall (surfaced as NIBE_REMOVE_FRONTEND=1 by run.sh).
    remove_frontend: bool = False

    # TLS — optional CA certificate for verifying the Nibe device's self-signed cert.
    # When set, TLS verification is fully enabled against this CA.
    # When unset (default), verification is disabled with a startup warning.
    nibe_ca_cert: str | None = None

    # MQTT TLS — optional; set mqtt_tls=True and optionally mqtt_ca_cert to
    # encrypt broker traffic and protect MQTT credentials in transit.
    mqtt_tls: bool = False
    mqtt_ca_cert: str | None = None

    # Derived — populated by load_config(), not set by callers
    api_base_url: str = ""
    nibe_auth: str | None = None

    # Deferred log warnings collected before logging was ready
    warnings: list[str] = field(default_factory=list)

    def __repr__(self) -> str:
        """Return a log-safe representation — all credential fields are redacted."""

        def _mask(val: str | None) -> str:
            return "***" if val else "None"

        return (
            f"BridgeConfig("
            f"api={self.api_host}:{self.api_port}, "
            f"mqtt={self.mqtt_broker}:{self.mqtt_port}, "
            f"mqtt_user={_mask(self.mqtt_username)}, "
            f"mqtt_password={_mask(self.mqtt_password)}, "
            f"nibe_user={_mask(self.nibe_username)}, "
            f"nibe_password={_mask(self.nibe_password)}, "
            f"nibe_basic_auth={_mask(self.nibe_basic_auth)}, "
            f"nibe_auth={_mask(self.nibe_auth)}, "
            f"device={self.device_name!r}, "
            f"mode={self.mode!r}, "
            f"poll={self.poll_interval}s"
            f")"
        )


def load_config(cli_args: argparse.Namespace | None = None) -> BridgeConfig:
    """Resolve runtime configuration from all sources into a BridgeConfig.

    Sources are applied lowest-to-highest priority — each step unconditionally
    overwrites what came before, so no guard logic is needed anywhere.

    Priority (highest wins):
      4. CLI arguments  — log level and mode only (used by run.sh)
      3. Environment variables — non-credential settings for development/Docker
      2. options.json   — standard HA add-on configuration (primary source)
      1. secrets.yaml   — lowest priority; sets only what options.json omits
         (nibe_basic_auth and mqtt credentials)

    Credentials (nibe_username/password, mqtt_username/password) are only
    read from options.json and secrets.yaml — not from environment variables,
    to avoid credentials leaking into process listings or Docker inspect output.
    """
    cfg = BridgeConfig()
    deferred_warnings: list[str] = []

    _VALID_POLL_INTERVALS = {15, 30, 60, 120, 300}

    def _opt_str(options: dict, key: str) -> str | None:
        v = options.get(key)
        return str(v) if v else None

    def _opt_int(options: dict, key: str) -> int | None:
        """The option as a whole number, or None when absent or not one.

        A value that is not a number is ignored with a warning, never raised:
        the options are read in one block, and an error there would drop every
        option after it — among them the TLS settings, which would then read
        as "not configured" and connect unverified and unencrypted. Home
        Assistant validates the file against config.yaml's schema; a file
        written by hand (a standalone container) is not.
        """
        v = options.get(key)
        if v is None:
            return None
        try:
            # A JSON number may be written 30.0; int(str(30.0)) would refuse it.
            return int(v) if isinstance(v, float) else int(str(v))
        except (ValueError, OverflowError):
            deferred_warnings.append(f"options.json: {key}={v!r} is not a whole number — ignored")
            return None

    def _validated_poll(value: int, source: str) -> int:
        """Clip poll interval to nearest valid value and warn if not exact."""
        if value in _VALID_POLL_INTERVALS:
            return value
        clipped = min(_VALID_POLL_INTERVALS, key=lambda x: abs(x - value))
        deferred_warnings.append(
            f"{source}: poll_interval={value} is not a valid value "
            f"{sorted(_VALID_POLL_INTERVALS)} — using {clipped}s"
        )
        return clipped

    # Sources are applied lowest-to-highest priority so each later step
    # unconditionally overwrites what came before — no guard logic needed.
    #
    # Priority (highest wins):
    #   4 (last)  CLI arguments
    #   3         Environment variables
    #   2         options.json  — primary HA add-on UI source
    #   1 (first) secrets.yaml — lowest priority, sets only what options.json omits

    # ── 1. secrets.yaml — credentials only ────────────────────────────────
    # Supports nibe_basic_auth (pre-encoded Basic token) and mqtt credentials.
    # Values may contain any character including '#' — quoted values have
    # their surrounding quotes stripped; unquoted values are read to end of line.
    for path in ["/config/secrets.yaml", "/homeassistant/secrets.yaml", "./secrets.yaml"]:
        try:
            if not os.path.exists(path):
                continue
            with open(path) as f:
                _secrets_content = f.read()

            def _yaml_val(key: str, _src: str = _secrets_content) -> str | None:
                # Match: key: "value" or key: 'value' or key: bare_value
                # Quoted: captures everything between the quotes (allows # and spaces).
                # Unquoted: to end of line, minus a trailing comment — in YAML a
                # '#' preceded by whitespace starts one, so `pw: s3cret  # broker`
                # is "s3cret", while `pw: a#b` keeps its '#'. Both used to be read
                # whole, the comment becoming part of the credential.
                # [ \t]* rather than \s* after the colon: \s also matches the
                # newline, so an empty `key:` took the whole next line as its value.
                m = re.search(
                    rf"^{re.escape(key)}:[ \t]*"
                    rf'(?:"([^"]*)"'  # double-quoted value
                    rf"|'([^']*)'"  # single-quoted value
                    rf"|([^\n]*))",  # bare value (rest of line)
                    _src,
                    re.MULTILINE,
                )
                if not m:
                    return None
                if m.group(1) is not None or m.group(2) is not None:
                    return (m.group(1) or m.group(2) or "").strip() or None
                bare = m.group(3) or ""
                if bare.startswith("#"):
                    return None  # `key: # comment` — no value
                return re.split(r"\s#", bare, maxsplit=1)[0].strip() or None

            cfg.mqtt_username = _yaml_val("mqtt_user") or cfg.mqtt_username
            cfg.mqtt_password = _yaml_val("mqtt_password") or cfg.mqtt_password
            cfg.nibe_basic_auth = _yaml_val("nibe_basic_auth") or cfg.nibe_basic_auth
            break
        except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
            deferred_warnings.append(f"Could not read secrets file {path}: {e}")

    # ── 2. HA add-on options.json ──────────────────────────────────────────
    try:
        if os.path.exists("/data/options.json"):
            with open("/data/options.json") as f:
                opts = json.load(f)
            cfg.api_host = _opt_str(opts, "nibe_host") or cfg.api_host
            cfg.api_port = _opt_int(opts, "nibe_port") or cfg.api_port
            cfg.mqtt_broker = _opt_str(opts, "mqtt_host") or cfg.mqtt_broker
            cfg.mqtt_port = _opt_int(opts, "mqtt_port") or cfg.mqtt_port
            cfg.mqtt_username = _opt_str(opts, "mqtt_username") or cfg.mqtt_username
            cfg.mqtt_password = _opt_str(opts, "mqtt_password") or cfg.mqtt_password
            cfg.nibe_username = _opt_str(opts, "nibe_username") or cfg.nibe_username
            cfg.nibe_password = _opt_str(opts, "nibe_password") or cfg.nibe_password
            cfg.device_name = _opt_str(opts, "device_name") or cfg.device_name
            cfg.language = _opt_str(opts, "language") or cfg.language
            cfg.log_level = _opt_str(opts, "log_level") or cfg.log_level
            cfg.mode = _opt_str(opts, "mode") or cfg.mode
            cfg.mode_switch_behavior = (
                _opt_str(opts, "mode_switch_behavior") or cfg.mode_switch_behavior
            )
            if "debug_mode" in opts:
                cfg.debug_mode = bool(opts["debug_mode"])
            poll_interval = _opt_int(opts, "poll_interval")
            if poll_interval:
                cfg.poll_interval = _validated_poll(poll_interval, "options.json")
            failure_threshold = _opt_int(opts, "api_failure_threshold")
            if failure_threshold:
                # Upper bound (100) mirrors config.yaml's schema: int(1,100).
                cfg.api_failure_threshold = max(1, min(100, failure_threshold))
            retention_days = _opt_int(opts, "changelog_retention_days")
            if retention_days:
                # Upper bound (3650) mirrors config.yaml's schema: int(1,3650).
                cfg.changelog_retention_days = max(1, min(3650, retention_days))
            if opts.get("nibe_ca_cert"):
                cfg.nibe_ca_cert = str(opts["nibe_ca_cert"])
            if opts.get("mqtt_tls") is True:
                cfg.mqtt_tls = True
            if opts.get("mqtt_ca_cert"):
                cfg.mqtt_ca_cert = str(opts["mqtt_ca_cert"])
    except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
        deferred_warnings.append(f"Could not read /data/options.json: {e}")

    # ── 3. Environment variables — non-credential settings only ───────────
    # Credentials are intentionally excluded: env vars appear in process
    # listings and Docker inspect output, making them unsuitable for secrets.
    # Exception: NIBE_MQTT_SVC_* variables are set by run.sh from the
    # Supervisor Services API — these are Supervisor-injected values, not
    # user-provided secrets, and are treated as infrastructure plumbing.
    env = os.environ
    if env.get("NIBE_API_HOST"):
        cfg.api_host = env["NIBE_API_HOST"]
    if env.get("NIBE_MQTT_BROKER"):
        cfg.mqtt_broker = env["NIBE_MQTT_BROKER"]
    if env.get("NIBE_MQTT_SVC_USERNAME"):
        cfg.mqtt_username = env["NIBE_MQTT_SVC_USERNAME"]
    if env.get("NIBE_MQTT_SVC_PASSWORD"):
        cfg.mqtt_password = env["NIBE_MQTT_SVC_PASSWORD"]
    if env.get("NIBE_DEVICE_NAME"):
        cfg.device_name = env["NIBE_DEVICE_NAME"]
    if env.get("NIBE_LOG_LEVEL"):
        cfg.log_level = env["NIBE_LOG_LEVEL"]
    if env.get("NIBE_MODE"):
        cfg.mode = env["NIBE_MODE"]
    if env.get("NIBE_MODE_SWITCH_BEHAVIOR"):
        cfg.mode_switch_behavior = env["NIBE_MODE_SWITCH_BEHAVIOR"]
    if env.get("NIBE_LANGUAGE"):
        cfg.language = env["NIBE_LANGUAGE"]
    if env.get("NIBE_REMOVE_FRONTEND") == "1":
        cfg.remove_frontend = True

    # Numeric env vars get their own try/except, unlike the plain string
    # settings above — a misconfigured/non-numeric value here must not crash
    # the whole add-on at startup (load_config runs before any exception
    # handling is installed), matching the defensive pattern already used
    # for options.json above.
    def _env_int(name: str) -> int | None:
        """The variable as a whole number; None when unset, blank or not one
        (with a warning). Each is read on its own, so a bad one cannot drop
        the others."""
        raw = env.get(name)
        if not raw:
            return None
        try:
            return int(raw)
        except ValueError:
            deferred_warnings.append(f"{name}={raw!r} is not a whole number — ignored")
            return None

    api_port = _env_int("NIBE_API_PORT")
    if api_port is not None:
        cfg.api_port = api_port
    mqtt_port = _env_int("NIBE_MQTT_PORT")
    if mqtt_port is not None:
        cfg.mqtt_port = mqtt_port
    poll_interval_env = _env_int("NIBE_POLL_INTERVAL")
    if poll_interval_env is not None:
        cfg.poll_interval = _validated_poll(poll_interval_env, "NIBE_POLL_INTERVAL")
    threshold_env = _env_int("NIBE_API_FAILURE_THRESHOLD")
    if threshold_env is not None:
        cfg.api_failure_threshold = max(1, min(100, threshold_env))

    # ── 4. CLI arguments — log level and mode only ───────────────────────
    # run.sh passes --log-level and --mode; other settings come from
    # options.json so the add-on UI remains the single source of truth.
    if cli_args:
        if cli_args.log_level:
            cfg.log_level = cli_args.log_level
        if cli_args.mode:
            cfg.mode = cli_args.mode

    # ── Validate mode/log_level against the same sets config.yaml's schema
    # promises — the schema only guards options.json; a hand-edited
    # options.json or the NIBE_MODE/NIBE_LOG_LEVEL env vars (dev/Docker-only,
    # not exposed via the HA UI) bypass it entirely. An unrecognised mode
    # would otherwise silently disable every enabled entity in apply_mode()
    # (MODES.get() returns None, falls through to an empty target set) with
    # no warning distinguishing it from a deliberate mode: none.
    _VALID_LOG_LEVELS = {"debug", "info", "warning", "error"}
    if cfg.mode not in MODES:
        deferred_warnings.append(
            f"mode={cfg.mode!r} is not valid {sorted(MODES)} — using 'essential'"
        )
        cfg.mode = "essential"
    if cfg.log_level.lower() not in _VALID_LOG_LEVELS:
        deferred_warnings.append(
            f"log_level={cfg.log_level!r} is not valid {sorted(_VALID_LOG_LEVELS)} — using 'info'"
        )
        cfg.log_level = "info"
    _VALID_MODE_SWITCH_BEHAVIORS = {"replace", "merge"}
    if cfg.mode_switch_behavior not in _VALID_MODE_SWITCH_BEHAVIORS:
        deferred_warnings.append(
            f"mode_switch_behavior={cfg.mode_switch_behavior!r} is not valid "
            f"{sorted(_VALID_MODE_SWITCH_BEHAVIORS)} — using 'replace'"
        )
        cfg.mode_switch_behavior = "replace"

    # ── Language auto-detection ────────────────────────────────────────────
    # An explicit `language` from any source above always wins. Only when
    # it's "auto" (config.yaml's default; a blank one from options.json or
    # NIBE_LANGUAGE is skipped above and leaves it there) do we ask HA's own
    # configured language via the Supervisor API — same precedence pattern
    # as mqtt_host's auto-discovery.
    if cfg.language == "auto":
        cfg.language = _get_ha_language()

    # ── Derived values ─────────────────────────────────────────────────────
    cfg.api_base_url = f"https://{cfg.api_host}:{cfg.api_port}/api/v1/devices/0"

    # Credentials entered in the add-on UI win; secrets.yaml's pre-encoded
    # token is only the fallback when they're blank (DOCS.md: secrets.yaml
    # "only fills in credential fields left blank"). The token used to win,
    # so a stale one kept being sent after the UI credentials were changed.
    if cfg.nibe_username and cfg.nibe_password:
        token = base64.b64encode(f"{cfg.nibe_username}:{cfg.nibe_password}".encode()).decode()
        cfg.nibe_auth = f"Basic {token}"
    elif cfg.nibe_basic_auth:
        token = cfg.nibe_basic_auth
        cfg.nibe_auth = token if token.startswith("Basic ") else f"Basic {token}"

    cfg.warnings = deferred_warnings
    return cfg


# ============================================================================
# LOGGING
# ============================================================================


def _build_logging(level: str) -> None:
    numeric = getattr(logging, level.upper(), logging.INFO)
    root = logging.getLogger("nibe")
    if root.handlers:
        root.setLevel(numeric)
        return
    root.setLevel(numeric)
    handler = logging.StreamHandler()
    handler.setLevel(logging.DEBUG)

    class _Formatter(logging.Formatter):
        def format(self, record: logging.LogRecord) -> str:
            ct = datetime.datetime.fromtimestamp(record.created).astimezone()
            ts = ct.strftime("%Y-%m-%d %H:%M:%S") + f".{ct.microsecond // 1000:03d}"
            return f"{ts} [{record.levelname:<8}] {record.name}: {record.getMessage()}"

    handler.setFormatter(_Formatter())
    root.addHandler(handler)


log_api = logging.getLogger("nibe.api")
log_mqtt = logging.getLogger("nibe.mqtt")
log_restore = logging.getLogger("nibe.restore")
log_startup = logging.getLogger("nibe.startup")
log_entities = logging.getLogger("nibe.entities")

_ALARM_POLL_INTERVAL = 10  # seconds — fixed, not user-configurable
_SHUTDOWN_TIMEOUT = 35  # seconds to wait for executors on clean shutdown
# (slightly longer than the 30s API request timeout)


# ============================================================================
# CLI ARGUMENT PARSING
# ============================================================================


def parse_arguments() -> argparse.Namespace:
    """Parse CLI arguments for log level and mode.

    Both flags default to None, not their eventual runtime default
    ('info'/'essential') — load_config() and _resolve_initial_mode() use
    ``if cli_args.log_level`` / ``if args.mode`` truthiness checks to decide
    whether the CLI explicitly overrides options.json/env-var settings.
    A truthy argparse default would make that check always true even when
    the caller never passed -l/-m, silently discarding NIBE_LOG_LEVEL/
    NIBE_MODE env vars and making run.sh's own options.json passthrough the
    only way those settings could ever take effect. BridgeConfig's own
    dataclass defaults already supply 'info'/'essential' as the final
    fallback, so nothing is lost by leaving the CLI defaults empty here.
    """
    parser = argparse.ArgumentParser(description="Nibe S-Series MQTT Bridge")
    # No default: argparse gives None, which load_config reads as "not set".
    parser.add_argument("-l", "--log-level", choices=["debug", "info", "warning", "error"])
    parser.add_argument(
        "-m", "--mode", choices=["essential", "monitoring", "advanced", "menus", "all", "none"]
    )
    return parser.parse_args()


# ============================================================================
# CARD FILE HELPERS
# ============================================================================


def _cleanup_mqtt_retained(mqtt_client: Any) -> None:
    """Remove all retained MQTT messages published by this bridge.

    The bridge owns two topic namespaces:
      homeassistant/+/+/+         — per-entity discovery configs, states,
                                   attributes, and availability topics.
                                   All bridge entity IDs start with "nibe_"
                                   and are filtered in _on_retained.
      nibe/browser/#             — point metadata, enabled state, changelog,
                                   dynamic events, and scan sentinel.

    Deletion is done by publishing an empty (zero-byte) retained payload to
    each topic, which is the standard MQTT mechanism for clearing a retained
    message.  A wildcard subscription is used to collect the current set of
    retained topics before clearing them, using the same sentinel pattern as
    scan_mqtt_discovery() to reliably detect end-of-retained-messages.

    Parameters
    ----------
    mqtt_client :
        The connected paho MQTT client instance.
    """
    _SCAN_TIMEOUT = 15
    _SENTINEL = BrowserTopic.SCAN_SENTINEL.value

    log_startup.info("Collecting retained MQTT topics for cleanup...")  # pragma: no mutate
    retained_topics = set()
    sentinel_received = threading.Event()

    @never_raises(log_mqtt, "the scan of retained topics")
    def _on_retained(_client: Any, _userdata: Any, message: Any) -> None:
        topic = message.topic
        if not message.retain or not message.payload or topic == _SENTINEL:
            return
        # Only collect topics that belong to this bridge.
        # Bridge HA topics follow the pattern homeassistant/<domain>/nibe_<id>/<suffix>
        # so the third segment always starts with "nibe_".
        # The nibe/browser/# namespace is always ours so no filter needed there.
        parts = topic.split("/")
        if topic.startswith(HA_TOPIC_PREFIX) and (
            len(parts) < 3 or not parts[2].startswith("nibe_")
        ):
            return
        retained_topics.add(topic)

    @never_raises(log_mqtt, "the retained-topic scan sentinel")
    def _on_sentinel(_client: Any, _userdata: Any, _message: Any) -> None:
        sentinel_received.set()

    # Subscribe to both bridge namespaces with wildcards.
    # Note: MQTT wildcards must match complete topic levels — "nibe_+" is not
    # valid. We use "homeassistant/+/+/+" to collect all discovery topics and
    # then only clear the ones that belong to this bridge (unique_id starts
    # with "nibe_"), relying on the payload filter in _on_retained.
    ha_wildcard = HA_ALL_TOPICS_WILDCARD
    browser_wildcard = f"{MQTT_PREFIX}/#"

    mqtt_client.subscribe(ha_wildcard)
    mqtt_client.subscribe(browser_wildcard)
    mqtt_client.message_callback_add(ha_wildcard, _on_retained)
    mqtt_client.message_callback_add(browser_wildcard, _on_retained)
    mqtt_client.subscribe(_SENTINEL)
    mqtt_client.message_callback_add(_SENTINEL, _on_sentinel)

    # Sentinel flush: any retained messages arrive before this non-retained one
    mqtt_client.publish(_SENTINEL, "cleanup", retain=False)

    if not sentinel_received.wait(timeout=_SCAN_TIMEOUT):
        # pragma: no mutate start
        log_startup.warning(
            "Sentinel timeout after %ds during MQTT cleanup — "
            "some retained messages may not have been collected",
            _SCAN_TIMEOUT,
        )
        # pragma: no mutate end

    # Tear down callbacks and subscriptions
    mqtt_client.message_callback_remove(ha_wildcard)
    mqtt_client.message_callback_remove(browser_wildcard)
    mqtt_client.message_callback_remove(_SENTINEL)
    mqtt_client.unsubscribe(ha_wildcard)
    mqtt_client.unsubscribe(browser_wildcard)
    mqtt_client.unsubscribe(_SENTINEL)

    if not retained_topics:
        log_startup.info("No retained MQTT messages found to clean up")  # pragma: no mutate
        return

    # pragma: no mutate start
    log_startup.info("Clearing %d retained MQTT topics...", len(retained_topics))
    # pragma: no mutate end
    pending = []
    for topic in retained_topics:
        result = mqtt_client.publish(topic, payload=None, retain=True)
        pending.append((topic, result))

    # Wait for publishes to confirm — best-effort, 2s per message
    cleared = 0
    for topic, result in pending:
        try:
            result.wait_for_publish(timeout=2.0)
            cleared += 1
            log_startup.debug("Cleared retained topic: %s", topic)  # pragma: no mutate
        except (ValueError, RuntimeError) as e:
            # wait_for_publish() only raises these two — ValueError if the
            # outgoing queue was full, RuntimeError for any other publish
            # failure (e.g. disconnected mid-publish).
            log_startup.warning("Could not confirm clear for %s: %s", topic, e)  # pragma: no mutate

    # pragma: no mutate start
    log_startup.info(
        "MQTT cleanup complete — cleared %d/%d retained topics", cleared, len(retained_topics)
    )
    # pragma: no mutate end


# ===========================================================================
# Startup helpers — extracted from main() for testability
# ===========================================================================


def _build_ssl_context(ca_cert_path: str | None) -> ssl.SSLContext:
    """Build an SSL context for the Nibe API connection.

    When *ca_cert_path* points to an existing file, full chain verification
    is enabled against that CA.  When it is set but the file doesn't exist,
    the error is logged and FileNotFoundError raised: a verified connection
    was asked for, so there is no fallback to an unverified one.  With no
    *ca_cert_path* a permissive context is returned that accepts self-signed
    certificates — the only practical default for a local device with no
    trusted CA.
    """
    if ca_cert_path and os.path.exists(ca_cert_path):
        ctx = ssl.create_default_context(cafile=ca_cert_path)
        # Same compatibility widening as the self-signed branch: the
        # controller's old TLS stack doesn't change when its certificate is
        # trusted. Verification (CERT_REQUIRED) stays on.
        ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        ctx.set_ciphers(TLS_COMPAT_CIPHERS)
        pinned_name = device_cert_name(ca_cert_path)
        if pinned_name is not None:
            # The controller's own self-signed cert (no subjectAltName): it
            # can't match the configured host, and as the only trust anchor
            # it already pins the device — see device_cert_name.
            ctx.check_hostname = False
            # pragma: no mutate start
            log_startup.info(
                "Nibe API TLS: verification enabled, pinned to the device certificate %s (CN=%s, host name not checked)",
                ca_cert_path,
                pinned_name,
            )
            # pragma: no mutate end
            return ctx
        # pragma: no mutate start
        log_startup.info("Nibe API TLS: verification enabled using CA cert %s", ca_cert_path)
        # pragma: no mutate end
        return ctx

    if ca_cert_path:
        # Configured but missing: the user asked for a verified connection,
        # so don't quietly fall back to an unverified one. /ssl is the usual
        # mistake, as it isn't mapped here.
        # pragma: no mutate start
        log_startup.error(
            "TLS: nibe_ca_cert file %s not found — not connecting without verification. "
            "The add-on sees Home Assistant's config folder as /homeassistant "
            "(/config/nibe-ca.pem is /homeassistant/nibe-ca.pem here) and has no access to /ssl. "
            "Correct the path, or leave nibe_ca_cert blank to connect without verification.",
            ca_cert_path,
        )
        # pragma: no mutate end
        raise FileNotFoundError(ca_cert_path)
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    # Verification is already off above, so these don't weaken security —
    # they widen compatibility with the Nibe controller's old embedded TLS
    # stack, which can offer ciphers below OpenSSL's default SECLEVEL=2 or
    # negotiate below the platform's default minimum TLS version.
    ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    ctx.set_ciphers(TLS_COMPAT_CIPHERS)
    # pragma: no mutate start
    log_startup.warning(
        "TLS: Certificate verification disabled (self-signed cert). "
        "Enable verification by setting 'nibe_ca_cert' in add-on options."
    )
    # pragma: no mutate end
    return ctx


_DEVICE_ID_FILE = "/data/device_id"


def _derive_device_id(response: dict, fallback: str, persist_path: str | None = None) -> str:
    """Derive a stable HA-safe device identifier from the API response.

    Uses the controller's serial number so two bridges running against
    different controllers on the same broker produce distinct identifiers.

    The resolved serial-based id is persisted to *persist_path* so that a
    LATER startup where the device happens to be transiently unreachable
    (flaky network, a firmware reboot, the kind of intermittent connectivity
    issue this add-on's users have hit in practice) reuses the same id
    instead of silently falling back to *fallback* — the generic config
    default. Without this, device_id flip-flops between the real
    serial-derived value and the generic default across restarts depending
    on whether that specific startup's connection attempt happened to
    succeed, and every entity (most importantly the Management device,
    which is published unconditionally at every startup regardless of
    whether point discovery succeeds) gets recreated under a *different*
    HA device identity each time this happens — the old one is never
    cleaned up, since the bridge has no way to know it was ever assigned.
    The result is an accumulating pile of empty "ghost" devices in HA, all
    sharing the same display name, that a user has to notice and manually
    delete. Falls back to *fallback* only on a genuinely first-ever
    startup, before any real id has ever been learned.
    """
    # Resolved inside the function body, not as a default-argument value —
    # default arguments are bound once at function-definition time, so a
    # test (or anything else) patching the module-level _DEVICE_ID_FILE
    # constant after import would have no effect on an already-bound
    # default. Reading it here re-evaluates the current module attribute
    # on every call instead.
    if persist_path is None:
        persist_path = _DEVICE_ID_FILE

    serial_raw = as_object(response.get("product")).get("serialNumber")
    serial = serial_raw.strip() if isinstance(serial_raw, str) else ""
    if serial:
        safe = "".join(c for c in serial.lower() if c.isalnum() or c == "_")
        device_id = f"nibe_{safe}"
        log_startup.info("Device ID derived from serial number: %s", device_id)  # pragma: no mutate
        try:
            # Atomic: this file is read back as `f.read().strip()` and used
            # only `if persisted:`, so a truncated write reads as empty and
            # silently falls through to the generic fallback id — producing
            # exactly the duplicate HA device this persistence exists to
            # prevent. See atomic_write_text.
            atomic_write_text(persist_path, device_id)
        except OSError as e:
            # pragma: no mutate start
            log_startup.warning(
                "Could not persist device_id to %s: %s — a future startup during "
                "a transient outage may fall back to the generic default instead.",
                persist_path,
                e,
            )
            # pragma: no mutate end
        return device_id

    try:
        with open(persist_path, encoding="utf-8") as f:
            persisted = f.read().strip()
    except OSError:
        persisted = ""
    if persisted:
        # pragma: no mutate start
        log_startup.warning(
            "Serial number not available this startup (device unreachable?) — "
            "reusing the previously learned device_id '%s' instead of the "
            "generic default, to avoid creating a duplicate HA device.",
            persisted,
        )
        # pragma: no mutate end
        return persisted

    # pragma: no mutate start
    log_startup.warning(
        "Serial number not available — using default device_id '%s'. "
        "Running two bridges without serial numbers may cause HA device collisions.",
        fallback,
    )
    # pragma: no mutate end
    return fallback


def _resolve_initial_mode(args: argparse.Namespace, cfg: "BridgeConfig") -> str:
    """Return the effective entity mode: CLI flag takes priority over config."""
    result: str = args.mode if args.mode else cfg.mode
    return result


def _build_mqtt_client_id(device_id: str) -> str:
    """Return an MQTT client ID derived from device_id, capped at 23 chars.

    23 chars satisfies conservative MQTT 3.1 broker limits; modern brokers
    accept much longer IDs but the cap ensures compatibility.
    """
    return device_id[:23]


def _configure_mqtt_tls(mqtt_client: Any, cfg: "BridgeConfig") -> None:
    """Apply TLS settings to *mqtt_client* according to *cfg*.

    Four cases:
    - TLS on  + CA cert file exists  → tls_set with the CA cert path
    - TLS on  + no CA cert           → tls_set with system CA store
    - TLS off + credentials present  → warning (plaintext credentials)
    - TLS off + no credentials       → silent (nothing to protect)
    """
    if cfg.mqtt_tls:
        ca = cfg.mqtt_ca_cert if (cfg.mqtt_ca_cert and os.path.exists(cfg.mqtt_ca_cert)) else None
        if cfg.mqtt_ca_cert and ca is None:
            # Falls back to the system CA store, which still verifies: a broker
            # with a private CA then fails the handshake with a bare SSL error.
            log_mqtt.warning(
                "mqtt_ca_cert file %s not found — verifying against the system CA store "
                "instead. The add-on sees Home Assistant's config folder as /homeassistant "
                "(/config/mqtt-ca.pem is /homeassistant/mqtt-ca.pem here).",
                cfg.mqtt_ca_cert,
            )
        mqtt_client.tls_set(ca_certs=ca)
        # pragma: no mutate start
        log_mqtt.info(
            "MQTT TLS enabled%s",
            f" (CA: {ca})" if ca else " (system CA store)",
        )
        # pragma: no mutate end
    else:
        if cfg.mqtt_username:
            # pragma: no mutate start
            log_mqtt.warning(
                "MQTT TLS disabled — credentials sent in plaintext. "
                "Enable with 'mqtt_tls: true' in add-on options."
            )
            # pragma: no mutate end


def _run_scan_with_retry(
    entity_manager: EntityManager,
    retries: int = 3,
    backoffs: list[int] | None = None,
) -> set[int]:
    """Scan MQTT for retained discovery configs, retrying on empty results.

    Returns immediately when the scan finds at least one config.  On failure
    (empty result) waits *backoffs[attempt]* seconds before retrying, up to
    *retries* total attempts.  Always returns a set (possibly empty).
    """
    if backoffs is None:
        backoffs = [3, 6, 12]

    result = entity_manager.scan_mqtt_discovery()
    for attempt, wait in enumerate(backoffs, start=1):
        if result:
            break
        if attempt >= retries:
            break
        # pragma: no mutate start
        log_restore.info(
            "Scan returned 0 configs (attempt %d/%d) — broker may still be "
            "loading. Retrying in %ds...",
            attempt,
            retries,
            wait,
        )
        # pragma: no mutate end
        time.sleep(wait)
        result = entity_manager.scan_mqtt_discovery()
    return result


def _execute_startup_action(
    entity_manager: EntityManager,
    startup_action: str,
    applied_mode: str | None,
    initial_mode: str,
    mqtt_client: Any,
    device_name: str,
) -> None:
    """Execute the startup action determined by decide_startup_action().

    Logs the context-specific startup message for each action, then delegates
    the actual mutations (apply_mode / restore_from_mqtt / record_applied_mode)
    to entity_manager.apply_startup_action() — the shared implementation also
    used by complete_deferred_discovery().

    apply     — fresh install: enable the configured mode.
    restore   — same mode as before: restore entities from MQTT database.
    reconcile — mode changed: restore then apply new mode to reconcile set.
    """
    if startup_action == "apply":
        # pragma: no mutate start
        log_restore.info("No existing MQTT configs — applying initial mode: %s", initial_mode)
        # pragma: no mutate end
    elif startup_action == "restore":
        pass  # apply_startup_action logs the applied-mode baseline message if needed
    else:  # "reconcile"
        # pragma: no mutate start
        log_restore.info(
            "Entity mode changed from '%s' to '%s' — restoring then reconciling "
            "the enabled set to the new mode.",
            applied_mode,
            initial_mode,
        )
        # pragma: no mutate end

    entity_manager.apply_startup_action(startup_action, applied_mode, initial_mode)

    # mode=none notification is a normal-startup-only concern — not replicated
    # in complete_deferred_discovery because deferred startups only reach this
    # path after the device comes back online and real points are discovered.
    if startup_action == "apply" and initial_mode == "none":
        # pragma: no mutate start
        log_restore.info(
            "Mode 'none' selected — no entities enabled by default. "
            "Use the Entity Manager card to enable entities."
        )
        # pragma: no mutate end
        notify_ha(
            mqtt_client,
            title="Nibe Bridge: No Entities Enabled",
            message=(
                f"{len(entity_manager.all_points)} data points were discovered on "
                f"{device_name} but none are enabled because the mode is set to "
                "'none'. No entities will appear in Home Assistant until you enable "
                "some. Use the Entity Manager card on the Nibe Bridge dashboard to "
                "enable a set of entities."
            ),
            notification_id="nibe_no_entities",
        )


def _keepalive_from_config(poll_interval: int) -> int:
    """Calculate MQTT keepalive from the poll interval.

    Keepalive must be longer than the poll interval so the broker does not
    disconnect between polls. Capped at a minimum of 60s for brokers that
    enforce a floor.
    """
    return max(60, poll_interval + 10)


class _ApiAuthError(Exception):
    """Raised by _fetch_api_response when the Nibe API rejects credentials."""


def _fetch_api_response(api_client: NibeApiClient) -> dict:
    """Fetch device info from the Nibe API and return the response dict.

    Returns an empty dict when the device is unreachable (offline at startup
    is acceptable — the bridge will retry in the poll loop).

    Raises _ApiAuthError when the API returns HTTP 401/403 — the caller
    should log the error and exit, since bad credentials will not fix
    themselves.
    """
    log_startup.info("Testing Nibe API connection...")  # pragma: no mutate
    try:
        response = api_client.fetch_device_info()
    except urllib.error.HTTPError as e:
        raise _ApiAuthError(e.code) from e

    if not response:
        # pragma: no mutate start
        log_startup.warning(
            "Cannot reach Nibe API at startup — device may be offline. "
            "The bridge will start and keep retrying."
        )
        # pragma: no mutate end
        return {}

    product = as_object(response.get("product"))
    # pragma: no mutate start
    log_startup.info(
        "Connected to %s %s (serial: %s, firmware: %s)",
        product.get("manufacturer", "NIBE"),
        product.get("name") or "S-series",
        product.get("serialNumber", "unknown"),
        product.get("firmwareId", "unknown"),
    )
    # pragma: no mutate end
    return response


def _load_menu_structure(
    app_dir: str, log_if_mode: bool = True, controller_family: str | None = None
) -> tuple[dict, frozenset]:
    """Load menu_structure.yaml and return (point_to_menu_map, menu_points).

    Returns ({}, frozenset()) on any error so callers can always unpack
    safely.  Errors are logged at WARNING level — a missing YAML degrades
    the menus dashboard but does not prevent the bridge from running.

    log_if_mode: suppress verbose build logs unless mode == 'menus'.
    The structure is always built — it's needed for runtime regardless of mode.

    controller_family: passed through to build_menu_points() so "menus"
    mode only enables points that apply to the connected hardware family
    (see family_from_model_name) — not passed to _build_point_to_menu,
    whose reverse point_id -> (menu_id, menu_title) lookup is used for
    dynamic-change notifications and should still recognise every point
    regardless of which family's menus the dashboard currently shows.
    """
    try:
        menu_path = os.path.join(app_dir, "menu_structure.yaml")
        point_to_menu = _build_point_to_menu(_load_menu_structure_yaml(menu_path))
        menu_points = build_menu_points(menu_path, controller_family=controller_family)
        if log_if_mode:
            # pragma: no mutate start
            log_startup.debug("Built point→menu map: %d entries", len(point_to_menu))
            # pragma: no mutate end
            # pragma: no mutate start
            log_startup.debug("MODES['menus'] populated: %d points", len(menu_points))
            # pragma: no mutate end
        return point_to_menu, menu_points
    except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
        # pragma: no mutate start
        log_startup.warning("Could not build point→menu map / MODES['menus']: %s", e)
        # pragma: no mutate end
        return {}, frozenset()


# ============================================================================
# INFRASTRUCTURE — build API client, MQTT client, establish connections
# ============================================================================


def _build_infrastructure(
    cfg: BridgeConfig,
) -> tuple:
    """Build and connect all external-facing clients.

    Returns
    -------
    tuple of (api_client, mqtt_client, response, device_id, shutting_down, set_entity_manager)
        api_client          – NibeApiClient ready for polling
        mqtt_client         – paho client, connected, loop_start() called
        response            – device-info dict from the Nibe API (may be {})
        device_id           – serial-derived HA-safe identifier
        shutting_down       – single-element list[bool]; set True before
                              disconnect() so on_disconnect suppresses warnings
        set_entity_manager  – callable(em) → None; call once after EntityManager
                              is constructed to wire it into the on_connect
                              reconnection callback

    Calls sys.exit(1) on unrecoverable errors (bad credentials, broker
    unreachable) — identical behaviour to the previous monolithic main().
    """
    if not cfg.nibe_auth:
        log_api.error("Could not find Nibe API credentials in any source.")  # pragma: no mutate
        # pragma: no mutate start
        log_api.error("  Add-on: set nibe_username + nibe_password in the add-on options UI")
        # pragma: no mutate end
        log_api.error("  secrets.yaml: add  nibe_basic_auth: <base64token>")  # pragma: no mutate
        sys.exit(1)

    try:
        ssl_context = _build_ssl_context(cfg.nibe_ca_cert)
    except ssl.SSLError as e:
        # pragma: no mutate start
        log_startup.error("Could not build TLS context for the Nibe API connection: %s", e)
        # pragma: no mutate end
        sys.exit(1)
    except FileNotFoundError:
        # nibe_ca_cert is set but the file is missing; already logged.
        sys.exit(1)
    except OSError as e:
        # nibe_ca_cert is set but can't be read: a directory, no permission.
        # pragma: no mutate start
        log_startup.error(
            "Could not read nibe_ca_cert %s: %s — not connecting without verification. "
            "Correct the path, or leave nibe_ca_cert blank to connect without verification.",
            cfg.nibe_ca_cert,
            e,
        )
        # pragma: no mutate end
        sys.exit(1)
    api_client = NibeApiClient(cfg.api_base_url, cfg.nibe_auth, ssl_context, cfg.language)

    log_startup.info("Bridge version: %s", BRIDGE_VERSION)  # pragma: no mutate
    copy_card_file()
    # pragma: no mutate start
    log_startup.info(
        "Config: API=%s  MQTT=%s:%d  device='%s'",
        cfg.api_base_url,
        cfg.mqtt_broker,
        cfg.mqtt_port,
        cfg.device_name,
    )
    # pragma: no mutate end

    # ── Test API connection ───────────────────────────────────────────────────
    try:
        response = _fetch_api_response(api_client)
    except _ApiAuthError as e:
        # pragma: no mutate start
        log_startup.error("Nibe API authentication failed (HTTP %s) — check credentials.", e)
        # pragma: no mutate end
        sys.exit(1)

    device_id = _derive_device_id(response, cfg.device_id)

    # ── MQTT client ───────────────────────────────────────────────────────────
    # device_id is serial-based so it is unique per physical controller.
    # Truncated to 23 chars to satisfy conservative MQTT 3.1 broker limits.
    mqtt_client_id = _build_mqtt_client_id(device_id)
    log_startup.info("Connecting to MQTT broker...")  # pragma: no mutate
    mqtt_client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=mqtt_client_id)
    mqtt_client.user_data_set({})
    mqtt_client.reconnect_delay_set(min_delay=1, max_delay=30)
    # Cap outbound queue to prevent unbounded memory growth under backpressure.
    mqtt_client.max_queued_messages_set(1000)

    if cfg.mqtt_username and cfg.mqtt_password:
        mqtt_client.username_pw_set(cfg.mqtt_username, cfg.mqtt_password)
    else:
        # pragma: no mutate start
        log_mqtt.warning(
            "MQTT broker connected without credentials — ensure broker ACLs "
            "restrict write access to nibe/ and homeassistant/ topics. "
            "Set mqtt_username and mqtt_password in the add-on options."
        )
        # pragma: no mutate end

    _configure_mqtt_tls(mqtt_client, cfg)
    mqtt_client.will_set(MGMT_AVAIL_TOPIC, "offline", retain=True)

    # _em holds entity_manager once it is built (after this function returns)
    # so the on_connect callback can call resubscribe_all / republish_availability
    # on reconnection without needing a forward reference.
    _em: list = []
    _auth_failed: threading.Event = threading.Event()
    shutting_down: list[bool] = [False]  # returned to caller
    # These are MQTTv5 CONNACK reason codes (134 = "Bad user name or
    # password", 135 = "Not authorized"), not the old MQTT 3.1.1 CONNACK
    # return codes (4, 5) they numerically correspond to. paho's
    # CallbackAPIVersion.VERSION2 on_connect always delivers a ReasonCode
    # object using the MQTTv5 numbering scheme, even for a plain MQTT 3.1.1
    # connection (this client's actual wire protocol, via mqtt.Client()'s
    # own default) — confirmed empirically against a real mosquitto broker
    # rejecting bad credentials, which reports reason_code.value == 135,
    # never 5. {4, 5} silently never matched, so bad credentials never set
    # _auth_failed or triggered the startup sys.exit(1) below — the add-on
    # would instead retry the same wrong credentials forever, logging only
    # the misleading "MQTT not yet connected after 2s — broker may be slow,
    # continuing" rather than a clear "check your credentials" failure.
    _FATAL_RC = {134, 135}
    keepalive = _keepalive_from_config(cfg.poll_interval)

    def on_connect(
        _client: Any, _userdata: Any, _flags: Any, reason_code: Any, _properties: Any
    ) -> None:
        try:
            _on_connect_inner(reason_code)
        except Exception:
            # Deliberately broad, matching every other paho callback in this
            # codebase: the client is constructed with paho's default
            # suppress_exceptions=False, so anything escaping here propagates
            # out of the network thread's read loop and permanently kills it.
            # That thread is also paho's own reconnect loop, so the failure is
            # terminal in both directions — no further MQTT commands are ever
            # delivered and no later reconnect is ever attempted, leaving a
            # bridge that looks alive but silently ignores Home Assistant
            # until it is restarted by hand. resubscribe_all() and
            # republish_availability() below iterate every active entity
            # issuing real subscribe/publish calls, so this is not a
            # theoretical path.
            # pragma: no mutate start
            log_mqtt.exception("Unhandled exception in MQTT on_connect — connection setup aborted")
            # pragma: no mutate end

    def _on_connect_inner(reason_code: Any) -> None:
        rc_value = reason_code.value if hasattr(reason_code, "value") else int(reason_code)
        if rc_value == 0:
            # pragma: no mutate start
            log_mqtt.info(
                "MQTT connected to %s:%d (keepalive %ds)",
                cfg.mqtt_broker,
                cfg.mqtt_port,
                keepalive,
            )
            # pragma: no mutate end
            if _em:
                _em[0].resubscribe_all()
                _em[0].republish_availability()
                # The broker may have lost its retained messages (see
                # EntityManager.republish_retained_state) — put them back.
                _em[0].republish_retained_state()
        elif rc_value in _FATAL_RC:
            # pragma: no mutate start
            log_mqtt.error(
                "MQTT broker %s:%d refused the connection (reason %d) — "
                "check mqtt_username and mqtt_password in the add-on options.",
                cfg.mqtt_broker,
                cfg.mqtt_port,
                rc_value,
            )
            # pragma: no mutate end
            _auth_failed.set()
        else:
            # pragma: no mutate start
            log_mqtt.error(
                "MQTT connection to %s:%d failed: %s",
                cfg.mqtt_broker,
                cfg.mqtt_port,
                reason_code,
            )
            # pragma: no mutate end

    def on_disconnect(
        _client: Any, _userdata: Any, _disconnect_flags: Any, reason_code: Any, _properties: Any
    ) -> None:
        try:
            _on_disconnect_inner(reason_code)
        except Exception:
            # Same network-thread reasoning as on_connect above.
            log_mqtt.exception("Unhandled exception in MQTT on_disconnect")  # pragma: no mutate

    def _on_disconnect_inner(reason_code: Any) -> None:
        if shutting_down[0]:
            return
        rc_value = reason_code.value if hasattr(reason_code, "value") else int(reason_code)
        _DISCONNECT_LABELS = {
            0: "clean disconnect or connection lost",
            1: "connection refused — wrong protocol version",
            2: "connection refused — client ID rejected",
            3: "connection refused — broker unavailable",
            4: "connection refused — wrong credentials",
            5: "connection refused — not authorised",
        }
        label = _DISCONNECT_LABELS.get(rc_value, str(reason_code))
        # pragma: no mutate start
        log_mqtt.warning(
            "MQTT disconnected from %s:%d (%s) — paho will reconnect automatically",
            cfg.mqtt_broker,
            cfg.mqtt_port,
            label,
        )
        # pragma: no mutate end

    mqtt_client.on_connect = on_connect
    mqtt_client.on_disconnect = on_disconnect

    try:
        mqtt_client.connect(cfg.mqtt_broker, cfg.mqtt_port, keepalive=keepalive)
        mqtt_client.loop_start()
        time.sleep(2)

        if _auth_failed.is_set():
            mqtt_client.loop_stop()
            sys.exit(1)

        if not mqtt_client.is_connected():
            # pragma: no mutate start
            log_mqtt.info("MQTT not yet connected after 2s — broker may be slow, continuing")
            # pragma: no mutate end
        else:
            log_mqtt.info("MQTT client connection verified")  # pragma: no mutate

        mqtt_client.publish(MGMT_AVAIL_TOPIC, "online", retain=True)
        log_mqtt.info("Availability topic pre-cleared to 'online'")  # pragma: no mutate

    except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
        # pragma: no mutate start
        log_mqtt.error(
            "Cannot connect to MQTT broker at %s:%d — %s. "
            "Check that the broker is running and that 'mqtt_host' and 'mqtt_port' "
            "are correctly set in the add-on configuration. "
            "If using the Mosquitto add-on, the default host is 'core-mosquitto'.",
            cfg.mqtt_broker,
            cfg.mqtt_port,
            e,
        )
        # pragma: no mutate end
        sys.exit(1)

    # Returns a callable so the caller can wire entity_manager into the
    # on_connect callback after construction, without attaching anything
    # to the paho client object.
    def _set_entity_manager(em: EntityManager) -> None:
        _em.append(em)

    return api_client, mqtt_client, response, device_id, shutting_down, _set_entity_manager


# ============================================================================
# STARTUP SEQUENCE — assemble subsystems, restore state, start threads
# ============================================================================


def _run_startup_sequence(
    cfg: BridgeConfig,
    api_client: NibeApiClient,
    mqtt_client: Any,
    response: dict,
    device_id: str,
    initial_mode: str,
    set_entity_manager: Callable,
) -> tuple:
    """_startup_sequence, cleaning up when a stop signal interrupts it (the
    handler turns SIGTERM into KeyboardInterrupt)."""
    built: list[EntityManager] = []

    def remember(entity_manager: EntityManager) -> None:
        built.append(entity_manager)
        set_entity_manager(entity_manager)

    try:
        return _startup_sequence(
            cfg, api_client, mqtt_client, response, device_id, initial_mode, remember
        )
    except KeyboardInterrupt:
        _abort_startup(built[0] if built else None, mqtt_client)
        raise


def _startup_sequence(
    cfg: BridgeConfig,
    api_client: NibeApiClient,
    mqtt_client: Any,
    response: dict,
    device_id: str,
    initial_mode: str,
    set_entity_manager: Callable,
) -> tuple:
    """Assemble all subsystems and bring the bridge to ready state.

    Steps (in order):
      1. Build EntityManager and MqttDiscoveryPublisher.
      2. Load menu structure and populate MODES['menus'].
      3. Discover points from the Nibe API.
      4. Publish management-interface entities.
      5. Scan MQTT for retained discovery configs; decide and execute startup action.
      6. Start HAEntityRegistryWatcher and Lovelace provisioning threads.
      7. Publish initial stats and device modes.

    Returns
    -------
    tuple of (entity_manager, publisher, registry_watcher, mgmt_executor)
    """
    # debug_mode controls exposure of debug-only entities/actions (Run Test
    # Suite button, Flush Dynamic Map button, Test Suite Result sensor,
    # debug dashboard extras) exclusively — log_level is a separate concern
    # (logging verbosity only) and must not also gate feature exposure, or
    # the two options become two inconsistent ways to reach the same effect.
    debug_mode = cfg.debug_mode

    device_info = _build_device_info(response, device_id, cfg.device_name, cfg.api_base_url)

    # Loaded once, here, and passed to both the publisher and the entity
    # manager — they must agree on the exact same translated labels for a
    # select entity's published options list, its state, and its write-back
    # lookup to all stay consistent. See
    # nibe_entity_manager._load_value_mapping_translations's own docstring.
    value_translations = _load_value_mapping_translations(cfg.language)

    publisher = MqttDiscoveryPublisher(
        mqtt_client=mqtt_client,
        device_info=device_info,
        device_id=device_id,
        device_name=cfg.device_name,
        value_translations=value_translations,
        bridge_version=BRIDGE_VERSION,
    )

    entity_manager = EntityManager(
        api_client=api_client,
        publisher=publisher,
        notify_fn=notify_ha,
        dismiss_fn=dismiss_ha,
        mqtt_client=mqtt_client,
        value_translations=value_translations,
    )

    entity_manager.bulk_interval = cfg.poll_interval
    entity_manager.api_failure_threshold = cfg.api_failure_threshold
    entity_manager.changelog_retention_days = cfg.changelog_retention_days
    entity_manager.mode_switch_behavior = cfg.mode_switch_behavior
    entity_manager.device_info = device_info

    # Wire entity_manager into the on_connect reconnection callback.
    set_entity_manager(entity_manager)

    # Build point → menu reverse lookup and populate MODES['menus'] from YAML.
    # Done eagerly before the Lovelace thread starts so point_to_menu_map is
    # available for dynamic-change notifications from the first poll cycle.
    # controller_family keeps MODES['menus'] in sync with the same
    # family-filtered menu set the dashboard itself will show — see
    # build_menu_points's own docstring for why this must not diverge.
    _app_dir = os.path.dirname(__file__)
    _controller_family = family_from_model_name(device_info.get("model"))
    # pragma: no mutate start
    log_startup.info(
        "Menu family for model %r: %s",
        device_info.get("model"),
        _controller_family or "not filtered",
    )
    # pragma: no mutate end
    entity_manager.point_to_menu_map, MODES["menus"] = _load_menu_structure(
        _app_dir, log_if_mode=(initial_mode == "menus"), controller_family=_controller_family
    )

    # pragma: no mutate start
    log_startup.debug(
        "Device info: model=%s, serial=%s, firmware=%s",
        device_info.get("model"),
        device_info.get("serial_number"),
        device_info.get("model_id"),
    )
    # pragma: no mutate end

    dismiss_ha(mqtt_client, "nibe_write_error")

    # ── Discover points ───────────────────────────────────────────────────────
    if not entity_manager.discover_points():
        # pragma: no mutate start
        log_startup.warning(
            "Initial point discovery failed — device unreachable. "
            "The bridge will keep retrying in the polling loop."
        )
        # pragma: no mutate end
        notify_ha(
            mqtt_client,
            title="Nibe Bridge: Started Without Device",
            message=(
                f"The {cfg.device_name} was unreachable at startup so no entities "
                "could be loaded. The bridge is running and will restore all "
                "entities automatically when the device comes back online. "
                "For a detailed diagnostic (network, TLS, and credentials checked "
                "independently), enable 'Debug mode' in the add-on configuration, "
                "restart, and use the 'Test API Connection' button on the "
                "Management device."
            ),
            notification_id="nibe_discovery_incomplete",
        )
        entity_manager._discovery_notification_active = True
        time.sleep(1)

    # ── Management interface ──────────────────────────────────────────────────
    publisher.publish_management_discovery(initial_mode, debug_mode=debug_mode)
    entity_manager._mgmt_discovery_args = (initial_mode, debug_mode)
    publisher.publish_initial_device_modes(response)

    # Reset stale test result attrs from previous run so the sensor
    # attributes show a clean state after a rebuild.  The state topic is
    # intentionally not published here — doing so would trigger HA
    # automations on every restart.
    if debug_mode:
        _json = json
        mqtt_client.publish(
            MgmtTopic.RUN_TESTS_ATTRS,
            _json.dumps(
                {
                    "status": "ready",
                    "summary": "No test run since last restart.",
                }
            ),
            retain=True,
        )

    mgmt_executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=2, thread_name_prefix="nibe_mgmt"
    )
    test_executor = concurrent.futures.ThreadPoolExecutor(
        max_workers=1, thread_name_prefix="nibe_test_runner"
    )
    ManagementCommandHandler(
        mqtt_client,
        entity_manager,
        publisher,
        mgmt_executor,
        test_executor,
        ca_cert_path=cfg.nibe_ca_cert
        if cfg.nibe_ca_cert and os.path.exists(cfg.nibe_ca_cert)
        else None,
    ).register_all()
    entity_manager._mgmt_avail_topic = MGMT_AVAIL_TOPIC

    # ── Scan / restore / apply mode ──────────────────────────────────────────
    mqtt_enabled_points = _run_scan_with_retry(entity_manager)

    applied_mode = entity_manager.read_applied_mode() if mqtt_enabled_points else None
    startup_action = decide_startup_action(
        has_existing_entities=bool(mqtt_enabled_points),
        applied_mode=applied_mode,
        config_mode=initial_mode,
    )
    if entity_manager.initial_discovery_complete:
        _execute_startup_action(
            entity_manager,
            startup_action,
            applied_mode,
            initial_mode,
            mqtt_client,
            cfg.device_name,
        )
    else:
        # The mode is not applied, and not recorded as applied: a mode changed
        # in the options was then never applied once the device answered, as
        # that decision (complete_deferred_discovery) found the mode already
        # recorded. What the broker holds is restored all the same.
        # pragma: no mutate start
        log_restore.info(
            "Device unreachable — the startup action ('%s') waits until it answers",
            startup_action,
        )
        # pragma: no mutate end
        entity_manager.restore_without_device()
        # Entities left by the previous run still show their last value as
        # available (a power cut skips the clean shutdown that clears them).
        marked = publisher.mark_retained_unavailable(sorted(mqtt_enabled_points))
        if marked:
            # pragma: no mutate start
            log_restore.info("Marked %d existing entities unavailable until it does", marked)
            # pragma: no mutate end

    entity_manager.publish_enabled_state()
    entity_manager.publish_snapshots()
    publisher.mqtt.publish(
        MgmtTopic.STATS_STATE,
        str(len(entity_manager.mqtt_enabled_points)),
        retain=True,
    )

    # ── HA Entity Registry Watcher + Lovelace ────────────────────────────────
    registry_watcher = HAEntityRegistryWatcher(entity_manager, publisher)
    entity_manager.entity_id_resolver = registry_watcher.entity_id_for
    registry_watcher.start()

    lovelace_thread = threading.Thread(
        target=provision_lovelace_ui,
        args=(BRIDGE_VERSION, cfg.device_name, registry_watcher, debug_mode),
        kwargs={
            "mode": initial_mode,
            # Retained, so a card opened later still compares its own ?v=.
            "on_card_version": lambda key: mqtt_client.publish(
                BrowserTopic.CARD_VERSION, key, retain=True
            ),
        },
        name="nibe_lovelace_setup",
        daemon=True,
    )
    lovelace_thread.start()

    if initial_mode == "menus":
        schedule_menu_dashboard_regen(
            entity_manager,
            registry_watcher,
            debug_mode,
            lovelace_thread=lovelace_thread,
        )
    else:
        remove_menu_dashboard(publisher)

    # ── Initial stats ─────────────────────────────────────────────────────────
    update_stats_and_health(entity_manager, publisher)
    update_device_modes(entity_manager, publisher)

    # pragma: no mutate start
    log_startup.info(
        "Bridge ready — %d points, %d enabled, %d active | poll=%ds alarm=%ds",
        len(entity_manager.all_points),
        len(entity_manager.mqtt_enabled_points),
        len(entity_manager.active_entities),
        entity_manager.bulk_interval,
        _ALARM_POLL_INTERVAL,
    )
    # pragma: no mutate end

    return entity_manager, publisher, registry_watcher, mgmt_executor, test_executor


# ============================================================================
# POLL LOOP — runs until KeyboardInterrupt (SIGTERM/SIGHUP via signal handler)
# ============================================================================


def _poll_loop(
    entity_manager: EntityManager,
    publisher: MqttDiscoveryPublisher,
    initial_mode: str,
) -> None:
    """Run the main polling loop until KeyboardInterrupt is raised.

    Fires update_all_states() every bulk_interval seconds (or
    _post_write_interval during post-write scan windows) and
    update_alarm_state() every _ALARM_POLL_INTERVAL seconds.

    Exceptions from individual poll cycles are caught, logged, and
    backed off exponentially — the loop never exits on its own.
    Raises KeyboardInterrupt to signal the caller to begin shutdown.
    """
    last_update = 0.0
    last_alarm_check = 0.0
    last_memory_log = 0.0
    _loop_consecutive_errors = 0

    while True:
        try:
            current_time = time.time()
            effective_outer = (
                entity_manager.post_write_interval
                if entity_manager.post_write_active
                else entity_manager.bulk_interval
            )

            if current_time - last_update >= effective_outer:
                log_entities.debug("Periodic state update")  # pragma: no mutate

                deferred_ran = False
                if (
                    not entity_manager.initial_discovery_complete
                    and entity_manager.api_consecutive_failures == 0
                ):
                    deferred_ran = entity_manager.complete_deferred_discovery(initial_mode)

                if deferred_ran:
                    # complete_deferred_discovery already fetched bulk data —
                    # skip update_all_states to avoid a redundant API call.
                    # last_bulk_fetch is also reassigned by resubscribe_all() on
                    # paho's MQTT thread after a reconnect — _em_lock serializes both.
                    with entity_manager._em_lock:
                        entity_manager.last_bulk_fetch = time.time()
                else:
                    entity_manager.update_all_states()

                update_stats_and_health(entity_manager, publisher)
                update_device_modes(entity_manager, publisher)
                entity_manager._check_memory_and_cleanup()

                last_update = current_time
                _loop_consecutive_errors = 0  # reset on a clean cycle

                # Log memory usage periodically (every 10 minutes).
                if current_time - last_memory_log >= 600:
                    try:
                        memory_stats = entity_manager.get_memory_usage()
                        # pragma: no mutate start
                        log_startup.debug(
                            "Memory usage: %d points, %d active entities, ~%.2f MB "
                            "(cache sizes: states=%d, strings=%d)",
                            memory_stats.get("total_points", 0),
                            memory_stats.get("active_entities", 0),
                            memory_stats.get("estimated_memory_mb", 0),
                            memory_stats.get("last_states_size", 0),
                            memory_stats.get("point_string_cache_size", 0),
                        )
                        # pragma: no mutate end
                    except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
                        log_startup.error("Memory logging error: %s", e)  # pragma: no mutate
                    last_memory_log = current_time

            if current_time - last_alarm_check >= _ALARM_POLL_INTERVAL:
                update_alarm_state(entity_manager, publisher)
                last_alarm_check = current_time

            time.sleep(1)

        except KeyboardInterrupt:
            raise
        except Exception as e:
            _loop_consecutive_errors += 1
            backoff = min(5 * _loop_consecutive_errors, 60)
            # pragma: no mutate start
            log_startup.exception(
                "Unexpected error in main loop (occurrence %d, backing off %ds)",
                _loop_consecutive_errors,
                backoff,
            )
            # pragma: no mutate end
            if _loop_consecutive_errors >= 5:
                try:  # noqa: SIM105 — deliberately broad, documented on the except line below
                    publisher.publish_bridge_alert(
                        alert_type="main_loop_error",
                        severity="error",
                        message=(
                            f"Bridge main loop has crashed {_loop_consecutive_errors} "
                            f"times consecutively. Last error: {e}"
                        ),
                        context={
                            "consecutive_errors": _loop_consecutive_errors,
                            "error": str(e),
                        },
                    )
                except Exception:  # noqa: BLE001, S110 — secondary failure during error/shutdown handling; primary already logged  # nosec B110
                    pass
            time.sleep(backoff)


# ============================================================================
# SHUTDOWN — drain executors, publish offline, disconnect cleanly
# ============================================================================


def _publish_offline_availability(entity_manager: EntityManager | None, mqtt_client: Any) -> None:
    """Publish 'offline' (retained) for every active entity and the bridge
    itself, and wait briefly for the broker to confirm them."""
    pending_publishes = []
    if entity_manager is not None:
        with entity_manager._active_entities_lock:
            for entity_info in entity_manager.active_entities:
                avail_topic = entity_info.get("availability_topic")
                if avail_topic:
                    result = mqtt_client.publish(avail_topic, "offline", retain=True)
                    pending_publishes.append(result)
    pending_publishes.append(mqtt_client.publish(MGMT_AVAIL_TOPIC, "offline", retain=True))

    for pub in pending_publishes:
        try:
            pub.wait_for_publish(timeout=2.0)
        except (ValueError, RuntimeError) as e:
            # wait_for_publish() only raises these two.
            log_mqtt.warning("Offline publish did not confirm: %s", e)  # pragma: no mutate


def _abort_startup(entity_manager: EntityManager | None, mqtt_client: Any) -> None:
    """Leave nothing looking alive after a stop signal during startup: the
    entities restored so far and the bridge are published offline, and the
    write executor is told to stop. (Before this the signal found only the
    default handler, which ended the process at once and left every entity
    "online" with its last value.)"""
    # pragma: no mutate start
    log_startup.info("Stopped during startup — publishing offline availability...")
    # pragma: no mutate end
    if entity_manager is not None:
        entity_manager.begin_shutdown()
    _publish_offline_availability(entity_manager, mqtt_client)


def _shutdown(
    entity_manager: EntityManager,
    publisher: MqttDiscoveryPublisher,
    mqtt_client: Any,
    registry_watcher: HAEntityRegistryWatcher,
    mgmt_executor: concurrent.futures.ThreadPoolExecutor,
    test_executor: concurrent.futures.ThreadPoolExecutor,
    shutting_down: list[bool],
    atexit_cleanup_fn: Callable,
    remove_frontend: bool = False,
) -> None:
    """Execute a clean shutdown sequence.

    Steps (in order):
      1. Stop the HA registry watcher thread.
      2. Kill an in-flight test-suite subprocess, if any.
      3. Drain the write, management, and test executors with a timeout.
      4. Publish 'offline' to every active entity's availability topic.
      5. Optionally wipe all retained MQTT messages (remove_frontend option).
      6. Tear down Lovelace resources.
      7. Disconnect MQTT cleanly.
    """
    log_startup.info("Shutting down...")  # pragma: no mutate
    registry_watcher.stop()

    # A test-suite run can legitimately take 25-30+ minutes, far longer than
    # Docker's stop grace period — without this, Python's own atexit hook
    # for ThreadPoolExecutor would block process exit until that subprocess
    # finishes on its own, and the container gets SIGKILLed by Docker before
    # that ever happens. Killing the subprocess directly lets the worker
    # thread return immediately so the executor drain below is fast.
    abort_test_suite("add-on shutting down")

    # Same reasoning for the write executor: a learning detection in flight
    # holds its single worker for the rest of a 90s window — longer than the
    # entire shutdown budget below, which all three executors share, so the
    # write drain would consume the whole budget without finishing and leave
    # the other two no time to drain at all.
    entity_manager.begin_shutdown()

    log_startup.info("Waiting for in-flight commands to complete...")  # pragma: no mutate
    # Share one _SHUTDOWN_TIMEOUT deadline across all three executors rather
    # than giving each its own full budget — three independent 35s joins
    # could otherwise sum to ~105s if all three are legitimately busy at
    # once, defeating the point of _SHUTDOWN_TIMEOUT being "slightly longer
    # than the 30s API request timeout" and risking a SIGKILL mid-drain from
    # a supervisor whose stop grace period is shorter than that.
    shutdown_deadline = time.monotonic() + _SHUTDOWN_TIMEOUT
    for executor, name in [
        (entity_manager._write_executor, "write"),
        (mgmt_executor, "management"),
        (test_executor, "test suite"),
    ]:
        t = threading.Thread(
            target=executor.shutdown, kwargs={"wait": True, "cancel_futures": False}
        )
        t.start()
        remaining = max(0.0, shutdown_deadline - time.monotonic())
        t.join(timeout=remaining)
        if t.is_alive():
            # pragma: no mutate start
            log_startup.warning(
                "%s executor did not finish within the shared %ds shutdown "
                "budget — proceeding with shutdown",
                name,
                _SHUTDOWN_TIMEOUT,
            )
            # pragma: no mutate end

    log_startup.info("Publishing offline availability...")  # pragma: no mutate
    _publish_offline_availability(entity_manager, mqtt_client)

    if remove_frontend:
        _cleanup_mqtt_retained(mqtt_client)
    else:
        log_startup.info("MQTT discovery configs retained for next startup")  # pragma: no mutate

    teardown_lovelace(remove_frontend)

    # Unregister atexit so loop_stop/disconnect are not called a second time.
    atexit.unregister(atexit_cleanup_fn)
    shutting_down[0] = True
    mqtt_client.loop_stop()
    mqtt_client.disconnect()
    log_startup.info("Service stopped cleanly")  # pragma: no mutate


# ============================================================================
# MAIN — thin orchestrator: parse, configure, call the four phases
# ============================================================================


def _register_thread_dump_signal() -> bool:
    """Make SIGUSR1 print every thread's stack to stderr (the add-on log).

    A diagnostic for a bridge that is misbehaving without logging anything —
    e.g. a background thread spinning at full CPU while the poll loop logs
    normally. ``docker kill --signal=USR1 addon_local_nibe_s_series`` then
    shows exactly which thread is busy and where, without stopping the
    process. Python is PID 1 in the container (run.sh execs it), so the
    signal reaches it directly. Returns False where SIGUSR1 doesn't exist.
    """
    if not hasattr(signal, "SIGUSR1"):
        return False
    faulthandler.register(signal.SIGUSR1, all_threads=True, chain=False)
    return True


def main() -> None:
    """Initialise all subsystems and run the polling loop.

    Startup sequence:
      1.  Parse CLI args and load config from all sources.
      2.  Build infrastructure: API client, MQTT client, initial connection.
      3.  Run startup sequence: assemble subsystems, restore state, start threads.
      4.  Enter the polling loop (exits only via KeyboardInterrupt / signal).
      5.  On shutdown: drain executors, publish offline, disconnect.
    """
    args = parse_arguments()
    cfg = load_config(cli_args=args)
    log_level = args.log_level if args.log_level else cfg.log_level
    _build_logging(level=log_level)

    for warning in cfg.warnings:
        log_api.warning("%s", warning)  # pragma: no mutate

    log_startup.info("Log level: %s", log_level)  # pragma: no mutate
    _register_thread_dump_signal()

    initial_mode = _resolve_initial_mode(args, cfg)
    log_startup.info("Initial mode: %s", initial_mode)  # pragma: no mutate

    # ── Phase 1: infrastructure ───────────────────────────────────────────────
    api_client, mqtt_client, response, device_id, shutting_down, set_entity_manager = (
        _build_infrastructure(cfg)
    )

    # ── Atexit guard: best-effort cleanup if we crash before clean shutdown ───
    def _atexit_cleanup() -> None:
        try:
            mqtt_client.loop_stop()
            mqtt_client.disconnect()
        except Exception:  # noqa: BLE001, S110 — secondary failure during error/shutdown handling; primary already logged  # nosec B110
            pass

    atexit.register(_atexit_cleanup)

    # ── Signal handlers: convert SIGTERM/SIGHUP into KeyboardInterrupt ────────
    # The add-on runs as a supervised container — no terminal, no Ctrl-C.
    # Set before the startup sequence, which takes a while: a stop then found
    # only the default handler, which ended the process at once.
    # KeyboardInterrupt is used purely as a lightweight internal shutdown signal.
    def _sigterm_handler(signum: int, _frame: Any) -> None:
        # pragma: no mutate start
        sig_name = "SIGTERM" if signum == signal.SIGTERM else "SIGHUP"
        log_startup.info("%s received — shutting down cleanly...", sig_name)
        # pragma: no mutate end
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _sigterm_handler)
    signal.signal(signal.SIGHUP, _sigterm_handler)

    # ── Phase 2: startup sequence ─────────────────────────────────────────────
    try:
        entity_manager, publisher, registry_watcher, mgmt_executor, test_executor = (
            _run_startup_sequence(
                cfg,
                api_client,
                mqtt_client,
                response,
                device_id,
                initial_mode,
                set_entity_manager,
            )
        )
    except KeyboardInterrupt:
        # _run_startup_sequence has published what there was offline.
        shutting_down[0] = True
        atexit.unregister(_atexit_cleanup)
        _atexit_cleanup()
        log_startup.info("Service stopped during startup")  # pragma: no mutate
        return

    # ── Phase 3: poll loop ────────────────────────────────────────────────────
    with contextlib.suppress(KeyboardInterrupt):
        _poll_loop(entity_manager, publisher, initial_mode)

    # ── Phase 4: shutdown ─────────────────────────────────────────────────────
    _shutdown(
        entity_manager,
        publisher,
        mqtt_client,
        registry_watcher,
        mgmt_executor,
        test_executor,
        shutting_down,
        _atexit_cleanup,
        cfg.remove_frontend,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
