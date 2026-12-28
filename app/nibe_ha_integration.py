"""
nibe_ha_integration.py
======================
Home Assistant integration layer — everything that talks to HA itself rather
than to the Nibe device or the MQTT broker.

Responsibilities
----------------
- notify_ha / dismiss_ha: create/clear HA persistent notifications via the
  Supervisor REST API.
- HAEntityRegistryWatcher: a long-lived WebSocket subscriber that handles
  entity_registry_updated events in real time, replacing the previously
  required companion HA automation.
- create_management_handlers: subscribe to the management MQTT topics that
  the frontend card and HA buttons publish to (aid/smart mode, alarm
  reset, force poll, enable/disable entity, changelog read).

What this module does NOT do
-----------------------------
- No direct calls to the Nibe API.
- No MQTT discovery config publishing.
- No entity lifecycle management (those go through EntityManager).

Public surface
--------------
notify_ha(mqtt_client, title, message, notification_id)
dismiss_ha(mqtt_client, notification_id)
HAEntityRegistryWatcher(entity_manager, publisher)
    .start()
    .stop()
create_management_handlers(mqtt_client, entity_manager, publisher, mgmt_executor)
"""

import concurrent.futures
import functools
import http.client
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlparse

from nibe_accessory_menus import accessory_menus_not_installed
from nibe_connectivity_check import run_connectivity_check
from nibe_mqtt_publisher import (
    BrowserTopic,
    MgmtTopic,
    MqttDiscoveryPublisher,
)
from nibe_system_detection import (
    CONTROLLER_TYPE_POINT,
    SystemDetection,
    current_system_detection,
    describe,
    firmware_label,
)
from nibe_test_runner import run_test_suite
from nibe_utils import SNAPSHOT_NAME_MAX, as_object, clip
from nibe_utils import fmt_ts as _fmt_ts

if TYPE_CHECKING:
    from nibe_entity_manager import EntityManager

# Re-read aid/smart mode from the API at least this often, even with nothing
# marking the cache dirty — see EntityManager.device_modes_fetched_at.
_DEVICE_MODES_MAX_AGE_S = 300

log_mqtt = logging.getLogger("nibe.mqtt")
log_commands = logging.getLogger("nibe.commands")
log_startup = logging.getLogger("nibe.startup")
log_stats = logging.getLogger("nibe.stats")
log_registry = logging.getLogger("nibe.registry")
log_history = logging.getLogger("nibe.history")


# ============================================================================
# PERSISTENT NOTIFICATION HELPERS
# ============================================================================

_ha_base_url: str | None = None  # cached after first successful fetch
_ha_base_url_retry_after: float = 0.0  # time.monotonic(); a failed fetch is retryable after this
_HA_BASE_URL_RETRY_COOLDOWN = 30.0  # seconds


