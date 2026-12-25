"""Rules every discovery config and published state must keep, checked over
every point of the real controller dumps in reference-dumps/ (local only, so
this skips in CI and on a machine without them).

The rules are the ones Home Assistant enforces or silently mishandles (a
select without options, a number step below 0.001, a duplicate unique_id, a
state the entity's own config does not allow). They stand in for HA's own
validator, which cannot be installed in the Python 3.12 test environment;
the e2e stack, where HA loads the entities, stays the real check."""

import json
import logging
import re
import unittest
from collections import defaultdict
from pathlib import Path
from unittest.mock import MagicMock

from conftest import _make_em

DUMPS = Path(__file__).resolve().parent.parent / "reference-dumps"
NAMES = ("all_points_en.json", "all_points_en_s1155_issue82.json")


def _is_number(text) -> bool:
    try:
        float(text)
    except (TypeError, ValueError):
        return False
    return True


def _walk(name: str) -> dict[str, list]:
    """Every point of one dump through classification, discovery and state
    publishing; returns the problems found, by rule."""
    import nibe_entity_detection as ed
    from nibe_mqtt_publisher import MqttDiscoveryPublisher

    dump = json.loads((DUMPS / name).read_text(encoding="utf-8"))
    em = _make_em()
    mqtt = MagicMock()
    mqtt.publish.return_value.rc = 0
    em.mqtt = mqtt
    pub = MqttDiscoveryPublisher(
        mqtt_client=mqtt, device_info={"identifiers": ["x"]}, device_id="d", device_name="N"
    )
    em._pub = pub
    problems: dict[str, list] = defaultdict(list)
    unique_ids: dict[str, int] = {}

    for pid_text, point in dump.items():
        pid = int(pid_text)
        metadata = ed.apply_metadata_overrides(pid, dict(point["metadata"]))
        indexed = em._classify_and_index(
            pid,
            metadata,
            ed.clean_string(point["title"]),
            ed.clean_string(point.get("description", "")),
            False,
        )
        value = point.get("value", {})
        first = value.get("integerValue", 0)
        mqtt.publish.reset_mock()
        info = pub.publish_entity_discovery(indexed, {pid: {"raw_value": first, "is_ok": True}})
        if not info:
            continue
        config = None
        for call in mqtt.publish.call_args_list:
            if call.args[0].endswith("/config") and call.args[1]:
                config = json.loads(call.args[1])
        if config is None:
            continue
        kind = info["entity_type"]
        _check_config(problems, pid, kind, config, unique_ids)

        low, high = metadata.get("minValue", 0), metadata.get("maxValue", 0)
        raws = {first, 0, 1, low, high, low - 1, high + 1, -1, 100, 2**15 - 1}
        if high > low:
            raws.add((low + high) // 2)
        if kind == "binary_sensor":
            raws = {first, 0, 1}
        if kind == "select":
            raws |= set(range(12))
        for raw in sorted(raws):
            if not -(2**31) <= raw < 2**31:
                continue
            mqtt.publish.reset_mock()
            try:
                em._process_and_publish_state(
                    info, raw, value.get("stringValue", ""), metadata, force=True
                )
            except Exception as error:  # noqa: BLE001 — any raise is the finding
                problems["raises"].append((pid, raw, repr(error)[:80]))
                continue
            states = [
                str(c.args[1])
                for c in mqtt.publish.call_args_list
                if c.args[0] == info["state_topic"] and c.args[1] not in ("", None)
            ]
            for state in states:
                _check_state(problems, pid, kind, config, metadata, raw, state)
    return problems


def _check_config(problems, pid, kind, config, unique_ids) -> None:
    if config["unique_id"] in unique_ids:
        problems["duplicate unique_id"].append((pid, unique_ids[config["unique_id"]]))
    unique_ids[config["unique_id"]] = pid
    if not config.get("name"):
        problems["empty name"].append(pid)
    if kind == "number":
        if "min" not in config or "max" not in config:
            problems["number without min/max (HA assumes 1..100)"].append(pid)
        elif not config["min"] < config["max"]:
            problems["number min >= max"].append(pid)
        elif config.get("step", 1) > config["max"] - config["min"]:
            problems["number step larger than its range"].append(pid)
        if config.get("step", 1) < 0.001:
            problems["number step below 0.001 (HA rejects it)"].append(pid)
    if kind == "select":
        options = config.get("options")
        if not options:
            problems["select without options"].append(pid)
        elif len(options) != len(set(options)):
            problems["select with duplicate options"].append(pid)
    if kind == "sensor":
        if config.get("device_class") in ("date", "enum") and config.get("state_class"):
            problems["state_class on a date/enum sensor"].append(pid)
        if (
            config.get("state_class")
            and config.get("device_class")
            and not config.get("unit_of_measurement")
        ):
            problems["state_class and device_class without a unit"].append(pid)
        if "suggested_display_precision" in config and not (
            config.get("unit_of_measurement") or config.get("state_class")
        ):
            problems["display precision on a non-numeric sensor"].append(pid)
    if kind == "binary_sensor" and config.get("unit_of_measurement"):
        problems["binary sensor with a unit"].append(pid)


def _check_state(problems, pid, kind, config, metadata, raw, state) -> None:
    where = (pid, raw, state)
    if kind == "select" and config.get("options") and state not in config["options"]:
        problems["select state not among its options"].append(where)
    elif kind == "number":
        if not _is_number(state):
            problems["number state not numeric"].append(where)
        elif (
            "min" in config
            and metadata.get("minValue") != metadata.get("maxValue")
            and not config["min"] - 1e-9 <= float(state) <= config["max"] + 1e-9
        ):
            problems["number state outside min/max"].append(where)
    elif kind == "binary_sensor" and state not in ("ON", "OFF"):
        problems["binary state"].append(where)
    elif kind == "switch" and state not in ("0", "1"):
        problems["switch state"].append(where)
    elif kind == "time" and not re.fullmatch(r"\d\d:\d\d(:\d\d)?", state):
        problems["time state"].append(where)
    elif kind == "sensor":
        if (config.get("unit_of_measurement") or config.get("state_class")) and not _is_number(
            state
        ):
            problems["numeric sensor with a non-numeric state"].append(where)
        if config.get("device_class") == "date" and not re.fullmatch(r"\d{4}-\d\d-\d\d", state):
            problems["date state"].append(where)


@unittest.skipUnless(
    all((DUMPS / n).is_file() for n in NAMES), "reference-dumps/ is local only (not in CI)"
)
class TestRealDumps(unittest.TestCase):
    def test_every_config_and_state_follows_the_rules(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        for name in NAMES:
            with self.subTest(dump=name):
                problems = _walk(name)
                self.assertEqual({k: v[:5] for k, v in problems.items()}, {})
