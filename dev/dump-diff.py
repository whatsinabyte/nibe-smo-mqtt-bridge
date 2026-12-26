#!/usr/bin/env python3
"""Compare a fresh dump of the controller's points with the reference dump.

The e2e harness replays one fixed dump (reference-dumps/all_points_en.json) so
that a failing run always means the code changed, never the data. This script
is the other half: it asks the real controller for its points once, compares
the answer with that reference and writes a short report of what moved:

- points that appeared or disappeared (a firmware update adds and removes);
- a changed title, description, unit, size, divisor, range or register type;
- a point the bridge would show as a binary sensor that reads something other
  than 0 or 1 (the reclassification safety net exists for this);
- a point with value labels that reads a value without a label.

It is read-only (one GET of the point list) and changes nothing on the
controller. Nothing here is committed: dumps and reports are developer-local
data in reference-dumps/weekly/, like the dumps they come from.

Usage:
    NIBE_HOST=192.168.1.50 NIBE_USERNAME=admin dev/dump-diff.py
    dev/dump-diff.py --fresh some_dump.json      # compare a file, no network

The password is never a flag. It comes from $NIBE_PASSWORD, or from the macOS
Keychain, where you store it once (the command asks for it, it is not typed
into the line):

    security add-generic-password -a "$NIBE_USERNAME" -s nibe-bridge-dump -w

Exit status: 0 when a report was written (findings or not), 2 when the
controller could not be asked or answered with something that is not a point
list. A finding does not fail the run; it shows in the report and, on macOS,
as a notification.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import json
import os
import ssl
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))

from nibe_entity_detection import _is_auto_binary_sensor, get_value_mapping

KEYCHAIN_SERVICE = "nibe-bridge-dump"
KEEP_DUMPS = 8

# The metadata fields whose change matters to how a point is shown or written.
META_FIELDS = (
    "variableType",
    "variableSize",
    "unit",
    "divisor",
    "decimal",
    "minValue",
    "maxValue",
    "modbusRegisterType",
    "modbusRegisterID",
    "isWritable",
)

# "Not available" readings by variable size (the bridge shows these as such).
SENTINELS = {
    "s8": -128,
    "u8": 255,
    "s16": -32768,
    "u16": 65535,
    "s32": -2147483648,
    "u32": 4294967295,
}


def _meta(entry: dict) -> dict:
    return entry.get("metadata") or {}


def _raw(entry: dict) -> int | None:
    value = entry.get("value") or {}
    raw = value.get("integerValue")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _name(point_id: str, dump: dict) -> str:
    return f"{point_id} {dump.get(point_id, {}).get('title', '?')!r}"


def structural_changes(reference: dict, fresh: dict) -> dict:
    """Points added or removed, and the changed fields of the ones in both."""
    added = sorted(fresh.keys() - reference.keys(), key=int)
    removed = sorted(reference.keys() - fresh.keys(), key=int)
    changed: dict[str, list[str]] = {}
    for point_id in sorted(fresh.keys() & reference.keys(), key=int):
        old, new = reference[point_id], fresh[point_id]
        diffs = []
        for field in ("title", "description"):
            if old.get(field) != new.get(field):
                diffs.append(f"{field}: {old.get(field)!r} -> {new.get(field)!r}")
        for field in META_FIELDS:
            if _meta(old).get(field) != _meta(new).get(field):
                diffs.append(f"{field}: {_meta(old).get(field)!r} -> {_meta(new).get(field)!r}")
        if diffs:
            changed[point_id] = diffs
    return {"added": added, "removed": removed, "changed": changed}


def value_findings(dump: dict) -> dict[str, str]:
    """Readings the bridge's rules would not expect, by point id."""
    findings: dict[str, str] = {}
    for point_id, entry in dump.items():
        raw = _raw(entry)
        meta = _meta(entry)
        if raw is None or not meta:
            continue
        if raw == SENTINELS.get(meta.get("variableSize")):
            continue  # the controller says "not available"
        point = {
            "variableId": int(point_id),
            "metadata": meta,
            "description": entry.get("description", ""),
            "title": entry.get("title", ""),
        }
        if _is_auto_binary_sensor(point, meta) and raw not in (0, 1):
            findings[point_id] = f"reads {raw}, but the bridge would show it as a binary sensor"
            continue
        mapping = get_value_mapping(int(point_id), point)
        if mapping and raw not in mapping:
            findings[point_id] = f"reads {raw}, which has no label ({sorted(mapping)})"
    return findings


