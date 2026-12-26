"""
mock_nibe_api.py
=================
Minimal HTTPS mock of the Nibe SMO S40 local REST API, for the dev/e2e
harness only. Not part of the production bridge or the pytest suite.

Serves the exact endpoint shapes NibeApiClient (app/nibe_api.py) expects,
replaying real firmware data from reference-dumps/all_points_<lang>.json:

  GET  /api/v1/devices/0                → device root / product info
  GET  /api/v1/devices/0/points         → bulk points dict {id: point}
  GET  /api/v1/devices/0/points/{id}    → single point, 404 if absent
  PATCH /api/v1/devices/0/points        → accepts writes, updates in-memory state
  GET  /api/v1/devices/0/notifications  → {"alarms": [...]} (empty unless set below)
  DELETE /api/v1/devices/0/notifications → 204, and clears them
  POST /mock-control/alarms             → test-only: set the active alarm list
  GET  /mock-control/last-request       → test-only: Authorization and
                                          Accept-Language of the last bulk fetch

  POST /mock-control/points/{id}        → test-only control channel (see below)
  POST /mock-control/hidden/{id}        → test-only: withhold/restore a point
  POST /mock-control/shows              → test-only: which points a value shows
  POST /mock-control/list               → test-only: let the point list lag
  POST /mock-control/list-refresh       → test-only: let a lagging list catch up
  POST /mock-control/list-snapshot      → test-only: what the list catches up to
  POST /mock-control/fail               → test-only: fail the next bulk fetches

Any HTTP Basic Authorization header is accepted (this is a dev harness, not
an auth test). Runs over HTTPS with a generated self-signed certificate,
since NibeApiClient always connects over TLS.

The /mock-control/points/{id} endpoint is not part of the real Nibe API
surface — it exists purely so the e2e harness's own tests can simulate a
firmware value change across polls (e.g. to exercise dynamic binary_sensor
reclassification: a point starts out reporting a boolean 0/1 value, and a
later poll needs to see it report something else). It unconditionally
overwrites a point's value.integerValue/stringValue, bypassing the
read-only check this mock's PATCH .../points applies — this simulates the
device itself changing the value, not an HA-side write.
Body: {"integerValue": <int>} and/or {"stringValue": <str>}, and/or
{"metadata": {...}}, merged into the point's metadata to simulate a firmware
update changing a register's description (its range or unit, say).

The /mock-control/hidden/{id} endpoint (body {"hidden": true|false}) makes a
point behave exactly as if the firmware stopped serving it: absent from the
bulk dict, 404 on the single-point read, and rejected by PATCH as "no such
param". The point definition is kept, so unhiding restores it unchanged. This
reproduces what a real controller does while it restarts — during a 4.13.12
firmware update one served 1145 of its 1169 points for about a minute, across
four polls, before the rest returned.

/mock-control/shows models a switch or select showing settings: body
{"controller": "10613", "value": 1, "points": ["3260", "4694", "10614"]}
means those points are served only while 10613 has the value 1, and the
mock applies it after every value change (a PATCH or the points channel).
The points must exist (inject them first). {"reset": true} drops every rule
and ends a lagging list. Independent of /hidden: a point is withheld if
either withholds it.

/mock-control/list with {"lagging": true} reproduces the REST API's point
list lagging behind its values (docs/known-firmware-quirks.md): values still
change at once, but what the rules show or hide only reaches the bulk
response at the next POST /mock-control/list-refresh. A spec decides that
way exactly whether the list catches up before or after its next action.
The real list can also catch up to a state that is already gone (a switch
turned on and straight off shows its "on" settings after the off): POST
/mock-control/list-snapshot records what the rules show now, and a refresh
with {"from_snapshot": true} publishes that instead of the current state.

/mock-control/fail with {"count": N} answers the next N bulk fetches with
HTTP 500, as an unreachable or restarting controller would, without
restarting the mock (which would lose injected points and rules). A "kind"
chooses another way to fail: "garbage" (200 with a body that is not JSON, as a
proxy's error page), "truncated" (200 with a body cut off half way, as a
dropped connection) or "slow" (the right answer after "delay" seconds).
"""

