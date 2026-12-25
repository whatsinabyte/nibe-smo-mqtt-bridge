"""
nibe_api.py
===========
NibeApiClient — all HTTP communication with the Nibe SMO S40 REST API.

Responsibilities
----------------
- Executing GET / PATCH / POST / DELETE requests against the Nibe API.
- Handling authentication, TLS (self-signed cert), retries, and error mapping.
- Fetching the bulk point data, individual points, device info, notifications,
  and device-mode endpoints (aid mode, smart mode).

Nothing in this module knows about MQTT, Home Assistant, or entity types.
All callers receive plain Python dicts / booleans and handle MQTT/HA concerns
themselves.

Public surface
--------------
NibeApiClient(base_url, auth, ssl_context)
    .request(url, method, data)       → dict | None   (raises on auth/404)
    .fetch_bulk_points()              → dict | None
    .fetch_device_info()              → dict | None
    .fetch_notifications()            → list | None
    .reset_notifications()            → bool
    .write_point(point_id, value)     → bool
    .write_device_mode(mode, value)   → bool
"""

import http.client
import json
import logging
import random
import ssl
import threading
import time
import urllib.error
import urllib.request

from nibe_utils import as_object

log_api = logging.getLogger("nibe.api")
log_commands = logging.getLogger("nibe.commands")


def _describe_network_error(e: Exception) -> str:
    """Return a human-readable description of a network/connection failure.

    str(e) is empty for several common exceptions (a bare ``TimeoutError()``
    in particular), which produces useless log lines and notification text
    like "Request to <url> failed:  — giving up" — no indication of what
    actually went wrong. This adds a category-specific hint on top of
    whatever text the exception does carry, and a fallback to the exception's
    class name when str(e) is blank, so there's always something actionable
    to show a user who has no access to (or isn't looking at) the container
    logs — this is meant to end up directly in the "API Unreachable" HA
    notification, not just internal logging.
    """
    detail = str(e).strip()
    hint: str | None
    if isinstance(e, TimeoutError):
        hint = "timed out waiting for a response"
    elif isinstance(e, ConnectionRefusedError):
        hint = "connection actively refused (wrong port, or the API service isn't running)"
    elif isinstance(e, ConnectionResetError):
        hint = "connection reset by the device"
    elif isinstance(e, (http.client.HTTPException, ValueError)):
        hint = "the controller's response was cut off or was not valid JSON"
    elif isinstance(e, urllib.error.URLError) and isinstance(e.reason, OSError):
        # DNS failures and low-level socket errors surface as URLError
        # wrapping the real OSError/gaierror in .reason. str(e) is never
        # empty for a URLError — "<urlopen error >" with a blank reason — so
        # the reason's own text is the detail.
        detail = str(e.reason).strip()
        hint = "could not resolve host or reach network" if not detail else None
    else:
        hint = None
    if detail and hint:
        return f"{detail} ({hint})"
    if detail:
        return detail
    if hint:
        return hint
    return type(e).__name__


# ── Retry / backoff constants ──────────────────────────────────────────────────
# The API client retries once on transient errors.  The delay uses full jitter
# (random in [0, base]) to avoid thundering-herd if multiple components retry
# simultaneously after a network event.
_RETRY_BASE_S = 2.0  # base delay in seconds
_RETRY_MAX_S = 10.0  # cap (relevant if base is increased in future)


def _retry_delay() -> float:
    """Return a jittered backoff delay in seconds.

    Uses full jitter: ``random.uniform(0, min(base, cap))``.  This prevents
    correlated retries when multiple callers hit the same transient failure.
    """
    return random.uniform(0, min(_RETRY_BASE_S, _RETRY_MAX_S))  # retry jitter, not cryptographic  # nosec B311