def build_report(reference: dict, fresh: dict, today: str) -> tuple[str, int]:
    """The report text and the number of things worth a look."""
    structure = structural_changes(reference, fresh)
    known = value_findings(reference)
    new_findings = {p: why for p, why in value_findings(fresh).items() if known.get(p) != why}
    lines = [f"# Controller dump compared with the reference, {today}", ""]
    lines.append(f"{len(fresh)} points now, {len(reference)} in the reference.")

    def section(title: str, rows: list[str]) -> None:
        lines.extend(["", f"## {title}", ""])
        lines.extend(rows if rows else ["None."])

    section("Added", [f"- {_name(p, fresh)}" for p in structure["added"]])
    section("Removed", [f"- {_name(p, reference)}" for p in structure["removed"]])
    section(
        "Changed",
        [f"- {_name(p, fresh)}: " + "; ".join(d) for p, d in structure["changed"].items()],
    )
    section(
        "Readings the bridge's rules do not expect",
        [f"- {_name(p, fresh)} {w}" for p, w in new_findings.items()],
    )
    count = (
        len(structure["added"])
        + len(structure["removed"])
        + len(structure["changed"])
        + len(new_findings)
    )
    return "\n".join(lines) + "\n", count


def password(user: str) -> str:
    """$NIBE_PASSWORD, else the Keychain item; never a flag, never printed."""
    value = os.environ.get("NIBE_PASSWORD")
    if value:
        return value
    if sys.platform != "darwin":
        raise RuntimeError("no password: set NIBE_PASSWORD (the Keychain is macOS only)")
    result = subprocess.run(
        ["security", "find-generic-password", "-a", user, "-s", KEYCHAIN_SERVICE, "-w"],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"no password: set NIBE_PASSWORD or store it in the Keychain as service "
            f"{KEYCHAIN_SERVICE!r} for account {user!r} (see this script's header)"
        )
    return result.stdout.strip()


def fetch(host: str, port: str, user: str) -> dict:
    """The controller's point list, in English. The certificate is self-signed.

    Plain Python, so it runs anywhere. (Under macOS launchd the venv's Python
    cannot reach the local network: a scheduled job there should download the
    file with curl and pass it in with --fresh.)
    """
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    token = base64.b64encode(f"{user}:{password(user)}".encode()).decode()
    request = urllib.request.Request(
        f"https://{host}:{port}/api/v1/devices/0/points",
        headers={"Authorization": f"Basic {token}", "Accept-Language": "en"},
    )
    with urllib.request.urlopen(request, context=context, timeout=60) as response:
        data = json.load(response)
    if not isinstance(data, dict) or not data:
        raise ValueError("the answer is not a point list keyed by point id")
    return data


def notify(message: str) -> None:
    """A macOS notification; quietly nothing elsewhere."""
    if sys.platform != "darwin":
        return
    script = f'display notification "{message}" with title "Nibe bridge dump check"'
    subprocess.run(["osascript", "-e", script], check=False, capture_output=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--host", default=os.environ.get("NIBE_HOST"))
    parser.add_argument("--port", default=os.environ.get("NIBE_PORT", "8443"))
    parser.add_argument("--user", default=os.environ.get("NIBE_USERNAME"))
    parser.add_argument("--reference", default=str(ROOT / "reference-dumps" / "all_points_en.json"))
    parser.add_argument("--fresh", help="compare this file instead of asking the controller")
    parser.add_argument("--out", default=str(ROOT / "reference-dumps" / "weekly"))
    args = parser.parse_args(argv)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    today = datetime.date.today().isoformat()
    try:
        reference = json.loads(Path(args.reference).read_text(encoding="utf-8"))
        if args.fresh:
            fresh = json.loads(Path(args.fresh).read_text(encoding="utf-8"))
        else:
            if not args.host or not args.user:
                raise RuntimeError("set --host and --user (or NIBE_HOST and NIBE_USERNAME)")
            fresh = fetch(args.host, args.port, args.user)
            (out / f"all_points_en_{today}.json").write_text(json.dumps(fresh), encoding="utf-8")
            for old in sorted(out.glob("all_points_en_*.json"))[:-KEEP_DUMPS]:
                old.unlink()
    except (OSError, ValueError, RuntimeError) as exc:  # say why and stop
        print(f"Could not compare: {exc}", file=sys.stderr)
        notify("Could not fetch or read the controller dump")
        return 2

    text, count = build_report(reference, fresh, today)
    (out / f"report_{today}.md").write_text(text, encoding="utf-8")
    print(text)
    if count:
        notify(f"{count} difference(s) from the reference dump, see reference-dumps/weekly")
    return 0


if __name__ == "__main__":
    sys.exit(main())