from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DUMP_PATH = os.environ.get("MOCK_NIBE_DUMP", "/data/all_points_en.json")
DEVICE_ID = "0"
BASE_PATH = f"/api/v1/devices/{DEVICE_ID}"

with open(DUMP_PATH, encoding="utf-8") as f:
    POINTS: dict[str, dict] = json.load(f)

# Point IDs currently withheld from every read/write path; see the module
# docstring. Normally empty, so the bulk response is served as-is.
HIDDEN: set[str] = set()
# Show rules, {controller: {value: point ids}} (/mock-control/shows), the
# points they withhold as last applied, and whether the list lags (applied
# only at /mock-control/list-refresh). See the module docstring.
SHOWS: dict[str, dict[int, set[str]]] = {}
RULE_HIDDEN: set[str] = set()
LIST_LAGS = False
# What /mock-control/list-snapshot recorded, for a refresh "from_snapshot".
SNAPSHOT: set[str] | None = None
# Bulk fetches still to fail (/mock-control/fail).
FAILS_LEFT = 0
# How those fail: "error" (HTTP 500), "garbage", "truncated" or "slow".
FAIL_KIND = "error"
FAIL_DELAY = 0.0


def _withheld_now() -> set[str]:
    """Every point a rule lists for a value its controller doesn't have."""
    withheld: set[str] = set()
    for controller, by_value in SHOWS.items():
        current = ((POINTS.get(controller) or {}).get("value") or {}).get("integerValue")
        shown = by_value.get(current, set())
        for points in by_value.values():
            withheld |= points - shown
    return withheld


def _apply_shows(refresh: bool = False, withheld: set[str] | None = None) -> None:
    """Apply the rules — at once, or with a lagging list only on a refresh."""
    if LIST_LAGS and not refresh:
        return
    RULE_HIDDEN.clear()
    RULE_HIDDEN.update(_withheld_now() if withheld is None else withheld)


def _hidden(point_id: str) -> bool:
    return point_id in HIDDEN or point_id in RULE_HIDDEN


# Active alarms served by GET /notifications; set via /mock-control/alarms,
# cleared by DELETE /notifications (the bridge's Reset Alarms).
ALARMS: list = []

# Authorization and Accept-Language of the last bulk GET .../points, served by
# GET /mock-control/last-request: this mock accepts any credentials and any
# language, so without it a spec can't see what the bridge actually sent.
LAST_REQUEST: dict = {}

DEVICE_ROOT = {
    "product": {
        # The model the bridge sees (and classifies air/water or water/water
        # by): an SMO S40 unless a spec serves another model's dump.
        "name": os.environ.get("MOCK_PRODUCT_NAME", "SMO S40"),
        "manufacturer": "NIBE",
        "firmwareId": "8310",
        "serialNumber": "0000000000000000",
    },
    "connectionState": "ONLINE",
}


