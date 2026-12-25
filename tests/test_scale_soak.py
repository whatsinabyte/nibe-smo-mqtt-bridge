"""All 1,169 points of a real controller enabled at once, polled many times:
memory must not grow with the number of polls, the poll time must not drift
upwards, and a poll where nothing changed must not republish everything.

Needs the real dump in reference-dumps/ (local only), so this skips in CI.
Absolute poll times depend on the machine (about 50 ms here, several times
that on the ODROID), so only the trend is asserted; the numbers a run
measured are in the failure message."""

import copy
import json
import logging
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from conftest import _make_em

DUMP = Path(__file__).resolve().parent.parent / "reference-dumps" / "all_points_en.json"
POLLS = 120
WARMUP = 20
CHURN = 25  # points whose value changes every poll


def _everything_enabled(dump):
    import nibe_entity_detection as ed
    from nibe_mqtt_publisher import MqttDiscoveryPublisher

    em = _make_em()
    mqtt = MagicMock()
    mqtt.publish.return_value.rc = 0
    em.mqtt = mqtt
    pub = MqttDiscoveryPublisher(
        mqtt_client=mqtt, device_info={"identifiers": ["x"]}, device_id="d", device_name="N"
    )
    em._pub = pub
    em._api.fetch_bulk_points.return_value = dump
    em._fetch_bulk_data(detect_changes=False)
    for pid_text, point in dump.items():
        pid = int(pid_text)
        indexed = em._classify_and_index(
            pid,
            ed.apply_metadata_overrides(pid, dict(point["metadata"])),
            ed.clean_string(point["title"]),
            ed.clean_string(point.get("description", "")),
            False,
        )
        info = pub.publish_entity_discovery(indexed, em.bulk_data.get(pid, {"raw_value": 0}))
        if info:
            em.active_entities_by_id[pid] = info
            em.mqtt_enabled_points.add(pid)
    return em, mqtt


@unittest.skipUnless(DUMP.is_file(), "reference-dumps/ is local only (not in CI)")
class TestAllPointsEnabled(unittest.TestCase):
    def test_polling_everything_stays_flat_in_memory_and_time(self):
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        dump = json.loads(DUMP.read_text(encoding="utf-8"))
        em, mqtt = _everything_enabled(dump)
        self.assertGreater(len(em.active_entities_by_id), 1000)
        churning = [p for p in dump if dump[p]["metadata"].get("modbusRegisterType")][:CHURN]

        durations, publishes, memory = [], [], {}
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        for poll in range(POLLS):
            response = copy.deepcopy(dump)
            for pid in churning:
                value = response[pid]["value"]
                value["integerValue"] = value.get("integerValue", 0) + poll % 3
            em._api.fetch_bulk_points.return_value = response
            # The parent mock keeps every call made on its children: not reset,
            # it grows with the polls and looks like a leak.
            mqtt.reset_mock()
            started = time.perf_counter()
            em._fetch_bulk_data(detect_changes=False)
            em.update_all_states()
            durations.append(time.perf_counter() - started)
            publishes.append(mqtt.publish.call_count)
            if poll == WARMUP:
                memory["after_warmup"] = tracemalloc.get_traced_memory()[0]
        memory["end"] = tracemalloc.get_traced_memory()[0]

        grown = (memory["end"] - memory["after_warmup"]) / 1e6
        early = sum(durations[WARMUP : WARMUP + 20]) / 20
        late = sum(durations[-20:]) / 20
        report = (
            f"memory +{grown:.2f} MB over {POLLS - WARMUP} polls, poll "
            f"{early * 1000:.0f} ms -> {late * 1000:.0f} ms, publishes per poll "
            f"{min(publishes[WARMUP:])}..{max(publishes[WARMUP:])}"
        )
        self.assertLess(grown, 3.0, report)
        self.assertLess(late, early * 3 + 0.05, report)
        # Only the churning points publish; a full republish would be ~1000+.
        self.assertLess(max(publishes[WARMUP:]), CHURN * 6, report)