class NibeApiClient:
    """HTTP client for the Nibe SMO S40 local REST API.

    Parameters
    ----------
    base_url : str
        Root of the device API, e.g. ``https://192.168.2.201:8443/api/v1/devices/0``.
    auth : str
        HTTP Authorization header value, e.g. ``"Basic <token>"``.
    ssl_context : ssl.SSLContext
        Pre-built context with hostname verification disabled (self-signed cert).
    language : str | None
        Optional BCP-47 language tag (e.g. ``"nl"``, ``"de"``) sent as the
        ``Accept-Language`` header on every request. The Nibe REST API
        translates ``title``/``description`` text in its responses when this
        is set; leaving it unset (the default) gets English, matching prior
        behaviour. ``variableId`` and all numeric metadata are unaffected by
        language — only human-readable text changes.
    """

    # Class-level default so instances built via NibeApiClient.__new__()
    # bypassing __init__ (a pattern used by several tests that only set the
    # specific attributes each test cares about) still see a valid
    # self.language via normal attribute-lookup fallthrough, instead of
    # raising AttributeError.
    language: str | None = None

    # Same reasoning: a class-level default lock so __new__()-constructed
    # test instances that never set self._lock still serialize correctly
    # rather than raising AttributeError. A real instance's own __init__
    # gives it its own lock (see below) — this default is only a fallback.
    _lock: threading.Lock = threading.Lock()

    # Set on shutdown to stop starting new requests and to abandon a pending
    # retry. Deliberately None rather than a class-level Event(): an Event
    # here would be shared by every __new__()-built test double, so one test
    # setting it would leak "already shutting down" into later ones. None
    # simply reads as "not shutting down", preserving current behaviour for
    # doubles that never ran __init__.
    _shutting_down: threading.Event | None = None

    def __init__(
        self,
        base_url: str,
        auth: str,
        ssl_context: ssl.SSLContext,
        language: str | None = None,
    ) -> None:
        self.base_url = base_url
        self.auth = auth
        self.ssl_context = ssl_context
        self.language = language
        # One lock per real instance — see request()'s docstring for why
        # this exists. The class-level default above is only a fallback for
        # test doubles built via __new__() that bypass this constructor.
        self._lock = threading.Lock()
        self._shutting_down = threading.Event()
        # Human-readable reason for the most recent request() failure, or
        # None after a successful request. Read by EntityManager to include
        # an actual diagnostic reason in the "API Unreachable" HA
        # notification — without this, that notification only ever said
        # "has not responded", giving a user no way to tell a network
        # problem from a firewall block from an overloaded device without
        # digging through container logs.
        self.last_error: str | None = None

    def begin_shutdown(self) -> None:
        """Stop starting new requests and abandon any pending retry.

        See ``request()`` for why: one logical request can take ~62s against
        an unresponsive controller, which outlasts the whole shutdown drain
        budget and blocks interpreter exit with it.

        Idempotent. Requests already in flight are left to finish or time
        out on their own — interrupting those would mean tearing down the
        socket underneath urllib.
        """
        if self._shutting_down is not None:
            self._shutting_down.set()

    def _shutdown_refuses(self, what: str) -> bool:
        """True (and logs why) when shutdown has begun, so a write path can
        decline to open a fresh 30s socket — same rule request() applies."""
        if self._shutting_down is not None and self._shutting_down.is_set():
            log_commands.debug("%s skipped — shutting down", what)  # pragma: no mutate
            return True
        return False

    def _urlopen_serialized(self, req: urllib.request.Request) -> bytes:
        """Send one request under self._lock and return the response body.

        For the write paths (write_point, reset_notifications,
        write_device_mode), which don't retry and need the raw HTTPError to
        report the controller's own error body, so they can't go through
        request(). They must still hold the same lock, or the serialization
        request() exists to provide (at most one request in flight against
        the controller — see its docstring) silently doesn't cover writes:
        they used to call urlopen directly, so a write from the write
        executor or a management action could overlap the poll thread's
        bulk fetch, the exact overlapping load the lock was added to stop.
        """
        with self._lock:
            response = urllib.request.urlopen(  # self.base_url is admin-configured, not runtime-controllable input  # nosec B310
                req, context=self.ssl_context, timeout=30
            )
            body: bytes = response.read()
            return body

    # ------------------------------------------------------------------ #
    # Low-level request                                                    #
    # ------------------------------------------------------------------ #

    def request(
        self,
        url: str,
        method: str = "GET",
        data: str | None = None,
    ) -> dict | None:
        """Send an HTTP request and return the parsed JSON body, or None.

        Returns None on recoverable errors (non-auth HTTP errors, network issues)
        so callers treat a failed fetch as a temporary outage rather than a crash.
        Raises urllib.error.HTTPError for auth (401/403) and 404 errors because
        those signal configuration problems or genuinely missing resources that
        callers must handle specifically.

        A single automatic retry is attempted after a jittered delay for
        transient network errors.  Auth errors and 404s are never retried.

        Serialized via self._lock: the poll thread, the write executor, and
        the management executor all share this one client and can call this
        method concurrently with no coordination otherwise. The controller
        is a single embedded device that has been observed (via community
        reports — see GitHub discussion #2) to stop responding under
        overlapping request load; holding one lock for the full duration of
        a logical request (including any retry backoff) — not just the
        socket I/O — guarantees at most one request is in flight against the
        device at a time, the same effect a serializing reverse proxy in
        front of the controller was independently found to provide.

        That serialization is also why shutdown is handled here. Two 30s
        socket timeouts plus the backoff between them make one logical
        request take ~62s against an unresponsive controller, and a caller
        waiting on the lock behind it waits that long again before its own
        request even starts. Both far exceed the shutdown drain budget in
        ``generate_nibe_mqtt._shutdown``, which is shared across every
        executor, and the executor threads are non-daemon, so the delay also
        blocks interpreter exit. After ``begin_shutdown()`` no new attempt is
        started and a pending retry is abandoned, bounding the wait to
        whichever single request was already in flight.
        """
        # pragma: no mutate start
        headers = {
            "Authorization": self.auth,
            "Accept": "application/json",
        }
        # pragma: no mutate end
        if self.language:
            headers["Accept-Language"] = self.language  # pragma: no mutate
        if data:
            headers["Content-Type"] = "application/json"  # pragma: no mutate

        body = data.encode() if isinstance(data, str) else data
        req = urllib.request.Request(url, data=body, headers=headers, method=method)

        with self._lock:
            for attempt in range(2):  # attempt 0 = first try, attempt 1 = single retry
                last_attempt = attempt == 1
                if self._shutting_down is not None and self._shutting_down.is_set():
                    # Don't open a fresh 30s socket during shutdown. Callers
                    # already treat None as a temporary outage, and the value
                    # is worthless now anyway. Checked per attempt so a retry
                    # is abandoned too — see the shutdown note in request()'s
                    # docstring for why that matters to the drain budget.
                    self.last_error = "shutting down"
                    return None
                try:
                    response = urllib.request.urlopen(  # self.base_url is admin-configured, not runtime-controllable input  # nosec B310
                        req, context=self.ssl_context, timeout=30
                    )
                    self.last_error = None
                    result = json.loads(response.read().decode())
                    if not isinstance(result, dict):
                        # Every endpoint answers with an object. Anything else
                        # (a list, null) is a bad reply, retried like one.
                        raise ValueError("the reply is not a JSON object")  # noqa: TRY004
                    return result

                except urllib.error.HTTPError as e:
                    if e.code in (401, 403):
                        self.last_error = (
                            f"HTTP {e.code} — authentication rejected, check credentials"
                        )
                        # pragma: no mutate start
                        log_api.error(
                            "API authentication failed (HTTP %d) for %s — check credentials",
                            e.code,
                            url,
                        )
                        # pragma: no mutate end
                        raise
                    if e.code == 404:
                        self.last_error = f"HTTP 404 — {url} not found"
                        raise
                    self.last_error = f"HTTP {e.code} from {url}"
                    # Only 5xx is plausibly transient (an overloaded/rebooting
                    # controller) and worth a retry, per this method's own
                    # docstring ("A single automatic retry ... for transient
                    # network errors"). A 4xx other than 401/403/404 (e.g. a
                    # malformed request) will fail identically on retry — retrying
                    # it just wastes the jittered delay and doubles load on the
                    # device for a response that can never change.
                    retryable = e.code >= 500
                    # pragma: no mutate start
                    log_api.warning(
                        "HTTP %d from %s — %s",
                        e.code,
                        url,
                        "giving up" if (last_attempt or not retryable) else "retrying with backoff",
                    )
                    # pragma: no mutate end
                    if last_attempt or not retryable:
                        return None

                except (
                    urllib.error.URLError,
                    ConnectionError,
                    TimeoutError,
                    OSError,
                    # A reply cut off mid-body (IncompleteRead) or not JSON at all
                    # (a busy controller's error page): transient like a reset
                    # connection, not a bug in the bridge.
                    http.client.HTTPException,
                    ValueError,
                ) as e:
                    self.last_error = _describe_network_error(e)
                    # pragma: no mutate start
                    log_api.warning(
                        "Request to %s failed: %s — %s",
                        url,
                        self.last_error,
                        "giving up" if last_attempt else "retrying with backoff",
                    )
                    # pragma: no mutate end
                    if last_attempt:
                        return None

                except Exception as e:
                    self.last_error = _describe_network_error(e)
                    # pragma: no mutate start
                    log_api.exception(
                        "Unexpected error in request to %s — this is likely a bug",
                        url,
                    )
                    # pragma: no mutate end
                    return None

                # Transient failure on first attempt — sleep before retry.
                # Left uninterruptible: it is at most _RETRY_BASE_S, and the
                # shutdown check at the top of the next iteration abandons
                # the retry itself, so the delay a shutdown can inherit here
                # is negligible next to the 30s attempt it prevents.
                delay = _retry_delay()
                log_api.debug("Retry delay: %.2fs", delay)  # pragma: no mutate
                time.sleep(delay)

            return None  # pragma: no cover — unreachable; satisfies type checkers

    # ------------------------------------------------------------------ #
    # High-level fetch methods                                             #
    # ------------------------------------------------------------------ #

    def fetch_device_info(self) -> dict | None:
        """GET the root device endpoint for product / serial / firmware info."""
        return self.request(self.base_url)

    def fetch_bulk_points(self) -> dict | None:
        """GET /points — return the full dict of all data points, or None."""
        return self.request(f"{self.base_url}/points")

    def fetch_point(self, point_id: int) -> dict | None:
        """GET /points/{point_id} — return a single point dict, or None.

        Returns None on network errors and on HTTP 404.  The Nibe API returns
        404 when a dynamic point's controlling condition is currently inactive
        (firmware deviation #3 — undocumented; spec only documents 200/401/403).
        Callers treat None uniformly as "point unavailable" regardless of cause.
        """
        try:
            result = self.request(f"{self.base_url}/points/{point_id}")
            # pragma: no mutate start
            log_api.debug(
                "fetch_point(%d) → %s",
                point_id,
                repr(result)[:120] if result is not None else "None",
            )
            # pragma: no mutate end
            return result
        except urllib.error.HTTPError as e:
            log_api.debug("fetch_point(%d) → HTTP %d", point_id, e.code)  # pragma: no mutate
            if e.code == 404:
                # pragma: no mutate start
                log_api.debug(
                    "fetch_point(%d): point absent (dynamic point inactive "
                    "or does not exist at this firmware version)",
                    point_id,
                )
                # pragma: no mutate end
                return None
            raise

    def fetch_notifications(self) -> list[dict] | None:
        """GET /notifications — return the alarm list, or None on error.

        None includes the refusals request() raises for (401, 403, 404): the
        sole caller (update_alarm_state) only guards a None response, and an
        exception would reach the main loop's catch-all and come back on
        every pass, with a traceback each time, while /points works fine.
        """
        try:
            response = self.request(f"{self.base_url}/notifications")
        except urllib.error.HTTPError:
            # request() has set last_error, and logged an authentication failure.
            return None
        if not isinstance(response, dict):
            return None
        # An absent key, an explicit "alarms": null and any other wrong shape
        # all read as no alarms; the sole caller (update_alarm_state) only
        # guards a None response.
        alarms = response.get("alarms")
        # An element that is not an object is no alarm: one odd entry must not
        # fail the whole alarm poll (update_alarm_state reads each one's fields).
        return [a for a in alarms if isinstance(a, dict)] if isinstance(alarms, list) else []

    # ------------------------------------------------------------------ #
    # Write methods                                                        #
    # ------------------------------------------------------------------ #

    def write_point(self, point_id: int, value: int, entity_info: dict) -> bool:
        """PATCH /points to write a value to a register.

        Parameters
        ----------
        point_id :
            Nibe variableId of the register to write.
        value :
            Raw integer value (pre-divisor) to write.
        entity_info :
            The entity_info dict from EntityManager.  Used for writability,
            range checks, and degenerate-range detection.

        Returns True on success, False on any failure.
        """
        # `or {}` covers an absent key and an explicit None alike.
        metadata = entity_info.get("metadata") or {}

        if not entity_info.get("is_writable"):
            log_commands.warning("Point %d is not writable", point_id)  # pragma: no mutate
            return False

        # The request below carries a number. A text value would go out as an
        # "integerValue" holding text: no text write is supported (see
        # nibe_entity_detection), so it is refused instead of sent.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            # pragma: no mutate start
            log_commands.warning(
                "Point %d: writing %s values is not supported — not sent",
                point_id,
                type(value).__name__,
            )
            # pragma: no mutate end
            return False

        min_val = metadata.get("minValue")
        max_val = metadata.get("maxValue")
        is_degenerate = entity_info.get("is_degenerate_range")
        # min == max is this firmware's "no bounds declared" convention for
        # every entity type, not just numbers — is_degenerate_range is only
        # ever set by build_number_config, so a switch or button reporting
        # min=max=0 (e.g. 3754 "Activate forced control", 8982 "Away mode
        # status") used to have every write of 1 rejected
        # here as "above maximum 0", before it ever reached the controller —
        # those switches could be turned off but never on.
        if min_val is not None and min_val == max_val:
            is_degenerate = True

        if not is_degenerate:
            if min_val is not None and value < min_val:
                # pragma: no mutate start
                log_commands.warning(
                    "Value %s below minimum %s for point %d", value, min_val, point_id
                )
                # pragma: no mutate end
                return False
            if max_val is not None and value > max_val:
                # pragma: no mutate start
                log_commands.warning(
                    "Value %s above maximum %s for point %d", value, max_val, point_id
                )
                # pragma: no mutate end
                return False

        if self._shutdown_refuses(f"Write to point {point_id}"):
            return False

        payload = json.dumps(
            [
                {
                    "type": "datavalue",  # pragma: no mutate
                    "variableId": point_id,  # pragma: no mutate
                    "integerValue": value,  # pragma: no mutate
                    "stringValue": None,  # pragma: no mutate
                }
            ]
        )

        url = f"{self.base_url}/points"
        try:
            # Header key casing is irrelevant — urllib.request.Request
            # normalises header names internally.
            # pragma: no mutate start
            req = urllib.request.Request(
                url,
                data=payload.encode(),
                headers={
                    "Authorization": self.auth,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                method="PATCH",
            )
            # pragma: no mutate end
            data_json = as_object(json.loads(self._urlopen_serialized(req).decode()))
            point_resp = data_json.get(str(point_id))

            # Accept both the documented string response and the actual full-object
            # response returned by SMO S40 firmware.
            if point_resp == "modified":
                return True
            if isinstance(point_resp, dict):
                dv = as_object(point_resp.get("value"))
                if dv.get("isOk"):
                    # pragma: no mutate start
                    log_commands.debug(
                        "Write confirmed for point %d (firmware full-object response)", point_id
                    )
                    # pragma: no mutate end
                    return True
                # pragma: no mutate start
                log_commands.error(
                    "Write for point %d: firmware returned object but isOk=False "
                    "(value may not have been committed)",
                    point_id,
                )
                # pragma: no mutate end
                return False

            if point_resp == "error: no such param":
                # pragma: no mutate start
                log_commands.error(
                    "Write rejected for point %d: register does not exist in this firmware version",
                    point_id,
                )
                # pragma: no mutate end
            elif point_resp == "error: read only value":
                # pragma: no mutate start
                log_commands.error(
                    "Write rejected for point %d: register is read-only "
                    "(check entity configuration)",
                    point_id,
                )
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_commands.error(
                    "Write for point %d: unexpected API response: %r "
                    "(expected 'modified' or point object)",
                    point_id,
                    point_resp,
                )
                # pragma: no mutate end
            return False

        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")  # pragma: no mutate
            except (OSError, http.client.HTTPException, ValueError) as body_err:
                # OSError/HTTPException: the underlying socket read can fail
                # (connection reset, timeout, truncated response). ValueError:
                # raised if the response is already closed. decode() itself
                # cannot raise here since errors='replace' never raises.
                # pragma: no mutate start
                log_commands.debug(
                    "HTTP %d error response unavailable for point %d write: %s",
                    e.code,
                    point_id,
                    body_err,
                )
                # pragma: no mutate end
            if e.code == 400:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.error("Write rejected for point %d (HTTP 400): %s", point_id, body)
                # pragma: no mutate end
            elif e.code == 401:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.error("Write rejected for point %d: auth invalid (HTTP 401)", point_id)
                # pragma: no mutate end
            elif e.code == 403:  # pragma: no mutate
                # The API spec only documents "wrong deviceId" for this status,
                # but the firmware has no separate error code for a read-only
                # REST API credential (Menu 7.5.15) attempting a write -- that
                # returns this same 403. Logging the real body rather than
                # assuming the documented meaning avoids misdiagnosing one as
                # the other.
                # pragma: no mutate start
                log_commands.error("Write rejected for point %d (HTTP 403): %s", point_id, body)
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_commands.error("Write HTTP %d for point %d: %s", e.code, point_id, body)
                # pragma: no mutate end
            return False
        except (
            urllib.error.URLError,
            ConnectionError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
            ValueError,
        ) as e:
            # pragma: no mutate start
            log_commands.error("Network error writing point %d: %s", point_id, e)
            # pragma: no mutate end
            return False
        except Exception:
            # pragma: no mutate start
            log_commands.exception("Unexpected error writing point %d", point_id)
            # pragma: no mutate end
            return False

    def reset_notifications(self) -> bool:
        """DELETE /notifications — clear all active alarms.

        Returns True on HTTP 204, False on any error.
        """
        if self._shutdown_refuses("Notifications reset"):
            return False
        # pragma: no mutate start
        headers = {
            "Authorization": self.auth,
            "Accept": "application/json",
        }
        # pragma: no mutate end
        try:
            req = urllib.request.Request(
                f"{self.base_url}/notifications", headers=headers, method="DELETE"
            )
            self._urlopen_serialized(req)
            log_commands.info("Notifications reset: all alarms cleared")  # pragma: no mutate
            return True
        except urllib.error.HTTPError as e:
            if e.code == 405:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.warning("Notifications reset not supported (HTTP 405)")
                # pragma: no mutate end
            elif e.code == 401:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.error("Notifications reset: auth invalid (HTTP 401)")
                # pragma: no mutate end
            elif e.code == 403:  # pragma: no mutate
                body = ""
                try:
                    body = e.read().decode("utf-8", errors="replace")  # pragma: no mutate
                except (OSError, http.client.HTTPException, ValueError) as body_err:
                    # pragma: no mutate start
                    log_commands.debug(
                        "HTTP 403 error response unavailable for notifications reset: %s",
                        body_err,
                    )
                    # pragma: no mutate end
                # See write_point()'s own 403 handler for why the real body is
                # logged rather than assuming the documented "wrong deviceId"
                # meaning -- a read-only REST API credential hits this same
                # status with no distinct error code of its own.
                # pragma: no mutate start
                log_commands.error("Notifications reset rejected (HTTP 403): %s", body)
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_commands.error("Notifications reset failed: HTTP %d", e.code)
                # pragma: no mutate end
            return False
        except (
            urllib.error.URLError,
            ConnectionError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
            ValueError,
        ) as e:
            log_commands.error("Network error resetting notifications: %s", e)  # pragma: no mutate
            return False
        except Exception:
            log_commands.exception("Unexpected error resetting notifications")  # pragma: no mutate
            return False

    def write_device_mode(self, mode_type: str, value: str) -> bool:
        """POST /{mode_type} — write aid mode or smart mode.

        Parameters
        ----------
        mode_type : str
            One of "aidmode" or "smartmode".
        value : str
            The string value to write (e.g. "on"/"off" for aidmode,
            "normal"/"away" for smartmode).
        """
        if self._shutdown_refuses(f"Device mode {mode_type} write"):
            return False
        url = f"{self.base_url}/{mode_type}"
        payload = json.dumps({mode_type: value})
        try:
            # Header key casing is irrelevant — urllib.request.Request
            # normalises header names internally.
            # pragma: no mutate start
            req = urllib.request.Request(
                url,
                data=payload.encode(),
                headers={
                    "Authorization": self.auth,
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            # pragma: no mutate end
            self._urlopen_serialized(req)
            log_commands.info("Device mode %s set to %s", mode_type, value)  # pragma: no mutate
            return True
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")  # pragma: no mutate
            except (OSError, http.client.HTTPException, ValueError) as body_err:
                # OSError/HTTPException: the underlying socket read can fail
                # (connection reset, timeout, truncated response). ValueError:
                # raised if the response is already closed. decode() itself
                # cannot raise here since errors='replace' never raises.
                # pragma: no mutate start
                log_commands.debug(
                    "HTTP %d error response unavailable for device mode %s write: %s",
                    e.code,
                    mode_type,
                    body_err,
                )
                # pragma: no mutate end
            if e.code == 400:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.error("Device mode %s rejected (HTTP 400): %s", mode_type, body)
                # pragma: no mutate end
            elif e.code == 401:  # pragma: no mutate
                # pragma: no mutate start
                log_commands.error("Device mode %s: auth invalid (HTTP 401)", mode_type)
                # pragma: no mutate end
            elif e.code == 403:  # pragma: no mutate
                # See write_point()'s own 403 handler for why the real body is
                # logged rather than assuming the documented "wrong deviceId"
                # meaning -- a read-only REST API credential hits this same
                # status with no distinct error code of its own.
                # pragma: no mutate start
                log_commands.error("Device mode %s rejected (HTTP 403): %s", mode_type, body)
                # pragma: no mutate end
            else:
                # pragma: no mutate start
                log_commands.error("Device mode %s failed: HTTP %d — %s", mode_type, e.code, body)
                # pragma: no mutate end
            return False
        except (
            urllib.error.URLError,
            ConnectionError,
            TimeoutError,
            OSError,
            http.client.HTTPException,
            ValueError,
        ) as e:
            # pragma: no mutate start
            log_commands.error("Network error setting device mode %s: %s", mode_type, e)
            # pragma: no mutate end
            return False
        except Exception:
            # pragma: no mutate start
            log_commands.exception("Unexpected error setting device mode %s", mode_type)
            # pragma: no mutate end
            return False