def _ensure_cert(cert_path: str, key_path: str) -> None:
    if os.path.exists(cert_path) and os.path.exists(key_path):
        return
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            key_path,
            "-out",
            cert_path,
            "-days",
            "3650",
            "-nodes",
            "-subj",
            "/CN=mock-nibe-api",
        ],
        check=True,
    )


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: D401 — keep container logs quiet
        sys.stderr.write("mock-nibe-api: " + (fmt % args) + "\n")

    def _send_json(self, status: int, payload) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _send_raw(self, status: int, body: bytes, claimed: int | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body) if claimed is None else claimed))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self) -> None:  # noqa: N802 — stdlib method name
        path = self.path.split("?", 1)[0]
        if path == BASE_PATH or path == BASE_PATH + "/":
            self._send_json(200, DEVICE_ROOT)
        elif path == "/mock-control/last-request":
            self._send_json(200, LAST_REQUEST)
        elif path == f"{BASE_PATH}/points":
            global FAILS_LEFT, FAIL_KIND, FAIL_DELAY
            if FAILS_LEFT > 0:
                FAILS_LEFT -= 1
                if FAIL_KIND == "garbage":
                    self._send_raw(200, b"<html><body>502 Bad Gateway</body></html>")
                    return
                if FAIL_KIND == "truncated":
                    good = json.dumps([{"parameterId": 1}] * 50).encode("utf-8")
                    self._send_raw(200, good[: len(good) // 2], claimed=len(good))
                    self.close_connection = True
                    return
                if FAIL_KIND == "slow":
                    time.sleep(FAIL_DELAY)  # then answers as usual
                else:
                    self._send_json(500, {"error": "mock failure"})
                    return
            LAST_REQUEST.clear()
            LAST_REQUEST.update(
                {
                    "authorization": self.headers.get("Authorization"),
                    "accept_language": self.headers.get("Accept-Language"),
                }
            )
            if HIDDEN or RULE_HIDDEN:
                self._send_json(200, {k: v for k, v in POINTS.items() if not _hidden(k)})
            else:
                self._send_json(200, POINTS)
        elif path.startswith(f"{BASE_PATH}/points/"):
            point_id = path.rsplit("/", 1)[-1]
            point = None if _hidden(point_id) else POINTS.get(point_id)
            if point is None:
                self._send_json(404, {"error": "not found"})
            else:
                self._send_json(200, point)
        elif path == f"{BASE_PATH}/notifications":
            self._send_json(200, {"alarms": ALARMS})
        else:
            self._send_json(404, {"error": "not found"})

    def do_PATCH(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path != f"{BASE_PATH}/points":
            self._send_json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"[]"
        try:
            writes = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "bad json"})
            return

        result = {}
        for item in writes:
            point_id = str(item.get("variableId"))
            point = None if _hidden(point_id) else POINTS.get(point_id)
            if point is None:
                result[point_id] = "error: no such param"
                continue
            # Answers "read only value" for points flagged isWritable false.
            # How the real firmware answers a write to the 17 holding
            # registers flagged that way is unconfirmed (see
            # docs/known-firmware-quirks.md); the bridge no longer relies on
            # the flag and leaves the verdict to the controller.
            if not point.get("metadata", {}).get("isWritable", False):
                result[point_id] = "error: read only value"
                continue
            point["value"]["integerValue"] = item.get("integerValue")
            point["value"]["stringValue"] = item.get("stringValue")
            point["value"]["isOk"] = True
            result[point_id] = "modified"
        _apply_shows()
        self._send_json(200, result)

    def do_DELETE(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == f"{BASE_PATH}/notifications":
            ALARMS.clear()
            self.send_response(204)
            self.end_headers()
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        # Test-only control channel — see module docstring. Not part of the
        # real Nibe API; used by dev/e2e/tests/*.spec.ts to simulate a
        # firmware value change across polls without restarting the mock,
        # and (see the "new point" branch below) to simulate a point that
        # only becomes available once some other point's value changes —
        # e.g. SG Ready's 3260/4694/10614, gated behind writing to 10613,
        # which reference-dumps/all_points_en.json has no data for at all
        # since it was captured with SG Ready never enabled.
        path = self.path.split("?", 1)[0]
        if path == "/mock-control/alarms":
            # Body {"alarms": [...]}: replaces the active alarm list GET
            # /notifications serves, in the controller's own alarm shape
            # (alarmId, header, description, severity, time, equipName).
            length = int(self.headers.get("Content-Length", 0))
            try:
                body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "bad json"})
                return
            ALARMS[:] = list(body.get("alarms", []))
            self._send_json(200, {"status": "ok", "alarms": ALARMS})
            return
        if path in (
            "/mock-control/shows",
            "/mock-control/list",
            "/mock-control/list-refresh",
            "/mock-control/list-snapshot",
            "/mock-control/fail",
        ):
            self._list_control(path)
            return
        hidden_prefix = "/mock-control/hidden/"
        prefix = "/mock-control/points/"
        if not path.startswith((prefix, hidden_prefix)):
            self._send_json(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            body = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "bad json"})
            return

        if path.startswith(hidden_prefix):
            point_id = path[len(hidden_prefix) :]
            if point_id not in POINTS:
                self._send_json(404, {"error": "not found"})
                return
            if body.get("hidden", True):
                HIDDEN.add(point_id)
            else:
                HIDDEN.discard(point_id)
            self._send_json(200, {"status": "ok", "hidden": sorted(HIDDEN)})
            return

        point_id = path[len(prefix) :]
        point = POINTS.get(point_id)
        if point is None:
            # New point: the request body must be a full point definition
            # (title/description/metadata/value), in the same shape every
            # other entry in POINTS already has — this bypasses the real
            # controller's own "this point doesn't exist until some other
            # point unlocks it" behavior, which this mock has no model of
            # at all; the test itself is responsible for injecting the
            # right shape at the right time.
            for required in ("title", "metadata", "value"):
                if required not in body:
                    self._send_json(
                        400, {"error": f"new point definition missing required key: {required}"}
                    )
                    return
            POINTS[point_id] = {
                "title": body["title"],
                "description": body.get("description", ""),
                "metadata": body["metadata"],
                "value": body["value"],
            }
            self._send_json(201, {"status": "created", "point": POINTS[point_id]})
            return

        if "metadata" in body:
            # Merged into the point's metadata: a firmware update changing a
            # register's description (range, unit, ...), as the bridge's
            # firmware-update changelog entry reports it.
            point["metadata"].update(body["metadata"])
        if "integerValue" in body:
            point["value"]["integerValue"] = body["integerValue"]
        if "stringValue" in body:
            point["value"]["stringValue"] = body["stringValue"]
        point["value"]["isOk"] = True
        _apply_shows()
        self._send_json(200, {"status": "ok", "point": point})

    def _list_control(self, path: str) -> None:
        """/mock-control/shows, /list and /list-refresh — see the module
        docstring."""
        global LIST_LAGS, SNAPSHOT, FAILS_LEFT, FAIL_KIND, FAIL_DELAY
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads((self.rfile.read(length) if length else b"{}").decode("utf-8"))
        except json.JSONDecodeError:
            self._send_json(400, {"error": "bad json"})
            return
        if path == "/mock-control/shows":
            if body.get("reset"):
                SHOWS.clear()
                LIST_LAGS = False
                SNAPSHOT = None
                FAILS_LEFT = 0
            else:
                points = {str(p) for p in body.get("points", [])}
                missing = sorted(p for p in points if p not in POINTS)
                if missing:
                    self._send_json(400, {"error": f"unknown points (inject first): {missing}"})
                    return
                controller = str(body["controller"])
                SHOWS.setdefault(controller, {})[int(body["value"])] = points
            _apply_shows()
        elif path == "/mock-control/list":
            LIST_LAGS = bool(body.get("lagging"))
            _apply_shows()
        elif path == "/mock-control/list-snapshot":
            SNAPSHOT = _withheld_now()
        elif path == "/mock-control/fail":
            FAILS_LEFT = int(body.get("count", 1))
            FAIL_KIND = str(body.get("kind", "error"))
            FAIL_DELAY = float(body.get("delay", 0))
        elif body.get("from_snapshot"):
            if SNAPSHOT is None:
                self._send_json(400, {"error": "no snapshot recorded"})
                return
            _apply_shows(refresh=True, withheld=SNAPSHOT)
        else:
            _apply_shows(refresh=True)
        self._send_json(
            200,
            {
                "lagging": LIST_LAGS,
                "withheld": sorted(RULE_HIDDEN),
                "shows": {c: {v: sorted(p) for v, p in r.items()} for c, r in SHOWS.items()},
            },
        )


def main() -> None:
    port = int(os.environ.get("MOCK_NIBE_PORT", "8443"))
    cert_dir = tempfile.mkdtemp(prefix="mock-nibe-tls-")
    cert_path = os.path.join(cert_dir, "cert.pem")
    key_path = os.path.join(cert_dir, "key.pem")
    _ensure_cert(cert_path, key_path)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cert_path, keyfile=key_path)

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)  # nosec B104 - dev harness only
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    print(f"mock-nibe-api: serving {len(POINTS)} points from {DUMP_PATH} on :{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