def _get_ha_base_url() -> str:
    """Return the HA instance base URL for use in notification links.

    Fetches ``internal_url`` (preferred) or ``external_url`` from the HA
    config API via the Supervisor proxy.  Falls back to the empty string so
    callers can always do ``f"{_get_ha_base_url()}/local/..."`` — the link
    will be a relative ``/local/...`` path when the host is unknown, which
    still works when copied into a browser, and avoids a broken absolute URL.

    A successful result is cached for the lifetime of the add-on process —
    the URL doesn't change without a restart. A *failed* fetch is not cached
    that way: it's retried after a short cooldown instead. This call runs at
    startup, exactly when a transient "Supervisor API not up yet" hiccup is
    most likely, and caching that failure forever used to permanently
    degrade every future notification link to a relative path for the rest
    of the process's life. Missing SUPERVISOR_TOKEN is the one failure that
    genuinely is permanent — the environment doesn't change without a
    restart either — so that case is still cached forever.
    """
    global _ha_base_url, _ha_base_url_retry_after
    if _ha_base_url is not None:
        return _ha_base_url

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        _ha_base_url = ""
        return _ha_base_url

    now = time.monotonic()
    if now < _ha_base_url_retry_after:
        return ""

    req = urllib.request.Request(
        "http://supervisor/core/api/config",
        headers={"Authorization": f"Bearer {supervisor_token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(
            req, timeout=5
        ) as resp:  # hardcoded http://supervisor/ URL, not runtime-controllable input  # nosec B310
            cfg = json.loads(resp.read().decode())
        # Prefer internal_url; fall back to external_url; default to empty.
        url = cfg.get("internal_url") or cfg.get("external_url") or ""
        _ha_base_url = url.rstrip("/")
        log_mqtt.debug("HA base URL resolved: %r", _ha_base_url)  # pragma: no mutate
        return _ha_base_url
    except (
        urllib.error.URLError,
        OSError,
        TimeoutError,
        # A reply cut off or malformed at the HTTP level (IncompleteRead,
        # BadStatusLine) is not an OSError.
        http.client.HTTPException,
        json.JSONDecodeError,
        UnicodeDecodeError,
        AttributeError,
    ) as e:
        # URLError/OSError/TimeoutError: request failed (Supervisor
        # unreachable, timed out). JSONDecodeError/UnicodeDecodeError: the
        # response body wasn't valid UTF-8 JSON. AttributeError: the parsed
        # body wasn't a dict (cfg.get() doesn't exist on e.g. a JSON array).
        log_mqtt.warning("Could not fetch HA base URL: %s", e)  # pragma: no mutate
        _ha_base_url_retry_after = now + _HA_BASE_URL_RETRY_COOLDOWN
        return ""


_ha_language: str | None = None  # cached after first successful fetch
_ha_language_retry_after: float = 0.0  # time.monotonic(); a failed fetch is retryable after this


def _api_language(ha_language: str) -> str:
    """The query language for an HA language setting.

    HA names languages as BCP-47 tags with region or script parts ("en-GB",
    "pt-BR", "zh-Hans") and Norwegian by its written standards ("nb" Bokmål,
    "nn" Nynorsk); the bridge's language list (config.yaml) and
    translations/*.yaml use bare codes and "no". A Norwegian HA got no
    translations file, so value labels stayed English.
    """
    primary = ha_language.strip().lower().replace("_", "-").split("-")[0]
    return "no" if primary in ("nb", "nn") else primary


def _get_ha_language() -> str:
    """Return Home Assistant's configured language, for auto-detecting the
    Nibe REST API query language when the ``language`` option is left blank.

    Fetches the ``language`` field from HA's config API via the Supervisor
    proxy — the same endpoint ``_get_ha_base_url()`` reads ``internal_url``/
    ``external_url`` from. Kept as an independent request (not sharing that
    cached response) so a failure or retry cooldown in one does not couple
    to the other, and each stays simple to test in isolation.

    A successful result is cached for the lifetime of the add-on process.
    A *failed* fetch is retried after a short cooldown rather than cached
    forever, for the same reason documented on ``_get_ha_base_url()``.
    Falls back to the empty string, meaning "use the API's default
    (English)" — callers must never crash or block startup on this being
    unavailable.
    """
    global _ha_language, _ha_language_retry_after
    if _ha_language is not None:
        return _ha_language

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        _ha_language = ""
        return _ha_language

    now = time.monotonic()
    if now < _ha_language_retry_after:
        return ""

    req = urllib.request.Request(
        "http://supervisor/core/api/config",
        headers={"Authorization": f"Bearer {supervisor_token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(
            req, timeout=5
        ) as resp:  # hardcoded http://supervisor/ URL, not runtime-controllable input  # nosec B310
            cfg = json.loads(resp.read().decode())
        _ha_language = _api_language(cfg.get("language") or "")
        log_mqtt.debug("HA language resolved: %r", _ha_language)  # pragma: no mutate
        return _ha_language
    except (
        urllib.error.URLError,
        OSError,
        TimeoutError,
        # A reply cut off or malformed at the HTTP level (IncompleteRead,
        # BadStatusLine) is not an OSError.
        http.client.HTTPException,
        json.JSONDecodeError,
        UnicodeDecodeError,
        AttributeError,
    ) as e:
        log_mqtt.warning("Could not fetch HA language: %s", e)  # pragma: no mutate
        _ha_language_retry_after = now + _HA_BASE_URL_RETRY_COOLDOWN
        return ""


def notify_ha(mqtt_client: Any, title: str, message: str, notification_id: str) -> None:
    """Create or replace a persistent notification in Home Assistant.

    Uses the HA Supervisor REST API.  Falls back to a log warning when running
    outside the HA add-on environment (no SUPERVISOR_TOKEN).

    ``mqtt_client`` is accepted for API compatibility but not used.
    """
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        # pragma: no mutate start
        log_mqtt.info("HA notification (no supervisor token): [%s] %s", notification_id, title)
        # pragma: no mutate end
        return

    payload = json.dumps(
        {
            "title": title,
            "message": message,
            "notification_id": notification_id,
        }
    ).encode()

    req = urllib.request.Request(
        "http://supervisor/core/api/services/persistent_notification/create",
        data=payload,
        headers={
            "Authorization": f"Bearer {supervisor_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(
            req, timeout=10
        )  # hardcoded http://supervisor/ URL, not runtime-controllable input  # nosec B310
        log_mqtt.info("HA notification sent: [%s] %s", notification_id, title)  # pragma: no mutate
    except Exception as e:  # noqa: BLE001 — must never raise; called from other exception handlers
        log_mqtt.error("Failed to send HA notification: %s", e)  # pragma: no mutate


def dismiss_ha(mqtt_client: Any, notification_id: str) -> None:
    """Dismiss a persistent notification in Home Assistant.

    ``mqtt_client`` is accepted for API compatibility but not used.
    """
    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if not supervisor_token:
        # pragma: no mutate start
        log_mqtt.info("HA notification dismiss (no supervisor token): [%s]", notification_id)
        # pragma: no mutate end
        return

    payload = json.dumps({"notification_id": notification_id}).encode()
    req = urllib.request.Request(
        "http://supervisor/core/api/services/persistent_notification/dismiss",
        data=payload,
        headers={
            "Authorization": f"Bearer {supervisor_token}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        urllib.request.urlopen(
            req, timeout=10
        )  # hardcoded http://supervisor/ URL, not runtime-controllable input  # nosec B310
        log_mqtt.debug("HA notification dismissed: [%s]", notification_id)  # pragma: no mutate
    except Exception as e:  # noqa: BLE001 — must never raise; called from other exception handlers
        log_mqtt.error("Failed to dismiss HA notification: %s", e)  # pragma: no mutate


# ============================================================================
# HA ENTITY REGISTRY WATCHER
# ============================================================================


class HAEntityRegistryWatcher:
    """Long-lived WebSocket subscriber for HA entity_registry_updated events.

    Handles HA-side entity enable/disable events in real time so the bridge
    stays in sync with the HA entity registry without requiring any user-installed
    automation.

    Parameters
    ----------
    entity_manager : EntityManager
        The bridge's entity lifecycle manager.  The watcher calls
        ``enable_entity``, ``disable_entity``, and ``build_disable_notification``
        on it — the minimal interface needed.
    publisher : MqttDiscoveryPublisher
        Used to republish discovery configs when a disable must be blocked
        (dynamic point or one with live dependents).
    """

    _INITIAL_BACKOFF = 2

    # Ordering for full-registry fetches. Several can be in flight at once
    # (the debounced refresh, the menu regen's synchronous one, its retry's,
    # and a reconnect's), each over its own connection, and each replaces the
    # nibe_ entries wholesale when applied — so one finishing after a newer
    # one would roll the map back, deleting entities created in between and
    # restoring removed ones. Each fetch takes a sequence number when its
    # request is sent; a response older than one already applied is dropped.
    # Class-level defaults so watcher doubles built via __new__() work too.
    _map_seq_issued: int = 0
    _map_seq_applied: int = 0
    _MAX_BACKOFF = 300  # cap at 5 minutes between reconnect attempts

    def __init__(self, entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher) -> None:
        self._em = entity_manager
        self._pub = publisher
        # Bridge entities HA's registry lists as disabled by the user, from
        # the last successful registry fetch — see _reconcile_user_disabled.
        self._user_disabled_entities: set[str] = set()
        # Entities this watcher re-enabled itself (_clear_disabled_by); the
        # registry event that follows is its own echo, not a user action.
        self._self_reenabled: set[str] = set()
        # Set when a rename arrives for an entity not mapped yet; the next
        # registry refresh then regenerates the menu dashboard.
        self._regen_after_refresh = False
        self._stop_event = threading.Event()
        entity_manager._after_deferred_discovery.append(self._reconcile_user_disabled)
        self._thread: threading.Thread | None = None
        self._ws_lock = threading.Lock()
        self._current_ws = None
        self._msg_id = 0
        self._unique_id_map: dict = {}
        # Protects _unique_id_map. _connect_and_subscribe (watcher thread, on
        # every reconnect) reassigns the dict wholesale; refresh_registry()
        # (runs on a separate debounce-timer thread) mutates it in place.
        # Without this lock, a reconnect racing an in-flight refresh_registry()
        # call could either silently lose that refresh's updates (writes
        # landing on the old, about-to-be-discarded dict), or — worse — a
        # caller iterating the dict via resolve_point_from_entity_id() could
        # hit "RuntimeError: dictionary changed size during iteration" if a
        # concurrent write added a key mid-iteration.
        self._registry_map_lock = threading.Lock()
        # Coalesces refresh_registry() calls triggered by entity_registry_updated
        # events — see _schedule_refresh_registry() for why this exists.
        self._refresh_timer: threading.Timer | None = None
        self._refresh_timer_lock = threading.Lock()

    def start(self) -> None:
        """Start the background watcher thread."""
        supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
        if not supervisor_token:
            # pragma: no mutate start
            log_registry.debug(
                "No SUPERVISOR_TOKEN — entity registry watcher disabled "
                "(running outside HA add-on environment)"
            )
            # pragma: no mutate end
            return
        self._thread = threading.Thread(target=self._run, name="nibe_registry_watcher", daemon=True)
        self._thread.start()
        log_registry.info("Entity registry watcher started")  # pragma: no mutate

    def entity_id_for(self, point_id: int) -> str | None:
        """Return the HA entity_id for a Nibe point, or None if not registered.

        Uses the local cache populated from the initial registry fetch and
        live registry events. Returns None if not found.
        """
        with self._registry_map_lock:
            return self._unique_id_map.get(f"nibe_{point_id}")

    def _clear_disabled_by(self, entity_id: str) -> None:
        """Re-enable an entity in HA's entity registry (disabled_by: null),
        over its own short-lived Supervisor connection, the same way
        refresh_registry fetches the registry."""
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            return
        # Recorded before sending: HA fires the registry event for this update
        # to the watcher's own connection, which can handle it before the
        # response below is read — called off the watcher thread (the
        # reconcile after deferred discovery), it did, and the echo was taken
        # for the user re-enabling the entity.
        self._self_reenabled.add(entity_id)
        try:
            import websocket as _ws_lib

            ws = _ws_lib.create_connection("ws://supervisor/core/websocket", timeout=10)
            try:
                self._ws_authenticate(ws, token)
                ws.send(
                    json.dumps(
                        {
                            "id": 1,
                            "type": "config/entity_registry/update",
                            "entity_id": entity_id,
                            "disabled_by": None,
                        }
                    )
                )
                resp = json.loads(ws.recv())
            finally:
                ws.close()
            if not resp.get("success"):
                self._self_reenabled.discard(entity_id)
                # pragma: no mutate start
                log_registry.warning("Could not re-enable %s in HA: %s", entity_id, resp)
                # pragma: no mutate end
        except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
            self._self_reenabled.discard(entity_id)
            # pragma: no mutate start
            log_registry.warning("Could not re-enable %s in HA: %s", entity_id, e)
            # pragma: no mutate end

    def refresh_registry(self) -> None:
        """Re-fetch the full entity registry and refresh the local cache.

        Called when entity_id_for returns None for a point that is known to
        be active — handles the case where HA registered the entity but the
        registry event was missed or had unexpected structure.
        """
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            return
        try:
            import websocket as _ws_lib

            ws = _ws_lib.create_connection(
                "ws://supervisor/core/websocket",
                timeout=10,
            )
            try:
                self._ws_authenticate(ws, token)
            except RuntimeError as e:
                # _ws_authenticate already closes ws on the failure paths
                # that raise this — closing again here would double-close.
                log_registry.warning("Registry refresh: %s", e)  # pragma: no mutate
                return
            # Fetch registry — close ws in a finally so a send/recv/parse
            # failure after a successful auth handshake can't leak the
            # socket (unlike the auth-failure paths above, which close it
            # themselves before raising).
            try:
                seq = self._next_map_seq()
                ws.send(json.dumps({"id": 1, "type": "config/entity_registry/list"}))
                raw = ws.recv()
                resp = json.loads(raw)
            finally:
                ws.close()
            if resp.get("success"):
                fresh = {}
                for entry in resp.get("result", []):
                    uid = entry.get("unique_id")
                    eid = entry.get("entity_id")
                    if uid and eid and uid.startswith("nibe_"):
                        fresh[uid] = eid
                # Replace the nibe_ entries wholesale rather than merging into
                # them: the response is the complete registry, so a nibe_
                # entry missing from it is an entity HA no longer has. Merging
                # only ever added or overwrote, which left a removed entity's
                # stale entity_id resolvable until the next watcher reconnect.
                # Non-nibe entries (only ever written by _fetch_entity_registry)
                # are left alone.
                with self._registry_map_lock:
                    if not self._newer_than_applied(seq):
                        return
                    # A point whose entity_id is new or different: the saved
                    # menu dashboard still names its old one. A changed entity
                    # type does this — select to switch keeps the unique_id
                    # but HA gives the entity a new id — and it leaves the
                    # enabled set, which is what otherwise rebuilds the
                    # dashboard, unchanged.
                    moved = any(self._unique_id_map.get(uid) != eid for uid, eid in fresh.items())
                    for uid in [k for k in self._unique_id_map if k.startswith("nibe_")]:
                        if uid not in fresh:
                            del self._unique_id_map[uid]
                    self._unique_id_map.update(fresh)
                # pragma: no mutate start
                log_registry.debug("Registry refresh: updated %d nibe entries", len(fresh))
                # pragma: no mutate end
                if moved or self._regen_after_refresh:
                    # _regen_after_refresh: a rename that arrived before the
                    # entity was mapped (_apply_entity_id_rename) — the map
                    # now has its new id.
                    self._regen_after_refresh = False
                    regen = self._em._on_enabled_state_change
                    if regen is not None:
                        regen()
        except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
            log_registry.warning("Registry refresh failed: %s", e)  # pragma: no mutate

    _REFRESH_DEBOUNCE_S = 5.0

    def _apply_entity_id_rename(self, old_eid: str, new_eid: str) -> None:
        """Follow a user renaming an entity_id in Home Assistant.

        HA's registry update event never carries unique_id (for any
        integration — confirmed in HA's own entity_registry), only the new
        entity_id and old_entity_id, so this remaps by value straight away,
        like the remove branch's reverse scan, instead of resolving the point
        to the old id until the debounced refresh lands. A rename also never
        changes the enabled set, which is what regenerates the menu
        dashboard, so the saved dashboard kept referencing the old entity_id
        — an "entity not available" row — until something unrelated rebuilt
        it. Renaming one of the bridge's entities therefore schedules that
        regen itself (debounced; a no-op outside menus mode).
        """
        with self._registry_map_lock:
            renamed = [uid for uid, eid in self._unique_id_map.items() if eid == old_eid]
            for uid in renamed:
                self._unique_id_map[uid] = new_eid
        if not renamed:
            # Not mapped yet — e.g. renamed right after HA created it, before
            # the debounced refresh that maps new entities. The scheduled
            # refresh will map it under its new id; regenerate then.
            self._regen_after_refresh = True
            return
        if not any(uid.startswith("nibe_") for uid in renamed):
            return
        log_registry.info("Entity renamed: %s -> %s", old_eid, new_eid)  # pragma: no mutate
        regen = self._em._on_enabled_state_change
        if regen is not None:
            try:
                regen()
            except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
                # pragma: no mutate start
                log_registry.warning("Dashboard regen after rename failed: %s", e)
                # pragma: no mutate end

    def _schedule_refresh_registry(self) -> None:
        """Coalesce refresh_registry() calls that arrive in a burst into a
        single call after the burst settles, rather than one full
        WebSocket round-trip per entity.

        refresh_registry() opens a brand-new WebSocket connection to the
        Supervisor, does a full auth handshake, and fetches the entire
        entity registry — every call is expensive. Without coalescing,
        every entity_registry_updated "create" event that lacks a
        unique_id (which per HA's own MQTT-entity behaviour is normal for
        essentially every newly created entity) independently scheduled
        its own refresh_registry() call. Enabling a large point set in one
        go — e.g. a mode change or a fresh install into a large mode —
        creates that many entities in a tight window, so that many nearly
        simultaneous WebSocket connections were opened to the Supervisor
        at once. In production this was observed to overwhelm the
        Supervisor's WebSocket proxy: most calls timed out, and once
        enough piled up the connection started failing outright with
        broken-pipe errors.

        Cancel-and-reschedule debounce: each call cancels any pending
        timer and starts a fresh one, so a burst of N events — however
        large — results in exactly one refresh_registry() call, fired
        _REFRESH_DEBOUNCE_S after the last event in the burst.
        """
        with self._refresh_timer_lock:
            if self._refresh_timer is not None:
                self._refresh_timer.cancel()
            t = threading.Timer(self._REFRESH_DEBOUNCE_S, self.refresh_registry)
            t.daemon = True
            t.name = "nibe_registry_refresh_debounce"
            log_registry.debug("Scheduling registry refresh (debounce)")  # pragma: no mutate
            self._refresh_timer = t
            t.start()

    def stop(self) -> None:
        """Signal the watcher thread to exit and wait briefly for it to finish."""
        self._stop_event.set()
        with self._refresh_timer_lock:
            if self._refresh_timer is not None:
                self._refresh_timer.cancel()
                self._refresh_timer = None
        with self._ws_lock:
            if self._current_ws:
                try:  # noqa: SIM105 — deliberately broad, documented on the except line below
                    self._current_ws.close()
                except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
                    pass
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=5)
        log_registry.debug("Entity registry watcher stopped")  # pragma: no mutate

    def _next_map_seq(self) -> int:
        with self._registry_map_lock:
            self._map_seq_issued += 1
            return self._map_seq_issued

    def _newer_than_applied(self, seq: int) -> bool:
        """Caller must hold _registry_map_lock. Marks seq applied if it is
        the newest fetch seen so far; returns False for a stale response."""
        if seq < self._map_seq_applied:
            # pragma: no mutate start
            log_registry.debug(
                "Registry fetch #%d finished after newer fetch #%d — discarding it",
                seq,
                self._map_seq_applied,
            )
            # pragma: no mutate end
            return False
        self._map_seq_applied = seq
        return True

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    @staticmethod
    def _ws_authenticate(ws: Any, token: str) -> None:
        """Authenticate a newly opened WebSocket connection to the HA Supervisor.

        Performs the three-step auth handshake expected by HA's WebSocket API:
        wait for ``auth_required``, send credentials, confirm ``auth_ok``.

        Args:
            ws: Open WebSocket connection.
            token: Supervisor access token.

        Raises:
            RuntimeError: When the greeting or auth response is unexpected.
        """
        greeting = json.loads(ws.recv())
        if greeting.get("type") != "auth_required":
            ws.close()
            raise RuntimeError(f"Unexpected WS greeting type: {greeting.get('type', 'unknown')}")
        ws.send(json.dumps({"type": "auth", "access_token": token}))
        auth_result = json.loads(ws.recv())
        if auth_result.get("type") != "auth_ok":
            ws.close()
            raise RuntimeError(
                f"WS auth failed (response type: {auth_result.get('type', 'unknown')})"
            )

    def _connect_and_subscribe(self, token: str) -> object:
        import websocket

        ws = websocket.create_connection("ws://supervisor/core/websocket", timeout=10)

        self._ws_authenticate(ws, token)

        sub_id = self._next_id()
        ws.send(
            json.dumps(
                {
                    "id": sub_id,
                    "type": "subscribe_events",
                    "event_type": "entity_registry_updated",
                }
            )
        )
        sub_result = json.loads(ws.recv())
        if not sub_result.get("success"):
            ws.close()
            raise RuntimeError(f"Event subscription failed: {sub_result}")

        seq = self._next_map_seq()
        fresh_map = self._fetch_entity_registry(ws)
        with self._registry_map_lock:
            if self._newer_than_applied(seq):
                self._unique_id_map = fresh_map
        if fresh_map:
            self._reconcile_user_disabled()

        # Set a per-recv timeout equal to the ping interval so the event
        # loop wakes up regularly to send keepalive pings. Without pings,
        # a stale connection goes undetected for up to the full recv timeout.
        # _PING_INTERVAL_S drives the recv timeout; _PING_TIMEOUT_S is how
        # long to wait for a pong before treating the connection as dead.
        ws.settimeout(self._PING_INTERVAL_S)
        # pragma: no mutate start
        log_registry.debug("WebSocket connected and subscribed to entity_registry_updated events")
        # pragma: no mutate end
        return ws

    # After this many failures in a row the watcher says so once (a warning),
    # then keeps retrying every _MAX_BACKOFF seconds for as long as it runs.
    _WARN_AFTER_FAILURES = 10
    _PING_INTERVAL_S = 30  # send a ping after this many seconds of silence
    _PING_TIMEOUT_S = 15  # reconnect if no pong arrives within this long

    def _run(self) -> None:
        """Main loop: connect → recv events → reconnect on failure.

        Never gives up: Home Assistant Core being down for longer than a
        restart takes (an update, a slow host) must not leave HA-side
        enable/disable events undetected until the bridge itself restarts.
        Failures back off to one attempt every _MAX_BACKOFF seconds, with one
        warning after _WARN_AFTER_FAILURES in a row. The counter resets to
        zero on any successful connection.
        """
        token = os.environ.get("SUPERVISOR_TOKEN", "")
        backoff = self._INITIAL_BACKOFF
        consec_failures = 0

        while not self._stop_event.is_set():
            ws: Any = None
            try:
                ws = self._connect_and_subscribe(token)
                with self._ws_lock:
                    self._current_ws = ws
                if consec_failures >= self._WARN_AFTER_FAILURES:
                    # pragma: no mutate start
                    log_registry.info(
                        "Registry watcher reconnected after %d failed attempts", consec_failures
                    )
                    # pragma: no mutate end
                backoff = self._INITIAL_BACKOFF
                consec_failures = 0

                # The websocket timeout exception, for keepalive detection.
                from websocket import WebSocketTimeoutException

                ping_sent_at: float = 0.0

                while not self._stop_event.is_set():
                    try:
                        raw = ws.recv()
                    except WebSocketTimeoutException:
                        # recv timed out after _PING_INTERVAL_S — send ping
                        now = time.time()
                        if ping_sent_at > 0 and now - ping_sent_at > self._PING_TIMEOUT_S:
                            raise ConnectionError(
                                f"WebSocket keepalive timeout — no pong received "
                                f"in {self._PING_TIMEOUT_S}s after ping"
                            ) from None
                        ws.send(
                            json.dumps(
                                {
                                    "id": self._next_id(),
                                    "type": "ping",
                                }
                            )
                        )
                        ping_sent_at = now
                        continue

                    # Any received frame (including pong) resets ping state
                    ping_sent_at = 0.0

                    if not raw:
                        # Server-initiated clean close (websocket-client's
                        # normal signal — recv() doesn't always raise for
                        # this). Must go through the except Exception branch
                        # below like any other disconnect, not `break`
                        # straight to the outer loop — a bare break skips
                        # both the backoff wait and the consec_failures
                        # counter, so a proxy that closes cleanly on every
                        # attempt (restart loop, rate-limiting, HA Core not
                        # yet ready at startup) would spin in a zero-delay
                        # reconnect loop that never backs off.
                        raise ConnectionError("WebSocket closed by server (empty recv)")
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError as e:
                        # pragma: no mutate start
                        log_registry.debug("Registry watcher: discarding malformed frame: %s", e)
                        # pragma: no mutate end
                        continue
                    if not isinstance(msg, dict):
                        # Valid JSON, but not a message: discard it like broken
                        # JSON, rather than let msg.get() raise and drop the
                        # connection.
                        continue

                    # Only events are handled; a pong has done its work by
                    # resetting ping_sent_at above.
                    if msg.get("type") == "event":
                        try:
                            self._handle_event(as_object(msg.get("event")))
                        except Exception as e:
                            # pragma: no mutate start
                            log_registry.warning(
                                "Error handling registry event: %s", e, exc_info=True
                            )
                            # pragma: no mutate end

            except ImportError:
                # pragma: no mutate start
                log_registry.warning(
                    "websocket-client not installed — entity registry watcher cannot run. "
                    "Add 'websocket-client' to requirements.txt."
                )
                # pragma: no mutate end
                return

            except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
                if self._stop_event.is_set():
                    break
                consec_failures += 1
                if consec_failures == self._WARN_AFTER_FAILURES:
                    # pragma: no mutate start
                    log_registry.warning(
                        "Registry watcher: %d consecutive failures — HA-side entity "
                        "enable/disable events will not be detected until Home Assistant "
                        "answers. Still retrying every %ds.",
                        consec_failures,
                        self._MAX_BACKOFF,
                    )
                    # pragma: no mutate end
                # pragma: no mutate start
                log_registry.info(
                    "Registry watcher disconnected (%s) — reconnecting in %ds (failure %d)",
                    e,
                    backoff,
                    consec_failures,
                )
                # pragma: no mutate end
                self._stop_event.wait(timeout=backoff)
                backoff = min(backoff * 2, self._MAX_BACKOFF)

            finally:
                with self._ws_lock:
                    self._current_ws = None
                if ws:
                    try:  # noqa: SIM105 — deliberately broad, documented on the except line below
                        ws.close()
                    except Exception:  # noqa: BLE001, S110 — best-effort ws.close() during cleanup; primary error already logged  # nosec B110
                        pass

        log_registry.debug("Registry watcher thread exiting")  # pragma: no mutate

    def _fetch_entity_registry(self, ws: Any) -> dict:
        """Fetch unique_id → entity_id mapping from the HA entity registry.

        Loops recv() until the response matching req_id arrives, discarding
        any interleaved entity_registry_updated events that HA may push
        between the request and the list response.
        """
        req_id = self._next_id()
        ws.send(json.dumps({"id": req_id, "type": "config/entity_registry/list"}))
        try:
            ws.settimeout(30)
            while True:
                raw = ws.recv()
                msg = json.loads(raw)
                if msg.get("id") == req_id:
                    resp = msg
                    break
                # Discard interleaved push messages (e.g. entity_registry_updated
                # events arriving while our list request is in flight).
                # pragma: no mutate start
                log_registry.debug(
                    "Registry fetch: discarding interleaved message type=%s id=%s",
                    msg.get("type"),
                    msg.get("id"),
                )
                # pragma: no mutate end
        except Exception as e:  # noqa: BLE001 — best-effort; logged and degrades gracefully
            # pragma: no mutate start
            log_registry.warning("Could not fetch entity registry (timeout or error): %s", e)
            # pragma: no mutate end
            return {}
        finally:
            ws.settimeout(None)
        if not resp.get("success"):
            log_registry.warning("Could not fetch entity registry: %s", resp)  # pragma: no mutate
            return {}
        mapping = {}
        user_disabled: set[str] = set()
        result = resp.get("result", [])
        if not isinstance(result, list):
            # pragma: no mutate start
            log_registry.warning("Could not fetch entity registry: result is not a list")
            # pragma: no mutate end
            return {}
        for entry in result:
            # One odd entry must not fail the fetch: a failed fetch at connect
            # counts as a failed attempt (_WARN_AFTER_FAILURES).
            if not isinstance(entry, dict):
                continue
            uid = (
                entry.get("unique_id")
                or as_object(entry.get("config")).get("unique_id")
                or as_object(entry.get("options")).get("unique_id")
            )
            eid = entry.get("entity_id")
            if isinstance(uid, str) and isinstance(eid, str) and uid and eid:
                mapping[uid] = eid
                if uid.startswith("nibe_") and entry.get("disabled_by") == "user":
                    user_disabled.add(eid)
        self._user_disabled_entities = user_disabled
        nibe_count = sum(1 for k in mapping if k.startswith("nibe_"))
        # pragma: no mutate start
        log_registry.debug(
            "Entity registry cached: %d total entries, %d nibe entries",
            len(mapping),
            nibe_count,
        )
        # pragma: no mutate end
        return mapping

    def _handle_event(self, event: dict) -> None:
        """Process a single entity_registry_updated event payload."""
        data = as_object(event.get("data"))
        action = data.get("action")
        entity_id = data.get("entity_id", "unknown")
        # pragma: no mutate start
        log_registry.debug("Registry event: action=%s, entity_id=%s", action, entity_id)
        # pragma: no mutate end

        if action == "create":
            eid = data.get("entity_id")
            uid = data.get("unique_id") or as_object(data.get("config")).get("unique_id")
            if uid and eid:
                with self._registry_map_lock:
                    self._unique_id_map[uid] = eid
            elif eid:
                # HA create event lacks unique_id (known HA behaviour for MQTT
                # entities) — schedule a debounced registry refresh to populate
                # the map. Debounced (not a fixed per-event delay) because a
                # large batch of entities created together — e.g. a mode
                # change — fires this branch once per entity; without
                # coalescing, each would independently open its own
                # WebSocket connection to the Supervisor. See
                # _schedule_refresh_registry() for the full story.
                self._schedule_refresh_registry()
            return

        if action == "update":
            eid = data.get("entity_id")
            uid = data.get("unique_id") or as_object(data.get("config")).get("unique_id")
            old_eid = data.get("old_entity_id")
            if uid and eid:
                with self._registry_map_lock:
                    self._unique_id_map[uid] = eid
            elif eid:
                if old_eid and old_eid != eid:
                    self._apply_entity_id_rename(old_eid, eid)
                self._schedule_refresh_registry()

            # Detect HA-side enable/disable via the disabled_by field change.
            # prev_disabled == "user" means the entity WAS disabled → now enabled.
            # prev_disabled == None  means the entity WAS enabled  → now disabled.
            changes = as_object(data.get("changes"))
            if "disabled_by" in changes and eid:
                prev_disabled = changes["disabled_by"]
                if prev_disabled == "user":
                    self._on_entity_enabled(eid)
                elif prev_disabled is None:
                    self._on_entity_disabled(eid)
            return

        if action == "remove":
            # Clean up the local map so stale unique_id → entity_id entries
            # do not accumulate over time (Finding 7 — _unique_id_map growth).
            eid = data.get("entity_id")
            uid = data.get("unique_id") or as_object(data.get("config")).get("unique_id")
            if uid:
                with self._registry_map_lock:
                    self._unique_id_map.pop(uid, None)
            elif eid:
                # Same fallback as the create/update branches above: if HA's
                # remove event doesn't carry unique_id (confirmed the normal
                # case for MQTT-platform entities, not just "plausible" --
                # every real-world remove event observed so far lacks it).
                # The eventual debounced refresh_registry() replaces the nibe_
                # entries with the registry's current contents, dropping the
                # removed entity too, but it's a full websocket round-trip + registry re-fetch
                # that can take several seconds -- long enough for something
                # reading entity_id_for() in the meantime (e.g. the menu
                # dashboard regen, also triggered by this same disable) to
                # resolve this point to its now-stale entity_id and bake
                # that into a saved Lovelace config, permanently, well
                # before the slower refresh ever lands. Confirmed happening
                # in the wild: the dashboard's resolution pass captured the
                # stale value 1.5s before a refresh_registry() triggered by
                # the same event actually completed.
                #
                # We already have the entity_id this event is about, just
                # not the unique_id key to pop it by directly -- a reverse
                # scan (by value, not key) can invalidate it immediately
                # and synchronously, closing that window instead of hoping
                # the async refresh wins the race. The scheduled refresh
                # below still runs as a safety net — notably for a refresh
                # whose registry fetch was already in flight when this event
                # arrived: its response predates the removal and re-adds the
                # entry this scan just deleted, and only a later refresh
                # drops it again.
                with self._registry_map_lock:
                    stale_uids = [k for k, v in self._unique_id_map.items() if v == eid]
                    for stale_uid in stale_uids:
                        del self._unique_id_map[stale_uid]
                self._schedule_refresh_registry()
            return

    def _on_entity_enabled(self, ha_entity_id: str) -> None:
        """Handle a HA-side entity re-enable."""
        if ha_entity_id in self._self_reenabled:
            # The registry event caused by our own _clear_disabled_by: the
            # entity is already live in the bridge, and treating it as the
            # user re-enabling it replaced the "dynamic entity disabled in HA"
            # notification (same id) with a false "re-enabled via the HA
            # entity settings" one.
            self._self_reenabled.discard(ha_entity_id)
            # pragma: no mutate start
            log_registry.debug("Registry re-enable of %s was our own — ignoring", ha_entity_id)
            # pragma: no mutate end
            return
        with self._registry_map_lock:
            unique_id_map_snapshot = dict(self._unique_id_map)
        point_id = self._em.resolve_point_from_entity_id(
            ha_entity_id, unique_id_map=unique_id_map_snapshot
        )
        if point_id is None:
            return

        # pragma: no mutate start
        log_registry.info(
            "Entity %s (point %s) re-enabled via HA — republishing discovery",
            ha_entity_id,
            point_id,
        )
        # pragma: no mutate end

        notif_id = self._em.ha_disable_notif_id(ha_entity_id)
        dismiss_ha(self._em.mqtt, notif_id)

        if point_id not in self._em.mqtt_enabled_points:
            self._em.enable_entity(point_id)
            _publish_stats(self._em, self._pub)
        else:
            point_dict = self._em.all_points_by_id.get(point_id)
            if point_dict:
                self._pub.publish_entity_discovery(point_dict, self._em.bulk_data)

        title, message, _ = self._em.build_disable_notification(
            point_id, ha_entity_id, action="re-enabled"
        )
        notify_ha(self._em.mqtt, title=title, message=message, notification_id=notif_id)

    def _reconcile_user_disabled(self) -> None:
        """Mirror disables made in HA while no event could reach the bridge.

        Disabling one of the bridge's entities in HA's entity settings is
        mirrored from the registry event (_on_entity_disabled). Made while the
        add-on was stopped — or while this watcher was disconnected — there is
        no event to see: the bridge republished the entity at startup, HA kept
        it disabled, and the card listed it as enabled. Run after every
        successful connect, against the registry as it stands.

        Static entities are removed (they then leave the registry); dynamic
        ones are re-enabled in HA (_on_entity_disabled), after which the
        registry no longer lists them as disabled either — so neither repeats.
        Also run once deferred discovery has restored the entities: if the
        controller was unreachable at startup, nothing was enabled yet when
        this first ran after connecting.
        """
        for eid in sorted(self._user_disabled_entities):
            with self._registry_map_lock:
                unique_id_map_snapshot = dict(self._unique_id_map)
            point_id = self._em.resolve_point_from_entity_id(
                eid, unique_id_map=unique_id_map_snapshot
            )
            if point_id is None or point_id not in self._em.mqtt_enabled_points:
                continue
            # pragma: no mutate start
            log_registry.info(
                "Entity %s (point %s) is disabled in HA but enabled in the bridge — "
                "mirroring the disable",
                eid,
                point_id,
            )
            # pragma: no mutate end
            # Handled: until the next registry fetch replaces the set, a
            # second run (connect, then deferred discovery) must not re-enable
            # and notify a dynamic entity again.
            self._user_disabled_entities.discard(eid)
            self._on_entity_disabled(eid)

    def _on_entity_disabled(self, ha_entity_id: str) -> None:
        """Handle a HA-side entity disable."""
        with self._registry_map_lock:
            unique_id_map_snapshot = dict(self._unique_id_map)
        point_id = self._em.resolve_point_from_entity_id(
            ha_entity_id, unique_id_map=unique_id_map_snapshot
        )
        if point_id is None:
            return

        point = self._em.all_points_by_id.get(point_id)
        # Every indexed point carries is_dynamic.
        is_dynamic = point["is_dynamic"] if point else False

        # pragma: no mutate start
        log_registry.debug(
            "Entity %s (point %s) disabled via HA — mirroring disable",
            ha_entity_id,
            point_id,
        )
        # pragma: no mutate end

        title, message, notif_id = self._em.build_disable_notification(
            point_id, ha_entity_id, action="disabled"
        )

        if is_dynamic:
            point_dict = self._em.all_points_by_id.get(point_id)
            if point_dict:
                self._pub.publish_entity_discovery(point_dict, self._em.bulk_data)
            # Republishing the discovery config alone never undid the disable:
            # disabled_by is registry state that a discovery publish doesn't
            # touch (confirmed against HA 2026.9 — still "user" 30s later), so
            # the entity stayed disabled in HA while the bridge treated it as
            # live, though DOCS.md promises the bridge re-enables it.
            self._clear_disabled_by(ha_entity_id)
            # pragma: no mutate start
            log_registry.info("Re-enabled dynamic point %s after a HA-side disable", point_id)
            # pragma: no mutate end

        else:
            self._em.disable_entity(point_id)
            _publish_stats(self._em, self._pub)
            # pragma: no mutate start
            log_registry.info("Mirrored HA-side disable for point %s in bridge", point_id)
            # pragma: no mutate end
            return  # no confusing notification for an intentional disable

        notify_ha(self._em.mqtt, title=title, message=message, notification_id=notif_id)


# ============================================================================
# MANAGEMENT COMMAND HANDLERS
# ============================================================================


class ManagementCommandHandler:
    """Registers and handles all management MQTT topics.

    Instantiate and call ``register_all()`` once after management discovery
    configs have been published.  Each handler dispatches blocking work to
    ``mgmt_executor`` so the MQTT callback thread is never held. The test
    suite runner is the one exception: it uses its own single-worker
    ``test_executor`` so a 25-30 minute run can't be starved by, or starve,
    other management commands sharing ``mgmt_executor``.
    """

    def __init__(
        self,
        mqtt_client: Any,
        entity_manager: "EntityManager",
        publisher: MqttDiscoveryPublisher,
        mgmt_executor: concurrent.futures.ThreadPoolExecutor,
        test_executor: concurrent.futures.ThreadPoolExecutor | None = None,
        ca_cert_path: str | None = None,
    ) -> None:
        self._mqtt = mqtt_client
        self._em = entity_manager
        self._pub = publisher
        self._executor = mgmt_executor
        # Only set when nibe_ca_cert is configured and the file exists —
        # mirrors _build_ssl_context()'s own check in generate_nibe_mqtt.py,
        # so the connectivity check's curl invocation verifies against the
        # same CA the bridge's own NibeApiClient actually uses, rather than
        # always skipping verification and giving a falsely reassuring
        # result for a user who has verified TLS configured.
        self._ca_cert_path = ca_cert_path
        # Dedicated executor for run_test_suite so a 25-30 minute test run
        # can never be starved by (or starve) other management commands
        # sharing mgmt_executor's fixed worker pool.
        self._test_executor = test_executor or concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="nibe_test_runner"
        )
        self._test_running = threading.Event()

    def register_all(self) -> None:
        """Subscribe to all management topics and wire up their handlers.

        Every subscription is also recorded with
        ``entity_manager.register_mgmt_subscription`` so that
        ``resubscribe_all()`` can replay it after a Mosquitto restart.
        """
        self._sub(MgmtTopic.SMART_SET, self._handle_smart_mode)
        self._sub(MgmtTopic.AID_SET, self._handle_aid_mode)
        self._sub(MgmtTopic.ALARM_RESET_PRESS, self._handle_reset_alarms)
        self._sub(MgmtTopic.FORCE_POLL_PRESS, self._handle_force_poll)
        self._sub(MgmtTopic.REGEN_DASH_PRESS, self._handle_regen_dashboard)
        self._sub(MgmtTopic.HA_STATUS, self._handle_ha_status)
        self._sub(MgmtTopic.ENABLE_SET, self._handle_enable)
        self._sub(MgmtTopic.DISABLE_SET, self._handle_disable)
        self._sub(MgmtTopic.CHANGELOG_READ_PRESS, self._handle_changelog_reset)
        self._sub(MgmtTopic.FLUSH_MAP_PRESS, self._handle_flush_dynamic_map)
        self._sub(MgmtTopic.RUN_TESTS_PRESS, self._handle_run_tests)
        self._sub(MgmtTopic.TEST_CONNECTION_PRESS, self._handle_test_connection)
        self._sub(BrowserTopic.SNAPSHOTS_CMD, self._handle_snapshot_cmd)

    # ── Internal helper ───────────────────────────────────────────────────────

    def _sub(self, topic: str, handler: Callable, qos: int = 1) -> None:
        """Subscribe, add callback, and record for resubscription on reconnect.

        The handler is wrapped so that nothing can escape it. These run
        directly on paho's network thread, and the client uses paho's
        default ``suppress_exceptions=False``, so an exception propagating
        out of one leaves that thread's read loop and permanently kills it —
        and since it is also paho's reconnect loop, the bridge then ignores
        every future command while still appearing healthy.

        Each handler does its risky work inside the closure it hands to
        ``_submit`` (already wrapped), but the part that runs *here*, on the
        network thread, is not covered by that: ``message.payload.decode()``
        raises ``UnicodeDecodeError`` on a malformed payload, and
        ``_submit`` itself raises ``RuntimeError`` if a command arrives
        after the executor has been shut down. ``EntityManager._handle_command``
        guards its own callbacks for exactly this reason; these were missed.

        Wrapping at the single registration point rather than per handler
        means a handler added later cannot forget — which is how this was
        missed in the first place.
        """
        guarded = self._guard_callback(topic, handler)
        self._mqtt.subscribe(topic, qos=qos)
        self._mqtt.message_callback_add(topic, guarded)
        self._em.register_mgmt_subscription(topic, guarded, qos)

    @staticmethod
    def _guard_callback(topic: str, handler: Callable) -> Callable:
        """Return `handler` wrapped so no exception reaches paho's thread."""

        @functools.wraps(handler)
        def _guarded(client: Any, userdata: Any, message: Any) -> None:
            try:
                handler(client, userdata, message)
            except Exception:
                # pragma: no mutate start
                log_commands.exception(
                    "Unhandled exception in management command handler for %s", topic
                )
                # pragma: no mutate end

        return _guarded

    def _submit(self, fn: Callable) -> None:
        """Submit a handler's blocking work to mgmt_executor with logging.

        A bare ``self._executor.submit(fn)`` silently swallows any exception
        ``fn`` raises — nothing awaits the returned Future or checks
        ``.result()``, so a bug in a handler fails invisibly with no log
        line and no user-visible error. Wrapping it here ensures every
        command handler's failures are at least logged.
        """

        def _wrapped() -> None:
            try:
                fn()
            except Exception:
                # pragma: no mutate start
                log_commands.exception("Unhandled exception in management command handler")
                # pragma: no mutate end

        self._executor.submit(_wrapped)

    # ── Handlers ──────────────────────────────────────────────────────────────

    def _handle_smart_mode(self, _client: Any, _userdata: Any, message: Any) -> None:
        value = message.payload.decode().strip().lower()
        if value not in ("normal", "away"):
            # pragma: no mutate start
            log_commands.error(
                "Invalid smart mode value: %r — expected 'normal' or 'away'", clip(value)
            )
            # pragma: no mutate end
            return

        def _do() -> None:
            if self._em._api.write_device_mode("smartmode", value):
                self._mqtt.publish(MgmtTopic.SMART_STATE, value, retain=True)
                # device_modes_dirty/device_modes_cache are also read+written
                # together as a pair by _publish_device_modes on the poll
                # thread — _em_lock (RLock) serializes both sides.
                # device_modes_write_seq is bumped so _publish_device_modes
                # can detect a write landing while its own fetch_device_info()
                # call is in flight (see its declaration for why).
                with self._em._em_lock:
                    self._em.device_modes_dirty = True
                    self._em.device_modes_write_seq += 1

        self._submit(_do)

    def _handle_aid_mode(self, _client: Any, _userdata: Any, message: Any) -> None:
        payload = message.payload.decode().strip()
        value = "on" if payload in ("ON", "1", "on", "true", "True") else "off"

        def _do() -> None:
            if self._em._api.write_device_mode("aidmode", value):
                self._mqtt.publish(
                    MgmtTopic.AID_STATE,
                    "ON" if value == "on" else "OFF",
                    retain=True,
                )
                with self._em._em_lock:
                    self._em.device_modes_dirty = True
                    self._em.device_modes_write_seq += 1

        self._submit(_do)

    def _handle_reset_alarms(self, _client: Any, _userdata: Any, _message: Any) -> None:
        def _do() -> None:
            if self._em._api.reset_notifications():
                self._mqtt.publish(MgmtTopic.ALARM_STATE, "0", retain=True)
                self._mqtt.publish(
                    MgmtTopic.ALARM_ATTRS,
                    json.dumps({"alarms": []}),
                    retain=True,
                )

        self._submit(_do)

    def _handle_force_poll(self, _client: Any, _userdata: Any, _message: Any) -> None:
        def _do() -> None:
            log_startup.info("Force poll triggered from HA")  # pragma: no mutate
            self._em.update_all_states(force=True)
            update_stats_and_health(self._em, self._pub)
            # A forced poll should re-read the modes too, not serve the cache.
            with self._em._em_lock:
                self._em.device_modes_dirty = True
            _publish_device_modes(self._em, self._pub)

        self._submit(_do)

    def _handle_ha_status(self, _client: Any, _userdata: Any, message: Any) -> None:
        """Home Assistant's MQTT birth message: republish discovery and the
        rest of the bridge's retained state when HA comes online. HA's own
        documented convention for discovery publishers — if the broker lost
        its retained messages, a restarted HA otherwise finds none of the
        bridge's entities."""
        if message.payload.decode().strip() != "online":
            return
        # pragma: no mutate start
        log_startup.info("Home Assistant came online — republishing retained state")
        # pragma: no mutate end
        self._submit(self._em.republish_retained_state)

    def _handle_regen_dashboard(self, _client: Any, _userdata: Any, _message: Any) -> None:
        log_startup.info("Regenerate Dashboard triggered from HA")  # pragma: no mutate

        def _do() -> None:
            cb = self._em._on_enabled_state_change
            if cb is not None:
                cb()
            else:
                # pragma: no mutate start
                log_startup.info("Regenerate Dashboard: no callback registered")
                # pragma: no mutate end

        self._submit(_do)

    def _handle_enable(self, _client: Any, _userdata: Any, message: Any) -> None:
        raw = message.payload.decode().strip()

        def _do() -> None:
            try:
                point_id = int(raw)
                if self._em.enable_entity(point_id):
                    _publish_stats(self._em, self._pub)
            except ValueError:
                # pragma: no mutate start
                log_commands.warning("handle_enable: invalid point id '%s'", clip(raw))
                # pragma: no mutate end

        self._submit(_do)

    def _handle_disable(self, _client: Any, _userdata: Any, message: Any) -> None:
        raw = message.payload.decode().strip()

        def _do() -> None:
            try:
                point_id = int(raw)
                if self._em.disable_entity(point_id):
                    _publish_stats(self._em, self._pub)
            except ValueError:
                # pragma: no mutate start
                log_commands.warning("handle_disable: invalid point id '%s'", clip(raw))
                # pragma: no mutate end

        self._submit(_do)

    def _handle_changelog_reset(self, _client: Any, _userdata: Any, _message: Any) -> None:
        log_history.info("Changelog reset requested by user")  # pragma: no mutate
        self._submit(self._em.mark_changelog_read)

    def _handle_flush_dynamic_map(self, _client: Any, _userdata: Any, _message: Any) -> None:
        log_commands.info("Flush Dynamic Map triggered from HA (debug action)")  # pragma: no mutate

        def _do() -> None:
            entity_types = {
                pid: pt.get("entity_type", "") for pid, pt in self._em.all_points_by_id.items()
            }
            # dynamic_point_map._table is also mutated (under _em_lock) by
            # the poll thread (_publish_dynamic_changes, _finish_learning_window)
            # — this runs on mgmt_executor's thread, a second mutator that must
            # serialize against it the same way, or a flush landing
            # mid-mutation corrupts the table rather than just producing a
            # stale read.
            with self._em._em_lock:
                self._em.dynamic_point_map.flush(self._em.all_points_by_id, entity_types)
                self._em._persist_dynamic_map()
            # pragma: no mutate start
            log_commands.info("Dynamic map flushed — all entries reset to unprocessed")
            # pragma: no mutate end

        self._submit(_do)

    def _handle_snapshot_cmd(self, _client: Any, _userdata: Any, message: Any) -> None:
        """Handle snapshot commands from the card via nibe/browser/snapshots/cmd.

        Expected payload (JSON):
            {"action": "save",    "name": "Summer Profile"}
            {"action": "restore", "name": "Summer Profile", "mode": "flush|merge"}
            {"action": "delete",  "name": "Summer Profile"}
        """
        try:
            cmd = json.loads(message.payload.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            log_commands.error("snapshot_cmd: invalid payload: %s", e)  # pragma: no mutate
            return

        if not isinstance(cmd, dict):
            # Valid JSON but not an object (e.g. "5", null, ["x"]) — .get()
            # below would raise AttributeError uncaught on the MQTT client's
            # own thread, since this handler runs directly in the paho
            # message callback rather than the isolated command executor.
            # pragma: no mutate start
            log_commands.error("snapshot_cmd: expected a JSON object, got %s", clip(repr(cmd)))
            # pragma: no mutate end
            return

        # A field of another type (a number, null) is as good as missing.
        def _text(key: str, default: str = "") -> str:
            value = cmd.get(key, default)
            return value.strip() if isinstance(value, str) else default

        action = _text("action").lower()
        name = _text("name")
        if len(name) > SNAPSHOT_NAME_MAX:
            # No snapshot can have such a name, and it would be logged and
            # echoed in the result at whatever length the sender chose.
            log_commands.error(
                "snapshot_cmd: name longer than %d characters — ignored",  # pragma: no mutate
                SNAPSHOT_NAME_MAX,
            )
            return

        def _do() -> None:
            if action == "save":
                ok, msg = self._em.save_snapshot(name)
            elif action == "restore":
                mode = _text("mode", "flush").lower()
                if mode not in ("flush", "merge"):
                    # pragma: no mutate start
                    log_commands.error(
                        "snapshot_cmd restore: unknown mode %r — expected 'flush' or 'merge', "
                        "using flush",
                        clip(mode),
                    )
                    # pragma: no mutate end
                    mode = "flush"
                ok, msg = self._em.restore_snapshot(name, mode)
                if ok:
                    _publish_stats(self._em, self._pub)
            elif action == "delete":
                ok, msg = self._em.delete_snapshot(name)
            else:
                # pragma: no mutate start
                log_commands.error(
                    "snapshot_cmd: unknown action %r — expected 'save', 'restore', or 'delete'",
                    clip(action),
                )
                # pragma: no mutate end
                return
            log_commands.info("snapshot_cmd %s '%s': %s", action, name, msg)  # pragma: no mutate
            # Tell the card how it went. Results were only logged, so a
            # refused save (the snapshot limit) or restore (unknown name,
            # blocked mode) looked to the user exactly like a success.
            self._mqtt.publish(
                BrowserTopic.SNAPSHOTS_RESULT,
                json.dumps({"action": action, "name": name, "ok": ok, "message": msg}),
                retain=False,
            )

        self._submit(_do)

    def _handle_run_tests(self, _client: Any, _userdata: Any, _message: Any) -> None:
        """Run the full pytest suite in a background thread.

        The run itself (subprocess orchestration, HTML report
        post-processing, output parsing, MQTT/notification reporting) is
        implemented in nibe_test_runner.run_test_suite — this handler is
        only responsible for MQTT command routing and the duplicate-trigger
        guard.
        """
        log_commands.info("Run Test Suite triggered from HA (debug action)")  # pragma: no mutate

        if self._test_running.is_set():
            # pragma: no mutate start
            log_commands.info("Test suite already running — ignoring duplicate trigger")
            # pragma: no mutate end
            return
        self._test_running.set()

        self._test_executor.submit(
            run_test_suite,
            self._em.mqtt,
            notify_ha,
            dismiss_ha,
            _get_ha_base_url,
            self._test_running,
        )

    def _handle_test_connection(self, _client: Any, _userdata: Any, _message: Any) -> None:
        """Run an independent ping + curl connectivity check against the
        configured Nibe REST API host, for diagnosing "add-on can't reach
        the device" reports without needing SSH/terminal access to the HA
        host. See nibe_connectivity_check.py for why this deliberately
        avoids reusing NibeApiClient/urllib.
        """
        # pragma: no mutate start
        log_commands.info("Test API Connection triggered from HA (debug action)")
        # pragma: no mutate end

        def _do() -> None:
            base_url = self._em._api.base_url
            host = urlparse(base_url).hostname or base_url

            self._em.mqtt.publish(MgmtTopic.TEST_CONNECTION_STATE, "running", retain=True)

            result = run_connectivity_check(
                host,
                base_url,
                self._ca_cert_path,
                self._em._api.auth,
            )

            state = "reachable" if result["ok"] else "unreachable"
            self._em.mqtt.publish(MgmtTopic.TEST_CONNECTION_STATE, state, retain=True)
            self._em.mqtt.publish(
                MgmtTopic.TEST_CONNECTION_ATTRS,
                json.dumps(
                    {
                        "status": state,
                        "summary": result["summary"],
                        "ping": result["ping"],
                        "curl": result["curl"],
                        "timestamp": _fmt_ts(),
                    }
                ),
                retain=True,
            )
            if result["ok"]:
                dismiss_ha(self._em.mqtt, "nibe_connectivity_check")
            else:
                notify_ha(
                    self._em.mqtt,
                    title="Nibe Bridge: Connectivity Check",
                    message=(
                        f"{result['summary']}\n\n"
                        f"Ping: {result['ping']['summary']}\n"
                        f"Curl: {result['curl']['summary']}"
                    ),
                    notification_id="nibe_connectivity_check",
                )

        self._submit(_do)


# ============================================================================
# POLL-LOOP HELPERS
# ============================================================================


def update_alarm_state(
    entity_manager: "EntityManager",
    publisher: MqttDiscoveryPublisher,
) -> None:
    """Fetch /notifications and update the Active Alarms sensor + HA notification."""
    if entity_manager.api_consecutive_failures > 0:
        return

    alarms = entity_manager._api.fetch_notifications()
    if alarms is None:
        # pragma: no mutate start
        log_stats.debug("Alarm poll skipped — fetch_notifications returned None (API error)")
        # pragma: no mutate end
        return

    alarm_count = len(alarms)
    clean_alarms = [
        {
            "alarmId": a.get("alarmId"),
            "header": a.get("header", ""),
            "description": a.get("description", ""),
            "severity": a.get("severity"),
            "time": a.get("time", ""),
            "equipName": a.get("equipName", ""),
        }
        for a in alarms
    ]

    publisher.publish_alarm_state(alarm_count, clean_alarms)
    # Log only when count changes — suppress steady-state zero noise
    if alarm_count != entity_manager._last_alarm_count:
        log_stats.debug("Alarm poll: %d active alarm(s)", alarm_count)  # pragma: no mutate
        entity_manager._last_alarm_count = alarm_count

    mqtt_client = entity_manager.mqtt
    # Which alarms are active, not just how many: a second alarm appearing
    # while one is already shown, or one replacing another, must re-send the
    # notification. HA replaces a notification with the same id, so this
    # updates it in place instead of stacking a new one. It used to be sent
    # once on 0 -> N and never touched again while any alarm stayed active,
    # so a new alarm only ever showed on the sensor.
    alarm_ids = tuple(sorted(f"{a['alarmId']}|{a['header']}" for a in clean_alarms))
    first_poll = entity_manager._alarm_first_poll_pending
    entity_manager._alarm_first_poll_pending = False

    if alarm_count > 0 and (
        not entity_manager._alarm_notification_active
        or alarm_ids != entity_manager._alarm_notified_ids
    ):
        lines = []
        for a in clean_alarms:
            # clean_alarms (above) holds every key, "" for one the alarm lacks.
            parts = [a["header"] or "Unknown alarm"]
            if a["equipName"]:
                parts.append(f"Equipment: {a['equipName']}")
            if a["severity"]:
                parts.append(f"Severity: {a['severity']}")
            desc = a["description"]
            if desc and desc != a["header"]:
                parts.append(desc)
            lines.append(" — ".join(parts))

        device_model = entity_manager.device_info.get("model", "S-series")
        alarm_lines = "\n".join(f"• {line}" for line in lines)
        message = (
            f"{alarm_count} active alarm(s) on the Nibe {device_model}:\n"
            f"{alarm_lines}\n\n"
            f"Use the Reset Alarms button on the {device_model} Management device page "
            f"once the underlying issue is resolved."
        )
        notify_ha(
            mqtt_client,
            title=f"Nibe {device_model}: {alarm_count} Active Alarm(s)",
            message=message,
            notification_id="nibe_active_alarms",
        )
        # The same edge as the notification, for automations: a new alarm, or
        # a different set of them, once each.
        publisher.publish_bridge_alert(
            alert_type="alarm_active",
            severity="warning",
            message=f"{alarm_count} active alarm(s):\n{alarm_lines}",
            context={"alarm_count": alarm_count, "alarms": clean_alarms},
        )
        entity_manager._alarm_notification_active = True
        entity_manager._alarm_notified_ids = alarm_ids

    elif alarm_count == 0 and (entity_manager._alarm_notification_active or first_poll):
        # On the first successful poll after a start, dismiss even with no
        # notification of our own: one left from before the restart is
        # unknown to this process, and the alarms may have cleared while the
        # bridge was down — it used to stay in HA until dismissed by hand.
        dismiss_ha(mqtt_client, "nibe_active_alarms")
        if entity_manager._alarm_notification_active:
            # Only an alarm this process told about can be cleared: a first
            # poll that finds none dismisses a notification left from before
            # a restart, and that is not an event.
            publisher.publish_bridge_alert(
                alert_type="alarm_cleared",
                severity="info",
                message="All alarms on the controller have cleared.",
            )
        entity_manager._alarm_notification_active = False
        entity_manager._alarm_notified_ids = None


_NEW_ISSUE_URL = "https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/new"
_SYSTEM_NOTICE_ID = "nibe_unrecognised_system"


def update_system_detection(
    entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher
) -> SystemDetection:
    """Publish which system the type codes name, and tell the user when a
    code is not in the bridge's table (menus then show unfiltered)."""
    detection = current_system_detection(
        entity_manager.device_info.get("model"), entity_manager.bulk_data
    )
    label = describe(detection) if detection.codes_read else None
    firmware = (
        firmware_label(detection, entity_manager.firmware_versions())
        if detection.codes_read
        else None
    )
    # Only a poll that returned data counts as having had its say: this runs
    # every cycle, also while the controller does not answer.
    checked = detection.codes_read or bool(entity_manager.bulk_data)
    first = checked and not publisher.system_checked
    system_changed = label != publisher.detected_system
    if (
        system_changed or first or firmware != publisher.firmware_label
    ) and entity_manager._mgmt_discovery_args is not None:
        publisher.detected_system = label
        publisher.firmware_label = firmware
        publisher.system_checked = publisher.system_checked or checked
        if system_changed or first:
            # The Management device's Model follows it, so its configs go out again.
            publisher.publish_management_discovery(*entity_manager._mgmt_discovery_args)
        # The data entities' device shows both, so their configs go out again.
        entity_manager.republish_entity_devices()
    publisher.detected_system = label
    publisher.firmware_label = firmware
    publisher.system_checked = publisher.system_checked or checked
    publisher.publish_detected_system(
        describe(detection),
        {
            "controller_type_code": detection.controller_code,
            "heat_pump_type_code": detection.heat_pump_code,
            "heat_pump_size": detection.heat_pump_size,
            "menu_family": detection.family or "not filtered",
            "recognised": detection.recognised,
        },
    )
    _update_system_notice(entity_manager, detection)
    _regenerate_menus_if_family_changed(entity_manager, detection)
    _regenerate_menus_if_accessories_changed(entity_manager)
    return detection


def _regenerate_menus_if_accessories_changed(entity_manager: "EntityManager") -> None:
    """Regenerate the Menus dashboard when an accessory was added or removed
    since it was built (its flag point changed), so its menu follows."""
    built = entity_manager.menu_dashboard_accessories
    structure = entity_manager.menu_dashboard_structure
    regenerate = entity_manager._on_enabled_state_change
    if not isinstance(built, tuple) or not isinstance(structure, list) or regenerate is None:
        return  # no dashboard built yet, or not in menus mode
    now = accessory_menus_not_installed(structure, entity_manager.bulk_data)
    if now == built:
        return
    # Recorded first, so one change regenerates once; the build records it again.
    entity_manager.menu_dashboard_accessories = now
    # pragma: no mutate start
    log_startup.info(
        "Accessory menus changed (now reduced: %s): regenerating", ", ".join(now) or "none"
    )
    # pragma: no mutate end
    regenerate()


def _regenerate_menus_if_family_changed(
    entity_manager: "EntityManager", detection: SystemDetection
) -> None:
    """Regenerate the Menus dashboard when the type codes name another
    family than the one it was built for, as when the first build ran before
    the codes were read."""
    built = entity_manager.menu_dashboard_family
    if not isinstance(built, tuple) or built == (detection.family,):
        return
    regenerate = entity_manager._on_enabled_state_change
    if regenerate is None:  # not in menus mode
        return
    # Recorded first, so one change regenerates once; the build records it again.
    entity_manager.menu_dashboard_family = (detection.family,)
    # pragma: no mutate start
    log_startup.info(
        "Menu family is now %s (dashboard was built for %s): regenerating",
        detection.family or "not filtered",
        built[0] or "not filtered",
    )
    # pragma: no mutate end
    regenerate()


def _update_system_notice(entity_manager: "EntityManager", detection: SystemDetection) -> None:
    """Send the "system not recognised" notification once per set of unknown
    codes, and dismiss it when every code is recognised."""
    if not detection.codes_read:
        return
    previous = entity_manager._system_notice_codes
    if not isinstance(previous, tuple):
        previous = None
    unknown = detection.unknown_codes
    if unknown == previous:
        return
    entity_manager._system_notice_codes = unknown
    mqtt_client = entity_manager.mqtt
    if not unknown:
        # Also on the first read: a notice from before a restart is unknown to
        # this process.
        dismiss_ha(mqtt_client, _SYSTEM_NOTICE_ID)
        return
    codes = ", ".join(
        f"{'controller' if pid == CONTROLLER_TYPE_POINT else 'heat pump'} type {code}"
        for pid, code in unknown
    )
    title = f"System type not recognised ({codes})"
    link = (
        f"{_NEW_ISSUE_URL}?title={quote('System type codes: ' + codes)}"
        f"&body={quote('Type codes read from the controller: ' + codes + '.')}"
    )
    message = (
        f"The bridge does not know this system's type code(s): {codes}.\n\n"
        "Until they are added, the Menus dashboard shows the menus of every system "
        "type instead of only yours; nothing else is affected.\n\n"
        f"To have the code added, [open an issue]({link}) with the numbers above "
        "and, if you know it, the model of your system."
    )
    notify_ha(mqtt_client, title=title, message=message, notification_id=_SYSTEM_NOTICE_ID)


def update_stats_and_health(
    entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher
) -> None:
    """Publish all bridge health/stats sensors in one call."""
    _publish_stats(entity_manager, publisher)
    update_system_detection(entity_manager, publisher)
    publisher.publish_bridge_started(
        entity_manager.bridge_start_time,
        entity_manager.api_consecutive_failures,
    )
    publisher.publish_api_reachability(
        entity_manager.api_consecutive_failures,
        entity_manager.api_failure_threshold,
        entity_manager.api_last_success_time,
        entity_manager.last_fetch_duration,
    )
    # Consolidated health snapshot — single retained topic with everything
    # an automation or external monitor needs to assess bridge health.
    with entity_manager._pending_writes_lock:
        pending = len(entity_manager.pending_writes)
    publisher.publish_bridge_status(
        bridge_start_time=entity_manager.bridge_start_time,
        api_consecutive_failures=entity_manager.api_consecutive_failures,
        api_failure_threshold=entity_manager.api_failure_threshold,
        api_last_success_time=entity_manager.api_last_success_time,
        last_fetch_duration=entity_manager.last_fetch_duration,
        write_total=entity_manager._write_total,
        write_success=entity_manager._write_success,
        write_failed=entity_manager._write_failed,
        last_write_error=entity_manager._last_write_error,
        pending_write_count=pending,
        mqtt_enabled_count=len(entity_manager.mqtt_enabled_points),
        all_points_count=len(entity_manager.all_points_by_id),
        known_dynamic_count=len(entity_manager.dynamic_point_map.all_known_dynamic_point_ids()),
    )


def update_device_modes(entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher) -> None:
    """Poll the device API for aid/smart mode and publish their states."""
    _publish_device_modes(entity_manager, publisher)


# ── Private helpers ────────────────────────────────────────────────────────────


def _publish_stats(entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher) -> None:
    with entity_manager._active_entities_lock:
        active_count = len(entity_manager.active_entities_by_id)

    publisher.publish_stats(
        all_points_count=len(entity_manager.all_points_by_id),
        mqtt_enabled_count=len(entity_manager.mqtt_enabled_points),
        active_count=active_count,
        type_counts=dict(entity_manager._stats_type_counts),
        category_counts=dict(entity_manager._stats_category_counts),
        writable_count=entity_manager._stats_writable_count,
        write_total=entity_manager._write_total,
        write_success=entity_manager._write_success,
        write_failed=entity_manager._write_failed,
    )
    mqtt_count = len(entity_manager.mqtt_enabled_points)
    total_count = len(entity_manager.all_points_by_id)
    stats_key = (mqtt_count, active_count, total_count)
    if getattr(entity_manager, "_last_stats_key", None) != stats_key:
        # pragma: no mutate start
        log_stats.debug(
            "Stats: MQTT=%d, Active=%d, Total=%d",
            mqtt_count,
            active_count,
            total_count,
        )
        # pragma: no mutate end
        entity_manager._last_stats_key = stats_key


def _publish_device_modes(
    entity_manager: "EntityManager", publisher: MqttDiscoveryPublisher
) -> None:
    """Publish aid mode and smart mode states.

    Uses a cache to avoid an extra fetch_device_info() API call on every
    poll cycle.  The cache is marked dirty on startup and after any write
    to either mode, so the next call always fetches fresh values when needed.
    """
    if entity_manager.api_consecutive_failures > 0:
        return

    # dirty+cache are read together, and cache/dirty are written together
    # below — _em_lock (RLock) keeps both sides consistent against the
    # command-handler threads that set device_modes_dirty on a write.
    with entity_manager._em_lock:
        cache_expired = (
            time.time() - entity_manager.device_modes_fetched_at >= _DEVICE_MODES_MAX_AGE_S
        )
        if (
            not entity_manager.device_modes_dirty
            and not cache_expired
            and entity_manager.device_modes_cache
        ):
            cached_aid = entity_manager.device_modes_cache.get("aidMode", "off")
            cached_smart = entity_manager.device_modes_cache.get("smartMode", "normal")
            fresh = False
        else:
            fresh = True
        # Captured before the unlocked fetch below — see device_modes_write_seq's
        # declaration in EntityManager.__init__ for why this matters: a write
        # handler on another thread can set dirty=True (and bump this seq)
        # while fetch_device_info() is in flight, meaning the response we're
        # about to get may predate that write. Blindly clearing dirty=False
        # afterward would clobber the writer's dirty=True with stale data,
        # leaving HA showing the pre-write mode until another write happens
        # to re-dirty the cache.
        write_seq_before = entity_manager.device_modes_write_seq

    if not fresh:
        publisher.publish_device_modes(aid_mode=cached_aid, smart_mode=cached_smart)
        return

    response = entity_manager._api.fetch_device_info()
    if not response:
        # pragma: no mutate start
        log_commands.warning(
            "Could not fetch device mode states — aid/smart mode display may be stale "
            "(see API errors above for the cause)"
        )
        # pragma: no mutate end
        return

    with entity_manager._em_lock:
        aid_mode = response.get("aidMode", "off")
        smart_mode = response.get("smartMode", "normal")
        if entity_manager.device_modes_write_seq == write_seq_before:
            # No concurrent write landed during the fetch — safe to cache
            # and clear dirty.
            entity_manager.device_modes_cache = {
                "aidMode": aid_mode,
                "smartMode": smart_mode,
            }
            entity_manager.device_modes_dirty = False
            entity_manager.device_modes_fetched_at = time.time()
        # else: a write raced this fetch and already set dirty=True for us
        # (with a bumped write_seq) — leave dirty/cache alone so the next
        # poll re-fetches, rather than overwriting the writer's dirty flag
        # with a response that may predate the write.

    publisher.publish_device_modes(aid_mode=aid_mode, smart_mode=smart_mode)
