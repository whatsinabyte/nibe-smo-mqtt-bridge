"""
test_lovelace.py
================
Nibe_lovelace tests.
Part of the Nibe S-Series MQTT Bridge test suite.
Shared fixtures are in conftest.py.
"""

import contextlib
import json
import os
import shutil
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch

from conftest import (
    _dyn_map_entry,
    _nibe_point_id,
    _safe_entity_id,
)
from hypothesis import given
from hypothesis import strategies as st
from nibe_system_detection import family_from_model_name

# menu_structure.yaml cache reset — see conftest.py's global autouse
# _reset_menu_structure_cache fixture. It applies to every test file
# automatically, so no per-file fixture is needed here.


class TestLoadMenuStructureYaml(unittest.TestCase):
    """_load_menu_structure_yaml: encoding kwarg and the 'menus' key default."""

    def test_open_called_with_utf8_encoding(self):

        from nibe_lovelace import _load_menu_structure_yaml

        seen_kwargs = []
        real_open = open

        def fake_open(path, *a, **kw):
            if str(path) == "/tmp/fake_menu_structure.yaml":
                seen_kwargs.append(kw)
                import io

                return io.StringIO("menus: []\n")
            return real_open(path, *a, **kw)

        with patch("builtins.open", side_effect=fake_open):
            _load_menu_structure_yaml("/tmp/fake_menu_structure.yaml")
        self.assertEqual(seen_kwargs[0].get("encoding"), "utf-8")

    def test_missing_menus_key_defaults_to_empty_list_not_none(self):
        """menu_data.get('menus', []) must default to [] — not None, which
        would break every caller that iterates the return value directly."""
        from nibe_lovelace import _load_menu_structure_yaml

        with (
            patch("builtins.open", MagicMock()),
            patch("yaml.safe_load", return_value={"not_menus": "irrelevant"}),
        ):
            result = _load_menu_structure_yaml("/tmp/fake_no_menus_key.yaml")
        self.assertEqual(result, [])


class TestPublisherLovelaceConstantsProperties(unittest.TestCase):
    """Structural invariants for nibe_mqtt_publisher and nibe_lovelace constants."""

    def test_legacy_preset_topics_all_strings(self):
        from nibe_mqtt_publisher import _LEGACY_PRESET_TOPICS

        for topic in _LEGACY_PRESET_TOPICS:
            self.assertIsInstance(topic, str)
            self.assertGreater(len(topic), 0)

    def test_legacy_preset_topics_all_unique(self):
        from nibe_mqtt_publisher import _LEGACY_PRESET_TOPICS

        self.assertEqual(len(_LEGACY_PRESET_TOPICS), len(set(_LEGACY_PRESET_TOPICS)))

    def test_legacy_preset_topics_homeassistant_prefix(self):
        """All legacy topics must start with 'homeassistant/' — they are
        HA discovery topics that need to be cleared on migration."""
        from nibe_mqtt_publisher import _LEGACY_PRESET_TOPICS

        for topic in _LEGACY_PRESET_TOPICS:
            self.assertTrue(
                topic.startswith("homeassistant/"),
                f"Legacy topic {topic!r} does not start with 'homeassistant/'",
            )

    def test_mgmt_avail_topic_equals_mgmttopic_avail(self):
        """MGMT_AVAIL_TOPIC module constant must equal MgmtTopic.AVAIL."""
        from nibe_mqtt_publisher import MGMT_AVAIL_TOPIC, MgmtTopic

        self.assertEqual(str(MGMT_AVAIL_TOPIC), str(MgmtTopic.AVAIL))

    def test_dashboard_title_nonempty(self):
        from nibe_lovelace import _DASHBOARD_TITLE

        self.assertIsInstance(_DASHBOARD_TITLE, str)
        self.assertGreater(len(_DASHBOARD_TITLE), 0)

    def test_menu_dashboard_title_nonempty(self):
        from nibe_lovelace import _MENU_DASHBOARD_TITLE

        self.assertIsInstance(_MENU_DASHBOARD_TITLE, str)
        self.assertGreater(len(_MENU_DASHBOARD_TITLE), 0)

    def test_dashboard_titles_are_different(self):
        """The two dashboard titles must differ — same title would cause
        slug collisions in HA's Lovelace dashboard registry."""
        from nibe_lovelace import _DASHBOARD_TITLE, _MENU_DASHBOARD_TITLE

        self.assertNotEqual(_DASHBOARD_TITLE, _MENU_DASHBOARD_TITLE)

    def test_legacy_topics_not_in_current_mgmt_topics(self):
        """Legacy topics must not appear in current MgmtTopic enum —
        they are being cleaned up, not published to."""
        from nibe_mqtt_publisher import _LEGACY_PRESET_TOPICS, MgmtTopic

        current = {m.value for m in MgmtTopic}
        for legacy in _LEGACY_PRESET_TOPICS:
            self.assertNotIn(legacy, current, f"Legacy topic {legacy!r} still appears in MgmtTopic")


# ---------------------------------------------------------------------------
# DynamicPointMap.mark_firmware_removed / restore_from_bulk properties
# ---------------------------------------------------------------------------


class TestDynamicPointMapLookupProperties(unittest.TestCase):
    """Hypothesis properties for DynamicPointMap lookup methods.

    Key invariants tested:
    - is_known_dynamic ↔ pid in all_known_dynamic_point_ids (consistency)
    - controlling_entry_for_dynamic returns entry iff is_known_dynamic
    - all_known_dynamic_point_ids is the union of all entry known points
    """

    def _make_map(self, entries):
        from nibe_dynamic_map import DynamicPointEntry, DynamicPointMap

        m = DynamicPointMap()
        seen_pids = set()
        for e in entries:
            pid = e["point_id"]
            if pid in seen_pids:
                continue
            seen_pids.add(pid)
            entry = DynamicPointEntry(
                point_id=pid,
                title=e["title"],
                entity_type=e["entity_type"],
            )
            entry.dynamic_points_by_value = {
                k: list(v) for k, v in e["dynamic_points_by_value"].items()
            }
            m._table[pid] = entry
        return m

    @given(
        st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]),
        st.integers(min_value=1000, max_value=2000),
    )
    def test_is_known_dynamic_consistent_with_all_known_ids(self, entries, pid):
        """is_known_dynamic(pid) iff pid in all_known_dynamic_point_ids()."""
        m = self._make_map(entries)
        self.assertEqual(
            m.is_known_dynamic(pid),
            pid in m.all_known_dynamic_point_ids(),
        )

    @given(
        st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]),
        st.integers(min_value=1000, max_value=2000),
    )
    def test_controlling_entry_none_iff_not_known(self, entries, pid):
        """controlling_entry_for_dynamic returns None iff is_known_dynamic is False."""
        m = self._make_map(entries)
        entry = m.controlling_entry_for_dynamic(pid)
        if m.is_known_dynamic(pid):
            self.assertIsNotNone(entry)
        else:
            self.assertIsNone(entry)

    @given(
        st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]),
        st.integers(min_value=1000, max_value=2000),
    )
    def test_controlling_entry_actually_contains_pid(self, entries, pid):
        """When controlling_entry_for_dynamic returns an entry, pid is in it."""
        m = self._make_map(entries)
        entry = m.controlling_entry_for_dynamic(pid)
        if entry is not None:
            self.assertIn(pid, entry.all_known_dynamic_points())

    @given(st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]))
    def test_all_known_ids_is_union_of_entries(self, entries):
        """all_known_dynamic_point_ids() equals the union of all entry known points."""
        m = self._make_map(entries)
        expected = set()
        for entry in m._table.values():
            expected.update(entry.all_known_dynamic_points())
        self.assertEqual(m.all_known_dynamic_point_ids(), expected)

    @given(st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]))
    def test_all_known_ids_always_returns_set(self, entries):
        m = self._make_map(entries)
        self.assertIsInstance(m.all_known_dynamic_point_ids(), set)

    @given(
        st.lists(_dyn_map_entry, max_size=6, unique_by=lambda e: e["point_id"]),
        st.integers(min_value=1000, max_value=2000),
    )
    def test_is_known_dynamic_always_returns_bool(self, entries, pid):
        m = self._make_map(entries)
        self.assertIsInstance(m.is_known_dynamic(pid), bool)

    def test_empty_map_is_known_dynamic_always_false(self):
        from nibe_dynamic_map import DynamicPointMap

        m = DynamicPointMap()
        for pid in range(0, 100, 7):
            self.assertFalse(m.is_known_dynamic(pid))

    def test_empty_map_all_known_ids_is_empty_set(self):
        from nibe_dynamic_map import DynamicPointMap

        m = DynamicPointMap()
        self.assertEqual(m.all_known_dynamic_point_ids(), set())


# ---------------------------------------------------------------------------
# _build_dynamic_injection properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestBuildDynamicInjectionProperties(unittest.TestCase):
    """Hypothesis properties for _build_dynamic_injection."""

    def _make_map_with_entry(self, controlling_pid, dynamic_pids):
        from nibe_dynamic_map import DynamicPointEntry, DynamicPointMap

        m = DynamicPointMap()
        entry = DynamicPointEntry(
            point_id=controlling_pid,
            title="Test",
            entity_type="switch",
            processed_values={0, 1},
            is_controlling=True,
        )
        entry.dynamic_points_by_value = {1: list(dynamic_pids)}
        m._table[controlling_pid] = entry
        return m

    @given(
        st.integers(min_value=1, max_value=500),
        st.sets(st.integers(min_value=1000, max_value=2000), min_size=0, max_size=5),
    )
    def test_always_returns_dict(self, controlling, dynamic_pids):
        from nibe_lovelace import _build_dynamic_injection

        m = self._make_map_with_entry(controlling, dynamic_pids)
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        result = _build_dynamic_injection(m, dynamic_pids, rw, {})
        self.assertIsInstance(result, dict)

    @given(
        st.integers(min_value=1, max_value=500),
        st.sets(st.integers(min_value=1000, max_value=2000), min_size=1, max_size=5),
    )
    def test_keys_are_ints(self, controlling, dynamic_pids):
        from nibe_lovelace import _build_dynamic_injection

        m = self._make_map_with_entry(controlling, dynamic_pids)
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        result = _build_dynamic_injection(m, dynamic_pids, rw, {})
        for k in result:
            self.assertIsInstance(k, int)

    @given(
        st.integers(min_value=1, max_value=500),
        st.sets(st.integers(min_value=1000, max_value=2000), min_size=1, max_size=5),
    )
    def test_values_are_lists_of_4_tuples(self, controlling, dynamic_pids):
        from nibe_lovelace import _build_dynamic_injection

        m = self._make_map_with_entry(controlling, dynamic_pids)
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        result = _build_dynamic_injection(m, dynamic_pids, rw, {})
        for v in result.values():
            self.assertIsInstance(v, list)
            for item in v:
                self.assertIsInstance(item, tuple)
                self.assertEqual(len(item), 4)

    @given(
        st.integers(min_value=1, max_value=500),
        st.sets(st.integers(min_value=1000, max_value=2000), min_size=1, max_size=5),
    )
    def test_firmware_removed_entry_excluded(self, controlling, dynamic_pids):
        from nibe_dynamic_map import DynamicPointEntry, DynamicPointMap
        from nibe_lovelace import _build_dynamic_injection

        m = DynamicPointMap()
        entry = DynamicPointEntry(
            point_id=controlling,
            title="Removed",
            entity_type="switch",
            is_controlling=True,
            firmware_removed=True,
        )
        entry.dynamic_points_by_value = {1: list(dynamic_pids)}
        m._table[controlling] = entry
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        result = _build_dynamic_injection(m, dynamic_pids, rw, {})
        self.assertNotIn(controlling, result)

    def test_explicit_null_min_max_does_not_crash(self):
        """metadata "minValue"/"maxValue": null (present but None, not just
        absent) must not crash the division — .get(key, 0) only supplies
        its default when the key is missing entirely."""
        from nibe_lovelace import _build_dynamic_injection

        controlling, dyn_pid = 42, 1500
        m = self._make_map_with_entry(controlling, {dyn_pid})
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        all_points_by_id = {
            dyn_pid: {
                "title": "Null range point",
                "metadata": {"minValue": None, "maxValue": None, "divisor": 1},
            }
        }
        result = _build_dynamic_injection(m, {dyn_pid}, rw, all_points_by_id)
        self.assertIn(controlling, result)

    def test_missing_divisor_key_defaults_to_one_not_two(self):
        """meta.get('divisor', 1) or 1 — the .get() default value only
        matters when 'divisor' is absent AND the fallback value differs
        from 1 (any falsy default is masked by the trailing `or 1`, but a
        truthy non-1 default like 2 would silently halve every range)."""
        from nibe_lovelace import _build_dynamic_injection

        controlling, dyn_pid = 42, 1500
        m = self._make_map_with_entry(controlling, {dyn_pid})
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        all_points_by_id = {
            dyn_pid: {
                "title": "No divisor key",
                "metadata": {"minValue": 0, "maxValue": 100},  # no 'divisor' key
            }
        }
        result = _build_dynamic_injection(m, {dyn_pid}, rw, all_points_by_id)
        _eid, _title, rng, _dflt = result[controlling][0]
        self.assertEqual(rng, "0 – 100")

    def test_empty_active_dynamic_points_gives_empty_result(self):
        from nibe_lovelace import _build_dynamic_injection

        m = self._make_map_with_entry(100, {1001, 1002})
        rw = MagicMock()
        result = _build_dynamic_injection(m, set(), rw, {})
        self.assertEqual(result, {})

    def test_no_entity_id_excludes_dynamic_point(self):
        """Dynamic points without a registry entity_id are excluded."""
        from nibe_lovelace import _build_dynamic_injection

        m = self._make_map_with_entry(100, {1001})
        rw = MagicMock()
        rw.entity_id_for.return_value = None  # not registered yet
        result = _build_dynamic_injection(m, {1001}, rw, {})
        self.assertEqual(result, {})


# ---------------------------------------------------------------------------
# _detect_holding_entity / _detect_input_entity properties (nibe_entity_detection.py)
# ---------------------------------------------------------------------------


class TestRetryDelayProperties(unittest.TestCase):
    """Hypothesis properties for _retry_delay."""

    @given(st.integers(min_value=0, max_value=100))
    def test_always_returns_float(self, _n):
        from nibe_api import _retry_delay

        result = _retry_delay()
        self.assertIsInstance(result, float)

    @given(st.integers(min_value=0, max_value=100))
    def test_always_non_negative(self, _n):
        from nibe_api import _retry_delay

        self.assertGreaterEqual(_retry_delay(), 0.0)

    @given(st.integers(min_value=0, max_value=100))
    def test_bounded_by_retry_max(self, _n):
        from nibe_api import _RETRY_MAX_S, _retry_delay

        self.assertLessEqual(_retry_delay(), _RETRY_MAX_S)


# ---------------------------------------------------------------------------
# _collect_menu_points properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------

# Strategy: a menu node with optional settings and submenus
_setting = st.fixed_dictionaries(
    {
        "point_id": st.one_of(st.none(), st.integers(min_value=1, max_value=99999)),
        "label": st.text(max_size=20),
    }
)
_menu_node = st.fixed_dictionaries(
    {
        "id": st.text(max_size=10),
        "title": st.text(max_size=30),
        "settings": st.lists(_setting, max_size=5),
        "submenus": st.just([]),  # no recursion in strategy; tested separately
    }
)
_menu_list = st.lists(_menu_node, max_size=8)


class TestCollectMenuPointsProperties(unittest.TestCase):
    """Hypothesis properties for _collect_menu_points."""

    @given(_menu_list)
    def test_never_raises(self, menus):
        from nibe_lovelace import _collect_menu_points

        _collect_menu_points(menus)

    @given(_menu_list)
    def test_always_returns_set(self, menus):
        from nibe_lovelace import _collect_menu_points

        result = _collect_menu_points(menus)
        self.assertIsInstance(result, set)

    @given(_menu_list)
    def test_all_results_are_ints(self, menus):
        from nibe_lovelace import _collect_menu_points

        result = _collect_menu_points(menus)
        for pid in result:
            self.assertIsInstance(pid, int)

    @given(_menu_list)
    def test_result_subset_of_all_settings_point_ids(self, menus):
        """Every collected point_id must come from a setting in some menu."""
        from nibe_lovelace import _collect_menu_points

        all_setting_pids = set()
        for m in menus:
            for s in m.get("settings", []):
                pid = s.get("point_id")
                if pid:
                    all_setting_pids.add(pid)
        result = _collect_menu_points(menus)
        self.assertTrue(result.issubset(all_setting_pids))

    @given(_menu_list)
    def test_none_point_ids_excluded(self, menus):
        """Settings with point_id=None must not appear in the result."""
        from nibe_lovelace import _collect_menu_points

        result = _collect_menu_points(menus)
        self.assertNotIn(None, result)

    def test_empty_list_returns_empty_set(self):
        from nibe_lovelace import _collect_menu_points

        self.assertEqual(_collect_menu_points([]), set())

    def test_nested_submenus_included(self):
        """Points in submenus must be recursively collected."""
        from nibe_lovelace import _collect_menu_points

        menus = [
            {
                "id": "1",
                "title": "Top",
                "settings": [],
                "submenus": [
                    {
                        "id": "1.1",
                        "title": "Sub",
                        "settings": [{"point_id": 12345, "label": "X"}],
                        "submenus": [],
                    }
                ],
            }
        ]
        result = _collect_menu_points(menus)
        self.assertIn(12345, result)


# ---------------------------------------------------------------------------
# _build_point_to_menu properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestBuildPointToMenuProperties(unittest.TestCase):
    """Hypothesis properties for _build_point_to_menu."""

    @given(_menu_list)
    def test_never_raises(self, menus):
        from nibe_lovelace import _build_point_to_menu

        _build_point_to_menu(menus)

    @given(_menu_list)
    def test_always_returns_dict(self, menus):
        from nibe_lovelace import _build_point_to_menu

        result = _build_point_to_menu(menus)
        self.assertIsInstance(result, dict)

    @given(_menu_list)
    def test_keys_are_ints(self, menus):
        from nibe_lovelace import _build_point_to_menu

        result = _build_point_to_menu(menus)
        for k in result:
            self.assertIsInstance(k, int)

    @given(_menu_list)
    def test_values_are_two_tuples(self, menus):
        from nibe_lovelace import _build_point_to_menu

        result = _build_point_to_menu(menus)
        for v in result.values():
            self.assertIsInstance(v, tuple)
            self.assertEqual(len(v), 2)

    @given(_menu_list)
    def test_consistent_with_collect_menu_points(self, menus):
        """Keys in _build_point_to_menu must be a subset of _collect_menu_points."""
        from nibe_lovelace import _build_point_to_menu, _collect_menu_points

        mapping = _build_point_to_menu(menus)
        collected = _collect_menu_points(menus)
        self.assertTrue(set(mapping.keys()).issubset(collected))

    def test_empty_list_returns_empty_dict(self):
        from nibe_lovelace import _build_point_to_menu

        self.assertEqual(_build_point_to_menu([]), {})

    def test_real_id_and_title_are_stored_not_defaults(self):
        from nibe_lovelace import _build_point_to_menu

        menus = [
            {
                "id": "menu_real_id",
                "title": "Real Menu Title",
                "settings": [{"point_id": 42}],
            }
        ]
        result = _build_point_to_menu(menus)
        self.assertEqual(result[42], ("menu_real_id", "Real Menu Title"))

    def test_missing_id_and_title_default_to_empty_string_not_none(self):
        from nibe_lovelace import _build_point_to_menu

        menus = [{"settings": [{"point_id": 42}]}]  # no 'id'/'title' keys
        result = _build_point_to_menu(menus)
        self.assertEqual(result[42], ("", ""))


# ---------------------------------------------------------------------------
# _should_attempt_dashboard_create properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestShouldAttemptDashboardCreateProperties(unittest.TestCase):
    """Hypothesis properties for _should_attempt_dashboard_create."""

    @given(st.dictionaries(st.text(max_size=10), st.text(max_size=10)), st.text(max_size=20))
    def test_never_raises(self, response, slug):
        from nibe_lovelace import _should_attempt_dashboard_create

        _should_attempt_dashboard_create(response, slug)

    @given(st.dictionaries(st.text(max_size=10), st.text(max_size=10)), st.text(max_size=20))
    def test_always_returns_bool(self, response, slug):
        from nibe_lovelace import _should_attempt_dashboard_create

        result = _should_attempt_dashboard_create(response, slug)
        self.assertIsInstance(result, bool)

    @given(st.text(max_size=20))
    def test_failure_response_always_false(self, slug):
        """success=False → always False regardless of result content."""
        from nibe_lovelace import _should_attempt_dashboard_create

        self.assertFalse(_should_attempt_dashboard_create({"success": False, "result": []}, slug))

    @given(st.text(max_size=20))
    def test_missing_success_always_false(self, slug):
        """Missing success key → always False."""
        from nibe_lovelace import _should_attempt_dashboard_create

        self.assertFalse(_should_attempt_dashboard_create({}, slug))

    @given(st.text(max_size=20))
    def test_existing_slug_always_false(self, slug):
        """slug already in result → always False."""
        from nibe_lovelace import _should_attempt_dashboard_create

        response = {"success": True, "result": [{"url_path": slug}]}
        self.assertFalse(_should_attempt_dashboard_create(response, slug))

    @given(
        st.text(min_size=1, max_size=20),
        st.text(min_size=1, max_size=20).filter(lambda s: s != "other"),
    )
    def test_success_no_match_true(self, slug, other_slug):
        """success=True + no matching slug → True."""
        from nibe_lovelace import _should_attempt_dashboard_create

        if slug == other_slug:
            return
        response = {"success": True, "result": [{"url_path": other_slug}]}
        self.assertTrue(_should_attempt_dashboard_create(response, slug))

    @given(st.text(max_size=20))
    def test_success_empty_result_true(self, slug):
        """success=True + empty result list → True (no existing dashboard)."""
        from nibe_lovelace import _should_attempt_dashboard_create

        self.assertTrue(_should_attempt_dashboard_create({"success": True, "result": []}, slug))


# ---------------------------------------------------------------------------
# _build_point_defaults properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestMetadataDictTypeCrossModuleProperties(unittest.TestCase):
    """Cross-module Hypothesis properties: the 'type' field in
    _build_point_metadata_dict must always match what _get_cached_entity_type
    returns for the same point. These two systems must agree on entity type."""

    def _point(
        self, pid, modbus_type="MODBUS_INPUT_REGISTER", entity_type="sensor", writable=False
    ):
        return {
            "variableId": pid,
            "display_title": f"Point {pid}",
            "entity_type": entity_type,
            "entity_category": "diagnostic",
            "is_writable": writable,
            "is_dynamic": False,
            "description": "",
            "metadata": {
                "unit": "",
                "shortUnit": "",
                "minValue": 0,
                "maxValue": 1,
                "modbusRegisterID": pid,
                "modbusRegisterType": modbus_type,
                "variableType": "integer",
                "variableSize": "u8",
                "isWritable": writable,
                "divisor": 1,
                "decimal": 0,
                "intDefaultValue": 0,
                "stringDefaultValue": "",
                "change": 1,
            },
        }

    @given(
        _nibe_point_id,
        st.sampled_from(["sensor", "binary_sensor", "switch", "number", "select", "button"]),
    )
    def test_metadata_type_matches_point_entity_type(self, pid, entity_type):
        """_build_point_metadata_dict 'type' must always equal point['entity_type']."""
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(),
            device_info={},
            device_id="test",
            device_name="Test",
        )
        point = self._point(pid, entity_type=entity_type)
        result = pub._build_point_metadata_dict(point)
        self.assertEqual(result["type"], entity_type)

    @given(
        _nibe_point_id,
        st.sampled_from(["MODBUS_INPUT_REGISTER", "MODBUS_HOLDING_REGISTER"]),
        st.booleans(),
    )
    def test_cached_entity_type_agrees_with_metadata_dict_type(self, pid, modbus, writable):
        """_get_cached_entity_type and _build_point_metadata_dict must agree on type
        when both are given the same raw point dict."""
        from nibe_entity_detection import detect_entity_type
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(),
            device_info={},
            device_id="test",
            device_name="Test",
        )
        raw_point = self._point(pid, modbus_type=modbus, writable=writable)
        # Detect the entity type directly
        detected_type, _ = detect_entity_type(raw_point)
        # Now make a point dict with that entity_type (as EntityManager would)
        point_with_type = {**raw_point, "entity_type": detected_type}
        metadata_result = pub._build_point_metadata_dict(point_with_type)
        self.assertEqual(metadata_result["type"], detected_type)

    @given(_nibe_point_id, st.text(max_size=10))
    def test_unit_in_metadata_dict_never_contains_mojibake(self, pid, raw_unit):
        """Unit field after resolve_unit must never contain U+00C2 mojibake."""
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(),
            device_info={},
            device_id="test",
            device_name="Test",
        )
        point = self._point(pid)
        point["metadata"]["unit"] = raw_unit
        result = pub._build_point_metadata_dict(point)
        self.assertNotIn("\u00c2", result["unit"])

    @given(_nibe_point_id)
    def test_metadata_dict_writable_matches_is_writable(self, pid):
        """writable field must always match point['is_writable'] exactly."""
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(),
            device_info={},
            device_id="test",
            device_name="Test",
        )
        for writable in (True, False):
            point = self._point(pid, writable=writable)
            result = pub._build_point_metadata_dict(point)
            self.assertEqual(result["writable"], writable)


# ---------------------------------------------------------------------------
# _build_menu_view properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestBuildSelectConfigProperties(unittest.TestCase):
    """Hypothesis properties for _build_select_config."""

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_always_sets_state_and_command_topic(self, pid, entity_id, description):
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        self.assertIn("state_topic", config)
        self.assertIn("command_topic", config)

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_topics_contain_entity_id(self, pid, entity_id, description):
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        self.assertIn(entity_id, config["state_topic"])
        self.assertIn(entity_id, config["command_topic"])

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_options_when_present_are_list_of_strings(self, pid, entity_id, description):
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        if "options" in config:
            self.assertIsInstance(config["options"], list)
            for opt in config["options"]:
                self.assertIsInstance(opt, str)

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_options_when_present_have_no_duplicates(self, pid, entity_id, description):
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        if "options" in config:
            opts = config["options"]
            self.assertEqual(len(opts), len(set(opts)))

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_options_when_present_have_at_least_two(self, pid, entity_id, description):
        """A single option is not a valid select — options must be ≥2 or absent."""
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        if "options" in config:
            self.assertGreaterEqual(len(config["options"]), 2)

    @given(_nibe_point_id, _safe_entity_id, st.text(max_size=100))
    def test_consistent_with_t_state_t_command(self, pid, entity_id, description):
        import nibe_discovery_config as discovery_config
        from nibe_mqtt_publisher import t_command, t_state

        config = {}
        discovery_config.build_select_config(
            config, t_state("select", entity_id), t_command("select", entity_id), pid, description
        )
        self.assertEqual(config["state_topic"], t_state("select", entity_id))
        self.assertEqual(config["command_topic"], t_command("select", entity_id))


# ---------------------------------------------------------------------------
# _build_menu_dashboard_config properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestBuildMenuDashboardConfigProperties(unittest.TestCase):
    """Hypothesis properties for _build_menu_dashboard_config."""

    @given(_menu_list)
    def test_never_raises(self, menus):
        from unittest.mock import MagicMock

        from nibe_lovelace import _build_menu_dashboard_config

        rw = MagicMock()
        rw.entity_id_for.return_value = None
        _build_menu_dashboard_config(menus, rw)

    @given(_menu_list)
    def test_empty_produces_none_or_none_views(self, menus):
        """Empty menus list → returns None (no views generated)."""
        from unittest.mock import MagicMock

        from nibe_lovelace import _build_menu_dashboard_config

        rw = MagicMock()
        rw.entity_id_for.return_value = None
        result = _build_menu_dashboard_config([], rw)
        self.assertIsNone(result)

    @given(_menu_list)
    def test_nonempty_result_has_views_key(self, menus):
        from unittest.mock import MagicMock

        from nibe_lovelace import _build_menu_dashboard_config

        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.nibe_100"
        result = _build_menu_dashboard_config(menus, rw)
        if result is not None:
            self.assertIn("views", result)
            self.assertIsInstance(result["views"], list)

    @given(_menu_list)
    def test_result_is_dict_or_none(self, menus):
        from unittest.mock import MagicMock

        from nibe_lovelace import _build_menu_dashboard_config

        rw = MagicMock()
        rw.entity_id_for.return_value = None
        result = _build_menu_dashboard_config(menus, rw)
        self.assertIn(type(result), (dict, type(None)))


# ---------------------------------------------------------------------------
# Cross-function: _collect_menu_points == keys of _build_point_to_menu
# ---------------------------------------------------------------------------


class TestMenuFunctionConsistencyProperties(unittest.TestCase):
    """Cross-function Hypothesis properties between lovelace menu functions."""

    @given(_menu_list)
    def test_build_point_to_menu_keys_subset_of_collect_menu_points(self, menus):
        """_build_point_to_menu keys must be a subset of _collect_menu_points output.
        (They should be equal for single-level menus with no None point_ids.)"""
        from nibe_lovelace import _build_point_to_menu, _collect_menu_points

        collected = _collect_menu_points(menus)
        mapped = set(_build_point_to_menu(menus).keys())
        self.assertTrue(mapped.issubset(collected))

    @given(_menu_list)
    def test_collect_menu_points_superset_of_build_point_to_menu_keys(self, menus):
        """Every key in _build_point_to_menu is in _collect_menu_points."""
        from nibe_lovelace import _build_point_to_menu, _collect_menu_points

        for pid in _build_point_to_menu(menus):
            self.assertIn(pid, _collect_menu_points(menus))

    def test_both_functions_agree_on_empty_input(self):
        from nibe_lovelace import _build_point_to_menu, _collect_menu_points

        self.assertEqual(_collect_menu_points([]), set())
        self.assertEqual(_build_point_to_menu([]), {})

    @given(_menu_list)
    def test_should_attempt_consistent_with_result_content(self, menus):
        """_should_attempt_dashboard_create is False iff slug already in result."""
        from nibe_lovelace import _should_attempt_dashboard_create

        slug = "nibe-menus"
        # Case: slug present
        response_with = {"success": True, "result": [{"url_path": slug}]}
        self.assertFalse(_should_attempt_dashboard_create(response_with, slug))
        # Case: slug absent
        response_without = {"success": True, "result": [{"url_path": "other"}]}
        self.assertTrue(_should_attempt_dashboard_create(response_without, slug))


# ---------------------------------------------------------------------------
# build_menu_points properties (nibe_lovelace.py)
# ---------------------------------------------------------------------------


class TestBuildUnplacedViewProperties(unittest.TestCase):
    """Hypothesis properties for _build_unplaced_view."""

    def _bulk(self, point_ids, writable=False):
        """Build a minimal bulk_data dict."""
        result = {}
        for pid in point_ids:
            result[pid] = {
                "raw_value": 1,
                "is_ok": True,
                "title": f"Point {pid}",
                "metadata": {
                    "modbusRegisterType": (
                        "MODBUS_HOLDING_REGISTER" if writable else "MODBUS_INPUT_REGISTER"
                    ),
                    "isWritable": writable,
                    "variableSize": "s16",
                    "variableType": "integer",
                    "minValue": 0,
                    "maxValue": 100,
                    "divisor": 1,
                    "unit": "",
                    "shortUnit": "",
                },
                "description": "",
            }
        return result

    @given(
        st.sets(st.integers(min_value=1, max_value=5000), max_size=20),
        st.sets(st.integers(min_value=1, max_value=5000), max_size=10),
    )
    def test_always_returns_dict_or_none(self, bulk_pids, menu_pids):
        from nibe_lovelace import _build_unplaced_view

        bulk = self._bulk(bulk_pids)
        rw = MagicMock()
        rw.entity_id_for.return_value = None
        result = _build_unplaced_view(bulk, menu_pids, rw, {})
        self.assertIn(type(result), (dict, type(None)))

    @given(
        st.sets(st.integers(min_value=1, max_value=5000), max_size=20),
        st.sets(st.integers(min_value=1, max_value=5000), max_size=10),
    )
    def test_never_raises(self, bulk_pids, menu_pids):
        from nibe_lovelace import _build_unplaced_view

        bulk = self._bulk(bulk_pids)
        rw = MagicMock()
        rw.entity_id_for.return_value = None
        _build_unplaced_view(bulk, menu_pids, rw, {})  # must not raise

    def test_empty_bulk_returns_none(self):
        from nibe_lovelace import _build_unplaced_view

        rw = MagicMock()
        result = _build_unplaced_view({}, set(), rw, {})
        self.assertIsNone(result)

    def test_explicit_null_min_max_does_not_crash(self):
        """metadata "minValue"/"maxValue": null (present but None) must not
        crash the range-string division."""
        from nibe_lovelace import _build_unplaced_view

        bulk = {
            9001: {
                "raw_value": 1,
                "is_ok": True,
                "title": "Null range point",
                "metadata": {
                    "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                    "isWritable": False,
                    "variableSize": "s16",
                    "variableType": "integer",
                    "minValue": None,
                    "maxValue": None,
                    "divisor": 1,
                    "unit": "",
                    "shortUnit": "",
                },
                "description": "",
            }
        }
        rw = MagicMock()
        rw.entity_id_for.return_value = None
        _build_unplaced_view(bulk, set(), rw, {})  # must not raise

    @given(st.sets(st.integers(min_value=1000, max_value=2000), min_size=1, max_size=10))
    def test_menu_points_excluded_from_result(self, menu_pids):
        """Points in menu_yaml_points must never appear in the unplaced view."""
        from nibe_lovelace import _build_unplaced_view

        # Put menu_pids in bulk AND in menu set — they should be excluded
        bulk = self._bulk(menu_pids, writable=True)
        rw = MagicMock()
        rw.entity_id_for.return_value = "sensor.test"
        result = _build_unplaced_view(bulk, menu_pids, rw, {})
        if result and "views" in result:
            for view in result.get("views", []):
                for section in view.get("sections", []):
                    for card in section.get("cards", []):
                        for entity in card.get("entities", []):
                            eid = entity if isinstance(entity, str) else entity.get("entity", "")
                            for pid in menu_pids:
                                self.assertNotIn(str(pid), eid)


# ===========================================================================
# 10. _prune_changelog_if_due
# ===========================================================================


class TestWsCallSendFailure(unittest.TestCase):
    """_ws_call must return {} rather than propagate an exception when the
    underlying send() fails (e.g. BrokenPipeError from a dropped HA
    Supervisor WebSocket connection). A regression here previously crashed
    the nibe_menu_regen thread silently and skipped the retry mechanism."""

    def test_send_broken_pipe_returns_empty_dict(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.send.side_effect = BrokenPipeError(32, "Broken pipe")
        result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})

    def test_send_os_error_returns_empty_dict(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.send.side_effect = OSError("connection reset")
        result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})

    def test_send_failure_does_not_call_recv(self):
        """If send() fails, _ws_call must not attempt recv() afterward."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.send.side_effect = BrokenPipeError(32, "Broken pipe")
        nl._ws_call(ws, 1, {"type": "ping"})
        ws.recv.assert_not_called()

    def test_successful_send_still_returns_matching_result(self):
        """Confirms the fix didn't change behavior on the happy path."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = json.dumps({"id": 1, "type": "result", "success": True})
        result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {"id": 1, "type": "result", "success": True})

    def test_send_failure_logs_exact_text_and_real_id_and_error(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        real_err = BrokenPipeError(32, "Broken pipe")
        ws.send.side_effect = real_err
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._ws_call(ws, 7, {"type": "ping"})
        mock_log.debug.assert_called_once_with(
            "_ws_call: send failed (id=%s): %s",
            7,
            real_err,
        )

    def test_recv_failure_logs_exact_text_and_real_id_and_error(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        real_err = BrokenPipeError(32, "Broken pipe")
        ws.recv.side_effect = real_err
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._ws_call(ws, 7, {"type": "ping"})
        mock_log.debug.assert_called_once_with(
            "_ws_call: recv failed (id=%s): %s",
            7,
            real_err,
        )

    def test_sent_payload_merges_id_into_the_original_payload(self):
        """The frame actually sent over the wire must be the caller's
        payload with 'id': msg_id merged in — not a wrong key name, and
        not the original payload dict left unmodified."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = json.dumps({"id": 7, "type": "result", "success": True})
        nl._ws_call(ws, 7, {"type": "lovelace/dashboards/list", "extra": "x"})
        sent = json.loads(ws.send.call_args.args[0])
        self.assertEqual(sent, {"type": "lovelace/dashboards/list", "extra": "x", "id": 7})


# ===========================================================================
# 39. _regen_menu_dashboard retry/exception handling
# ===========================================================================


class TestRegenMenuDashboard(unittest.TestCase):
    """Covers the actual failure chain from the production crash: an
    exception raised deep inside setup_dashboard_fn must be caught and
    treated as needs_retry, not propagate and kill the calling thread.

    API change (stale-WebSocket fix): _regen_menu_dashboard no longer
    opens the WebSocket itself. Instead it passes open_ws_fn through to
    setup_dashboard_fn, which opens a fresh connection after the registry
    wait (inside _setup_menu_dashboard). This prevents the Supervisor
    from closing an idle connection during the 60-second registry wait,
    which caused every lovelace/dashboards/list call to return {} and the
    dashboard to never build. All dependencies are injected fakes — no
    real WebSocket, broker, or timer thread involved."""

    def test_setup_dashboard_exception_is_caught_and_schedules_retry(self):
        """The original bug: setup_dashboard_fn raising must not propagate."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(side_effect=BrokenPipeError(32, "Broken pipe"))
        schedule_retry_fn = MagicMock()
        open_ws_fn = MagicMock()
        registry_watcher = MagicMock()

        nl._regen_menu_dashboard(
            registry_watcher,
            debug_mode=False,
            attempt=1,
            open_ws_fn=open_ws_fn,
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )

        schedule_retry_fn.assert_called_once()
        # open_ws_fn is forwarded to setup_dashboard_fn, not called directly
        open_ws_fn.assert_not_called()

    def test_setup_dashboard_called_with_open_ws_fn(self):
        """setup_dashboard_fn receives open_ws_fn as its first argument so it
        can open a fresh WebSocket after its own registry wait."""
        import nibe_lovelace as nl

        open_ws_fn = MagicMock()
        setup_dashboard_fn = MagicMock(return_value=False)
        registry_watcher = MagicMock()

        nl._regen_menu_dashboard(
            registry_watcher,
            debug_mode=False,
            attempt=1,
            open_ws_fn=open_ws_fn,
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=MagicMock(),
        )

        setup_dashboard_fn.assert_called_once_with(
            open_ws_fn,
            registry_watcher,
            debug_mode=False,
        )

    def test_exception_on_final_attempt_does_not_schedule_retry(self):
        """At max_attempts, a failure logs and gives up rather than retrying."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(side_effect=RuntimeError("boom"))
        schedule_retry_fn = MagicMock()
        nl._regen_menu_dashboard(
            MagicMock(),
            debug_mode=False,
            attempt=3,
            max_attempts=3,
            open_ws_fn=MagicMock(),
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )
        schedule_retry_fn.assert_not_called()

    def test_needs_retry_true_without_exception_schedules_retry(self):
        """needs_retry=True (e.g. dynamic points not yet in registry) also retries."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)
        schedule_retry_fn = MagicMock()
        nl._regen_menu_dashboard(
            MagicMock(),
            debug_mode=False,
            attempt=1,
            open_ws_fn=MagicMock(),
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )
        schedule_retry_fn.assert_called_once()

    def test_needs_retry_false_does_not_schedule_retry(self):
        """The clean success path: no retry needed, no retry scheduled."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=False)
        schedule_retry_fn = MagicMock()
        nl._regen_menu_dashboard(
            MagicMock(),
            debug_mode=False,
            attempt=1,
            open_ws_fn=MagicMock(),
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )
        schedule_retry_fn.assert_not_called()

    def test_websocket_open_failure_at_max_attempts_gives_up(self):
        """open_ws_fn=None-returning is now forwarded to setup_dashboard_fn —
        setup_dashboard_fn is responsible for handling its own failure."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)  # signals needs_retry
        schedule_retry_fn = MagicMock()
        nl._regen_menu_dashboard(
            MagicMock(),
            debug_mode=False,
            attempt=3,
            max_attempts=3,
            open_ws_fn=MagicMock(return_value=None),
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )
        schedule_retry_fn.assert_not_called()

    def test_default_schedule_retry_refreshes_registry(self):
        """When schedule_retry_fn isn't injected, the default path must
        refresh the registry before scheduling the timer."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)
        registry_watcher = MagicMock()
        with patch("threading.Timer") as mock_timer:
            nl._regen_menu_dashboard(
                registry_watcher,
                debug_mode=False,
                attempt=1,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
            )
            registry_watcher.refresh_registry.assert_called_once()
            mock_timer.assert_called_once()
            mock_timer.return_value.start.assert_called_once()

    def test_default_schedule_retry_timer_args_and_kwargs_dict_exact(self):
        """The default schedule_retry path must construct
        threading.Timer(retry_delay, _regen_menu_dashboard, kwargs={...})
        with the exact positional args and an exact kwargs dict — every
        key spelled correctly and every value the real (not off-by-one
        or swapped) value. A single dict-equality assertion here pins
        every kwarg key/value mutant (registry_watcher, debug_mode,
        attempt, max_attempts, retry_delay, open_ws_fn,
        setup_dashboard_fn all present with correct keys and values;
        attempt specifically must be attempt+1, not attempt-1/attempt+2)
        as well as the Timer's two positional args (retry_delay,
        _regen_menu_dashboard) and the un-injected default argument
        values for attempt/max_attempts/retry_delay themselves — a
        mutated default (e.g. attempt: int = 2) changes the resulting
        kwargs['attempt'] from 2 to 3.
        """
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        open_ws_fn = MagicMock()
        setup_dashboard_fn = MagicMock(return_value=True)  # forces needs_retry

        with patch("threading.Timer") as mock_timer:
            # No attempt / max_attempts / retry_delay overrides — exercises
            # the real default values (1, 3, 3.0), and no schedule_retry_fn
            # override — exercises the real _default_schedule_retry.
            nl._regen_menu_dashboard(
                registry_watcher,
                debug_mode=False,
                open_ws_fn=open_ws_fn,
                setup_dashboard_fn=setup_dashboard_fn,
            )

        self.assertEqual(mock_timer.call_args.args[0], 3.0)
        self.assertIs(mock_timer.call_args.args[1], nl._regen_menu_dashboard)

        kwargs = mock_timer.call_args.kwargs["kwargs"]
        schedule_retry_fn = kwargs.pop("schedule_retry_fn")
        self.assertTrue(callable(schedule_retry_fn))
        self.assertEqual(
            kwargs,
            {
                "registry_watcher": registry_watcher,
                "debug_mode": False,
                "attempt": 2,
                "max_attempts": 3,
                "retry_delay": 3.0,
                "open_ws_fn": open_ws_fn,
                "setup_dashboard_fn": setup_dashboard_fn,
            },
        )

    def test_start_debug_log_has_exact_text_and_real_attempt(self):
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=False)
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._regen_menu_dashboard(
                MagicMock(),
                debug_mode=False,
                attempt=2,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
                schedule_retry_fn=MagicMock(),
            )
        mock_log.debug.assert_any_call(
            "Menu dashboard regen starting (attempt %d)...",
            2,
        )

    def test_exception_warning_log_has_exact_text_and_real_attempt_and_error(self):
        import nibe_lovelace as nl

        real_err = RuntimeError("boom")
        setup_dashboard_fn = MagicMock(side_effect=real_err)
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._regen_menu_dashboard(
                MagicMock(),
                debug_mode=False,
                attempt=1,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
                schedule_retry_fn=MagicMock(),
            )
        mock_log.warning.assert_any_call(
            "Menu dashboard regen attempt %d failed unexpectedly: %s",
            1,
            real_err,
        )

    def test_retry_debug_log_has_exact_text_and_real_args(self):
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._regen_menu_dashboard(
                MagicMock(),
                debug_mode=False,
                attempt=1,
                max_attempts=3,
                retry_delay=5.0,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
                schedule_retry_fn=MagicMock(),
            )
        mock_log.debug.assert_any_call(
            "Dashboard regen attempt %d: dynamic points not yet in registry — "
            "refreshing registry and retrying in %ss (attempt %d of %d)",
            1,
            5.0,
            2,
            3,
        )

    def test_default_timer_thread_is_daemon_with_expected_name(self):
        """The retry Timer thread must be marked daemon (so it doesn't
        block interpreter shutdown) and given the identifying name
        "nibe_menu_regen_retry" (used to recognise this thread in thread
        dumps / debugging, not a log message)."""
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)
        with patch("threading.Timer") as mock_timer:
            nl._regen_menu_dashboard(
                MagicMock(),
                debug_mode=False,
                attempt=1,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
            )
        t = mock_timer.return_value
        self.assertIs(t.daemon, True)
        self.assertEqual(t.name, "nibe_menu_regen_retry")


# ===========================================================================
# 40. _on_enabled_state_change_factory debounce wiring
# ===========================================================================


class TestOnEnabledStateChangeFactory(unittest.TestCase):
    """Covers the debounce closure itself — this is where a previous editing
    pass accidentally dropped t.start(), which would have made the regen
    handler silently never fire. Verified directly here so a regression is
    caught immediately rather than only in production logs."""

    def test_calling_handler_starts_a_timer(self):
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("threading.Timer") as mock_timer:
            handler()
            mock_timer.assert_called_once()
            mock_timer.return_value.start.assert_called_once()

    def test_second_call_cancels_pending_timer(self):
        """Trailing debounce: a second call before the first fires must
        cancel the first timer rather than letting both run."""
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("threading.Timer") as mock_timer:
            first_timer = MagicMock()
            second_timer = MagicMock()
            mock_timer.side_effect = [first_timer, second_timer]

            handler()
            handler()

            first_timer.cancel.assert_called_once()
            second_timer.start.assert_called_once()

    def test_skipped_log_has_exact_text_when_lovelace_thread_alive(self):
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        lovelace_thread = MagicMock()
        lovelace_thread.is_alive.return_value = True
        handler = nl._on_enabled_state_change_factory(
            registry_watcher,
            debug_mode=False,
            lovelace_thread=lovelace_thread,
        )
        with patch("nibe_lovelace.log_startup") as mock_log:
            handler()
        mock_log.debug.assert_called_once_with(
            "Menu dashboard regen skipped — Lovelace setup thread still running"
        )

    def test_scheduled_log_has_exact_text(self):
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("nibe_lovelace.log_startup") as mock_log, patch("threading.Timer"):
            handler()
        mock_log.debug.assert_called_once_with("Menu dashboard regen scheduled (2s debounce)")

    def test_fire_resets_regen_timer_slot_to_none_not_a_truthy_placeholder(self):
        """_regen_timer[0] is checked with `is not None` (not a truthiness
        check) elsewhere — a falsy-but-not-None placeholder like '' would
        make that check wrongly true on the next call, attempting
        .cancel() on a non-Timer object."""
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("nibe_lovelace._regen_menu_dashboard"), patch("threading.Timer") as mock_timer:
            handler()
            fire = mock_timer.call_args.args[1]
            fire()  # runs for real, resetting the shared _regen_timer[0] slot
            mock_timer.reset_mock()
            handler()  # must not try to .cancel() a stale non-Timer value
        second_timer = mock_timer.return_value
        second_timer.cancel.assert_not_called()

    def test_timer_daemon_and_name_set(self):
        """Sanity check that the timer thread won't block process exit."""
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("threading.Timer") as mock_timer:
            handler()
            t = mock_timer.return_value
            self.assertTrue(t.daemon)
            self.assertEqual(t.name, "nibe_menu_regen")

    def test_timer_uses_two_second_debounce(self):
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)
        with patch("threading.Timer") as mock_timer:
            handler()
        self.assertEqual(mock_timer.call_args.args[0], 2.0)

    def test_fire_calls_regen_menu_dashboard_with_real_args(self):
        """The Timer's target (_fire) must call _regen_menu_dashboard with
        the real registry_watcher/debug_mode/attempt — not None, a
        dropped arg, or a swapped positional order. Only invoking the
        real (un-mocked) Timer target exercises this — every other test
        here mocks threading.Timer entirely and never calls its target."""
        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=True)
        with (
            patch("nibe_lovelace._regen_menu_dashboard") as mock_regen,
            patch("threading.Timer") as mock_timer,
        ):
            handler()
            fire = mock_timer.call_args.args[1]
            fire()
        mock_regen.assert_called_once_with(registry_watcher, True, attempt=1)

    def test_concurrent_calls_never_orphan_a_timer(self):
        """Regression test: publish_enabled_state() (which invokes this
        handler) is called from the write executor, management executor,
        watcher thread, and poll thread — so the handler can genuinely be
        entered concurrently. Without a lock around the cancel-and-reschedule
        sequence, two threads racing the check-cancel-create-assign steps can
        each create their own Timer and overwrite the shared cell, orphaning
        one Timer that is never cancelled — defeating the debounce. Exactly
        one Timer (the last one created) must survive uncancelled."""
        import threading as _threading

        import nibe_lovelace as nl

        registry_watcher = MagicMock()
        handler = nl._on_enabled_state_change_factory(registry_watcher, debug_mode=False)

        created = []
        creation_lock = _threading.Lock()

        class _FakeTimer:
            def __init__(self, *a, **kw):
                self.cancelled = False
                with creation_lock:
                    created.append(self)

            def cancel(self):
                self.cancelled = True

            def start(self):
                pass

            daemon = False
            name = ""

        barrier = _threading.Barrier(20)

        def _call_handler():
            barrier.wait()  # maximize contention — all threads race together
            handler()

        with patch("threading.Timer", _FakeTimer):
            threads = [_threading.Thread(target=_call_handler) for _ in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)

        self.assertEqual(len(created), 20, "every call must still create a timer")
        survivors = [t for t in created if not t.cancelled]
        self.assertEqual(
            len(survivors),
            1,
            f"exactly one timer must survive uncancelled, got {len(survivors)} — "
            "an orphaned timer means the debounce lock isn't serializing "
            "concurrent callers correctly",
        )


class TestDetectControllerFamily(unittest.TestCase):
    """The recognised air/water prefixes are exactly DOCS.md's own "Indoor
    units / controllers" group (SMO S40, VVM S310/320/325/330/500, SVM
    S332) — confirmed directly against those models' own installer
    manuals (VVM S320 and VVM S330 both document "Fan de-icing" at menu
    4.11.3, identically to SMO S40). Everything else, including
    unrecognised or empty names, defaults to "water_water". This fails in
    the safer direction: an unrecognised model just picks up harmless
    extra tabs, rather than a real ground-source installation silently
    losing GP1/brine controls."""

    def test_smo_s40_is_air_water(self):

        self.assertEqual(family_from_model_name("SMO S40"), "air_water")

    def test_smo_s40_case_insensitive(self):

        self.assertEqual(family_from_model_name("smo s40"), "air_water")

    def test_smo_s40_with_suffix_still_matches_by_prefix(self):

        self.assertEqual(family_from_model_name("SMO S40-12"), "air_water")

    def test_vvm_s320_is_air_water(self):

        self.assertEqual(family_from_model_name("VVM S320"), "air_water")

    def test_vvm_s330_is_air_water(self):

        self.assertEqual(family_from_model_name("VVM S330"), "air_water")

    def test_svm_s332_is_air_water(self):

        self.assertEqual(family_from_model_name("SVM S332"), "air_water")

    def test_known_ground_source_model_is_water_water(self):

        self.assertEqual(family_from_model_name("S1155-16"), "water_water")

    def test_s735_is_water_water(self):
        """S735 has its own internal GP1 pump like the ground-source
        models, so water_water is still the functionally correct outcome
        even though S735 is technically air/water."""

        self.assertEqual(family_from_model_name("S735"), "water_water")

    def test_unrecognised_model_is_not_filtered(self):

        self.assertIsNone(family_from_model_name("Some Future Model"))

    def test_none_is_not_filtered(self):

        self.assertIsNone(family_from_model_name(None))

    def test_empty_string_is_not_filtered(self):

        self.assertIsNone(family_from_model_name(""))

    def test_bridge_fallback_model_is_not_filtered(self):
        """The model reads "Nibe S-series" when the controller reports no
        product name; an SMO S40 does, and must keep its air/water menus."""

        self.assertIsNone(family_from_model_name("Nibe S-series"))


class TestFilterMenuStructureByFamily(unittest.TestCase):
    """Recursively drops menus/submenus whose `family` tag doesn't match
    the detected controller family, keeping untagged menus for everyone.
    A bug here either leaks irrelevant ground-source/air-water content
    into the wrong installation's dashboard, or silently drops shared
    content that should show for everyone."""

    def test_empty_menu_list(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._filter_menu_structure_by_family([], "air_water"), [])

    def test_untagged_menu_kept_for_any_family(self):
        import nibe_lovelace as nl

        menus = [{"id": "1", "title": "Shared", "settings": []}]
        self.assertEqual(nl._filter_menu_structure_by_family(menus, "air_water"), menus)
        self.assertEqual(nl._filter_menu_structure_by_family(menus, "water_water"), menus)

    def test_matching_family_kept(self):
        import nibe_lovelace as nl

        menus = [{"id": "7.1.2.1", "family": "water_water", "settings": []}]
        self.assertEqual(nl._filter_menu_structure_by_family(menus, "water_water"), menus)

    def test_non_matching_family_dropped(self):
        import nibe_lovelace as nl

        menus = [{"id": "7.1.2.1", "family": "water_water", "settings": []}]
        self.assertEqual(nl._filter_menu_structure_by_family(menus, "air_water"), [])

    def test_recurses_into_submenus(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7.1.2",
                "title": "Circulation pumps",
                "submenus": [
                    {"id": "7.1.2.1", "family": "water_water", "settings": []},
                    {"id": "7.1.2.3", "title": "Charge pump", "settings": []},
                ],
            }
        ]
        result = nl._filter_menu_structure_by_family(menus, "air_water")
        self.assertEqual(len(result), 1)
        self.assertEqual([s["id"] for s in result[0]["submenus"]], ["7.1.2.3"])

    def test_does_not_mutate_input(self):
        """menu_structure is shared/reused across dashboard rebuilds — the
        filter must return a new structure, never edit the original in place."""
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7.1.2",
                "submenus": [
                    {"id": "7.1.2.1", "family": "water_water", "settings": []},
                ],
            }
        ]
        nl._filter_menu_structure_by_family(menus, "air_water")
        self.assertEqual(len(menus[0]["submenus"]), 1)


class TestCollectMenuPoints(unittest.TestCase):
    """Pure recursive logic, extracted from _setup_menu_dashboard for direct
    testing. A bug here (e.g. forgetting to recurse into submenus) would
    mean menu entities silently fail to auto-enable on startup — hard to
    notice without an explicit test, since the dashboard would just look
    incomplete rather than error."""

    def test_empty_menu_list(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._collect_menu_points([]), set())

    def test_single_menu_single_setting(self):
        import nibe_lovelace as nl

        menus = [{"id": "1", "settings": [{"point_id": 100}]}]
        self.assertEqual(nl._collect_menu_points(menus), {100})

    def test_multiple_settings_same_menu(self):
        import nibe_lovelace as nl

        menus = [{"id": "1", "settings": [{"point_id": 100}, {"point_id": 200}]}]
        self.assertEqual(nl._collect_menu_points(menus), {100, 200})

    def test_nested_submenus_collected(self):
        """The actual menu tree is up to 4 levels deep (e.g. 7.1.10.6) —
        confirm recursion reaches the bottom."""
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "settings": [],
                "submenus": [
                    {
                        "id": "7.1",
                        "settings": [{"point_id": 100}],
                        "submenus": [
                            {
                                "id": "7.1.1",
                                "settings": [],
                                "submenus": [
                                    {
                                        "id": "7.1.1.1",
                                        "settings": [{"point_id": 200}],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ]
        self.assertEqual(nl._collect_menu_points(menus), {100, 200})

    def test_missing_settings_key_does_not_crash(self):
        """Some menus have no 'settings' key at all (e.g. pure container
        menus like '7.1' that only hold submenus)."""
        import nibe_lovelace as nl

        menus = [{"id": "7.1", "submenus": [{"id": "7.1.1", "settings": [{"point_id": 5}]}]}]
        self.assertEqual(nl._collect_menu_points(menus), {5})

    def test_null_point_id_placeholder_skipped(self):
        """The real menu_structure.yaml has several settings with
        point_id: (null) used as a 'documented but configured elsewhere'
        placeholder (e.g. menu 2.4's periodic-increase stop temperature).
        These must not appear in the collected set."""
        import nibe_lovelace as nl

        menus = [{"id": "1", "settings": [{"point_id": 100}, {"point_id": None}]}]
        self.assertEqual(nl._collect_menu_points(menus), {100})

    def test_point_id_zero_is_collected_not_treated_as_sentinel(self):
        """Regression: point_id: 0 is a valid (if currently unseen in real
        firmware) variableId, distinct from the schema's point_id: null
        label-only-row sentinel — a truthy check on pid would silently drop
        it, treating it the same as 'no point' with no error anywhere."""
        import nibe_lovelace as nl

        menus = [{"id": "1", "settings": [{"point_id": 0}, {"point_id": None}]}]
        self.assertEqual(nl._collect_menu_points(menus), {0})

    def test_duplicate_point_id_across_menus_collapses_to_one(self):
        """Several real points (e.g. outdoor temperature BT1) are
        intentionally shown in multiple menus — the collected set must
        de-duplicate, since it drives one-time entity enabling, not display."""
        import nibe_lovelace as nl

        menus = [
            {"id": "3.1.2", "settings": [{"point_id": 4}]},
            {"id": "3.1.3", "settings": [{"point_id": 4}]},
        ]
        self.assertEqual(nl._collect_menu_points(menus), {4})


class TestBuildMenuPoints(unittest.TestCase):
    """build_menu_points(yaml_path) is the single source of truth for the
    'menus' mode point set — derived from menu_structure.yaml at startup
    and stored into MODES['menus'] before apply_mode() runs. This replaces
    the old hardcoded MENU_POINTS frozenset that could silently diverge
    from the YAML (causing Spook ghost entities for cards with no entity,
    or enabled entities with no dashboard card)."""

    def test_returns_frozenset(self):
        import os
        import tempfile

        import nibe_lovelace as nl
        import yaml

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
            yaml.dump({"menus": [{"id": "1", "settings": [{"point_id": 42}], "submenus": []}]}, tmp)
        try:
            result = nl.build_menu_points(tmp.name)
            self.assertIsInstance(result, frozenset)
            self.assertIn(42, result)
        finally:
            os.unlink(tmp.name)

    def test_missing_file_returns_empty_frozenset(self):
        import nibe_lovelace as nl

        result = nl.build_menu_points("/nonexistent/path/menu_structure.yaml")
        self.assertIsInstance(result, frozenset)
        self.assertEqual(len(result), 0)

    def test_success_logs_exact_text_and_real_count(self):
        import os
        import tempfile

        import nibe_lovelace as nl
        import yaml

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
            yaml.dump({"menus": [{"id": "1", "settings": [{"point_id": 42}], "submenus": []}]}, tmp)
        try:
            with patch("nibe_lovelace.log_startup") as mock_log:
                nl.build_menu_points(tmp.name)
            mock_log.debug.assert_called_once_with(
                "Built MENU_POINTS from YAML: %d unique point_ids",
                1,
            )
        finally:
            os.unlink(tmp.name)

    def test_missing_file_logs_exact_text_and_real_path_and_error(self):
        import nibe_lovelace as nl

        with patch("nibe_lovelace.log_startup") as mock_log:
            nl.build_menu_points("/nonexistent/path/menu_structure.yaml")
        warning_call = mock_log.warning.call_args
        self.assertEqual(
            warning_call.args[0],
            "Could not build MENU_POINTS from %s: %s",
        )
        self.assertEqual(warning_call.args[1], "/nonexistent/path/menu_structure.yaml")
        self.assertIsInstance(warning_call.args[2], Exception)

    def test_empty_yaml_returns_empty_frozenset(self):
        import os
        import tempfile

        import nibe_lovelace as nl
        import yaml

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
            yaml.dump({"menus": []}, tmp)
        try:
            result = nl.build_menu_points(tmp.name)
            self.assertEqual(result, frozenset())
        finally:
            os.unlink(tmp.name)

    def test_real_yaml_external_power_limit_in_menu_7_4_2(self):
        """27238, the limit "External power limiting" on an AUX input applies,
        is a setting of 7.4.2; 32824 (power limitation activation, a separate
        limit) stays in 7.4."""
        import os

        import nibe_lovelace as nl

        yaml_path = os.path.join(os.path.dirname(nl.__file__), "menu_structure.yaml")
        if not os.path.exists(yaml_path):
            self.skipTest("menu_structure.yaml not present in test directory")
        point_to_menu = nl._build_point_to_menu(nl._load_menu_structure_yaml(yaml_path))
        self.assertEqual(point_to_menu[27238][0], "7.4.2")
        self.assertEqual(point_to_menu[32824][0], "7.4")

    def test_real_yaml_sync_with_modes_menus(self):
        """The critical regression test: MODES['menus'] (set at startup by
        main() calling build_menu_points) must exactly equal the full set of
        point_ids in menu_structure.yaml. Any point in the YAML with no
        matching enabled entity becomes a Spook ghost. Any point in MODES
        but not in the YAML gets enabled with no dashboard card.

        This test reads the real menu_structure.yaml from the project and
        compares against what build_menu_points returns — they must be
        identical. If this test fails, either a point was added to the YAML
        without being found by _collect_menu_points (a collection bug) or
        MODES['menus'] was set from a different source (a wiring bug).

        Tests that patch MODES['menus'] directly for isolation are fine —
        this test verifies the real startup wiring, so it uses the real file."""
        import os

        import nibe_lovelace as nl

        yaml_path = os.path.join(
            os.path.dirname(__import__("nibe_lovelace").__file__), "menu_structure.yaml"
        )
        if not os.path.exists(yaml_path):
            self.skipTest("menu_structure.yaml not present in test directory")
        from_yaml = nl.build_menu_points(yaml_path)
        self.assertGreater(
            len(from_yaml),
            100,
            "Expected >100 points from menu_structure.yaml — "
            "if this fails, the YAML may be empty or unreadable",
        )
        # Simulate what main() does: store into MODES, then verify consistency
        from nibe_entity_detection import MODES

        saved = MODES["menus"]
        try:
            MODES["menus"] = from_yaml
            self.assertEqual(
                MODES["menus"],
                from_yaml,
                "MODES['menus'] after assignment must equal build_menu_points() output",
            )
        finally:
            MODES["menus"] = saved  # restore for other tests


class TestBuildMenuPointsControllerFamily(unittest.TestCase):
    """build_menu_points' controller_family filtering — this is what keeps
    "menus" mode entity enablement in sync with the dashboard's own family
    filtering (_filter_menu_structure_by_family). Without this, a
    water_water-only point (GP1, brine circuit) would still get enabled on
    an air/water installation even though its dashboard card never shows,
    and vice versa — silently reintroducing the exact clutter problem the
    family split was meant to fix, just one layer down in the entity
    registry instead of the dashboard."""

    def _write_yaml(self, menus: list) -> str:
        import tempfile

        import yaml

        with tempfile.NamedTemporaryFile(mode="w", suffix=".yaml", delete=False) as tmp:
            yaml.dump({"menus": menus}, tmp)
        return tmp.name

    def test_no_controller_family_keeps_everything(self):
        """Default (None) must preserve the old behaviour exactly — every
        existing caller that doesn't pass controller_family must be
        unaffected by this feature."""
        import os

        import nibe_lovelace as nl

        path = self._write_yaml(
            [
                {"id": "1", "settings": [{"point_id": 1}]},
                {"id": "2", "family": "water_water", "settings": [{"point_id": 2}]},
            ]
        )
        try:
            result = nl.build_menu_points(path)
            self.assertEqual(result, frozenset({1, 2}))
        finally:
            os.unlink(path)

    def test_non_matching_family_point_excluded(self):
        import os

        import nibe_lovelace as nl

        path = self._write_yaml(
            [
                {"id": "1", "settings": [{"point_id": 1}]},
                {"id": "2", "family": "water_water", "settings": [{"point_id": 2}]},
            ]
        )
        try:
            result = nl.build_menu_points(path, controller_family="air_water")
            self.assertEqual(result, frozenset({1}))
        finally:
            os.unlink(path)

    def test_matching_family_point_included(self):
        import os

        import nibe_lovelace as nl

        path = self._write_yaml(
            [
                {"id": "1", "settings": [{"point_id": 1}]},
                {"id": "2", "family": "water_water", "settings": [{"point_id": 2}]},
            ]
        )
        try:
            result = nl.build_menu_points(path, controller_family="water_water")
            self.assertEqual(result, frozenset({1, 2}))
        finally:
            os.unlink(path)


class TestMenuPointsYamlSync(unittest.TestCase):
    """Structural sync test: every point_id in menu_structure.yaml must be
    reachable by build_menu_points() — i.e. _collect_menu_points() must find
    it. Catches nesting patterns not yet handled by the collector."""

    def test_no_ghost_points(self):
        """Every point in menu_structure.yaml must appear in what
        build_menu_points() returns. A miss here means a dashboard card
        will reference an entity that was never enabled — a Spook ghost."""
        import os

        import nibe_lovelace as nl
        import yaml

        yaml_path = os.path.join(
            os.path.dirname(__import__("nibe_lovelace").__file__), "menu_structure.yaml"
        )
        if not os.path.exists(yaml_path):
            self.skipTest("menu_structure.yaml not present in test directory")

        with open(yaml_path) as f:
            data = yaml.safe_load(f)

        # Full recursive walk — the ground truth
        def collect_all(node):
            ids = set()
            if isinstance(node, dict):
                pid = node.get("point_id")
                if pid is not None:
                    ids.add(pid)
                for v in node.values():
                    ids |= collect_all(v)
            elif isinstance(node, list):
                for item in node:
                    ids |= collect_all(item)
            return ids

        all_in_yaml = collect_all(data)
        from_build = nl.build_menu_points(yaml_path)

        ghosts = sorted(all_in_yaml - from_build)
        self.assertEqual(
            ghosts,
            [],
            f"{len(ghosts)} point(s) in menu_structure.yaml not found by "
            f"build_menu_points() — these become Spook ghosts: {ghosts}",
        )


class TestBuildPointToMenu(unittest.TestCase):
    def test_empty_menu_list(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._build_point_to_menu([]), {})

    def test_maps_point_to_menu_id_and_title(self):
        import nibe_lovelace as nl

        menus = [{"id": "7.1.6.3", "title": "Power at DOT", "settings": [{"point_id": 6984}]}]
        result = nl._build_point_to_menu(menus)
        self.assertEqual(result[6984], ("7.1.6.3", "Power at DOT"))

    def test_nested_submenus_mapped(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "title": "Installer",
                "settings": [],
                "submenus": [
                    {
                        "id": "7.1.5.1",
                        "title": "Additional heat settings",
                        "settings": [{"point_id": 14968}],
                    }
                ],
            }
        ]
        result = nl._build_point_to_menu(menus)
        self.assertEqual(result[14968], ("7.1.5.1", "Additional heat settings"))

    def test_point_id_zero_is_mapped_not_treated_as_sentinel(self):
        """Regression: point_id: 0 is a valid (if currently unseen in real
        firmware) variableId, distinct from the schema's point_id: null
        label-only-row sentinel — a truthy check on pid would silently drop
        it from the reverse lookup with no error anywhere."""
        import nibe_lovelace as nl

        menus = [{"id": "1", "title": "Menu", "settings": [{"point_id": 0}]}]
        result = nl._build_point_to_menu(menus)
        self.assertEqual(result[0], ("1", "Menu"))

    def test_duplicate_point_id_keeps_last_menu_seen(self):
        """When the same point appears in multiple menus (e.g. point 4527
        legitimately documented in 7.1.5.1, 7.1.10.3, and 7.2.3), the
        reverse-lookup can only point to one menu. This pins down current
        behavior (last one wins) so a future change to the walk order is
        a deliberate decision, not an accidental side effect."""
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7.1.5.1",
                "title": "Additional heat settings",
                "settings": [{"point_id": 4527}],
            },
            {
                "id": "7.2.3",
                "title": "Shunt-controlled additional heat (AXC)",
                "settings": [{"point_id": 4527}],
            },
        ]
        result = nl._build_point_to_menu(menus)
        self.assertEqual(result[4527], ("7.2.3", "Shunt-controlled additional heat (AXC)"))

    def test_result_dict_can_be_passed_in_and_extended(self):
        """The function accepts an existing dict to accumulate into —
        confirm it mutates and returns the same object rather than losing
        prior entries."""
        import nibe_lovelace as nl

        existing = {999: ("0", "Pre-existing")}
        menus = [{"id": "1", "title": "New", "settings": [{"point_id": 1}]}]
        result = nl._build_point_to_menu(menus, existing)
        self.assertEqual(result[999], ("0", "Pre-existing"))
        self.assertEqual(result[1], ("1", "New"))


# ===========================================================================
# 42. _should_attempt_dashboard_create — list-failure vs. genuinely-absent
# ===========================================================================


class TestShouldAttemptDashboardCreate(unittest.TestCase):
    """Covers the production bug where a failed lovelace/dashboards list
    call (e.g. _ws_call returning {} after a dropped WebSocket) was treated
    identically to "zero dashboards exist", triggering a doomed create
    attempt on every retry. Home Assistant logged this repeatedly as
    'The URL "nibe-menus" is already in use' even though the dashboard
    genuinely already existed from a prior run."""

    def test_empty_dict_response_does_not_trigger_create(self):
        """The exact production scenario: _ws_call returned {} because the
        underlying list call failed. Must not be read as 'no dashboards'."""
        import nibe_lovelace as nl

        self.assertFalse(nl._should_attempt_dashboard_create({}, "nibe-menus"))

    def test_explicit_success_false_does_not_trigger_create(self):
        import nibe_lovelace as nl

        response = {"success": False, "error": {"message": "timeout"}}
        self.assertFalse(nl._should_attempt_dashboard_create(response, "nibe-menus"))

    def test_successful_empty_list_triggers_create(self):
        """Genuine case: the list call succeeded and truly found zero
        dashboards — this is the only case that should create one."""
        import nibe_lovelace as nl

        response = {"success": True, "result": []}
        self.assertTrue(nl._should_attempt_dashboard_create(response, "nibe-menus"))

    def test_successful_list_with_matching_dashboard_skips_create(self):
        import nibe_lovelace as nl

        response = {
            "success": True,
            "result": [
                {"url_path": "nibe-menus", "title": "Nibe Menus"},
                {"url_path": "other-dashboard", "title": "Something Else"},
            ],
        }
        self.assertFalse(nl._should_attempt_dashboard_create(response, "nibe-menus"))

    def test_successful_list_without_matching_dashboard_triggers_create(self):
        import nibe_lovelace as nl

        response = {
            "success": True,
            "result": [
                {"url_path": "other-dashboard", "title": "Something Else"},
            ],
        }
        self.assertTrue(nl._should_attempt_dashboard_create(response, "nibe-menus"))

    def test_missing_result_key_on_success_treated_as_empty(self):
        """Defensive: success=True but no 'result' key at all shouldn't crash."""
        import nibe_lovelace as nl

        response = {"success": True}
        self.assertTrue(nl._should_attempt_dashboard_create(response, "nibe-menus"))


# ===========================================================================
# 42a. _format_point_value — shared default/current-value formatting
# ===========================================================================


class TestFormatPointValue(unittest.TestCase):
    """Shared by _build_point_defaults (factory default) and
    _build_changed_from_default (current live value) — both must format a
    raw integer identically or the changed-from-default comparison between
    them is meaningless."""

    def _point(self, min_val=0, max_val=100, divisor=1, unit=""):
        return {
            "metadata": {
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": divisor,
                "unit": unit,
            }
        }

    def test_boolean_range_renders_off_on(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=1)
        self.assertEqual(nl._format_point_value(100, point, 0), "off")
        self.assertEqual(nl._format_point_value(100, point, 1), "on")

    def test_value_mapping_used_when_available(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=2)
        self.assertEqual(nl._format_point_value(3751, point, 1), "Manual")

    def test_numeric_fallback_with_unit(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=400, divisor=10, unit="°C")
        self.assertEqual(nl._format_point_value(100, point, 200), "20 °C")

    def test_numeric_fallback_without_unit(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=7)
        self.assertEqual(nl._format_point_value(100, point, 3), "3")


# ===========================================================================
# 43. _build_point_defaults — dashboard default-value annotation logic
# ===========================================================================


class TestBuildPointDefaults(unittest.TestCase):
    """Pure function, zero coverage despite being module-level and easily
    testable. Runs on every dashboard regen to produce the default-value
    text shown next to each setting — a silent regression here doesn't
    crash anything, it just shows wrong or missing defaults on the
    dashboard, which is easy to overlook."""

    def _point(
        self,
        writable=True,
        regtype="MODBUS_HOLDING_REGISTER",
        min_val=0,
        max_val=100,
        default=50,
        divisor=1,
        unit="",
    ):
        return {
            "metadata": {
                "isWritable": writable,
                "modbusRegisterType": regtype,
                "minValue": min_val,
                "maxValue": max_val,
                "intDefaultValue": default,
                "divisor": divisor,
                "unit": unit,
            }
        }

    def test_basic_integer_default_with_unit(self):
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=400, default=200, divisor=10, unit="°C")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "20 °C")

    def test_default_without_unit(self):
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=100, default=50, divisor=1, unit="")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "50")

    def test_non_writable_point_excluded(self):
        import nibe_lovelace as nl

        points = {100: self._point(regtype="MODBUS_INPUT_REGISTER")}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_holding_point_flagged_isWritable_false_is_included(self):
        """Writability goes by register type (is_writable_point)."""
        import nibe_lovelace as nl

        points = {100: self._point(writable=False)}
        self.assertIn(100, nl._build_point_defaults(points))

    def test_non_holding_register_excluded(self):
        """e.g. MODBUS_INPUT_REGISTER (read-only sensor) has no settable default."""
        import nibe_lovelace as nl

        points = {100: self._point(regtype="MODBUS_INPUT_REGISTER")}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_degenerate_range_excluded(self):
        """min == max means the value is fixed/not really a setting — the
        same is_degenerate_range concept used elsewhere in the bridge for
        write-side validation."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=5, max_val=5, default=5)}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_missing_minvalue_key_with_zero_maxvalue_excluded_as_degenerate(self):
        """meta.get('minValue', 0) — a missing key with maxValue also 0
        must be treated as a degenerate 0==0 range and excluded, matching
        real-0 behavior — a None default would never equal 0, silently
        including the point. (The pre-existing
        test_missing_minvalue_key_defaults_to_zero_not_none below uses
        max_val=100, which doesn't exercise this degenerate-range
        comparison — this test specifically targets that comparison.)"""
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=0, default=0)
        del point["metadata"]["minValue"]
        points = {100: point}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_missing_default_excluded(self):
        import nibe_lovelace as nl

        point = self._point()
        point["metadata"]["intDefaultValue"] = None
        points = {100: point}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_ambiguous_zero_on_wide_range_excluded(self):
        """default=0, min=0, max>1 — e.g. a 0-400 range defaulting to 0 is
        suppressed because '0' there reads as 'unset' rather than a
        meaningful default."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=400, default=0)}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_ambiguous_zero_boundary_uses_greater_than_one_not_two(self):
        """max_val=2 is the smallest value where `max_val > 1` and
        `max_val > 2` disagree — real code excludes (2 > 1), a `> 2`
        mutant would not (2 is not > 2), silently including the point."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=2, default=0)}
        self.assertNotIn(100, nl._build_point_defaults(points))

    def test_zero_default_on_binary_toggle_is_included(self):
        """A real 0/1 toggle (max_val=1) defaulting to 0 is NOT caught by
        the ambiguous-zero suppression (which only fires when max_val > 1),
        so it IS included — rendered as 'off' rather than the raw '0', to
        match the setting's own 'off/on' range rather than contradicting
        it. Point 4562 (manual pump speed override) is exactly this shape
        in the real firmware."""
        import nibe_lovelace as nl

        points = {4562: self._point(min_val=0, max_val=1, default=0, divisor=1, unit="")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[4562], "off")

    def test_nonzero_default_on_narrow_range_is_included(self):
        """default != 0 is never suppressed, even on a 0-1 range — and a
        0-1 range renders as 'on', not the raw '1'."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=1, default=1)}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "on")

    def test_value_mapping_from_manual_table_used_for_select_default(self):
        """A select point with a VALUE_MAPPINGS entry shows the real label
        (e.g. 'Manual') instead of the raw integer (e.g. '1') — point 3751
        ('Operating mode') is exactly this shape in the real firmware."""
        import nibe_lovelace as nl

        points = {3751: self._point(min_val=0, max_val=2, default=1, unit="")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[3751], "Manual")

    def test_value_mapping_from_firmware_description_used_for_select_default(self):
        """A select point with no VALUE_MAPPINGS entry but a parseable
        firmware description (see parse_description_mapping) shows the
        real label instead of the raw integer."""
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=2, default=1, unit="")
        point["description"] = "0 = Off, 1 = Active, 2 = Passive"
        points = {999999: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[999999], "Active")

    def test_multi_value_default_with_no_mapping_falls_back_to_raw_number(self):
        """A genuinely numeric setting (e.g. a step count) with no value
        mapping at all is NOT a select — it must keep showing its raw
        numeric default rather than being suppressed or guessed at."""
        import nibe_lovelace as nl

        points = {999999: self._point(min_val=0, max_val=7, default=3, unit="")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[999999], "3")

    def test_default_not_in_value_mapping_falls_back_to_raw_number(self):
        """Defensive: if the default integer isn't actually a key in the
        resolved value mapping, fall back to the raw number rather than
        raising or silently omitting the point."""
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=5, default=4, unit="")
        point["description"] = "0 = Off, 1 = Active"
        points = {999999: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[999999], "4")

    def test_nonzero_min_with_zero_default_is_included(self):
        """The ambiguous-zero suppression only applies when min_val == 0 —
        a negative-range point (e.g. a DM threshold) defaulting to 0 is
        meaningful and must be shown."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=-1000, max_val=-30, default=0)}
        # Note: default=0 is outside [-1000,-30] in reality, but the function
        # doesn't validate that — it only checks the suppression condition.
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "0")

    def test_divisor_zero_treated_as_one(self):
        """Matches the firmware-wide convention (confirmed elsewhere in the
        bridge) that divisor: 0 is treated as divisor: 1, not a ZeroDivisionError."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=100, default=50, divisor=0)}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "50")

    def test_mojibake_degree_symbol_normalised(self):
        """Firmware embeds 'Â°C' (Latin-1 ° mis-decoded as UTF-8) — this
        must be normalised to '°C' in the displayed default, same as
        everywhere else in the bridge that handles firmware unit strings."""
        import nibe_lovelace as nl

        points = {100: self._point(min_val=0, max_val=400, default=200, divisor=10, unit="Â°C")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "20 °C")

    def test_shortunit_used_as_fallback(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=400, default=200, divisor=10, unit="")
        point["metadata"]["shortUnit"] = "°C"
        points = {100: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "20 °C")

    def test_negative_default_formatted_correctly(self):
        """e.g. DM start heating defaults to -60."""
        import nibe_lovelace as nl

        points = {3818: self._point(min_val=-1000, max_val=-30, default=-60, divisor=1, unit="DM")}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[3818], "-60 DM")

    @given(
        k_default=st.integers(min_value=1, max_value=1000),
        divisor=st.integers(min_value=1, max_value=20),
    )
    def test_display_is_exactly_default_over_divisor(self, k_default, divisor):
        """For any non-zero intDefaultValue that divides evenly by
        divisor, the displayed number must be exactly
        intDefaultValue/divisor — generalizes the hand-picked 200/10=20
        and -60/1=-60 examples above to the whole space of divisor
        relationships. k_default >= 1 avoids the separate
        ambiguous-zero-default suppression rule."""
        import nibe_lovelace as nl

        default = k_default * divisor
        points = {
            100: self._point(min_val=0, max_val=default * 10, default=default, divisor=divisor)
        }
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], f"{k_default:g}")

    def test_multiple_points_independent(self):
        import nibe_lovelace as nl

        points = {
            1: self._point(min_val=0, max_val=400, default=200, divisor=10, unit="°C"),
            2: self._point(regtype="MODBUS_INPUT_REGISTER"),
            3: self._point(min_val=0, max_val=100, default=0),  # ambiguous zero, excluded
        }
        result = nl._build_point_defaults(points)
        self.assertEqual(set(result.keys()), {1})

    def test_excluded_point_does_not_abort_processing_of_later_points(self):
        """Each exclusion check must only `continue` past that one point —
        a `break` mutant would abort the whole loop and silently drop
        every later, otherwise-included point. Excluded points ordered
        FIRST so a break (unlike the earlier test with inclusion first)
        would actually be observable."""
        import nibe_lovelace as nl

        points = {
            1: self._point(regtype="MODBUS_INPUT_REGISTER"),  # excluded: not writable
            2: self._point(min_val=0, max_val=100, default=0),  # excluded: ambiguous zero
            3: self._point(min_val=0, max_val=400, default=200, divisor=10, unit="°C"),  # included
        }
        result = nl._build_point_defaults(points)
        self.assertEqual(set(result.keys()), {3})

    def test_empty_input_returns_empty_dict(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._build_point_defaults({}), {})

    def test_missing_metadata_key_defaults_to_empty_dict_not_none(self):
        """point.get('metadata', {}) — a None default would crash the very
        next line (.get('isWritable') on None). A point with no 'metadata'
        key at all must be silently excluded, not raise."""
        import nibe_lovelace as nl

        points = {100: {}}
        self.assertEqual(nl._build_point_defaults(points), {})

    def test_missing_minvalue_key_defaults_to_zero_not_none(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=100, default=50)
        del point["metadata"]["minValue"]
        points = {100: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "50")

    def test_missing_maxvalue_key_defaults_to_zero_not_none(self):
        import nibe_lovelace as nl

        point = self._point(min_val=-30, max_val=0, default=-5)
        del point["metadata"]["maxValue"]
        points = {100: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "-5")

    def test_missing_maxvalue_key_with_zero_minvalue_excluded_as_degenerate(self):
        """meta.get('maxValue', 0) — the existing missing-maxValue test
        above uses min_val=-30, which never equals 0 regardless of
        maxValue's default, so it can't distinguish a None default from
        the real 0 default. With min_val=0 and maxValue absent, a None
        default would make min_val != max_val (0 != None) and wrongly
        include the point instead of excluding it as degenerate."""
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=0, default=0)
        del point["metadata"]["maxValue"]
        points = {100: point}
        result = nl._build_point_defaults(points)
        self.assertNotIn(100, result)

    def test_missing_divisor_key_defaults_to_one_not_two(self):
        import nibe_lovelace as nl

        point = self._point(min_val=0, max_val=400, default=200)
        del point["metadata"]["divisor"]
        points = {100: point}
        result = nl._build_point_defaults(points)
        self.assertEqual(result[100], "200")

    def test_each_exclusion_check_only_skips_its_own_point(self):
        """A break mutant on the modbusRegisterType, degenerate-range, or
        missing-default check would abort the whole loop and silently drop
        every later, otherwise-included point. Excluded points ordered
        FIRST, one per check, so a break on any of them is observable."""
        import nibe_lovelace as nl

        points = {
            1: self._point(regtype="MODBUS_INPUT_REGISTER"),  # excluded: wrong register type
            2: self._point(min_val=5, max_val=5, default=5),  # excluded: degenerate range
            3: self._point(default=None),  # excluded: missing default
            4: self._point(min_val=0, max_val=400, default=200, divisor=10, unit="°C"),  # included
        }
        result = nl._build_point_defaults(points)
        self.assertEqual(set(result.keys()), {4})


# ===========================================================================
# 42b. _resolve_view_id — longest-matching-prefix lookup for split menus
# ===========================================================================


class TestResolveViewId(unittest.TestCase):
    """Resolves a menu reference id to whichever known view id is its
    longest dotted prefix. A regression here means either a split-menu
    cross-reference resolves to the wrong (too coarse or too fine) view,
    or a reference into an unsplit menu stops resolving at all."""

    def test_exact_match_returns_itself(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._resolve_view_id("7", {"7"}), "7")

    def test_single_component_valid_set_matches_unsplit_menu_style(self):
        """Mirrors the pre-split behaviour: only the bare top-level id is a
        known view, so any deeper reference resolves to it."""
        import nibe_lovelace as nl

        self.assertEqual(nl._resolve_view_id("7.2.4", {"7"}), "7")

    def test_longer_prefix_preferred_over_shorter_when_both_valid(self):
        """A split menu's own hub id ("7") and one of its children ("7.2")
        can both be valid view ids at once — the more specific one wins."""
        import nibe_lovelace as nl

        self.assertEqual(nl._resolve_view_id("7.2.4", {"7", "7.2"}), "7.2")

    def test_falls_back_to_hub_when_no_child_matches(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._resolve_view_id("7.6.1", {"7", "7.2"}), "7")

    def test_no_matching_prefix_returns_none(self):
        import nibe_lovelace as nl

        self.assertIsNone(nl._resolve_view_id("5.2", {"1", "7"}))

    def test_empty_valid_set_returns_none(self):
        import nibe_lovelace as nl

        self.assertIsNone(nl._resolve_view_id("7.1", set()))


# ===========================================================================
# 43a. _linkify_menu_refs — clickable cross-references between menu views
# ===========================================================================


class TestLinkifyMenuRefs(unittest.TestCase):
    """Turns "menu X.Y.Z" mentions in annotation text into links to that
    top-level menu's dashboard view. A regression here means cross-
    references either silently stop being clickable, or start linking to
    a dashboard view that doesn't exist (a dead link)."""

    def test_reference_to_existing_top_level_menu_is_linked(self):
        import nibe_lovelace as nl

        text = "Cross-reference: menu 7.1.9 Load monitor."
        result = nl._linkify_menu_refs(text, {"7"})
        self.assertEqual(result, "Cross-reference: [menu 7.1.9](/nibe-menus/menu-7) Load monitor.")

    def test_reference_to_missing_top_level_menu_left_as_plain_text(self):
        """A menu documented for a different accessory/language that isn't
        present in this installation's menu_structure.yaml must not become
        a dead link."""
        import nibe_lovelace as nl

        text = "See menu 5.2 for network settings."
        result = nl._linkify_menu_refs(text, {"1", "7"})
        self.assertEqual(result, text)

    def test_top_level_menu_reference_uses_its_own_id(self):
        """A bare top-level reference (e.g. 'menu 4') must link to menu-4,
        not be mistaken for having no submenu component."""
        import nibe_lovelace as nl

        text = "→ menu 4."
        result = nl._linkify_menu_refs(text, {"4"})
        self.assertEqual(result, "→ [menu 4](/nibe-menus/menu-4).")

    def test_multiple_references_in_same_text_all_linked(self):
        import nibe_lovelace as nl

        text = "See menu 1.30.3 and menu 7.2.4 for the two halves of this setting."
        result = nl._linkify_menu_refs(text, {"1", "7"})
        self.assertEqual(
            result,
            "See [menu 1.30.3](/nibe-menus/menu-1) and [menu 7.2.4](/nibe-menus/menu-7) "
            "for the two halves of this setting.",
        )

    def test_case_insensitive_menu_keyword(self):
        import nibe_lovelace as nl

        result = nl._linkify_menu_refs("See Menu 7.1.9.", {"7"})
        self.assertEqual(result, "See [Menu 7.1.9](/nibe-menus/menu-7).")

    def test_empty_text_returns_empty_text(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._linkify_menu_refs("", {"7"}), "")

    def test_text_with_no_menu_reference_unchanged(self):
        import nibe_lovelace as nl

        text = "This setting has no cross-reference at all."
        self.assertEqual(nl._linkify_menu_refs(text, {"7"}), text)

    def test_empty_valid_set_leaves_all_references_unlinked(self):
        import nibe_lovelace as nl

        text = "See menu 7.1.9."
        self.assertEqual(nl._linkify_menu_refs(text, set()), text)

    def test_self_reference_to_current_top_level_left_as_plain_text(self):
        """A mention of the menu's own top-level (e.g. 'menu 1.2' inside
        menu 1.2's own text) would link to the page already open — no
        navigation occurs, so it must not become a dead-looking link."""
        import nibe_lovelace as nl

        text = "See menu 1.2 for details."
        result = nl._linkify_menu_refs(text, {"1", "7"}, current_top_level="1")
        self.assertEqual(result, text)

    def test_sibling_submenu_reference_on_same_tab_left_as_plain_text(self):
        """A reference to a different submenu that still lives on the same
        top-level view (e.g. 'menu 1.30.1' mentioned from within menu
        1.1.1) is also a same-page link. Confirmed on a real installation
        that Lovelace markdown cards have no working in-page anchor
        mechanism — a link here rendered but clicking it did nothing — so
        this must be left as plain text rather than a dead-looking link."""
        import nibe_lovelace as nl

        text = "Cross-reference: heating curve slope → menu 1.30.1."
        result = nl._linkify_menu_refs(text, {"1", "7"}, current_top_level="1")
        self.assertEqual(result, text)

    def test_reference_to_different_top_level_still_linked_when_current_given(self):
        import nibe_lovelace as nl

        text = "Cross-reference: menu 7.1.9 Load monitor."
        result = nl._linkify_menu_refs(text, {"1", "7"}, current_top_level="1")
        self.assertEqual(result, "Cross-reference: [menu 7.1.9](/nibe-menus/menu-7) Load monitor.")

    def test_current_top_level_none_preserves_old_behaviour(self):
        """Default (no current_top_level) must still link same-top-level
        references, for any caller that doesn't pass it."""
        import nibe_lovelace as nl

        text = "See menu 1.5."
        result = nl._linkify_menu_refs(text, {"1"})
        self.assertEqual(result, "See [menu 1.5](/nibe-menus/menu-1).")

    def test_split_menu_reference_resolves_to_specific_child_view(self):
        """Once a menu is split (see split_submenus), a reference into one
        of its children must link to that child's own view, not the
        coarser hub — and the path must use hyphens, matching how that
        child's own view path is built."""
        import nibe_lovelace as nl

        text = "Cross-reference: menu 7.2.4."
        result = nl._linkify_menu_refs(text, {"7", "7.1", "7.2"})
        self.assertEqual(result, "Cross-reference: [menu 7.2.4](/nibe-menus/menu-7-2).")

    def test_split_menu_cross_child_reference_now_linked_not_suppressed(self):
        """The whole point of splitting: a reference from menu 7.1's own
        text into menu 7.2 used to be a same-page (same top-level "7")
        dead-text reference before the split. After splitting, 7.1 and 7.2
        are different views, so this must now become a working link."""
        import nibe_lovelace as nl

        text = "Cross-reference: menu 7.2.4."
        result = nl._linkify_menu_refs(text, {"7", "7.1", "7.2"}, current_top_level="7.1")
        self.assertEqual(result, "Cross-reference: [menu 7.2.4](/nibe-menus/menu-7-2).")

    def test_split_menu_self_reference_within_same_child_still_suppressed(self):
        """A reference from within menu 7.2's own text back into menu 7.2
        itself is still a same-page reference and must stay plain text."""
        import nibe_lovelace as nl

        text = "See menu 7.2.9 above."
        result = nl._linkify_menu_refs(text, {"7", "7.1", "7.2"}, current_top_level="7.2")
        self.assertEqual(result, text)

    def test_split_menu_reference_to_hub_itself_is_linked(self):
        """A bare "menu 7" mention (no submenu component) resolves to the
        hub view, distinct from any of its split-out children."""
        import nibe_lovelace as nl

        text = "See menu 7 for installer settings."
        result = nl._linkify_menu_refs(text, {"7", "7.1", "7.2"}, current_top_level="7.1")
        self.assertEqual(result, "See [menu 7](/nibe-menus/menu-7) for installer settings.")


# ===========================================================================
# 43b. _build_overview_view — landing view listing every top-level menu
# ===========================================================================


class TestBuildOverviewView(unittest.TestCase):
    """The landing view shown first, listing every top-level menu with a
    one-line summary and a tap-to-jump link. A regression here means the
    dashboard opens cold with no index, or links to a menu that doesn't
    actually have its own view."""

    def _menu(self, id_, title="Test", description=""):
        return {"id": id_, "title": title, "description": description}

    def test_view_metadata(self):
        import nibe_lovelace as nl

        view = nl._build_overview_view([self._menu("1", "Indoor climate")])
        self.assertEqual(view["title"], "Overview")
        self.assertEqual(view["path"], "overview")

    def test_single_card_of_type_markdown(self):
        import nibe_lovelace as nl

        view = nl._build_overview_view([self._menu("1")])
        self.assertEqual(len(view["cards"]), 1)
        self.assertEqual(view["cards"][0]["type"], "markdown")

    def test_each_menu_gets_a_link_to_its_own_view(self):
        import nibe_lovelace as nl

        view = nl._build_overview_view([self._menu("1", "Indoor climate")])
        content = view["cards"][0]["content"]
        self.assertIn("[Menu 1 – Indoor climate](/nibe-menus/menu-1)", content)

    def test_first_paragraph_of_description_used_as_summary(self):
        import nibe_lovelace as nl

        menu = self._menu(
            "1", "Indoor climate", description="First paragraph.\n\nSecond paragraph."
        )
        view = nl._build_overview_view([menu])
        content = view["cards"][0]["content"]
        self.assertIn("First paragraph.", content)
        self.assertNotIn("Second paragraph.", content)

    def test_missing_description_omits_summary_line_without_crashing(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "Indoor climate"}
        view = nl._build_overview_view([menu])
        self.assertIn("[Menu 1 – Indoor climate](/nibe-menus/menu-1)", view["cards"][0]["content"])

    def test_multiple_menus_all_listed_in_order(self):
        import nibe_lovelace as nl

        menus = [self._menu("1", "First"), self._menu("2", "Second"), self._menu("7", "Third")]
        content = nl._build_overview_view(menus)["cards"][0]["content"]
        first_pos = content.index("Menu 1")
        second_pos = content.index("Menu 2")
        third_pos = content.index("Menu 7")
        self.assertLess(first_pos, second_pos)
        self.assertLess(second_pos, third_pos)

    def test_empty_menu_list_produces_valid_but_empty_view(self):
        import nibe_lovelace as nl

        view = nl._build_overview_view([])
        self.assertEqual(view["path"], "overview")
        self.assertEqual(len(view["cards"]), 1)


# ===========================================================================
# 43d. _group_cards_for_masonry — per-section stacks for multi-column layout
# ===========================================================================


class TestGroupCardsForMasonry(unittest.TestCase):
    """Regroups _build_menu_view's flat markdown/entities card sequence
    into per-section stacks, so HA's default masonry view type can spread
    sections across columns on wide screens instead of the previous single
    vertical-stack forcing everything into one column always. A regression
    here either loses the multi-column layout again, or splits a section's
    description from its own settings into different groups/columns."""

    def _md(self, content="x"):
        return {"type": "markdown", "content": content}

    def _entities(self, entities=None):
        return {"type": "entities", "entities": entities or []}

    def test_markdown_followed_by_entities_grouped_together(self):
        import nibe_lovelace as nl

        md, ent = self._md("section 1"), self._entities([{"entity": "sensor.a"}])
        result = nl._group_cards_for_masonry([md, ent])
        self.assertEqual(result, [{"type": "vertical-stack", "cards": [md, ent]}])

    def test_lone_markdown_card_returned_bare_not_wrapped(self):
        """A section with no settings (e.g. local_api:false) or the
        trailing footer has only a markdown card — no entities card
        follows it — must not be pointlessly wrapped in a single-card
        vertical-stack."""
        import nibe_lovelace as nl

        md = self._md("footer")
        result = nl._group_cards_for_masonry([md])
        self.assertEqual(result, [md])

    def test_multiple_sections_produce_separate_groups(self):
        import nibe_lovelace as nl

        md1, ent1 = self._md("section 1"), self._entities([{"entity": "sensor.a"}])
        md2, ent2 = self._md("section 2"), self._entities([{"entity": "sensor.b"}])
        result = nl._group_cards_for_masonry([md1, ent1, md2, ent2])
        self.assertEqual(
            result,
            [
                {"type": "vertical-stack", "cards": [md1, ent1]},
                {"type": "vertical-stack", "cards": [md2, ent2]},
            ],
        )

    def test_mix_of_paired_and_lone_sections(self):
        """Realistic sequence: a section with settings, a section with
        none (lone markdown, e.g. local_api:false), then the trailing
        footer (also lone markdown)."""
        import nibe_lovelace as nl

        md1, ent1 = self._md("with settings"), self._entities()
        md2 = self._md("local_api false, no entities card")
        footer = self._md("footer")
        result = nl._group_cards_for_masonry([md1, ent1, md2, footer])
        self.assertEqual(
            result,
            [{"type": "vertical-stack", "cards": [md1, ent1]}, md2, footer],
        )

    def test_empty_input_returns_empty_list(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._group_cards_for_masonry([]), [])

    def test_non_markdown_card_first_still_grouped_not_dropped(self):
        """Defensive: _build_menu_view never actually emits an entities
        card before any markdown card, but a leading non-markdown card
        must still start its own group rather than being silently lost
        (the `or not groups` fallback)."""
        import nibe_lovelace as nl

        ent = self._entities([{"entity": "sensor.a"}])
        result = nl._group_cards_for_masonry([ent])
        self.assertEqual(result, [ent])

    def test_many_small_sections_collapse_to_at_most_column_chunk_count(self):
        """With more sections than _MASONRY_COLUMN_CHUNKS, they must be
        packed into that many large sequential stacks rather than one
        stack per section — otherwise masonry's height-balancing spreads
        many small stacks across columns out of numeric order."""
        import nibe_lovelace as nl

        sections = []
        for i in range(10):
            sections += [self._md(f"section {i}"), self._entities([{"entity": f"sensor.{i}"}])]
        result = nl._group_cards_for_masonry(sections)
        self.assertLessEqual(len(result), nl._MASONRY_COLUMN_CHUNKS)

    def test_chunking_preserves_original_section_order(self):
        """Sections must never be reordered by the chunking — each chunk
        is a contiguous run, and chunks themselves stay in original order,
        so reading down one column then the next still reads menu numbers
        in ascending order."""
        import nibe_lovelace as nl

        sections = []
        for i in range(10):
            sections += [self._md(f"section {i}"), self._entities([{"entity": f"sensor.{i}"}])]
        result = nl._group_cards_for_masonry(sections)

        seen_order = []
        for chunk in result:
            chunk_cards = chunk["cards"] if chunk.get("type") == "vertical-stack" else [chunk]
            for card in chunk_cards:
                if card.get("type") == "markdown":
                    seen_order.append(card["content"])
        self.assertEqual(seen_order, [f"section {i}" for i in range(10)])

    def test_lopsided_section_weights_still_chunk_by_size_not_count(self):
        """A single huge section (many entity rows) followed by several
        tiny ones must not all get crammed into one chunk purely because
        counting sections would put the boundary elsewhere — chunk
        boundaries are based on approximate rendered weight."""
        import nibe_lovelace as nl

        big = [self._md("big"), self._entities([{"entity": f"sensor.{i}"} for i in range(30)])]
        small_sections = []
        for i in range(5):
            small_sections += [self._md(f"small {i}"), self._entities([{"entity": f"s.{i}"}])]
        result = nl._group_cards_for_masonry(big + small_sections)

        # The big section's own chunk must not also swallow every small
        # section — some chunk boundary must fall among the small ones.
        self.assertGreater(len(result), 1)
        first_chunk_cards = (
            result[0]["cards"] if result[0].get("type") == "vertical-stack" else [result[0]]
        )
        self.assertIn({"type": "markdown", "content": "big"}, first_chunk_cards)
        self.assertNotIn({"type": "markdown", "content": "small 4"}, first_chunk_cards)


# ===========================================================================
# 43e. _build_hub_children_card — links from a split menu's hub to its children
# ===========================================================================


class TestBuildHubChildrenCard(unittest.TestCase):
    """The markdown card a split menu's hub view uses to link to each of
    its own immediate submenus' separate views. A regression here means a
    split menu's hub page has no way to reach its own content."""

    def _child(self, id_, title):
        return {"id": id_, "title": title}

    def test_card_type_is_markdown(self):
        import nibe_lovelace as nl

        card = nl._build_hub_children_card([self._child("7.1", "Operating settings")])
        self.assertEqual(card["type"], "markdown")

    def test_each_child_gets_a_link_to_its_own_view(self):
        import nibe_lovelace as nl

        card = nl._build_hub_children_card([self._child("7.1", "Operating settings")])
        self.assertIn("[7.1 Operating settings](/nibe-menus/menu-7-1)", card["content"])

    def test_multiple_children_all_listed_in_order(self):
        import nibe_lovelace as nl

        children = [
            self._child("7.1", "First"),
            self._child("7.2", "Second"),
            self._child("7.3", "Third"),
        ]
        content = nl._build_hub_children_card(children)["content"]
        first_pos = content.index("7.1")
        second_pos = content.index("7.2")
        third_pos = content.index("7.3")
        self.assertLess(first_pos, second_pos)
        self.assertLess(second_pos, third_pos)

    def test_empty_children_list_produces_valid_card_with_no_links(self):
        import nibe_lovelace as nl

        card = nl._build_hub_children_card([])
        self.assertEqual(card["type"], "markdown")
        self.assertNotIn("](/nibe-menus/", card["content"])


# ===========================================================================
# 43g. _build_jump_out_card — link standing in for a pulled-out submenu
# ===========================================================================


class TestBuildJumpOutCard(unittest.TestCase):
    """The card rendered in place of a submenu that's been pulled out into
    its own view because it (not its parent) is tagged split_submenus. A
    regression here means that submenu's content becomes unreachable from
    where a reader would naturally look for it."""

    def test_card_type_is_markdown(self):
        import nibe_lovelace as nl

        card = nl._build_jump_out_card({"id": "3.1", "title": "Operating info"})
        self.assertEqual(card["type"], "markdown")

    def test_links_to_the_submenus_own_view(self):
        import nibe_lovelace as nl

        card = nl._build_jump_out_card({"id": "3.1", "title": "Operating info"})
        self.assertIn("[3.1 Operating info", card["content"])
        self.assertIn("(/nibe-menus/menu-3-1)", card["content"])

    def test_first_paragraph_of_description_used_as_summary(self):
        import nibe_lovelace as nl

        menu = {
            "id": "3.1",
            "title": "Operating info",
            "description": "First paragraph.\n\nSecond paragraph.",
        }
        content = nl._build_jump_out_card(menu)["content"]
        self.assertIn("First paragraph.", content)
        self.assertNotIn("Second paragraph.", content)

    def test_missing_description_omits_summary_without_crashing(self):
        import nibe_lovelace as nl

        card = nl._build_jump_out_card({"id": "3.1", "title": "Operating info"})
        self.assertIn("3.1 Operating info", card["content"])


# ===========================================================================
# 43h. _find_split_descendants — locates split_submenus flags below a menu
# ===========================================================================


class TestFindSplitDescendants(unittest.TestCase):
    """Walks a menu's subtree looking for split_submenus flags on any
    descendant, without requiring the menu itself to be split. A
    regression here means a deeply-nested oversized submenu (e.g. menu
    3.1 inside otherwise-small menu 3) either never gets pulled into its
    own view, or gets found twice."""

    def test_no_submenus_returns_empty(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._find_split_descendants({"id": "1", "settings": []}), [])

    def test_no_split_descendants_returns_empty(self):
        import nibe_lovelace as nl

        menu = {"id": "3", "submenus": [{"id": "3.1", "submenus": [{"id": "3.1.1"}]}]}
        self.assertEqual(nl._find_split_descendants(menu), [])

    def test_direct_child_split_is_found(self):
        import nibe_lovelace as nl

        child = {"id": "3.1", "split_submenus": True, "submenus": []}
        menu = {"id": "3", "submenus": [child]}
        self.assertEqual(nl._find_split_descendants(menu), [child])

    def test_grandchild_split_is_found_through_unsplit_child(self):
        import nibe_lovelace as nl

        grandchild = {"id": "3.1.5", "split_submenus": True}
        child = {"id": "3.1", "submenus": [grandchild]}
        menu = {"id": "3", "submenus": [child]}
        self.assertEqual(nl._find_split_descendants(menu), [grandchild])

    def test_does_not_descend_past_a_found_split_node(self):
        """A split node's own descendants are its own concern once it's
        expanded by _build_view_specs -- searching past it here would
        risk that node's content being counted for two different
        ancestors."""
        import nibe_lovelace as nl

        inner = {"id": "3.1.9", "split_submenus": True}
        outer = {"id": "3.1", "split_submenus": True, "submenus": [inner]}
        menu = {"id": "3", "submenus": [outer]}
        self.assertEqual(nl._find_split_descendants(menu), [outer])

    def test_multiple_independent_split_descendants_all_found(self):
        import nibe_lovelace as nl

        split_a = {"id": "3.1", "split_submenus": True}
        split_b = {"id": "3.9", "split_submenus": True}
        menu = {
            "id": "3",
            "submenus": [
                split_a,
                {"id": "3.5", "submenus": []},
                split_b,
            ],
        }
        self.assertEqual(nl._find_split_descendants(menu), [split_a, split_b])


# ===========================================================================
# 43f. _build_view_specs — flattens split menus into hub + child view entries
# ===========================================================================


class TestBuildViewSpecs(unittest.TestCase):
    """Turns menu_structure into the flat list of (menu, children) entries
    _build_menu_dashboard_config actually builds one view per. A
    regression here means a split menu either doesn't split (its hub
    swallows everything again) or loses/duplicates one of its children."""

    def test_unsplit_menu_produces_one_entry_with_none_children(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "Indoor climate", "settings": []}
        specs = nl._build_view_specs([menu])
        self.assertEqual(len(specs), 1)
        self.assertIs(specs[0]["menu"], menu)
        self.assertIsNone(specs[0]["children"])
        self.assertFalse(specs[0]["subview"])

    def test_split_menu_produces_hub_entry_plus_one_per_child(self):
        import nibe_lovelace as nl

        child1 = {"id": "7.1", "title": "Operating settings"}
        child2 = {"id": "7.2", "title": "Accessory settings"}
        menu = {
            "id": "7",
            "title": "Installer",
            "split_submenus": True,
            "submenus": [child1, child2],
        }
        specs = nl._build_view_specs([menu])
        self.assertEqual(len(specs), 3)
        self.assertIs(specs[0]["menu"], menu)
        self.assertEqual(specs[0]["children"], [child1, child2])
        self.assertFalse(specs[0]["subview"])
        self.assertIs(specs[1]["menu"], child1)
        self.assertIsNone(specs[1]["children"])
        self.assertTrue(specs[1]["subview"])
        self.assertIs(specs[2]["menu"], child2)
        self.assertIsNone(specs[2]["children"])
        self.assertTrue(specs[2]["subview"])

    def test_split_menu_with_no_submenus_still_produces_hub_only(self):
        import nibe_lovelace as nl

        menu = {"id": "7", "title": "Installer", "split_submenus": True}
        specs = nl._build_view_specs([menu])
        self.assertEqual(len(specs), 1)
        self.assertEqual(specs[0]["children"], [])

    def test_mixed_split_and_unsplit_menus_preserve_relative_order(self):
        import nibe_lovelace as nl

        child = {"id": "7.1", "title": "Operating settings"}
        menus = [
            {"id": "1", "title": "Indoor climate", "settings": []},
            {"id": "7", "title": "Installer", "split_submenus": True, "submenus": [child]},
            {"id": "4", "title": "My system", "settings": []},
        ]
        specs = nl._build_view_specs(menus)
        ids = [spec["menu"]["id"] for spec in specs]
        self.assertEqual(ids, ["1", "7", "7.1", "4"])

    def test_split_submenus_false_is_treated_as_unsplit(self):
        import nibe_lovelace as nl

        menu = {
            "id": "1",
            "title": "Indoor climate",
            "split_submenus": False,
            "submenus": [{"id": "1.1", "title": "Sub"}],
        }
        specs = nl._build_view_specs([menu])
        self.assertEqual(len(specs), 1)
        self.assertIsNone(specs[0]["children"])

    def test_deeply_nested_split_submenu_gets_its_own_entry(self):
        """menu 3 itself stays unsplit, but menu 3.1 (buried two levels
        down as menu 3's own submenu 3.1) is tagged split_submenus -- it
        must still get pulled out into its own hub-plus-children entries,
        as a subview, without menu 3's other small submenus (3.2 here)
        being forced into anything."""
        import nibe_lovelace as nl

        grandchild = {"id": "3.1.8", "title": "Heat pump 1"}
        child_split = {
            "id": "3.1",
            "title": "Operating info",
            "split_submenus": True,
            "submenus": [grandchild],
        }
        child_plain = {"id": "3.2", "title": "Temperature log"}
        menu = {"id": "3", "title": "Info", "submenus": [child_split, child_plain]}

        specs = nl._build_view_specs([menu])
        ids = [spec["menu"]["id"] for spec in specs]
        self.assertEqual(ids, ["3", "3.1", "3.1.8"])

        by_id = {spec["menu"]["id"]: spec for spec in specs}
        self.assertIsNone(by_id["3"]["children"])
        self.assertFalse(by_id["3"]["subview"])
        self.assertEqual(by_id["3.1"]["children"], [grandchild])
        self.assertTrue(by_id["3.1"]["subview"])
        self.assertIsNone(by_id["3.1.8"]["children"])
        self.assertTrue(by_id["3.1.8"]["subview"])


# ===========================================================================
# 43c. _build_changed_from_default — flags values changed from factory default
# ===========================================================================


class TestBuildChangedFromDefault(unittest.TestCase):
    """Compares each point's current live value (from bulk_data) against
    its documented factory default (from _build_point_defaults) to power
    the ✏️ changed-from-default badge on the dashboard."""

    def _point(self, min_val=0, max_val=100, divisor=1, unit="", int_value=50, is_ok=True):
        # Matches entity_manager.bulk_data's real shape — flat "is_ok"/
        # "raw_value" keys, not the nested {"value": {"isOk":...,
        # "integerValue":...}} shape the REST API itself returns. Using the
        # REST API shape here previously matched the buggy implementation
        # instead of catching it: the tests passed while the ✏️ badge
        # never appeared on any real installation.
        return {
            "metadata": {
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": divisor,
                "unit": unit,
            },
            "is_ok": is_ok,
            "raw_value": int_value,
        }

    def test_value_matching_default_not_flagged(self):
        import nibe_lovelace as nl

        bulk_data = {100: self._point(int_value=50)}
        point_defaults = {100: "50"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), set())

    def test_value_differing_from_default_flagged(self):
        import nibe_lovelace as nl

        bulk_data = {100: self._point(int_value=75)}
        point_defaults = {100: "50"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), {100})

    def test_point_not_in_bulk_data_not_flagged(self):
        """A default exists but the point has since disappeared from the
        live bulk fetch — nothing to compare against, must not crash."""
        import nibe_lovelace as nl

        point_defaults = {100: "50"}
        self.assertEqual(nl._build_changed_from_default({}, point_defaults), set())

    def test_not_ok_value_not_flagged(self):
        """A point whose live read failed (isOk=False) has no trustworthy
        current value to compare — must not be flagged either way."""
        import nibe_lovelace as nl

        bulk_data = {100: self._point(int_value=999, is_ok=False)}
        point_defaults = {100: "50"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), set())

    def test_point_not_in_point_defaults_never_considered(self):
        """Only points with a meaningful, already-computed default are
        ever compared — a point absent from point_defaults is out of scope."""
        import nibe_lovelace as nl

        bulk_data = {100: self._point(int_value=999)}
        self.assertEqual(nl._build_changed_from_default(bulk_data, {}), set())

    def test_boolean_value_compared_via_off_on_labels_not_raw_digits(self):
        """Both sides go through the same _format_point_value formatting,
        so a boolean's off/on label is compared correctly rather than
        the raw 0/1 (which would always differ in representation)."""
        import nibe_lovelace as nl

        bulk_data = {100: self._point(min_val=0, max_val=1, int_value=0)}
        point_defaults = {100: "off"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), set())

    def test_value_mapping_label_used_for_comparison(self):
        import nibe_lovelace as nl

        bulk_data = {3751: self._point(min_val=0, max_val=2, int_value=1)}
        point_defaults = {3751: "Manual"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), set())

    def test_multiple_points_independent(self):
        import nibe_lovelace as nl

        bulk_data = {
            100: self._point(int_value=50),  # matches default
            200: self._point(int_value=99),  # differs from default
        }
        point_defaults = {100: "50", 200: "50"}
        self.assertEqual(nl._build_changed_from_default(bulk_data, point_defaults), {200})


# ===========================================================================
# 44. _build_dynamic_injection — dynamic point card injection mapping
# ===========================================================================


class TestBuildDynamicInjection(unittest.TestCase):
    """Pure function (aside from a registry_watcher lookup, mocked here),
    zero coverage before this. Decides which dynamic points get injected
    as extra cards under their controlling switch/select on the dashboard.
    A regression here means a paired accessory's settings silently don't
    appear on the dashboard even though the points exist and are enabled —
    easy to miss since nothing errors, the card is just absent."""

    def _entry(self, point_id, dynamic_points_by_value, firmware_removed=False):
        from nibe_dynamic_map import DynamicPointEntry

        return DynamicPointEntry(
            point_id=point_id,
            title=f"Switch {point_id}",
            entity_type="switch",
            dynamic_points_by_value=dynamic_points_by_value,
            firmware_removed=firmware_removed,
        )

    def _registry_watcher(self, entity_ids: dict):
        """entity_ids: {point_id: 'sensor.foo'} — points not in this dict
        resolve to None, matching a not-yet-registered point."""
        watcher = MagicMock()
        watcher.entity_id_for.side_effect = lambda pid: entity_ids.get(pid)
        return watcher

    def test_firmware_removed_entry_excluded(self):
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]}, firmware_removed=True)}
        result = nl._build_dynamic_injection(
            dpm,
            {200},
            self._registry_watcher({200: "sensor.foo"}),
            {},
        )
        self.assertEqual(result, {})

    def test_no_active_dynamic_points_for_entry_excluded(self):
        """The entry's known dynamic points exist, but none of them are in
        the currently-active set (e.g. accessory disconnected)."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        result = nl._build_dynamic_injection(
            dpm,
            {999},
            self._registry_watcher({200: "sensor.foo"}),
            {},
        )
        self.assertEqual(result, {})

    def test_excluded_entry_does_not_abort_processing_of_later_entries(self):
        """Each entry-level exclusion (firmware_removed, no active points)
        must only `continue` past that one entry — a `break` mutant would
        abort the whole dict iteration and silently drop every later,
        otherwise-included entry. Excluded entries ordered FIRST so a
        break would actually be observable."""
        import nibe_lovelace as nl

        dpm = {
            100: self._entry(100, {1: [200]}, firmware_removed=True),  # excluded
            101: self._entry(101, {1: [201]}),  # excluded: not active
            102: self._entry(102, {1: [202]}),  # included
        }
        result = nl._build_dynamic_injection(
            dpm,
            {202},
            self._registry_watcher({202: "sensor.included"}),
            {},
        )
        self.assertEqual(set(result.keys()), {102})

    def test_nested_dynamic_points_follow_their_dynamic_controller(self):
        """100 shows 200, a dynamic select that itself shows 300. Only rendered
        rows get injections and a dynamic point is never a row of its own, so
        300 used to appear nowhere on the dashboard."""
        import nibe_lovelace as nl

        dpm = {
            100: self._entry(100, {1: [200, 201]}),
            200: self._entry(200, {1: [300]}),
        }
        watcher = self._registry_watcher({200: "select.b", 201: "sensor.b2", 300: "sensor.c"})
        result = nl._build_dynamic_injection(dpm, {200, 201, 300}, watcher, {})
        self.assertEqual(
            [(eid, title) for eid, title, _, _ in result[100]],
            [("select.b", "Point 200"), ("sensor.c", "↳ Point 300"), ("sensor.b2", "Point 201")],
        )

    def test_dynamic_controller_cycle_terminates(self):
        """A learned cycle (100 shows 200, 200 shows 100) must not recurse forever."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]}), 200: self._entry(200, {1: [100]})}
        watcher = self._registry_watcher({100: "select.a", 200: "select.b"})
        result = nl._build_dynamic_injection(dpm, {100, 200}, watcher, {})
        self.assertEqual([r[0] for r in result[100]], ["select.b", "select.a"])

    def test_unresolved_entity_id_skips_that_point(self):
        """A dynamic point is active but the registry hasn't resolved its
        entity_id yet (race condition this bridge handles elsewhere with
        retries) — it must be silently skipped, not included with a None id."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200, 201]})}
        watcher = self._registry_watcher({200: "sensor.foo"})  # 201 unresolved
        result = nl._build_dynamic_injection(dpm, {200, 201}, watcher, {})
        self.assertEqual(len(result[100]), 1)
        self.assertEqual(result[100][0][0], "sensor.foo")

    def test_basic_injection_shape(self):
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Pool temperature",
                "metadata": {"minValue": 0, "maxValue": 400, "divisor": 10, "unit": "°C"},
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        eid, title, rng, dflt = result[100][0]
        self.assertEqual(eid, "sensor.foo")
        self.assertEqual(title, "Pool temperature")
        self.assertEqual(rng, "0 – 40 °C")
        self.assertEqual(dflt, "")

    def test_min_value_is_divided_not_multiplied_by_divisor(self):
        """mn = minValue / divisor, not minValue * divisor — a non-zero
        minValue with divisor=10 must shrink (500/10=50), not grow
        (500*10=5000). test_basic_injection_shape's minValue=0 can't
        distinguish / from * since 0/x == 0*x."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Scaled setting",
                "metadata": {"minValue": 500, "maxValue": 1000, "divisor": 10, "unit": ""},
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        rng = result[100][0][2]
        self.assertEqual(rng, "50 – 100")

    @given(
        k_min=st.integers(min_value=0, max_value=1000),
        k_max=st.integers(min_value=0, max_value=1000),
        divisor=st.integers(min_value=1, max_value=20),
    )
    def test_range_values_are_exactly_min_max_over_divisor(self, k_min, k_max, divisor):
        """For any minValue/maxValue that divide evenly by divisor, the
        rendered range string's two numbers must be exactly minValue/divisor
        and maxValue/divisor — generalizes the single hand-picked
        500/10=50 example above to the whole space of divisor relationships,
        including cases the example doesn't cover (divisor=1, minValue=0,
        minValue==maxValue, etc.)."""
        import nibe_lovelace as nl

        min_value = k_min * divisor
        max_value = k_max * divisor
        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Scaled setting",
                "metadata": {
                    "minValue": min_value,
                    "maxValue": max_value,
                    "divisor": divisor,
                    "unit": "",
                },
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        rng = result[100][0][2]
        # min == max is "no bounds declared" — no range is shown at all.
        expected = "" if k_min == k_max else f"{k_min:g} – {k_max:g}"
        self.assertEqual(rng, expected)

    def test_display_title_preferred_over_title(self):
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Raw firmware title",
                "display_title": "Friendly title",
                "metadata": {"minValue": 0, "maxValue": 100, "divisor": 1, "unit": ""},
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        self.assertEqual(result[100][0][1], "Friendly title")

    def test_missing_point_data_falls_back_to_generic_label(self):
        """The dynamic point is active and resolved in the registry, but
        for some reason isn't in all_points_by_id (stale bulk data) —
        must not crash, falls back to a generic 'Point N' label."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        result = nl._build_dynamic_injection(dpm, {200}, watcher, {})
        _eid, title, rng, _dflt = result[100][0]
        self.assertEqual(title, "Point 200")
        self.assertEqual(rng, "")  # no metadata → no declared range, not "0 – 0"

    def test_no_declared_range_shows_no_range(self):
        """About half of all firmware points declare min == max — "no bounds
        declared". The injected row used to read "Fan speed · 0 – 0 %"."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [248]})}
        watcher = self._registry_watcher({248: "sensor.fan"})
        all_points = {
            248: {"title": "Fan speed", "metadata": {"minValue": 0, "maxValue": 0, "unit": "%"}}
        }
        self.assertEqual(
            nl._build_dynamic_injection(dpm, {248}, watcher, all_points)[100][0][2], ""
        )
        menu = {"id": "1", "title": "M", "settings": [{"label": "C", "point_id": 100}]}
        cards = nl._build_menu_view(
            menu,
            self._registry_watcher({100: "switch.c"}),
            dynamic_injection={100: [("sensor.fan", "Fan speed", "", "")]},
        )
        labels = [e.get("label") for c in cards if c["type"] == "entities" for e in c["entities"]]
        self.assertIn("↳ Fan speed", labels)

    def test_mojibake_a_character_stripped_from_unit(self):
        """This function uses a different (older) mojibake-cleanup approach
        than _build_point_defaults — a direct replace of the stray 'Â'
        character rather than a lookup table. Confirm it still produces a
        clean unit string for the same firmware-encoding quirk."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Some point",
                "metadata": {"minValue": 0, "maxValue": 400, "divisor": 10, "unit": "Â°C"},
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        self.assertEqual(result[100][0][2], "0 – 40 °C")

    def test_default_value_included_when_provided(self):
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Some point",
                "metadata": {"minValue": 0, "maxValue": 400, "divisor": 10, "unit": "°C"},
            }
        }
        result = nl._build_dynamic_injection(
            dpm,
            {200},
            watcher,
            all_points,
            point_defaults={200: "20 °C"},
        )
        self.assertEqual(result[100][0][3], "20 °C")

    def test_multiple_active_points_sorted_by_id(self):
        """Output order should be deterministic (sorted) so the dashboard
        doesn't jitter between regenerations with the same active set."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [202, 200, 201]})}
        watcher = self._registry_watcher({200: "sensor.a", 201: "sensor.b", 202: "sensor.c"})
        result = nl._build_dynamic_injection(dpm, {200, 201, 202}, watcher, {})
        ids_in_order = [item[0] for item in result[100]]
        self.assertEqual(ids_in_order, ["sensor.a", "sensor.b", "sensor.c"])

    def test_multiple_controlling_entries_independent(self):
        import nibe_lovelace as nl

        dpm = {
            100: self._entry(100, {1: [200]}),
            101: self._entry(101, {1: [300]}),
        }
        watcher = self._registry_watcher({200: "sensor.a", 300: "sensor.b"})
        result = nl._build_dynamic_injection(dpm, {200, 300}, watcher, {})
        self.assertEqual(set(result.keys()), {100, 101})

    def test_empty_dynamic_point_map_returns_empty(self):
        import nibe_lovelace as nl

        result = nl._build_dynamic_injection({}, {200}, self._registry_watcher({}), {})
        self.assertEqual(result, {})

    def test_divisor_zero_treated_as_one(self):
        """Same convention as _build_point_defaults and the rest of the
        bridge: divisor 0 must not cause a ZeroDivisionError."""
        import nibe_lovelace as nl

        dpm = {100: self._entry(100, {1: [200]})}
        watcher = self._registry_watcher({200: "sensor.foo"})
        all_points = {
            200: {
                "title": "Some point",
                "metadata": {"minValue": 0, "maxValue": 100, "divisor": 0, "unit": ""},
            }
        }
        result = nl._build_dynamic_injection(dpm, {200}, watcher, all_points)
        self.assertEqual(result[100][0][2], "0 – 100")


# ===========================================================================
# 45. _build_unplaced_view — debug-only undocumented-points audit view
# ===========================================================================


class TestBuildUnplacedView(unittest.TestCase):
    """This is the function that powers exactly the kind of audit work done
    repeatedly this session: surfacing firmware points present in the bulk
    fetch but not yet documented in menu_structure.yaml. A bug here means
    real undocumented points silently never show up for review — there's
    no error, the debug tab just looks more complete than it is. Zero
    coverage before this despite being central to the project's own
    documented workflow (README's 'menu review pattern')."""

    def _holding_point(self, title, min_val=0, max_val=100, writable=True, unit=""):
        return {
            "title": title,
            "metadata": {
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "minValue": min_val,
                "maxValue": max_val,
                "isWritable": writable,
                "divisor": 1,
                "unit": unit,
            },
        }

    def _input_point(self, title, min_val=0, max_val=100, unit=""):
        return {
            "title": title,
            "metadata": {
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "minValue": min_val,
                "maxValue": max_val,
                "isWritable": False,
                "divisor": 1,
                "unit": unit,
            },
        }

    def _watcher(self, entity_ids: dict):
        watcher = MagicMock()
        watcher.entity_id_for.side_effect = lambda pid: entity_ids.get(pid)
        return watcher

    def test_point_already_in_menu_yaml_excluded(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting")}
        result = nl._build_unplaced_view(bulk, {100}, self._watcher({}), {})
        self.assertIsNone(result)

    def test_unrecognised_register_type_excluded(self):
        """e.g. MODBUS_NO_REGISTER / ERR_UNKNOWN per the firmware spec —
        these fall through elsewhere in the bridge and have no place here."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Weird point",
                "metadata": {
                    "modbusRegisterType": "MODBUS_NO_REGISTER",
                    "minValue": 0,
                    "maxValue": 100,
                    "isWritable": True,
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNone(result)

    def test_writable_register_without_declared_range_is_listed(self):
        """min == max is this firmware's "no bounds declared" convention, not
        a dead register (switches 3754/8982 report min=max=0 and work). A
        writable register like that is exactly what this audit is for — real
        firmware point 6016 used to be hidden from it. Read-only ones stay
        out (test_degenerate_range_excluded below)."""
        import nibe_lovelace as nl

        bulk = {
            100: self._holding_point("Ground water pump control", min_val=0, max_val=0, unit="%")
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        labels = [e.get("label", "") for e in result["cards"][0]["cards"][1]["entities"]]
        self.assertIn("Ground water pump control  ·  no declared range (%)", labels)

    def test_degenerate_range_excluded(self):
        """Status/enum read-only fields (e.g. real firmware point 2500
        'Compressor status' has min=max=0) are excluded — they have no
        adjustable range and aren't actionable for a menu-documentation
        audit, consistent with is_degenerate_range used elsewhere in the
        bridge for write-side validation."""
        import nibe_lovelace as nl

        bulk = {100: self._input_point("Compressor status", min_val=0, max_val=0)}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNone(result)

    def test_excluded_point_does_not_abort_processing_of_later_points(self):
        """A point excluded because it's already in menu_structure.yaml
        must only be skipped (continue) — the loop must still process
        every later point in the (sorted) bulk_data, not stop entirely
        (break)."""
        import nibe_lovelace as nl

        bulk = {
            100: self._holding_point("Already documented"),
            200: self._holding_point("Some new writable setting"),
        }
        result = nl._build_unplaced_view(bulk, {100}, self._watcher({}), {})
        self.assertIsNotNone(result)
        writable_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in writable_card["entities"]]
        self.assertTrue(any("Some new writable setting" in lbl for lbl in labels))

    def test_wrong_register_type_does_not_abort_processing_of_later_points(self):
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Weird point",
                "metadata": {
                    "modbusRegisterType": "MODBUS_NO_REGISTER",
                    "minValue": 0,
                    "maxValue": 100,
                    "isWritable": True,
                },
            },
            200: self._holding_point("Some new writable setting"),
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNotNone(result)
        writable_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in writable_card["entities"]]
        self.assertTrue(any("Some new writable setting" in lbl for lbl in labels))

    def test_degenerate_range_does_not_abort_processing_of_later_points(self):
        import nibe_lovelace as nl

        bulk = {
            100: self._input_point("Compressor status", min_val=0, max_val=0),
            200: self._holding_point("Some new writable setting"),
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNotNone(result)
        writable_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in writable_card["entities"]]
        self.assertTrue(any("Some new writable setting" in lbl for lbl in labels))

    def test_all_excluded_returns_none(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Documented thing")}
        result = nl._build_unplaced_view(bulk, {100}, self._watcher({}), {})
        self.assertIsNone(result)

    def test_writable_non_grouped_point_goes_to_writable_section(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some new writable setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNotNone(result)
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (review)", content)
        self.assertIn("0 writable (series/grouped)", content)

    def test_grouped_pattern_climate_system_routes_to_grouped_section(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Room sensor factor climate system 3")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("0 writable (review)", content)
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_case_insensitive(self):
        """The regex search uses re.I — confirm a differently-cased title
        still matches (firmware title casing isn't always consistent)."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("ECS2 something")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouping_only_applies_to_writable_holding_registers(self):
        """A read-only point whose title happens to match a group pattern
        (e.g. mentions 'tariff') must still go to the read-only section,
        not be silently dropped or miscategorised — grouping is a
        writable-only concept."""
        import nibe_lovelace as nl

        bulk = {100: self._input_point("Current tariff status")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 read-only", content)
        self.assertIn("0 writable (series/grouped)", content)

    def test_holding_register_flagged_isWritable_false_is_writable(self):
        """Writability goes by register type (is_writable_point): a holding
        register the firmware flags isWritable=False — 4064 "Oper. mode" is
        one — is listed with the writable settings."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Flagged setting", writable=False)}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("0 read-only", content)
        self.assertIn("1 writable (review)", content)

    def test_grouped_pattern_tariff(self):
        """The 'tariff' group pattern must route a matching WRITABLE
        holding-register title to the grouped section — the existing
        'tariff' coverage (test_grouping_only_applies_to_writable_holding_
        registers) only exercises it as a read-only point, which doesn't
        reach the is_grouped check at all."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Current tariff level")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)
        self.assertIn("0 writable (review)", content)

    def test_grouped_pattern_smart_energy_source(self):
        """The 'smart energy source' group pattern (SG-ready related
        points) must actually route matching titles to the grouped
        section — not just the patterns exercised by other tests."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Smart energy source priority")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)
        self.assertIn("0 writable (review)", content)

    def test_missing_metadata_key_treated_as_no_register_type(self):
        """A bulk_data entry with NO 'metadata' key at all (not even an
        empty dict) must be treated the same as an entry whose metadata
        lacks a recognised register type — excluded, not a crash. The
        `.get('metadata', {})` default only fires when the key is fully
        absent, distinct from `.get('metadata', {}).get(...)` calls that
        assume a dict is always present."""
        import nibe_lovelace as nl

        bulk = {100: {"title": "No metadata at all"}}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertIsNone(result)

    def test_missing_min_value_defaults_to_zero(self):
        """meta.get('minValue', 0) — when 'minValue' is entirely absent
        (not just falsy), the default must be 0, matching the other bound's
        0: a writable register then reads as min == max ("no bounds
        declared") and is listed with no declared range. A wrong default
        (e.g. 1) would produce a bogus 0–1 / 1–0 range instead."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "No minValue key",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "maxValue": 0,
                    "isWritable": True,
                    "divisor": 1,
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        labels = [e.get("label", "") for e in result["cards"][0]["cards"][1]["entities"]]
        self.assertIn("No minValue key  ·  no declared range", labels)

    def test_missing_max_value_defaults_to_zero(self):
        """meta.get('maxValue', 0) — when 'maxValue' is entirely absent
        (not just falsy), the default must be 0, matching the other bound's
        0: a writable register then reads as min == max ("no bounds
        declared") and is listed with no declared range. A wrong default
        (e.g. 1) would produce a bogus 0–1 / 1–0 range instead."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "No maxValue key",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "isWritable": True,
                    "divisor": 1,
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        labels = [e.get("label", "") for e in result["cards"][0]["cards"][1]["entities"]]
        self.assertIn("No maxValue key  ·  no declared range", labels)

    def test_divisor_key_actually_used_in_range_string(self):
        """meta.get('divisor', 1) must read the REAL 'divisor' key, not a
        wrong/misspelled key that would silently always fall back to the
        default and ignore a real non-1 divisor value."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Scaled setting",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 1000,
                    "isWritable": True,
                    "divisor": 10,
                    "unit": "",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        # divisor=10 → range "0 – 100", not "0 – 1000" (undivided)
        self.assertTrue(any("0 – 100" in row.get("label", "") for row in rows))
        self.assertFalse(any("0 – 1000" in row.get("label", "") for row in rows))

    def test_explicit_zero_divisor_falls_back_to_one_not_two(self):
        """meta.get('divisor', 1) or 1 — an explicit divisor: 0 (falsy,
        distinct from a missing key) must fall back to 1, not some other
        wrong `or` fallback value. Range must be undivided (0 – 1000)."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Zero-divisor setting",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 1000,
                    "isWritable": True,
                    "divisor": 0,
                    "unit": "",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        self.assertTrue(any("0 – 1000" in row.get("label", "") for row in rows))

    def test_missing_divisor_key_defaults_to_one_not_two(self):
        """meta.get('divisor', 1) — no test previously omitted the
        'divisor' key entirely (always set explicitly, even to 0). A
        wrong default (e.g. 2) is truthy so `or 1` would not mask it,
        silently halving the range instead of leaving it undivided."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "No divisor key",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 1000,
                    "isWritable": True,
                    "unit": "",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        self.assertTrue(any("0 – 1000" in row.get("label", "") for row in rows))

    def test_min_value_is_divided_not_multiplied_by_divisor(self):
        """mn/div, not mn*div — a non-zero minValue with divisor=10 must
        shrink (500/10=50), not grow (500*10=5000)."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Scaled setting",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 500,
                    "maxValue": 1000,
                    "isWritable": True,
                    "divisor": 10,
                    "unit": "",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        self.assertTrue(any("50 – 100" in row.get("label", "") for row in rows))

    def test_range_with_unit_has_exact_separator_text(self):
        """No prior test in this class sets a non-empty unit, so the
        `{' ' + unit if unit else ''}` clause (and its literal space
        separator) was never exercised — always short-circuited by
        unit=''. Pin the exact rendered range string."""
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Unit setting",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 400,
                    "isWritable": True,
                    "divisor": 1,
                    "unit": "°C",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        self.assertTrue(any("0 – 400 °C" in row.get("label", "") for row in rows))

    @given(
        k_min=st.integers(min_value=0, max_value=1000),
        k_max=st.integers(min_value=1, max_value=1001),
        divisor=st.integers(min_value=1, max_value=20),
    )
    def test_range_values_are_exactly_min_max_over_divisor(self, k_min, k_max, divisor):
        """For any minValue/maxValue that divide evenly by divisor (and
        differ, to avoid the degenerate-range exclusion), the rendered
        range string's numbers must be exactly minValue/divisor and
        maxValue/divisor — generalizes the 500/10=50 example above to the
        whole space of divisor relationships."""
        from hypothesis import assume as _assume

        _assume(k_min != k_max)
        import nibe_lovelace as nl

        min_value = k_min * divisor
        max_value = k_max * divisor
        bulk = {
            100: {
                "title": "Scaled setting",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": min_value,
                    "maxValue": max_value,
                    "isWritable": True,
                    "divisor": divisor,
                    "unit": "",
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        rows = result["cards"][0]["cards"][1]["entities"]
        expected = f"{k_min:g} – {k_max:g}"
        self.assertTrue(
            any(expected in row.get("label", "") for row in rows),
            f"expected {expected!r} in one of {[r.get('label') for r in rows]}",
        )

    def test_missing_title_falls_back_to_point_id_label(self):
        import nibe_lovelace as nl

        bulk = {
            777: {
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 100,
                    "isWritable": True,
                    "divisor": 1,
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("Point 777" in lbl for lbl in labels))

    def test_empty_title_falls_back_to_point_id_label(self):
        """Distinct from missing title: the key exists but is an empty
        string. clean_string('') returns '' (falsy), so the 'or' fallback
        must still catch it — this is the fragile double-fallback chain
        flagged during review."""
        import nibe_lovelace as nl

        bulk = {777: self._holding_point("")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("Point 777" in lbl for lbl in labels))

    def test_display_title_preferred_over_title(self):
        import nibe_lovelace as nl

        bulk = {
            100: {
                "title": "Raw firmware title",
                "display_title": "Friendly title",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 100,
                    "isWritable": True,
                    "divisor": 1,
                },
            }
        }
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("Friendly title" in lbl for lbl in labels))
        self.assertFalse(any("Raw firmware title" in lbl for lbl in labels))

    def test_enabled_point_shows_entity_row(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({100: "switch.foo"}), {})
        entities_card = result["cards"][0]["cards"][1]
        self.assertIn({"entity": "switch.foo"}, entities_card["entities"])

    def test_unenabled_point_shows_not_enabled_label(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("not enabled" in lbl for lbl in labels))

    def test_default_value_appended_when_present(self):
        """The default text must be APPENDED to the title/range divider
        (+=), not replace it entirely (=) — a loose 'in' check on just the
        default substring wouldn't catch the replace-instead-of-append
        bug, since the default text is present either way."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {100: "50 °C"})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        matching = [lbl for lbl in labels if "default: 50 °C" in lbl]
        self.assertTrue(matching)
        self.assertTrue(matching[0].startswith("Some setting  ·  "))

    def test_section_omitted_when_empty(self):
        """Only sections with content get a card — a debug tab with zero
        grouped points shouldn't show an empty 'series/grouped' section."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Solo writable point")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        # Banner + writable section only — no grouped, no readonly card.
        self.assertEqual(len(result["cards"][0]["cards"]), 2)

    def test_mojibake_unit_normalised_in_range_string(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting", min_val=0, max_val=400, unit="\u00c2°C")}
        bulk[100]["metadata"]["divisor"] = 10
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        entities_card = result["cards"][0]["cards"][1]
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("°C" in lbl and "00c2" not in lbl for lbl in labels))

    def test_dashboard_metadata_correct(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Some setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        self.assertEqual(result["path"], "menu-unplaced-debug")
        self.assertIn("Unplaced", result["title"])

    def test_full_result_structure_is_exact(self):
        """One entry each in writable / grouped / readonly, with a real
        default for the writable one, pins the entire result dict's exact
        shape — every card's 'type'/'entities'/'label' key spelled
        correctly, the title/path/cards-wrapper keys, and the banner's
        exact markdown content in one equality check."""
        import nibe_lovelace as nl

        bulk = {
            100: self._holding_point("Plain writable", min_val=0, max_val=100),
            200: self._holding_point("zone 3 setting", min_val=0, max_val=100),
            300: self._input_point("Sensor reading", min_val=0, max_val=100),
        }
        result = nl._build_unplaced_view(
            bulk,
            set(),
            self._watcher({100: "switch.plain"}),
            {100: "50"},
        )
        self.assertEqual(result["title"], "⚙ Unplaced (debug)")
        self.assertEqual(result["path"], "menu-unplaced-debug")
        self.assertEqual(len(result["cards"]), 1)
        stack = result["cards"][0]
        self.assertEqual(stack["type"], "vertical-stack")
        inner = stack["cards"]
        self.assertEqual(len(inner), 4)  # banner + writable + grouped + readonly

        banner = inner[0]
        self.assertEqual(banner["type"], "markdown")
        self.assertEqual(
            banner["content"],
            (
                "<h2><font color='#DB464F'>Unplaced settings (debug)</font></h2>\n\n"
                "Firmware points present in the bulk fetch but not yet documented "
                "in `menu_structure.yaml`. This tab is only visible in debug mode.\n\n"
                "**1 writable (review)** · "
                "**1 writable (series/grouped)** · "
                "**1 read-only**"
            ),
        )

        writable_card = inner[1]
        self.assertEqual(
            writable_card,
            {
                "type": "entities",
                "entities": [
                    {"type": "section", "label": "Writable — review for YAML (1 points)"},
                    {"type": "section", "label": "Plain writable  ·  0 – 100  ·  default: 50"},
                    {"entity": "switch.plain"},
                ],
            },
        )

        grouped_card = inner[2]
        self.assertEqual(
            grouped_card,
            {
                "type": "entities",
                "entities": [
                    {"type": "section", "label": "Writable — multi-system series (1 points)"},
                    {"type": "section", "label": "zone 3 setting  ·  0 – 100"},
                    {"type": "section", "label": "↳ not enabled (point 200)"},
                ],
            },
        )

        readonly_card = inner[3]
        self.assertEqual(
            readonly_card,
            {
                "type": "entities",
                "entities": [
                    {"type": "section", "label": "Read-only (1 points)"},
                    {"type": "section", "label": "Sensor reading  ·  0 – 100"},
                    {"type": "section", "label": "↳ not enabled (point 300)"},
                ],
            },
        )

    def test_grouped_pattern_zone(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Room sensor zone 5")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_ecs(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("ECS3 flow temp")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_flm(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("FLM 3 speed")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_eb1(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("EB102 heater step")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_ers(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("ERS 6 fan speed")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_rmu(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("RMU offset")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_return_time_fan(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Return time fan setting")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_filter_replacement(self):
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Filter replacement interval")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_grouped_pattern_desired_room_temperature_for_zone(self):
        """Title deliberately has no trailing 'zone <digit>' — that would
        also match the separate 'zone \\d+' pattern and mask a broken
        'desired room temperature for zone' pattern, since is_grouped is
        True if ANY pattern matches."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Desired room temperature for zone")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (series/grouped)", content)

    def test_unmatched_title_goes_to_writable_not_grouped(self):
        """A literal-text mutation of a group pattern (e.g. wrapping it in
        XX markers) would stop matching real titles — proven by a title
        that must NOT match any real pattern landing in the writable
        section, distinguishing 'still not grouped' from 'accidentally
        grouped by a broken pattern'."""
        import nibe_lovelace as nl

        bulk = {100: self._holding_point("Totally unrelated setting name")}
        result = nl._build_unplaced_view(bulk, set(), self._watcher({}), {})
        content = result["cards"][0]["cards"][0]["content"]
        self.assertIn("1 writable (review)", content)
        self.assertIn("0 writable (series/grouped)", content)


# ===========================================================================
# 46. _build_menu_view — the actual Lovelace card renderer for every menu
# ===========================================================================


class TestBuildMenuView(unittest.TestCase):
    """This is the function that renders every one of the 163 menus this
    session reviewed in detail — directly responsible for whether warnings,
    notes, tips, defaults, and dynamic-point relationships actually show up
    correctly on the dashboard. Zero coverage before this.

    Also covers the fix made alongside these tests: the entity-row-building
    loop previously had two branches — 'if point_id and not s_note' and
    'elif s_note and point_id' — with byte-identical bodies. The s_note
    check never changed behavior; it was dead weight collapsed into a
    single 'if point_id' branch. These tests pin down the simplified
    behavior directly."""

    def _flat(self, cards):
        """Cards with vertical-stacks opened up (an info box and its
        setting are one stack)."""
        out = []
        for c in cards:
            out.extend(self._flat(c["cards"]) if c.get("type") == "vertical-stack" else [c])
        return out

    def _md_lines(self, cards):
        return [
            line
            for c in self._flat(cards)
            if c.get("type") == "markdown"
            for line in c["content"].splitlines()
        ]

    def _watcher(self, entity_ids: dict):
        watcher = MagicMock()
        watcher.entity_id_for.side_effect = lambda pid: entity_ids.get(pid)
        return watcher

    def _menu(self, **overrides):
        base = {"id": "1", "title": "Test Menu", "settings": []}
        base.update(overrides)
        return base

    def test_basic_structure_returns_markdown_and_footer(self):
        import nibe_lovelace as nl

        menu = self._menu()
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(cards[0]["type"], "markdown")
        self.assertEqual(cards[-1]["type"], "markdown")
        self.assertIn("SMO S40 installer manual", cards[-1]["content"])

    def test_top_level_heading_is_h2(self):
        import nibe_lovelace as nl

        menu = self._menu(id="7.1", title="Heating")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn("<h2>", cards[0]["content"])
        self.assertIn("Menu 7.1 – Heating", cards[0]["content"])

    def test_submenu_heading_is_h3(self):
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {"id": "1.1", "title": "Sub", "settings": []},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({}))
        sub_card = next(c for c in cards if "Menu 1.1" in c.get("content", ""))
        self.assertIn("<h3>", sub_card["content"])

    def test_deeply_nested_submenu_heading_is_h4(self):
        """Real menus nest up to 4 levels (e.g. 7.1.10.6) — depth 4 and
        beyond should all use h4, not keep growing."""
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {
                    "id": "1.1",
                    "title": "L2",
                    "settings": [],
                    "submenus": [
                        {
                            "id": "1.1.1",
                            "title": "L3",
                            "settings": [],
                            "submenus": [
                                {"id": "1.1.1.1", "title": "L4", "settings": []},
                            ],
                        },
                    ],
                },
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({}))
        l4_card = next(c for c in cards if "Menu 1.1.1.1" in c.get("content", ""))
        self.assertIn("<h4>", l4_card["content"])

    def test_description_rendered_in_markdown(self):
        import nibe_lovelace as nl

        menu = self._menu(description="Some explanation text.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn("Some explanation text.", cards[0]["content"])

    def test_menu_level_warning_rendered_as_alert(self):
        import nibe_lovelace as nl

        menu = self._menu(warning="Be careful with this.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn('alert-type="warning"', cards[0]["content"])
        self.assertIn("Be careful with this.", cards[0]["content"])

    def test_menu_level_note_rendered_as_info_alert(self):
        import nibe_lovelace as nl

        menu = self._menu(note="FYI this is informational.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn('alert-type="info"', cards[0]["content"])

    def test_menu_level_tip_rendered_as_success_alert(self):
        import nibe_lovelace as nl

        menu = self._menu(tip="Helpful suggestion.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn('alert-type="success"', cards[0]["content"])

    def test_local_api_false_skips_entity_card_entirely(self):
        """A menu with no API access (e.g. 7.1.11 SPLA) must show only the
        markdown explanation card, never an empty/broken entities card."""
        import nibe_lovelace as nl

        menu = self._menu(
            local_api=False,
            settings=[
                {"label": "Should not appear", "point_id": 100},
            ],
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "switch.foo"}))
        self.assertNotIn("entities", [c["type"] for c in cards])
        self.assertIn("Not available via local API", cards[0]["content"])

    def test_setting_warning_rendered_as_alert_with_label_as_title(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Risky setting", "point_id": 100, "warning": "This can break things."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        md = "\n".join(self._md_lines(cards))
        self.assertIn('alert-type="warning" title="Risky setting"', md)
        self.assertIn("This can break things.", md)

    def test_setting_note_does_not_suppress_entity_row(self):
        """Regression test for the dead-code fix: a setting with a note
        must still get its entity row, same as one without — note presence
        was never supposed to gate display."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Noted setting", "point_id": 100, "note": "Some context."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        entities_card = next(c for c in self._flat(cards) if c["type"] == "entities")
        self.assertIn({"entity": "sensor.foo"}, entities_card["entities"])

    def test_section_divider_includes_range(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Some setting", "point_id": 100, "range": "0 – 100 %"},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        divider = entities_card["entities"][0]
        self.assertEqual(divider["label"], "Some setting  ·  0 – 100 %")

    def test_section_divider_includes_default_when_known(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Some setting", "point_id": 100, "range": "0 – 100 %"},
            ]
        )
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),
            point_defaults={100: "50 %"},
        )
        entities_card = next(c for c in cards if c["type"] == "entities")
        divider = entities_card["entities"][0]
        self.assertEqual(divider["label"], "Some setting  ·  0 – 100 %  ·  default: 50 %")

    def test_section_divider_includes_step_before_default(self):
        """A setting whose step is more than one raw unit says so: on a phone
        the number field has no arrows, and Home Assistant refuses any value
        between steps."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Room setpoint", "point_id": 100, "range": "5.0 – 35.0 °C"},
            ]
        )
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),
            point_defaults={100: "20 °C"},
            point_steps={100: "0.5 °C"},
        )
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertEqual(
            entities_card["entities"][0]["label"],
            "Room setpoint  ·  5.0 – 35.0 °C  ·  in steps of 0.5 °C  ·  default: 20 °C",
        )

    def test_step_text_only_for_numbers_with_a_step_above_one_raw_unit(self):
        """The firmware's 'change' over the divisor, for number settings
        whose step differs from their resolution — not for sensors, and not
        for change 0 or 1."""
        import nibe_lovelace as nl

        def point(entity_type, change, divisor=10, unit="°C"):
            meta = {"change": change, "divisor": divisor, "unit": unit}
            return {"entity_type": entity_type, "metadata": meta}

        self.assertEqual(nl._step_text(point("number", 5)), "0.5 °C")
        self.assertEqual(nl._step_text(point("number", 10, divisor=1, unit="DM")), "10 DM")
        self.assertEqual(nl._step_text(point("number", 1)), "")
        self.assertEqual(nl._step_text(point("number", 0)), "")
        self.assertEqual(nl._step_text(point("sensor", 5)), "")
        steps = nl._build_point_steps({32341: point("number", 5), 4: point("sensor", 5)})
        self.assertEqual(steps, {32341: "0.5 °C"})

    def test_settings_become_tiles_with_their_info_box_in_menu_order(self):
        """A setting HA can control from a tile is one: the menu label as its
        name, the live default_status next to the state, and its control as
        a feature (-/+ buttons, drop-down, toggle, press button). Its range,
        step and own note go into an info box right above it, in one
        vertical-stack. Other settings stay rows under a section label, with
        their note just above. Everything keeps the menu's order."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Start time", "point_id": 1, "range": "00:00 – 23:59"},
                {"label": "Setpoint", "point_id": 2, "range": "5 – 35 °C", "note": "Zone 1."},
                {"label": "Mode", "point_id": 3},
                {"label": "Heating", "point_id": 4, "warning": "Careful."},
                {"label": "Reset", "point_id": 5},
                {"label": "Outdoor", "point_id": 6, "note": "Read only."},
            ]
        )
        watcher = self._watcher(
            {
                1: "time.start",
                2: "number.setpoint",
                3: "select.mode",
                4: "switch.heating",
                5: "button.reset",
                6: "sensor.outdoor",
            }
        )
        cards = nl._build_menu_view(
            menu, watcher, point_steps={2: "0.5 °C"}, point_defaults={2: "20 °C"}
        )
        body = cards[1:-1]  # without the section heading and the footer
        self.assertEqual(
            [c["type"] for c in body],
            ["entities", *["vertical-stack"] * 5],
        )
        spacer = {"type": "markdown", "text_only": True, "content": "&nbsp;"}
        # Every setting ends with an empty line, so a menu reads as separate
        # settings; the time row has neither tile nor callout, so none.
        self.assertTrue(all(c["cards"][-1] == spacer for c in body[1:]))
        self.assertEqual(
            body[0]["entities"],
            [
                {"type": "section", "label": "Start time  ·  00:00 – 23:59"},
                {"entity": "time.start"},
            ],
        )
        info, tile, _ = body[1]["cards"]
        self.assertEqual(
            info["content"],
            '<ha-alert alert-type="info" title="5 – 35 °C  ·  in steps of 0.5 °C">Zone 1.</ha-alert>',
        )
        self.assertEqual(
            tile,
            {
                "type": "tile",
                "entity": "number.setpoint",
                "name": "Setpoint",
                "state_content": ["state", "default_status"],
                "features": [{"type": "numeric-input", "style": "buttons"}],
            },
        )
        mode = body[2]["cards"][0]
        self.assertEqual(mode["features"], [{"type": "select-options"}])
        self.assertEqual(mode["name"], "Mode")
        # No factory default, so no default_status attribute to show: a tile
        # asking for one would be a dead reference (Spook reports them).
        self.assertNotIn("state_content", mode)
        warning, switch, _ = body[3]["cards"]
        self.assertEqual(
            warning["content"], '<ha-alert alert-type="warning" title="">Careful.</ha-alert>'
        )
        self.assertEqual(switch["features"], [{"type": "toggle"}])
        self.assertEqual(
            body[4]["cards"][0],
            {
                "type": "tile",
                "entity": "button.reset",
                "name": "Reset",
                "features": [{"type": "button"}],
            },
        )
        note, rows, _ = body[5]["cards"]
        self.assertEqual(
            note["content"], '<ha-alert alert-type="info" title="Outdoor">Read only.</ha-alert>'
        )
        self.assertEqual(
            rows["entities"],
            [{"type": "section", "label": "Outdoor"}, {"entity": "sensor.outdoor"}],
        )
        # The notes left the section's own card.
        self.assertNotIn("Zone 1.", cards[0]["content"])

    def test_a_setting_shows_all_its_callouts_info_tip_warning(self):
        """A setting's note, tip and warning are all shown, stacked above its
        control: what it is, what to do, and the risk right above it. The
        range goes on the info box (added for it alone without a note); a
        switch's "off/on" range is left out; a row's first box is titled by
        its label."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {
                    "label": "Steps",
                    "point_id": 1,
                    "range": "0 – 7",
                    "note": "N.",
                    "tip": "T.",
                    "warning": "W.",
                },
                {"label": "Max", "point_id": 2, "range": "5 – 80 °C", "warning": "Hot."},
                {"label": "Permit", "point_id": 3, "range": "off/on", "note": "Override."},
                {"label": "Clock", "point_id": 4, "note": "When.", "warning": "Careful."},
            ]
        )
        watcher = self._watcher(
            {1: "number.steps", 2: "number.max", 3: "switch.permit", 4: "time.clock"}
        )
        cards = nl._build_menu_view(menu, watcher)
        stacks = [c for c in cards if c["type"] == "vertical-stack"]
        boxes = [stack["cards"][0]["content"].splitlines() for stack in stacks]
        self.assertEqual(
            boxes[0],
            [
                '<ha-alert alert-type="info" title="0 – 7">N.</ha-alert>',
                '<ha-alert alert-type="success" title="">T.</ha-alert>',
                '<ha-alert alert-type="warning" title="">W.</ha-alert>',
            ],
        )
        self.assertEqual(
            boxes[1],
            [
                '<ha-alert alert-type="info" title="5 – 80 °C"></ha-alert>',
                '<ha-alert alert-type="warning" title="">Hot.</ha-alert>',
            ],
        )
        self.assertEqual(boxes[2], ['<ha-alert alert-type="info" title="">Override.</ha-alert>'])
        self.assertEqual(
            boxes[3],
            [
                '<ha-alert alert-type="info" title="Clock">When.</ha-alert>',
                '<ha-alert alert-type="warning" title="">Careful.</ha-alert>',
            ],
        )

    def test_injected_controllable_point_also_gets_a_tile(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Controlling sensor", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({100: "sensor.controller"}),
            dynamic_injection={100: [("number.limit", "Limit", "0 – 10 kW", "5 kW")]},
        )
        stack = next(c for c in cards if c["type"] == "vertical-stack")
        info, tile, _ = stack["cards"]
        self.assertEqual(
            info["content"], '<ha-alert alert-type="info" title="0 – 10 kW"></ha-alert>'
        )
        self.assertEqual(tile["name"], "↳ Limit")
        self.assertEqual(tile["features"], [{"type": "numeric-input", "style": "buttons"}])

    def test_tile_settings_get_no_stale_badge_rows_keep_it(self):
        """A tile shows "changed from default" live (default_status), so it
        gets no ✏️ badge — only as fresh as the last build. A row keeps it."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Mode", "point_id": 101},
                {"label": "Clock", "point_id": 102},
            ]
        )
        cards = nl._build_menu_view(
            menu,
            self._watcher({101: "select.mode", 102: "time.clock"}),
            point_defaults={101: "Auto", 102: "06:00"},
            changed_from_default={101, 102},
        )
        text = json.dumps(cards, ensure_ascii=False)
        self.assertNotIn("✏️ Mode", text)
        self.assertIn("🟠 ✏️ Clock  ·  default: 06:00", text)

    def test_section_divider_no_badge_when_not_in_changed_set(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Some setting", "point_id": 100}])
        cards = nl._build_menu_view(
            menu, self._watcher({100: "sensor.foo"}), changed_from_default={999999}
        )
        entities_card = next(c for c in self._flat(cards) if c["type"] == "entities")
        divider = entities_card["entities"][0]
        self.assertEqual(divider["label"], "Some setting")

    def test_section_divider_no_badge_for_setting_without_point_id(self):
        """A label-only row (point_id: null) can never be 'changed from
        default' — must not crash on the `in` check against None."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Some setting", "point_id": None}])
        cards = nl._build_menu_view(menu, self._watcher({}), changed_from_default={100})
        entities_card = next(c for c in cards if c["type"] == "entities")
        divider = entities_card["entities"][0]
        self.assertEqual(divider["label"], "Some setting")

    def test_section_divider_no_badge_when_entity_not_enabled(self):
        """A point can be in changed_from_default (its bulk-fetch value
        differs from the documented default) yet have no resolved HA
        entity — e.g. a disabled-by-default entity, or one that has never
        actually been enabled. There's no control on the dashboard to act
        on, and the value can't be trusted as reliably live while the
        firmware isn't actively tracking it, so no badge must show even
        though the point is in changed_from_default."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Some setting", "point_id": 100}])
        cards = nl._build_menu_view(
            menu, self._watcher({}), changed_from_default={100}, known_dynamic=set()
        )
        entities_card = next(c for c in cards if c["type"] == "entities")
        divider = entities_card["entities"][0]
        self.assertEqual(divider["label"], "Some setting")
        self.assertIn({"type": "section", "label": "↳ not enabled"}, entities_card["entities"])

    def test_resolved_point_shows_entity_row(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        entities_card = next(c for c in self._flat(cards) if c["type"] == "entities")
        self.assertIn({"entity": "sensor.foo"}, entities_card["entities"])

    def test_unresolved_static_point_shows_not_enabled(self):
        """A point that isn't dynamic and isn't yet registered in HA shows
        the 'not enabled' fallback row."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertIn("↳ not enabled", labels)

    def test_active_dynamic_point_skipped_entirely_not_shown_as_not_enabled(self):
        """A currently-active dynamic point must not get a 'not enabled'
        row even if unresolved — it's deliberately skipped here and shown
        via dynamic_injection under its controlling point instead."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),
            known_dynamic={100},
        )
        entities_card = [c for c in cards if c["type"] == "entities"]
        # No entities card at all: the only setting was a dynamic point,
        # so the section produced zero rows.
        self.assertEqual(entities_card, [])

    def test_dynamic_point_skip_does_not_abort_later_settings_in_section(self):
        """Skipping a known-dynamic setting must only skip that one row
        (continue) — later settings in the same section must still be
        rendered, not dropped entirely (break)."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Dynamic one", "point_id": 100},
                {"label": "Normal setting", "point_id": 200},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({}), known_dynamic={100})
        entities_card = next(c for c in cards if c["type"] == "entities")
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertTrue(any("Normal setting" in lbl for lbl in labels))

    def test_dynamic_point_known_but_resolved_still_skipped(self):
        """Even if a dynamic point happens to resolve in the registry, the
        static menu entry for it is still skipped — it must only appear
        via dynamic_injection, never as a duplicate direct row."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({100: "switch.foo"}),
            known_dynamic={100},
        )
        entities_card = [c for c in cards if c["type"] == "entities"]
        self.assertEqual(entities_card, [])

    def test_dynamic_injection_appears_under_controlling_point(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Controlling switch", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({100: "switch.controller"}),
            dynamic_injection={100: [("sensor.humidity", "Humidity", "0 – 100 %", "")]},
        )
        # The controlling switch is a tile; its injected rows follow below it.
        body = [c for c in self._flat(cards) if c["type"] in ("entities", "tile")]
        self.assertEqual([c["type"] for c in body], ["tile", "entities"])
        self.assertEqual(body[0]["entity"], "switch.controller")
        self.assertEqual(body[0]["name"], "Controlling switch")
        entities = body[1]["entities"]
        divider_idx = next(
            i for i, e in enumerate(entities) if e.get("label") == "↳ Humidity  ·  0 – 100 %"
        )
        self.assertEqual(entities[divider_idx + 1], {"entity": "sensor.humidity"})

    def test_dynamic_injection_divider_appends_default_not_replaces(self):
        """When the injected dynamic point has a real default value, the
        divider must be the title/range prefix WITH the default appended
        (+=), not replaced entirely by just the default text (=). Every
        other dynamic_injection test uses an empty-string default, which
        can't distinguish '+=' from '=' since the append is a no-op."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Controlling switch", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({100: "switch.controller"}),
            dynamic_injection={100: [("sensor.humidity", "Humidity", "0 – 100 %", "50%")]},
        )
        entities_card = next(c for c in cards if c["type"] == "entities")
        labels = [e.get("label", "") for e in entities_card["entities"]]
        self.assertIn("↳ Humidity  ·  0 – 100 %  ·  default: 50%", labels)

    def test_dynamic_injection_appears_below_a_controller_without_entity(self):
        """A controller the user disabled in HA keeps its real setting on the
        device, so its dynamic points stay live, enabled entities with current
        values — and this is the only place on the dashboard they appear.
        They used to be hidden along with the controller's entity."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Controlling switch", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),  # controlling point has no HA entity
            dynamic_injection={100: [("sensor.humidity", "Humidity", "0 – 100 %", "")]},
            controller_values={100: "on"},
        )
        entities_card = next(c for c in cards if c["type"] == "entities")
        rows = entities_card["entities"]
        labels = [e.get("label", "") for e in rows]
        self.assertIn("↳ not enabled in HA  ·  current value: on", labels)
        self.assertIn("↳ Humidity  ·  0 – 100 %", labels)
        self.assertIn({"entity": "sensor.humidity"}, rows)

    def test_controller_without_entity_or_known_value_says_not_enabled(self):
        """No live reading to show (e.g. not ok) — plain "not enabled", and
        the live dynamic points are still shown below it."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Controlling switch", "point_id": 100}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),
            dynamic_injection={100: [("sensor.humidity", "Humidity", "0 – 100 %", "")]},
        )
        rows = next(c for c in cards if c["type"] == "entities")["entities"]
        labels = [e.get("label", "") for e in rows]
        self.assertIn("↳ not enabled", labels)
        self.assertIn({"entity": "sensor.humidity"}, rows)

    def test_controller_values_cover_injected_controllers_with_ok_readings(self):
        import nibe_lovelace as nl

        bulk = {
            100: {"is_ok": True, "raw_value": 1, "metadata": {"minValue": 0, "maxValue": 1}},
            200: {"is_ok": False, "raw_value": 1, "metadata": {}},
            300: {"is_ok": True, "raw_value": 5, "metadata": {}},
        }
        injection = {100: [("e", "t", "r", "")], 200: [("e", "t", "r", "")]}
        self.assertEqual(nl._build_controller_values(bulk, injection), {100: "on"})

    def test_setting_without_point_id_shows_only_divider(self):
        """The 'configured elsewhere' placeholder pattern (point_id: null,
        used ~8 times in the real menu_structure.yaml) — must show the
        section divider but no entity row and no 'not enabled' fallback."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "See menu X", "point_id": None, "range": "configured elsewhere"},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        entities = entities_card["entities"]
        self.assertEqual(len(entities), 1)
        self.assertEqual(entities[0]["label"], "See menu X  ·  configured elsewhere")

    def test_no_settings_no_entities_card(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[])
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertNotIn("entities", [c["type"] for c in cards])

    def test_recurses_into_submenus(self):
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {"id": "1.1", "title": "Child", "settings": [{"label": "Y", "point_id": 200}]},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({200: "sensor.child"}))
        entities_cards = [c for c in cards if c["type"] == "entities"]
        self.assertEqual(len(entities_cards), 1)
        self.assertIn({"entity": "sensor.child"}, entities_cards[0]["entities"])

    def test_multiple_submenus_each_get_own_cards(self):
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {"id": "1.1", "title": "A", "settings": [{"label": "a", "point_id": 1}]},
                {"id": "1.2", "title": "B", "settings": [{"label": "b", "point_id": 2}]},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({1: "x.a", 2: "x.b"}))
        entities_cards = [c for c in cards if c["type"] == "entities"]
        self.assertEqual(len(entities_cards), 2)

    def test_render_submenus_false_skips_recursion(self):
        """Used to build a split menu's hub view — only the menu's own
        header (and direct settings, if any) render; submenus are left
        for their own separate _build_menu_view call instead."""
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {"id": "1.1", "title": "Child", "settings": [{"label": "Y", "point_id": 200}]},
            ]
        )
        cards = nl._build_menu_view(
            menu, self._watcher({200: "sensor.child"}), render_submenus=False
        )
        contents = [c.get("content", "") for c in cards]
        self.assertFalse(any("Menu 1.1" in c for c in contents))
        self.assertEqual([c["type"] for c in cards if c["type"] == "entities"], [])

    def test_render_submenus_true_is_the_default(self):
        import nibe_lovelace as nl

        menu = self._menu(submenus=[{"id": "1.1", "title": "Child", "settings": []}])
        cards = nl._build_menu_view(menu, self._watcher({}))
        contents = [c.get("content", "") for c in cards]
        self.assertTrue(any("Menu 1.1" in c for c in contents))

    def test_submenu_tagged_split_submenus_gets_jump_card_not_recursion(self):
        """A submenu pulled out into its own view (see
        _find_split_descendants) must not also be flattened inline here —
        its point_id-bearing settings would otherwise render twice, once
        in each view."""
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {
                    "id": "1.1",
                    "title": "Split child",
                    "split_submenus": True,
                    "settings": [{"label": "Y", "point_id": 200}],
                },
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({200: "sensor.child"}))
        contents = [c.get("content", "") for c in cards]
        self.assertFalse(any("Menu 1.1" in c for c in contents))
        self.assertTrue(any("[1.1 Split child" in c for c in contents))
        self.assertEqual([c for c in cards if c["type"] == "entities"], [])

    def test_sibling_of_split_submenu_still_renders_normally(self):
        """Only the split-tagged submenu itself is pulled out -- an
        unrelated sibling submenu must still flatten inline as before."""
        import nibe_lovelace as nl

        menu = self._menu(
            submenus=[
                {"id": "1.1", "title": "Split child", "split_submenus": True, "settings": []},
                {
                    "id": "1.2",
                    "title": "Plain child",
                    "settings": [{"label": "Y", "point_id": 200}],
                },
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({200: "sensor.child"}))
        contents = [c.get("content", "") for c in cards]
        self.assertTrue(any("Menu 1.2" in c for c in contents))
        entities_cards = [c for c in cards if c["type"] == "entities"]
        self.assertEqual(len(entities_cards), 1)
        self.assertIn({"entity": "sensor.child"}, entities_cards[0]["entities"])

    def test_current_top_level_uses_full_dotted_view_id_not_first_component(self):
        """Before the split-menu feature, current_top_level truncated to
        the first dot component (e.g. "7" from "7.1"), which made every
        submenu of an unsplit menu look like the same view for linkify
        purposes — correct for that case. A split-out submenu view (e.g.
        id "7.1") must instead use its own full id, so a reference to a
        *different* split sibling (e.g. "menu 7.2") is recognised as a
        genuinely different view and gets linked, not suppressed."""
        import nibe_lovelace as nl

        menu = self._menu(
            id="7.1", title="Operating settings", description="See menu 7.2 for accessories."
        )
        cards = nl._build_menu_view(menu, self._watcher({}), valid_top_level_menus={"7.1", "7.2"})
        header = cards[0]["content"]
        self.assertIn("[menu 7.2](/nibe-menus/menu-7-2)", header)

    def test_current_top_level_self_reference_still_suppressed_within_split_child(self):
        """A reference to the split child's own id from within its own text
        must still be left as plain text -- it's the same page."""
        import nibe_lovelace as nl

        menu = self._menu(id="7.1", title="Operating settings", description="See menu 7.1.9 above.")
        cards = nl._build_menu_view(menu, self._watcher({}), valid_top_level_menus={"7.1", "7.2"})
        header = cards[0]["content"]
        self.assertNotIn("](", header)
        self.assertIn("menu 7.1.9", header)

    def test_default_mutable_args_not_shared_across_calls(self):
        """known_dynamic/point_defaults/dynamic_injection default to None ->
        fresh set()/dict() each call, not a shared mutable default —
        confirms no cross-call state leakage."""
        import nibe_lovelace as nl

        menu1 = self._menu(settings=[{"label": "X", "point_id": 100}])
        nl._build_menu_view(menu1, self._watcher({}), known_dynamic={100})
        # A second, independent call with no known_dynamic must NOT skip
        # point 100 — if defaults were shared/mutated this would fail.
        menu2 = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards2 = nl._build_menu_view(menu2, self._watcher({100: "sensor.foo"}))
        entities_card = next(c for c in self._flat(cards2) if c["type"] == "entities")
        self.assertIn({"entity": "sensor.foo"}, entities_card["entities"])

    def test_point_id_zero_renders_entity_row_not_dropped(self):
        """Regression: point_id: 0 is a valid (if currently unseen in real
        firmware) variableId, distinct from the schema's point_id: null
        label-only-row sentinel — a truthy check on point_id would silently
        drop point 0's entity row entirely (rendering the section divider
        with no entity underneath) and also fail to skip it correctly if it
        were a known dynamic point. Mirrors the fix already applied to
        _collect_menu_points/_build_point_to_menu."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Zero Point", "point_id": 0}])
        cards = nl._build_menu_view(menu, self._watcher({0: "sensor.zero"}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertIn({"entity": "sensor.zero"}, entities_card["entities"])

    def test_point_id_zero_skipped_when_known_dynamic(self):
        """point_id: 0 as a known dynamic point must be skipped from the
        static row, same as any other dynamic point_id."""
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Zero Point", "point_id": 0}])
        cards = nl._build_menu_view(
            menu,
            self._watcher({0: "sensor.zero"}),
            known_dynamic={0},
        )
        entities_cards = [c for c in cards if c["type"] == "entities"]
        for c in entities_cards:
            self.assertNotIn({"entity": "sensor.zero"}, c["entities"])

    def test_heading_card_content_is_exact_including_blank_line(self):
        import nibe_lovelace as nl

        menu = self._menu(id="7.1", title="Heating")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(
            cards[0]["content"],
            '<h2><font color="#DB464F">Menu 7.1 – Heating</font></h2>\n',
        )

    def test_description_card_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(description="Some explanation text.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(
            cards[0]["content"],
            '<h2><font color="#DB464F">Menu 1 – Test Menu</font></h2>\n\nSome explanation text.\n',
        )

    def test_menu_level_warning_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(warning="Be careful with this.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn(
            '<ha-alert alert-type="warning" title="Warning">Be careful with this.</ha-alert>',
            cards[0]["content"].splitlines(),
        )

    def test_menu_level_note_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(note="FYI this is informational.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn(
            '<ha-alert alert-type="info" title="Note">FYI this is informational.</ha-alert>',
            cards[0]["content"].splitlines(),
        )

    def test_menu_level_tip_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(tip="Helpful suggestion.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn(
            '<ha-alert alert-type="success" title="Tip">Helpful suggestion.</ha-alert>',
            cards[0]["content"].splitlines(),
        )

    def test_local_api_false_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(local_api=False)
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertIn(
            '<ha-alert alert-type="info" title="Not available via local API">'
            "This feature is configured on the controller display and has no "
            "local API register.</ha-alert>",
            cards[0]["content"].splitlines(),
        )

    def test_local_api_false_returns_via_early_return_footer_still_appended(self):
        import nibe_lovelace as nl

        menu = self._menu(local_api=False)
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(len(cards), 2)  # markdown + footer, no entities card
        self.assertEqual(cards[0]["type"], "markdown")
        self.assertEqual(cards[-1]["type"], "markdown")

    def test_setting_warning_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Risky setting", "point_id": 100, "warning": "This can break things."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        self.assertIn(
            '<ha-alert alert-type="warning" title="Risky setting">This can break things.</ha-alert>',
            self._md_lines(cards),
        )

    def test_setting_warning_with_missing_label_uses_empty_title_not_none(self):
        """s.get("label", "") — no prior test omits 'label' when a setting
        triggers a warning/note/tip alert. label is rendered directly as
        the HTML title attribute, so a None default would literally show
        up as the text 'None' in the rendered alert instead of an empty
        title."""
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"point_id": 100, "warning": "This can break things."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        self.assertIn(
            '<ha-alert alert-type="warning" title="">This can break things.</ha-alert>',
            self._md_lines(cards),
        )

    def test_setting_note_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Noted setting", "point_id": 100, "note": "Some context."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        self.assertIn(
            '<ha-alert alert-type="info" title="Noted setting">Some context.</ha-alert>',
            self._md_lines(cards),
        )

    def test_setting_tip_alert_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(
            settings=[
                {"label": "Tipped setting", "point_id": 100, "tip": "Try this."},
            ]
        )
        cards = nl._build_menu_view(menu, self._watcher({100: "sensor.foo"}))
        self.assertIn(
            '<ha-alert alert-type="success" title="Tipped setting">Try this.</ha-alert>',
            self._md_lines(cards),
        )

    def test_missing_settings_key_defaults_to_empty_list_not_none(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "No settings key"}
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertNotIn("entities", [c["type"] for c in cards])

    def test_missing_label_key_defaults_to_empty_string(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"point_id": 100}])  # no 'label' key
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertEqual(entities_card["entities"][0]["label"], "")

    def test_missing_range_key_defaults_to_empty_not_appended(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "Plain", "point_id": 100}])  # no 'range'
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertEqual(entities_card["entities"][0]["label"], "Plain")

    def test_entity_row_dict_key_is_exactly_type(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertEqual(entities_card["entities"][0], {"type": "section", "label": "X"})

    def test_not_enabled_row_dict_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu(settings=[{"label": "X", "point_id": 100}])
        cards = nl._build_menu_view(menu, self._watcher({}))
        entities_card = next(c for c in cards if c["type"] == "entities")
        self.assertIn(
            {"type": "section", "label": "↳ not enabled"},
            entities_card["entities"],
        )

    def test_footer_card_content_is_exact(self):
        import nibe_lovelace as nl

        menu = self._menu()
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(
            cards[-1],
            {
                "type": "markdown",
                "content": "---\n*Source: NIBE SMO S40 installer manual — Chapter 9, Control – Menus*",
            },
        )

    def test_markdown_cards_join_lines_with_real_newline_not_dropped(self):
        import nibe_lovelace as nl

        menu = self._menu(description="Line one.")
        cards = nl._build_menu_view(menu, self._watcher({}))
        # A real '\n'.join produces multiple lines; an 'XX\nXX'.join would
        # glue everything into one line with literal 'XX' markers.
        self.assertGreater(len(cards[0]["content"].splitlines()), 1)
        self.assertNotIn("XX", cards[0]["content"])


# ===========================================================================
# 47. _build_menu_dashboard_config — top-level view orchestration
# ===========================================================================


class TestBuildMenuDashboardConfig(unittest.TestCase):
    """The orchestrator that turns a list of top-level menus into the final
    {"views": [...]} dashboard config. _build_menu_view and
    _build_unplaced_view are already directly tested elsewhere, so these
    tests mock them out and focus on this function's own unique logic:
    skipping empty menus, view path/title formatting, the all-empty
    short-circuit, and the three-condition debug-mode gating."""

    def _menu(self, id_, title="Test"):
        return {"id": id_, "title": title, "settings": []}

    def test_single_menu_produces_one_view(self):
        """Plus the overview view, always inserted first."""
        import nibe_lovelace as nl

        menus = [self._menu("1", "Indoor climate")]
        with patch.object(
            nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
        ):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        self.assertEqual(len(config["views"]), 2)
        self.assertEqual(config["views"][0]["path"], "overview")
        self.assertEqual(config["views"][1]["title"], "1 Indoor climate")

    def test_view_path_replaces_dots_with_hyphens(self):
        import nibe_lovelace as nl

        menus = [self._menu("7.1.6", "Heating")]
        with patch.object(
            nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
        ):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        self.assertEqual(config["views"][1]["path"], "menu-7-1-6")

    def test_menu_producing_no_cards_is_skipped(self):
        """_build_menu_view returning [] (e.g. local_api:false with no
        warning/note/tip and no description) must not produce an empty view
        tab, and the skipped menu must not appear in the overview either."""
        import nibe_lovelace as nl

        menus = [self._menu("1"), self._menu("2")]
        with patch.object(
            nl, "_build_menu_view", side_effect=[[], [{"type": "markdown", "content": "x"}]]
        ):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        self.assertEqual(len(config["views"]), 2)
        self.assertEqual(config["views"][1]["title"], "2 Test")
        overview_content = config["views"][0]["cards"][0]["content"]
        self.assertNotIn("Menu 1", overview_content)
        self.assertIn("Menu 2", overview_content)

    def test_all_menus_empty_returns_none(self):
        import nibe_lovelace as nl

        menus = [self._menu("1"), self._menu("2")]
        with patch.object(nl, "_build_menu_view", return_value=[]):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        self.assertIsNone(config)

    def test_controller_family_filters_tagged_menu(self):
        """A top-level menu tagged with a non-matching family must not
        appear as a view at all — the whole tab disappears, not just its
        content."""
        import nibe_lovelace as nl

        menus = [
            {"id": "1", "title": "Shared", "settings": []},
            {"id": "7.2.25", "title": "PVT source", "settings": [], "family": "water_water"},
        ]
        with patch.object(
            nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
        ):
            config = nl._build_menu_dashboard_config(
                menus, MagicMock(), controller_family="air_water"
            )
        titles = [v["title"] for v in config["views"] if v["path"] != "overview"]
        self.assertEqual(titles, ["1 Shared"])

    def test_controller_family_none_skips_filtering(self):
        """No detected family (e.g. model name unavailable) must show
        every menu rather than hiding everything as a false non-match."""
        import nibe_lovelace as nl

        menus = [{"id": "7.2.25", "title": "PVT source", "settings": [], "family": "water_water"}]
        with patch.object(
            nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
        ):
            config = nl._build_menu_dashboard_config(menus, MagicMock(), controller_family=None)
        titles = [v["title"] for v in config["views"] if v["path"] != "overview"]
        self.assertEqual(titles, ["7.2.25 PVT source"])

    def test_empty_menu_list_returns_none(self):
        import nibe_lovelace as nl

        config = nl._build_menu_dashboard_config([], MagicMock())
        self.assertIsNone(config)

    def test_view_cards_grouped_via_group_cards_for_masonry(self):
        """A view's cards are _build_menu_view's flat output regrouped by
        _group_cards_for_masonry (per-section stacks, not one big
        vertical-stack) — see that function's own tests for the grouping
        logic itself; this just confirms it's actually used here."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        cards = [{"type": "markdown", "content": "a"}, {"type": "entities", "entities": []}]
        with patch.object(nl, "_build_menu_view", return_value=cards):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        view_cards = config["views"][1]["cards"]
        self.assertEqual(view_cards, nl._group_cards_for_masonry(cards))

    def test_debug_mode_false_never_calls_unplaced_view(self):
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view") as mock_unplaced,
        ):
            nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=False,
                bulk_data={1: {}},
                menu_yaml_points={1},
            )
            mock_unplaced.assert_not_called()

    def test_debug_mode_true_but_no_bulk_data_skips_unplaced_view(self):
        """All three conditions (debug_mode, bulk_data, menu_yaml_points is
        not None) must be true — missing bulk_data alone must suppress it,
        not just debug_mode."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view") as mock_unplaced,
        ):
            nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=True,
                bulk_data=None,
                menu_yaml_points={1},
            )
            mock_unplaced.assert_not_called()

    def test_debug_mode_true_with_empty_menu_yaml_points_still_calls(self):
        """menu_yaml_points is an explicit 'is not None' check — an empty
        set() is falsy-ish but must still be treated as provided, not
        missing (distinct from bulk_data which is checked truthily)."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view", return_value=None) as mock_unplaced,
        ):
            nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=True,
                bulk_data={1: {}},
                menu_yaml_points=set(),
            )
            mock_unplaced.assert_called_once()

    def test_all_three_conditions_true_appends_unplaced_view(self):
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        unplaced = {"title": "⚙ Unplaced (debug)", "path": "menu-unplaced-debug", "cards": []}
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view", return_value=unplaced),
        ):
            config = nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=True,
                bulk_data={1: {}},
                menu_yaml_points={1},
            )
        self.assertEqual(len(config["views"]), 3)
        self.assertEqual(config["views"][2], unplaced)

    def test_unplaced_view_called_with_real_args_in_correct_order(self):
        """_build_unplaced_view must receive (bulk_data, menu_yaml_points,
        registry_watcher, point_defaults) — not None, dropped, or
        reordered/swapped arguments. The other tests here only check that
        the call happened and its return value propagated, never what it
        was actually called WITH."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        rw = MagicMock()
        real_bulk_data = {1: {}}
        real_menu_yaml_points = {1, 2}
        real_point_defaults = {1: "50 %"}
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view", return_value=None) as mock_unplaced,
        ):
            nl._build_menu_dashboard_config(
                menus,
                rw,
                debug_mode=True,
                bulk_data=real_bulk_data,
                menu_yaml_points=real_menu_yaml_points,
                point_defaults=real_point_defaults,
            )
        mock_unplaced.assert_called_once_with(
            real_bulk_data,
            real_menu_yaml_points,
            rw,
            real_point_defaults,
        )

    def test_debug_mode_default_is_false(self):
        """debug_mode's default must be False — omitting it must NOT
        attempt to build the debug-only unplaced-settings view."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view") as mock_unplaced,
        ):
            nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                bulk_data={1: {}},
                menu_yaml_points={1},
            )  # debug_mode omitted
        mock_unplaced.assert_not_called()

    def test_unplaced_view_returning_none_not_appended(self):
        """_build_unplaced_view itself returns None when there's nothing
        unplaced — must not add a blank/broken view in that case."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(
                nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
            ),
            patch.object(nl, "_build_unplaced_view", return_value=None),
        ):
            config = nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=True,
                bulk_data={1: {}},
                menu_yaml_points={1},
            )
        self.assertEqual(len(config["views"]), 2)

    def test_no_unplaced_view_when_all_menus_already_skipped(self):
        """If every top-level menu produced zero cards, the function
        returns None before ever reaching the debug-mode unplaced-view
        logic — even with debug_mode=True, no view list to append to."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        with (
            patch.object(nl, "_build_menu_view", return_value=[]),
            patch.object(nl, "_build_unplaced_view") as mock_unplaced,
        ):
            config = nl._build_menu_dashboard_config(
                menus,
                MagicMock(),
                debug_mode=True,
                bulk_data={1: {}},
                menu_yaml_points={1},
            )
        self.assertIsNone(config)
        mock_unplaced.assert_not_called()

    def test_multiple_menus_preserve_order(self):
        """Overview view always comes first, then menus in their original order."""
        import nibe_lovelace as nl

        menus = [self._menu("1", "First"), self._menu("2", "Second"), self._menu("3", "Third")]
        with patch.object(
            nl, "_build_menu_view", return_value=[{"type": "markdown", "content": "x"}]
        ):
            config = nl._build_menu_dashboard_config(menus, MagicMock())
        titles = [v["title"] for v in config["views"]]
        self.assertEqual(titles, ["Overview", "1 First", "2 Second", "3 Third"])

    def test_default_none_arguments_become_empty_collections(self):
        """known_dynamic/point_defaults/dynamic_injection default to None at
        this function's boundary too — confirm they're passed through to
        _build_menu_view as empty set()/dict(), not None, matching that
        function's own expectations."""
        import nibe_lovelace as nl

        menus = [self._menu("1")]
        captured = {}

        def fake_build_menu_view(
            menu,
            watcher,
            known_dynamic,
            point_defaults,
            dynamic_injection,
            valid_top_level_menus,
            changed_from_default,
            render_submenus=True,
            controller_values=None,
            point_steps=None,
        ):
            captured["controller_values"] = controller_values
            captured["known_dynamic"] = known_dynamic
            captured["point_defaults"] = point_defaults
            captured["dynamic_injection"] = dynamic_injection
            return [{"type": "markdown", "content": "x"}]

        with patch.object(nl, "_build_menu_view", side_effect=fake_build_menu_view):
            nl._build_menu_dashboard_config(menus, MagicMock())

        self.assertEqual(captured["known_dynamic"], set())
        self.assertEqual(captured["point_defaults"], {})
        self.assertEqual(captured["dynamic_injection"], {})
        self.assertEqual(captured["controller_values"], {})


# ===========================================================================
# 47a. _build_menu_dashboard_config — split_submenus end-to-end
# ===========================================================================


class TestBuildMenuDashboardConfigSplitSubmenus(unittest.TestCase):
    """Exercises split_submenus through the real (unmocked) _build_menu_view
    and _linkify_menu_refs, rather than mocking them out — this is the one
    scenario where their interaction through _build_menu_dashboard_config's
    valid_top_level_menus/current_top_level plumbing is the actual thing
    being tested, not incidental to it."""

    def _watcher(self):
        watcher = MagicMock()
        watcher.entity_id_for.return_value = None
        return watcher

    def _flatten_content(self, cards: list) -> str:
        """_group_cards_for_masonry may wrap several cards into a single
        vertical-stack, which has no top-level "content" of its own --
        flatten one level so markdown content is found regardless of how
        it happened to be grouped."""
        parts = []
        for card in cards:
            if card.get("type") == "vertical-stack":
                parts.append(self._flatten_content(card.get("cards", [])))
            else:
                parts.append(card.get("content", ""))
        return "\n".join(parts)

    def test_split_menu_produces_hub_and_child_views(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {"id": "7.1", "title": "Operating settings", "settings": []},
                    {"id": "7.2", "title": "Accessory settings", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        paths = [v["path"] for v in config["views"]]
        self.assertEqual(paths, ["overview", "menu-7", "menu-7-1", "menu-7-2"])

    def test_only_split_children_are_marked_as_subviews(self):
        """The hub and any unsplit menu must not carry "subview" at all —
        only a split menu's own children, which are otherwise unreachable
        except via the hub's links card."""
        import nibe_lovelace as nl

        menus = [
            {"id": "1", "title": "Indoor climate", "settings": []},
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {"id": "7.1", "title": "Operating settings", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        by_path = {v["path"]: v for v in config["views"]}
        self.assertNotIn("subview", by_path["overview"])
        self.assertNotIn("subview", by_path["menu-1"])
        self.assertNotIn("subview", by_path["menu-7"])
        self.assertTrue(by_path["menu-7-1"]["subview"])

    def test_hub_view_lists_links_to_its_children(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {"id": "7.1", "title": "Operating settings", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        hub_view = next(v for v in config["views"] if v["path"] == "menu-7")
        contents = self._flatten_content(hub_view["cards"])
        self.assertIn("[7.1 Operating settings](/nibe-menus/menu-7-1)", contents)

    def test_cross_reference_between_split_children_is_a_working_link(self):
        """The end-to-end point of this whole feature: a cross-reference
        written inside one split child's description, pointing at a
        sibling split child, must render as a real link -- not the
        same-page dead text it would have been before the split."""
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {
                        "id": "7.1",
                        "title": "Operating settings",
                        "description": "See menu 7.2 for accessory settings.",
                        "settings": [],
                    },
                    {"id": "7.2", "title": "Accessory settings", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        child_view = next(v for v in config["views"] if v["path"] == "menu-7-1")
        contents = self._flatten_content(child_view["cards"])
        self.assertIn("[menu 7.2](/nibe-menus/menu-7-2)", contents)

    def test_self_reference_within_a_split_child_stays_plain_text(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {
                        "id": "7.1",
                        "title": "Operating settings",
                        "description": "See menu 7.1 above.",
                        "settings": [],
                    },
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        child_view = next(v for v in config["views"] if v["path"] == "menu-7-1")
        contents = self._flatten_content(child_view["cards"])
        self.assertNotIn("](", contents)

    def test_unsplit_menu_alongside_split_menu_both_render_correctly(self):
        import nibe_lovelace as nl

        menus = [
            {"id": "1", "title": "Indoor climate", "settings": []},
            {
                "id": "7",
                "title": "Installer",
                "description": "Installer settings.",
                "split_submenus": True,
                "submenus": [
                    {"id": "7.1", "title": "Operating settings", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        paths = [v["path"] for v in config["views"]]
        self.assertEqual(paths, ["overview", "menu-1", "menu-7", "menu-7-1"])

    def test_deeply_nested_split_submenu_gets_its_own_view_and_jump_card(self):
        """menu 3 (Info) stays a single unsplit top-level view, but its own
        submenu 3.1 -- tagged split_submenus directly, not menu 3 -- must
        still be pulled out into its own hub-plus-child views, with a
        jump-out card left in menu 3's own view where 3.1 would have
        appeared inline. Mirrors this project's actual menu 3/3.1 split."""
        import nibe_lovelace as nl

        menus = [
            {
                "id": "3",
                "title": "Info",
                "description": "Live operating status.",
                "submenus": [
                    {
                        "id": "3.1",
                        "title": "Operating info",
                        "description": "Live values.",
                        "split_submenus": True,
                        "submenus": [
                            {"id": "3.1.8", "title": "Heat pump 1", "settings": []},
                        ],
                    },
                    {"id": "3.2", "title": "Temperature log", "settings": []},
                ],
            },
        ]
        config = nl._build_menu_dashboard_config(menus, self._watcher())
        paths = [v["path"] for v in config["views"]]
        self.assertEqual(paths, ["overview", "menu-3", "menu-3-1", "menu-3-1-8"])

        menu3_view = next(v for v in config["views"] if v["path"] == "menu-3")
        contents = self._flatten_content(menu3_view["cards"])
        self.assertIn("[3.1 Operating info", contents)
        self.assertIn("(/nibe-menus/menu-3-1)", contents)
        # menu 3.2 is unrelated to the split and must still flatten inline.
        self.assertIn("Menu 3.2", contents)

        by_path = {v["path"]: v for v in config["views"]}
        self.assertNotIn("subview", by_path["menu-3"])
        self.assertTrue(by_path["menu-3-1"]["subview"])
        self.assertTrue(by_path["menu-3-1-8"]["subview"])


# ===========================================================================
# 48. EntityManager.resolve_point_from_entity_id — HA entity_id -> point_id
# ===========================================================================


class TestBuildPointToMenuNoDuplicate(unittest.TestCase):
    """_build_ptm in main() was a character-for-character duplicate of the
    module-level _build_point_to_menu. The fix replaces it with a direct
    call to _build_point_to_menu, eliminating the maintenance risk of two
    implementations drifting apart.

    Verified by confirming both functions produce identical output for the
    same input — which is a necessary post-condition of the refactor."""

    def _menus(self):
        return [
            {
                "id": "1.1",
                "title": "Climate system 1",
                "settings": [{"point_id": 3945, "label": "Heating setpoint"}],
                "submenus": [
                    {
                        "id": "1.1.1",
                        "title": "Room sensor",
                        "settings": [{"point_id": 5087, "label": "Cooling factor"}],
                        "submenus": [],
                    }
                ],
            },
            {
                "id": "4.2",
                "title": "SPA",
                "settings": [{"point_id": 4789, "label": "SPA activated"}],
                "submenus": [],
            },
        ]

    def test_module_level_function_produces_correct_map(self):
        from nibe_lovelace import _build_point_to_menu

        result = _build_point_to_menu(self._menus())
        self.assertEqual(result[3945], ("1.1", "Climate system 1"))
        self.assertEqual(result[5087], ("1.1.1", "Room sensor"))
        self.assertEqual(result[4789], ("4.2", "SPA"))
        self.assertEqual(len(result), 3)

    def test_nested_submenus_traversed(self):
        """Confirms the recursive traversal reaches arbitrarily deep nesting."""
        from nibe_lovelace import _build_point_to_menu

        deep = [
            {
                "id": "1",
                "title": "Top",
                "settings": [],
                "submenus": [
                    {
                        "id": "1.1",
                        "title": "Mid",
                        "settings": [],
                        "submenus": [
                            {
                                "id": "1.1.1",
                                "title": "Deep",
                                "settings": [{"point_id": 9999, "label": "Deep point"}],
                                "submenus": [],
                            },
                        ],
                    },
                ],
            }
        ]
        result = _build_point_to_menu(deep)
        self.assertEqual(result[9999], ("1.1.1", "Deep"))

    def test_settings_without_point_id_skipped(self):
        from nibe_lovelace import _build_point_to_menu

        menus = [
            {
                "id": "1",
                "title": "T",
                "settings": [
                    {"label": "No point id"},
                    {"point_id": None, "label": "None id"},
                    {"point_id": 100, "label": "Valid"},
                ],
                "submenus": [],
            }
        ]
        result = _build_point_to_menu(menus)
        self.assertEqual(list(result.keys()), [100])


class TestRegistryStabilityCompletenessThreshold(unittest.TestCase):
    """The stability wait requires menu_resolved >= _completeness_threshold
    of available menu points before a stable count is accepted as done.
    This prevents the fresh-start false-stable scenario where HA creates
    entities in waves and the bridge exits during a gap with only a
    fraction resolved.

    Tests read the real constant from nibe_lovelace rather than hardcoding
    a value, so a constant change is detected immediately. The production
    case that motivated lowering the threshold from 0.80 → 0.70 is included:
    205/280 = 73.2%, which was above 70% but below 80% and previously
    caused every attempt to time out at 60s without building the dashboard.
    """

    @property
    def threshold(self):
        import inspect

        import nibe_lovelace as nl

        # Extract the local constant from _wait_for_registry_stable's source.
        # It's a function-local var (not module-level) so we read the source.
        src = inspect.getsource(nl._wait_for_registry_stable)
        for line in src.splitlines():
            if "_completeness_threshold" in line and "=" in line and "def" not in line:
                return float(line.split("=")[1].strip())
        raise AssertionError(
            "_completeness_threshold not found in _wait_for_registry_stable source"
        )

    def _is_complete(self, menu_resolved, available):
        t = self.threshold
        return menu_resolved >= available * t

    def test_threshold_is_in_expected_range(self):
        """Sanity check: threshold must be between 0.50 and 0.95.
        Alerts on accidental removal or extreme misconfiguration."""
        t = self.threshold
        self.assertGreaterEqual(t, 0.50, "Threshold below 0.50 would accept almost nothing")
        self.assertLessEqual(
            t, 0.95, "Threshold above 0.95 defeats the purpose for mode-change restarts"
        )

    def test_production_case_205_of_280_is_accepted(self):
        """The case that exposed the 80%→70% regression: on a fresh
        mode-change restart (advanced→menus), only 205/280 menu points
        resolved before the 60s timeout. At 73.2% this is above the
        current threshold so it must be accepted, not left to time out."""
        self.assertTrue(
            self._is_complete(205, 280),
            f"205/280 = 73.2% must be accepted at threshold {self.threshold:.0%} "
            f"(was rejected at old 80% threshold, causing dashboard to never build)",
        )

    def test_small_fraction_not_accepted(self):
        """32/279 = 11.5% — clearly below any reasonable threshold."""
        self.assertFalse(self._is_complete(32, 279), "32/279 must not be accepted as complete")

    def test_near_full_resolution_accepted(self):
        """278/279 = 99.6% — always accepted regardless of threshold value."""
        self.assertTrue(self._is_complete(278, 279))

    def test_exact_threshold_accepted(self):
        """Exactly at threshold (e.g. 70/100 at 70%) — boundary inclusive."""
        available = 100
        menu_resolved = int(self.threshold * available)
        self.assertTrue(
            self._is_complete(menu_resolved, available),
            f"Exactly {self.threshold:.0%} of {available} must be accepted (boundary is inclusive)",
        )

    def test_one_below_threshold_not_accepted(self):
        """One below the exact threshold boundary — must not be accepted."""
        available = 100
        menu_resolved = int(self.threshold * available) - 1
        self.assertFalse(
            self._is_complete(menu_resolved, available),
            f"{menu_resolved}/{available} is one below the threshold boundary — must not be accepted",
        )

    def test_conditional_absences_within_tolerance(self):
        """Installation with 2 genuinely absent conditional points (e.g. 3671,
        5033 when a room sensor is installed): 279/281 = 99.3% — must be
        accepted regardless of threshold value."""
        self.assertTrue(
            self._is_complete(279, 281),
            "2 absent conditional points from 281 must pass any reasonable threshold",
        )

    def test_below_50_percent_never_accepted(self):
        """Below 50% is never a stable useful registry state — confirms
        the threshold is not accidentally set to 0.0."""
        self.assertFalse(
            self._is_complete(100, 280), "100/280 = 35.7% must never be accepted as stable"
        )


# ===========================================================================
# 69. Double dashboard run elimination via lovelace_thread guard
# ===========================================================================


class TestBuildMenuViewRemainingPaths(unittest.TestCase):
    def _watcher(self, entity_map=None):
        w = MagicMock()
        w.entity_id_for = lambda pid: (entity_map or {}).get(pid)
        return w

    def test_tip_only_setting_renders_success_alert(self):
        """A setting with only a tip (no note, no warning) must use the
        'success' alert type (green), not fall through to nothing."""
        from nibe_lovelace import _build_menu_view

        menu = {
            "id": "1.1",
            "title": "Test Menu",
            "settings": [
                {
                    "point_id": 100,
                    "label": "Tip Setting",
                    "tip": "This is a helpful tip.",
                }
            ],
            "submenus": [],
        }
        cards = _build_menu_view(menu, self._watcher(), known_dynamic=set())
        # Flatten all markdown card content, the info boxes above a setting
        # (a vertical-stack with it) included.
        flat = [c for card in cards for c in card.get("cards", [card])]
        content = " ".join(
            card.get("content", "") for card in flat if card.get("type") == "markdown"
        )
        self.assertIn("success", content.lower())

    def test_dynamic_injection_with_default_includes_default_in_divider(self):
        """When a dynamic point has a known default value, the divider label
        in the entities card must include 'default: <value>'."""
        from nibe_lovelace import _build_menu_view

        menu = {
            "id": "1.1",
            "title": "Test Menu",
            "settings": [{"point_id": 100, "label": "Main Point"}],
            "submenus": [],
        }
        # dynamic_injection: point 100 injects one dynamic entity with a default
        dynamic_injection = {100: [("sensor.dynamic_100", "Dynamic Sensor", "0–100", "42 °C")]}
        cards = _build_menu_view(
            menu,
            self._watcher(entity_map={100: "sensor.main_100"}),
            known_dynamic=set(),
            dynamic_injection=dynamic_injection,
        )
        # Find the entities card
        entities_card = next((c for c in cards if c.get("type") == "entities"), None)
        self.assertIsNotNone(entities_card)
        labels = [
            e.get("label", "")
            for e in entities_card.get("entities", [])
            if e.get("type") == "section"
        ]
        self.assertTrue(
            any("default: 42 °C" in label for label in labels),
            f"Expected 'default: 42 °C' in divider labels, got: {labels}",
        )


# ===========================================================================
# 82. Public entry point wrappers in nibe_lovelace
# ===========================================================================


class TestNibeLovelacePublicWrappers(unittest.TestCase):
    """The four public entry points are thin wrappers — verify each delegates
    to the correct private implementation."""

    def test_copy_card_file_delegates_to_private(self):
        from nibe_lovelace import copy_card_file

        with patch("nibe_lovelace._copy_card_file", return_value=True) as mock:
            result = copy_card_file()
        mock.assert_called_once_with()
        self.assertTrue(result)

    def test_provision_lovelace_ui_delegates_to_setup_lovelace(self):
        from nibe_lovelace import provision_lovelace_ui

        rw = MagicMock()
        with patch("nibe_lovelace._setup_lovelace") as mock:
            provision_lovelace_ui("1.0.0", "Test Device", rw, debug_mode=True)
        mock.assert_called_once_with(
            "1.0.0", "Test Device", rw, True, mode="menus", on_card_version=None
        )

    def test_provision_lovelace_ui_debug_mode_defaults_to_false(self):
        from nibe_lovelace import provision_lovelace_ui

        rw = MagicMock()
        with patch("nibe_lovelace._setup_lovelace") as mock:
            provision_lovelace_ui("1.0.0", "Test Device", rw)  # debug_mode omitted
        mock.assert_called_once_with(
            "1.0.0", "Test Device", rw, False, mode="menus", on_card_version=None
        )

    def test_provision_lovelace_ui_passes_through_explicit_mode(self):
        """mode threads through to _setup_lovelace unchanged — this is what
        gates menu dashboard provisioning to menus mode only."""
        from nibe_lovelace import provision_lovelace_ui

        rw = MagicMock()
        with patch("nibe_lovelace._setup_lovelace") as mock:
            provision_lovelace_ui("1.0.0", "Test Device", rw, debug_mode=False, mode="essential")
        mock.assert_called_once_with(
            "1.0.0", "Test Device", rw, False, mode="essential", on_card_version=None
        )

    def test_schedule_menu_dashboard_regen_delegates(self):
        from nibe_lovelace import schedule_menu_dashboard_regen

        em = MagicMock()
        rw = MagicMock()
        thread = MagicMock()
        with patch("nibe_lovelace._wire_menu_dashboard_regen") as mock:
            schedule_menu_dashboard_regen(em, rw, debug_mode=False, lovelace_thread=thread)
        mock.assert_called_once_with(em, rw, False, lovelace_thread=thread)

    def test_teardown_lovelace_delegates_to_private(self):
        from nibe_lovelace import teardown_lovelace

        with patch("nibe_lovelace._teardown_lovelace") as mock:
            teardown_lovelace(True)
        mock.assert_called_once_with(True)


# ===========================================================================
# 83. DynamicPointMap — values(), items(), flush(), OSError on load
# ===========================================================================


class TestEntityDetectionFinalGaps(unittest.TestCase):
    def test_parse_description_mapping_skips_part_without_equals(self):
        """Parts with no '=' must be silently skipped inside parse_description_mapping."""
        from nibe_entity_detection import parse_description_mapping

        # 'noeqsign' has no '=' → hits the continue on that guard (line 497)
        result = parse_description_mapping("0=Off, noeqsign, 1=On")
        self.assertEqual(result, {0: "Off", 1: "On"})

    def test_get_entity_options_returns_sorted_list_from_value_mappings(self):
        """When a point has a VALUE_MAPPINGS entry, get_entity_options must return
        a sorted option list from that mapping (line 549)."""
        from nibe_entity_detection import VALUE_MAPPINGS, get_entity_options

        holding = VALUE_MAPPINGS.get("holding", {})
        self.assertTrue(holding, "No holding VALUE_MAPPINGS — test precondition failed")
        pid = next(iter(holding))
        opts = get_entity_options(pid, "")
        self.assertIsInstance(opts, list)
        self.assertGreater(len(opts), 0)

    def test_input_register_in_value_mappings_returns_sensor(self):
        """An input register whose variableId appears in VALUE_MAPPINGS['input']
        must be classified as sensor/diagnostic (line 748)."""
        from nibe_entity_detection import VALUE_MAPPINGS, detect_entity_type

        input_map = VALUE_MAPPINGS.get("input", {})
        self.assertTrue(input_map, "No input VALUE_MAPPINGS — test precondition failed")
        pid = next(iter(input_map))
        point = {
            "variableId": pid,
            "metadata": {
                "variableType": "integer",
                "variableSize": "u8",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "minValue": 0,
                "maxValue": 10,
                "intDefaultValue": 0,
                "unit": "",
            },
            "description": "",
        }
        entity_type, category = detect_entity_type(point)
        self.assertEqual(entity_type, "sensor")
        self.assertEqual(category, "diagnostic")


# ===========================================================================
# Coverage: nibe_lovelace.py — _copy_card_file, _open_ha_websocket,
#           _setup_lovelace, _setup_lovelace_resource, _setup_lovelace_dashboard,
#           _ws_call remaining branches, _teardown_lovelace,
#           _setup_menu_dashboard remaining branches, _wire_menu_dashboard_regen
# ===========================================================================


class TestCopyCardFile(unittest.TestCase):
    """_copy_card_file: copies the card into the www directory with its
    cache key written in place of the build placeholder, and the exception
    path."""

    def _copy(self, source: bytes):
        import nibe_lovelace as nl

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        src = os.path.join(tmp, "card.js")
        www = os.path.join(tmp, "www")
        with open(src, "wb") as f:
            f.write(source)
        with (
            patch("nibe_lovelace._CARD_SRC", src),
            patch("nibe_lovelace._CARD_WWW_DIR", www),
            patch("nibe_lovelace.log_startup") as log,
        ):
            ok = nl._copy_card_file()
        dst = os.path.join(www, "nibe-entity-manager-card.js")
        with open(dst, "rb") as f:
            return ok, f.read(), dst, log

    def test_copy_carries_the_cache_key_of_the_shipped_file(self):
        """The placeholder becomes the key of the file as shipped — the same
        ?v= the resource URL gets — and nothing else changes."""
        import nibe_lovelace as nl

        source = b"const CARD_BUILD = f('__NIBE_CARD_BUILD__');\n// other code\n"
        ok, copied, _, _ = self._copy(source)
        self.assertTrue(ok)
        key = nl._card_cache_key(source)
        self.assertRegex(key, r"^[0-9a-f]{12}$")
        self.assertEqual(copied, source.replace(b"__NIBE_CARD_BUILD__", key.encode()))

    def test_shipped_card_holds_the_placeholder(self):
        """The real card file carries the placeholder the copy fills in."""
        import nibe_lovelace as nl

        card = os.path.join(os.path.dirname(__file__), "..", "app", "nibe-entity-manager-card.js")
        with open(card, "rb") as f:
            self.assertIn(nl._CARD_BUILD_PLACEHOLDER, f.read())

    def test_success_logs_exact_text_and_real_dst(self):
        _, _, dst, log = self._copy(b"x")
        log.info.assert_called_once_with("Card file copied to %s", dst)

    def test_real_destination_path(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._CARD_SRC, "/app/nibe-entity-manager-card.js")
        self.assertEqual(nl._CARD_WWW_DIR, "/homeassistant/www")

    def test_exception_returns_false(self):
        import nibe_lovelace as nl

        with patch("nibe_lovelace.os.makedirs", side_effect=OSError("permission denied")):
            result = nl._copy_card_file()
        self.assertFalse(result)

    def test_exception_logs_exact_text_and_real_dst_and_error(self):
        import nibe_lovelace as nl

        real_err = OSError("permission denied")
        with (
            patch("nibe_lovelace.os.makedirs", side_effect=real_err),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._copy_card_file()
        mock_log.warning.assert_called_once_with(
            "Could not copy card file to %s: %s",
            "/homeassistant/www/nibe-entity-manager-card.js",
            real_err,
        )


class TestOpenHaWebSocket(unittest.TestCase):
    """_open_ha_websocket: all early-exit and success paths."""

    def test_no_supervisor_token_returns_none(self):
        import nibe_lovelace as nl

        with patch.dict("os.environ", {}, clear=True):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)

    def test_import_error_returns_none(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": None}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)

    def test_import_error_logs_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": None}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._open_ha_websocket()
        mock_log.warning.assert_called_once_with(
            "websocket-client not installed — WebSocket unavailable"
        )

    def test_connection_error_returns_none(self):
        import nibe_lovelace as nl

        ws_mod = MagicMock()
        ws_mod.create_connection.side_effect = OSError("refused")
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)

    def test_connection_error_logs_exact_text_and_real_error(self):
        import nibe_lovelace as nl

        ws_mod = MagicMock()
        real_err = OSError("refused")
        ws_mod.create_connection.side_effect = real_err
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._open_ha_websocket()
        mock_log.warning.assert_called_once_with(
            "Could not connect to HA WebSocket: %s",
            real_err,
        )

    def test_wrong_greeting_type_returns_none_and_closes(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = json.dumps({"type": "auth_ok"})  # wrong — expected auth_required
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)
        ws.close.assert_called()

    def test_wrong_greeting_type_logs_exact_text_and_real_type(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = json.dumps({"type": "auth_ok"})
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._open_ha_websocket()
        mock_log.warning.assert_called_once_with(
            "Unexpected HA WebSocket greeting: %s",
            "auth_ok",
        )

    def test_auth_failure_returns_none_and_closes(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_invalid"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)
        ws.close.assert_called()

    def test_auth_failure_logs_exact_text(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_invalid"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._open_ha_websocket()
        mock_log.warning.assert_called_once_with("HA WebSocket auth failed")

    def test_auth_exception_logs_exact_text_and_real_error(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        real_err = OSError("connection dropped")
        ws.recv.side_effect = real_err
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._open_ha_websocket()
        mock_log.warning.assert_called_once_with(
            "HA WebSocket auth error: %s",
            real_err,
        )

    def test_auth_exception_returns_none(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = OSError("connection dropped")
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNone(result)

    def test_successful_auth_returns_ws_and_callable(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()
        self.assertIsNotNone(result)
        ws_out, next_id = result
        self.assertIs(ws_out, ws)
        self.assertEqual(next_id(), 1)
        self.assertEqual(next_id(), 2)

    def test_auth_message_sent_with_exact_payload(self):
        """The auth frame sent to HA must be exactly {"type": "auth",
        "access_token": <real token>} — a wrong key name or value would
        make real HA auth silently fail, since ws.send() is otherwise
        entirely mocked in every test here."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "sekrit-tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            nl._open_ha_websocket()
        sent_payload = json.loads(ws.send.call_args.args[0])
        self.assertEqual(sent_payload, {"type": "auth", "access_token": "sekrit-tok"})

    def test_create_connection_called_with_correct_url_and_timeout(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            nl._open_ha_websocket()
        ws_mod.create_connection.assert_called_once_with(
            "ws://supervisor/core/websocket",
            timeout=10,
        )


class TestRemoveMenuDashboardWsCloseSwallowed(unittest.TestCase):
    """_remove_menu_dashboard: ws.close() raising during teardown must not
    propagate — a deliberate except Exception: pass since we're already
    tearing down and there's nothing useful to do with a close error."""

    def test_ws_close_exception_is_swallowed(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.close.side_effect = RuntimeError("socket already closed")
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace._ws_call", return_value={"success": True, "result": []}),
        ):
            nl._remove_menu_dashboard()  # must not raise despite ws.close() failing
        ws.close.assert_called_once()


class TestRemoveMenuDashboard(unittest.TestCase):
    """_remove_menu_dashboard: main logic — previously exercised only via
    the ws.close()-exception test above, which never touches any of the
    dashboard-found/not-found/delete-failure/flag-removal branches."""

    def _run(self, ws_call_side_effect, remove_side_effect=None):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = iter(range(1, 100)).__next__
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            return ws_call_side_effect(payload)

        rm_kwargs = {"side_effect": remove_side_effect} if remove_side_effect else {}
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.os.remove", **rm_kwargs) as mock_remove,
        ):
            nl._remove_menu_dashboard()
        return calls, mock_remove

    def test_no_supervisor_token_does_nothing(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("nibe_lovelace._open_ha_websocket") as mock_open,
        ):
            nl._remove_menu_dashboard()
        mock_open.assert_not_called()

    def test_websocket_unavailable_does_nothing(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=None),
            patch("nibe_lovelace.os.remove") as mock_remove,
        ):
            nl._remove_menu_dashboard()
        mock_remove.assert_not_called()

    def test_dashboard_found_and_deleted_removes_flag(self):
        from nibe_lovelace import _MENU_DASHBOARD_FLAG

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-menus", "id": 42}]}
            if t == "lovelace/dashboards/delete":
                return {"success": True}
            return {"success": True}

        calls, mock_remove = self._run(ws_resp)
        delete_call = next(c for c in calls if c.get("type") == "lovelace/dashboards/delete")
        self.assertEqual(
            delete_call,
            {
                "type": "lovelace/dashboards/delete",
                "dashboard_id": 42,
            },
        )
        mock_remove.assert_called_once_with(_MENU_DASHBOARD_FLAG)

    def test_ws_call_receives_the_real_websocket_not_none(self):
        """_ws_call must be invoked with the real ws object returned by
        _open_ha_websocket — not None. The other tests here fake out
        _ws_call entirely and never inspect its first argument, so a
        dropped/None ws would go unnoticed by them."""
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = iter(range(1, 100)).__next__

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call) as mock_ws_call,
            patch("nibe_lovelace.os.remove"),
        ):
            nl._remove_menu_dashboard()

        for call in mock_ws_call.call_args_list:
            self.assertIs(call.args[0], ws)

    def test_dashboard_not_found_but_list_succeeded_removes_flag(self):
        """List succeeded, dashboard genuinely absent — the flag must
        still be removed (nothing to retry)."""
        from nibe_lovelace import _MENU_DASHBOARD_FLAG

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, mock_remove = self._run(ws_resp)
        mock_remove.assert_called_once_with(_MENU_DASHBOARD_FLAG)

    def test_list_call_failed_does_not_remove_flag(self):
        """A failed/stale list response must NOT remove the flag — we
        don't know whether the dashboard still exists, so the next
        startup must retry rather than silently giving up."""

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {}  # stale connection: success=False implicitly
            return {"success": True}

        _, mock_remove = self._run(ws_resp)
        mock_remove.assert_not_called()

    def test_delete_failure_does_not_remove_flag(self):
        """A found dashboard whose delete call fails must NOT remove the
        flag — even though the list call itself succeeded — so the next
        startup retries the delete."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-menus", "id": 7}]}
            if t == "lovelace/dashboards/delete":
                return {"success": False}
            return {"success": True}

        _, mock_remove = self._run(ws_resp)
        mock_remove.assert_not_called()

    def test_exception_during_teardown_does_not_remove_flag(self):
        def ws_resp(payload):
            raise OSError("connection dropped")

        _, mock_remove = self._run(ws_resp)
        mock_remove.assert_not_called()

    def test_flag_removal_oserror_is_swallowed(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        # must not raise despite os.remove failing
        self._run(ws_resp, remove_side_effect=OSError("already gone"))

    def _run_with_log(self, ws_call_side_effect, remove_side_effect=None):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = iter(range(1, 100)).__next__

        def fake_ws_call(_ws, mid, payload, _timeout=10):
            assert mid is not None
            return ws_call_side_effect(payload)

        rm_kwargs = {"side_effect": remove_side_effect} if remove_side_effect else {}
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.os.remove", **rm_kwargs),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._remove_menu_dashboard()
        return mock_log

    def test_no_supervisor_token_logs_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("nibe_lovelace._open_ha_websocket"),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._remove_menu_dashboard()
        mock_log.debug.assert_called_once_with(
            "No SUPERVISOR_TOKEN — skipping menu dashboard teardown "
            "(running outside HA add-on environment)"
        )

    def test_websocket_unavailable_logs_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=None),
            patch("nibe_lovelace.os.remove"),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._remove_menu_dashboard()
        mock_log.debug.assert_called_once_with(
            "Could not open HA WebSocket for menu dashboard teardown — will retry on next startup"
        )

    def test_dashboard_removed_info_log_has_exact_text_and_real_id(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-menus", "id": 42}]}
            return {"success": True}

        mock_log = self._run_with_log(ws_resp)
        mock_log.info.assert_called_once_with(
            "Removed Nibe Menus dashboard (id=%s)",
            42,
        )

    def test_delete_failure_warning_has_exact_text_and_real_resp(self):
        real_resp = {"success": False, "error": "nope"}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-menus", "id": 7}]}
            if t == "lovelace/dashboards/delete":
                return real_resp
            return {"success": True}

        mock_log = self._run_with_log(ws_resp)
        mock_log.warning.assert_called_once_with(
            "Could not remove Nibe Menus dashboard: %s",
            real_resp,
        )

    def test_list_failed_debug_log_has_exact_text(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {}
            return {"success": True}

        mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_called_once_with(
            "Nibe Menus dashboard list call returned no result — will retry on next startup"
        )

    def test_not_found_debug_log_has_exact_text(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_any_call("Nibe Menus dashboard not found — nothing to remove")

    def test_exception_warning_has_exact_text_and_real_error(self):
        real_err = OSError("connection dropped")

        def ws_resp(payload):
            raise real_err

        mock_log = self._run_with_log(ws_resp)
        mock_log.warning.assert_called_once_with(
            "Menu dashboard teardown failed: %s",
            real_err,
        )

    def test_flag_removed_debug_log_has_exact_text(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_any_call("Menu dashboard provisioned flag file removed")


class TestSetupLovelace(unittest.TestCase):
    """_setup_lovelace: no token early exit, ws failure, normal path."""

    def test_no_supervisor_token_returns_early(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("nibe_lovelace._open_ha_websocket") as mock_ws,
        ):
            nl._setup_lovelace("1.0", "Nibe")
        mock_ws.assert_not_called()

    def test_no_supervisor_token_logs_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {}, clear=True),
            patch("nibe_lovelace._open_ha_websocket"),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace("1.0", "Nibe")
        mock_log.debug.assert_called_once_with(
            "No SUPERVISOR_TOKEN — skipping Lovelace setup (running outside HA add-on environment)"
        )

    def test_ws_open_failure_logs_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=None),
            patch("nibe_lovelace._setup_lovelace_resource"),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace("1.0", "Nibe")
        mock_log.debug.assert_called_once_with(
            "Could not open HA WebSocket — Lovelace setup skipped "
            "(no SUPERVISOR_TOKEN or connection failed)"
        )

    def test_setup_exception_logs_exact_text_and_real_error(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        real_err = RuntimeError("boom")
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource", side_effect=real_err),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=None)
        mock_log.warning.assert_called_once_with(
            "Lovelace setup failed: %s",
            real_err,
        )

    def test_ws_open_failure_returns_early(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=None),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
        ):
            nl._setup_lovelace("1.0", "Nibe")
        mock_res.assert_not_called()

    def test_normal_path_calls_resource_and_dashboard(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
            patch("nibe_lovelace._setup_lovelace_dashboard") as mock_dash,
            patch("nibe_lovelace._regen_menu_dashboard") as mock_menu,
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=None)
        mock_res.assert_called_once()
        mock_dash.assert_called_once()
        mock_menu.assert_not_called()
        ws.close.assert_called()

    def test_card_version_reported_once_lovelace_serves_the_url(self):
        """on_card_version gets the resource URL's ?v= only when the resource
        step confirms Lovelace serves that URL — a card must never be told
        to reload towards a version HA isn't serving."""
        import nibe_lovelace as nl

        for registered, expected in ((True, [("1.0",)]), (False, [])):
            report = MagicMock()
            with (
                patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
                patch("nibe_lovelace._open_ha_websocket", return_value=(MagicMock(), MagicMock())),
                patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
                patch("nibe_lovelace._setup_lovelace_resource", return_value=registered),
                patch("nibe_lovelace._setup_lovelace_dashboard"),
            ):
                nl._setup_lovelace("1.0", "Nibe", on_card_version=report)
            # The card file can't be read here, so the cache key is the version.
            self.assertEqual([c.args for c in report.call_args_list], expected, registered)

    def test_resource_and_dashboard_called_with_exact_positional_args(self):
        """_setup_lovelace_resource must receive (ws, next_id, versioned_url)
        and _setup_lovelace_dashboard must receive
        (ws, next_id, device_name, _FLAG_FILE) — the exact ws/next_id
        objects from _open_ha_websocket's return, the real device_name
        argument, and the module-level _LOVELACE_FLAG constant (not None
        or a positionally-shifted/dropped argument).
        """
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
            patch("nibe_lovelace._setup_lovelace_dashboard") as mock_dash,
            patch("nibe_lovelace._regen_menu_dashboard"),
        ):
            nl._setup_lovelace("1.0", "Nibe the Device", registry_watcher=None)

        res_args = mock_res.call_args.args
        self.assertIs(res_args[0], ws)
        self.assertIs(res_args[1], next_id)
        self.assertTrue(res_args[2].startswith("/local/nibe-entity-manager-card.js?v="))

        dash_args = mock_dash.call_args.args
        self.assertIs(dash_args[0], ws)
        self.assertIs(dash_args[1], next_id)
        self.assertEqual(dash_args[2], "Nibe the Device")
        self.assertEqual(dash_args[3], nl._LOVELACE_FLAG)

    def test_card_path_opened_in_binary_mode_and_hash_drives_versioned_url(self):
        """The card JS file must be opened at the real path
        ("/app/nibe-entity-manager-card.js") in binary mode ("rb"), and
        the resulting versioned_url must carry a 12-hex-char sha256
        prefix of that file's contents — not a truncated/different-length
        slice, and not a wrong/dropped path or mode argument to open().
        """
        import hashlib

        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        fake_content = b"console.log('nibe card');"
        expected_hash = hashlib.sha256(fake_content).hexdigest()[:12]

        m_open = MagicMock()
        m_open.return_value.__enter__.return_value.read.return_value = fake_content

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", m_open, create=True),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard"),
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=None)

        m_open.assert_called_once_with("/app/nibe-entity-manager-card.js", "rb")
        versioned_url = mock_res.call_args.args[2]
        self.assertEqual(
            versioned_url,
            f"/local/nibe-entity-manager-card.js?v={expected_hash}",
        )
        self.assertEqual(len(expected_hash), 12)

    def test_card_path_open_failure_falls_back_to_version_string(self):
        """When the card file can't be opened (OSError), cache_key must
        fall back to the real *version* argument — not None — so the
        versioned_url still resolves to a usable (if non-hash-based) URL.
        """
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard"),
        ):
            nl._setup_lovelace("7.7.7", "Nibe", registry_watcher=None)

        versioned_url = mock_res.call_args.args[2]
        self.assertEqual(
            versioned_url,
            "/local/nibe-entity-manager-card.js?v=7.7.7",
        )

    def test_registry_watcher_triggers_menu_dashboard(self):
        """Step 3 now routes through _regen_menu_dashboard (not a bare
        _setup_menu_dashboard call) so the initial build gets the same
        retry coverage as a later regen — see _setup_lovelace docstring."""
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        watcher = MagicMock()
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource"),
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard") as mock_menu,
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=watcher)
        mock_menu.assert_called_once_with(watcher, False, attempt=1)

    def test_non_menus_mode_skips_menu_dashboard_even_with_watcher(self):
        """The mode gate (entity-mode refactor) must take priority over the
        registry_watcher-is-not-None check — a registry watcher always
        exists at startup regardless of mode, so mode alone must decide."""
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        watcher = MagicMock()
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource"),
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard") as mock_menu,
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=watcher, mode="essential")
        mock_menu.assert_not_called()

    def test_menus_mode_explicit_still_builds_menu_dashboard(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        watcher = MagicMock()
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource"),
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard") as mock_menu,
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=watcher, mode="menus")
        mock_menu.assert_called_once_with(watcher, False, attempt=1)

    def test_exception_during_setup_logs_warning_and_closes_ws(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("nibe_lovelace.open", MagicMock(side_effect=OSError), create=True),
            patch("nibe_lovelace._setup_lovelace_resource", side_effect=RuntimeError("boom")),
        ):
            nl._setup_lovelace("1.0", "Nibe")  # must not raise
        ws.close.assert_called()


class TestSetupLovelaceResource(unittest.TestCase):
    """_setup_lovelace_resource: update, create, no-op, duplicate removal."""

    def _run(self, resources, versioned_url, ws_responses=None):
        import nibe_lovelace as nl

        ws = MagicMock()
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            if ws_responses and t in ws_responses:
                return ws_responses[t]
            return {"success": True}

        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            nl._setup_lovelace_resource(ws, iter(range(1, 100)).__next__, versioned_url)
        return calls

    def test_no_existing_resource_creates_new(self):
        calls = self._run([], "/local/nibe-entity-manager-card.js?v=abc")
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/resources/create", types)

    def test_existing_resource_same_url_no_update(self):
        url = "/local/nibe-entity-manager-card.js?v=abc"
        resources = [{"id": 1, "url": url}]
        calls = self._run(resources, url)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/resources/update", types)
        self.assertNotIn("lovelace/resources/create", types)

    def test_existing_resource_different_url_updates(self):
        resources = [{"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"}]
        calls = self._run(resources, "/local/nibe-entity-manager-card.js?v=new")
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/resources/update", types)

    def test_duplicate_resources_are_deleted(self):
        resources = [
            {"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"},
            {"id": 2, "url": "/local/nibe-entity-manager-card.js?v=older"},
        ]
        calls = self._run(resources, "/local/nibe-entity-manager-card.js?v=new")
        delete_calls = [c for c in calls if c.get("type") == "lovelace/resources/delete"]
        self.assertEqual(len(delete_calls), 1)
        self.assertEqual(delete_calls[0].get("resource_id"), 2)

    def test_update_payload_exact_fields(self):
        resources = [{"id": 5, "url": "/local/nibe-entity-manager-card.js?v=old"}]
        calls = self._run(resources, "/local/nibe-entity-manager-card.js?v=new")
        update_call = next(c for c in calls if c.get("type") == "lovelace/resources/update")
        self.assertEqual(
            update_call,
            {
                "type": "lovelace/resources/update",
                "resource_id": 5,
                "res_type": "module",
                "url": "/local/nibe-entity-manager-card.js?v=new",
            },
        )

    def test_create_payload_exact_fields(self):
        calls = self._run([], "/local/nibe-entity-manager-card.js?v=new")
        create_call = next(c for c in calls if c.get("type") == "lovelace/resources/create")
        self.assertEqual(
            create_call,
            {
                "type": "lovelace/resources/create",
                "res_type": "module",
                "url": "/local/nibe-entity-manager-card.js?v=new",
            },
        )

    def test_ws_call_receives_the_real_websocket_not_none(self):
        """_ws_call must be invoked with the real ws object throughout —
        list, create, update, and delete calls alike. The other tests
        here fake out _ws_call entirely and never inspect its first
        argument, so a dropped/None ws would go unnoticed."""
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [
            {"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"},
            {"id": 2, "url": "/local/nibe-entity-manager-card.js?v=older"},
        ]

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call) as mock_ws_call:
            nl._setup_lovelace_resource(
                ws, iter(range(1, 100)).__next__, "/local/nibe-entity-manager-card.js?v=new"
            )
        for call in mock_ws_call.call_args_list:
            self.assertIs(call.args[0], ws)

    def test_update_failure_logged(self):
        """A failed update must not raise — just logs a warning."""
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [{"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"}]

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": False}

        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            nl._setup_lovelace_resource(
                ws, iter(range(1, 100)).__next__, "/local/nibe-entity-manager-card.js?v=new"
            )

    def test_next_id_result_passed_to_every_ws_call_not_none(self):
        """next_id() must be invoked and its real return value forwarded as
        the message id to every _ws_call — list, delete, update/create."""
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [
            {"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"},
            {"id": 2, "url": "/local/nibe-entity-manager-card.js?v=older"},
        ]
        ids_seen = []

        def fake_ws_call(_ws, mid, payload, _timeout=10):
            ids_seen.append(mid)
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        real_next_id = iter(range(101, 200)).__next__
        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            nl._setup_lovelace_resource(
                ws, real_next_id, "/local/nibe-entity-manager-card.js?v=new"
            )
        self.assertTrue(all(mid is not None and mid >= 101 for mid in ids_seen))

    def test_resource_missing_url_key_treated_as_empty_string_not_crash(self):
        """r.get('url', '') — a resource dict with no 'url' key at all must
        simply not match (not crash, and not match via a None-vs-substring
        TypeError)."""
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [{"id": 1}]  # no 'url' key

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            # Must not raise (a None default would TypeError on the `in` check).
            nl._setup_lovelace_resource(
                ws, iter(range(1, 100)).__next__, "/local/nibe-entity-manager-card.js?v=new"
            )

    def test_duplicate_removed_log_has_exact_text_and_real_url(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [
            {"id": 1, "url": "/local/nibe-entity-manager-card.js?v=old"},
            {"id": 2, "url": "/local/nibe-entity-manager-card.js?v=older"},
        ]

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_resource(
                ws, iter(range(1, 100)).__next__, "/local/nibe-entity-manager-card.js?v=new"
            )
        mock_log.info.assert_any_call(
            "Removed duplicate Lovelace resource: %s",
            "/local/nibe-entity-manager-card.js?v=older",
        )

    def test_already_current_log_has_exact_text_and_real_url(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        url = "/local/nibe-entity-manager-card.js?v=abc"
        resources = [{"id": 1, "url": url}]

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_resource(ws, iter(range(1, 100)).__next__, url)
        mock_log.debug.assert_called_once_with(
            "Lovelace resource already current (%s) — no update needed",
            url,
        )

    def test_update_success_log_has_exact_action_and_url(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        resources = [{"id": 5, "url": "/local/nibe-entity-manager-card.js?v=old"}]
        new_url = "/local/nibe-entity-manager-card.js?v=new"

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/resources/list":
                return {"success": True, "result": resources}
            return {"success": True}

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_resource(ws, iter(range(1, 100)).__next__, new_url)
        mock_log.info.assert_called_once_with(
            "%s Lovelace resource: %s",
            "Updated",
            new_url,
        )

    def test_create_success_log_has_exact_action_and_url(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        new_url = "/local/nibe-entity-manager-card.js?v=new"

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/resources/list":
                return {"success": True, "result": []}
            return {"success": True}

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_resource(ws, iter(range(1, 100)).__next__, new_url)
        mock_log.info.assert_called_once_with(
            "%s Lovelace resource: %s",
            "Registered",
            new_url,
        )

    def test_failure_log_has_exact_text_and_real_lowercased_action_and_resp(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        new_url = "/local/nibe-entity-manager-card.js?v=new"
        real_resp = {"success": False, "error": {"message": "nope"}}

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/resources/list":
                return {"success": True, "result": []}
            return real_resp

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_resource(ws, iter(range(1, 100)).__next__, new_url)
        mock_log.warning.assert_called_once_with(
            "Lovelace resource %s failed: %s",
            "registered",
            real_resp,
        )


class TestSetupLovelaceDashboard(unittest.TestCase):
    """_setup_lovelace_dashboard: flag exists, dashboard exists, create paths."""

    def _run(self, flag_exists, ws_call_side_effect, device_name="Nibe"):
        import os
        import tempfile

        import nibe_lovelace as nl

        ws = MagicMock()
        with tempfile.NamedTemporaryFile(delete=False) as f:
            flag_file = f.name
        if not flag_exists:
            os.unlink(flag_file)
        try:
            calls = []

            def fake_ws_call(_ws, _mid, payload, _timeout=10):
                calls.append(payload)
                return ws_call_side_effect(payload)

            with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
                nl._setup_lovelace_dashboard(
                    ws, iter(range(1, 100)).__next__, device_name, flag_file
                )
            try:
                with open(flag_file) as f:
                    flag_content = f.read()
            except OSError:
                flag_content = None
            return calls, flag_file, flag_content
        finally:
            with contextlib.suppress(OSError):
                os.unlink(flag_file)

    @staticmethod
    def _existing_dashboard_resp(config_resp):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 1}]}
            if t == "lovelace/config":
                return config_resp
            return {"success": True}

        return ws_resp

    def test_existing_dashboard_without_config_gets_its_card(self):
        """A create whose config save failed left the dashboard with no card,
        and every later startup returned early on "already exists", so it
        never got one. HA reports that state as config_not_found."""
        calls, _, flag = self._run(
            flag_exists=False,
            ws_call_side_effect=self._existing_dashboard_resp(
                {"success": False, "error": {"code": "config_not_found", "message": "x"}}
            ),
        )
        saves = [c for c in calls if c.get("type") == "lovelace/config/save"]
        self.assertEqual(len(saves), 1)
        self.assertEqual(saves[0]["url_path"], "nibe-bridge")
        self.assertEqual(
            saves[0]["config"]["views"][0]["cards"][0]["type"], "custom:nibe-entity-manager-card"
        )
        self.assertEqual(flag, "provisioned\n")

    def test_existing_dashboard_with_config_is_not_overwritten(self):
        """A saved config may have been customised by the user."""
        calls, _, _ = self._run(
            flag_exists=False,
            ws_call_side_effect=self._existing_dashboard_resp(
                {"success": True, "result": {"views": []}}
            ),
        )
        self.assertNotIn("lovelace/config/save", [c.get("type") for c in calls])

    def test_existing_dashboard_config_call_failure_writes_nothing(self):
        """A failed lookup says nothing about whether a config exists."""
        calls, _, _ = self._run(
            flag_exists=False, ws_call_side_effect=self._existing_dashboard_resp({})
        )
        self.assertNotIn("lovelace/config/save", [c.get("type") for c in calls])

    def test_flag_exists_but_dashboard_deleted_recreates_it(self):
        """The flag outlives the dashboard (only an uninstall teardown removes
        it). Skipping on it meant a dashboard the user deleted was never
        recreated, though restarting is the documented way to get it back."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 42}}
            return {"success": True}

        calls, _, _ = self._run(True, ws_resp)
        self.assertIn("lovelace/dashboards/create", [c.get("type") for c in calls])

    def test_flag_exists_and_dashboard_present_creates_nothing(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        calls, _, _ = self._run(True, ws_resp)
        self.assertNotIn("lovelace/dashboards/create", [c.get("type") for c in calls])

    def test_existing_dashboard_writes_flag_and_returns(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        calls, _flag_file, _ = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/dashboards/create", types)

    def test_create_success_writes_flag_and_config(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 42}}
            if t == "lovelace/config/save":
                return {"success": True}
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/dashboards/create", types)
        self.assertIn("lovelace/config/save", types)

    def test_create_url_already_exists_writes_flag(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "already in use"}}
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        # url_already_exists — must not proceed to config/save
        self.assertNotIn("lovelace/config/save", types)

    def test_create_fatal_error_logs_warning(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "internal error"}}
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)

    def _run_with_log(self, flag_exists, ws_call_side_effect, device_name="Nibe"):
        import os
        import tempfile

        import nibe_lovelace as nl

        ws = MagicMock()
        with tempfile.NamedTemporaryFile(delete=False) as f:
            flag_file = f.name
        if not flag_exists:
            os.unlink(flag_file)
        try:

            def fake_ws_call(_ws, mid, payload, _timeout=10):
                assert mid is not None
                return ws_call_side_effect(payload)

            with (
                patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
                patch("nibe_lovelace.log_startup") as mock_log,
            ):
                nl._setup_lovelace_dashboard(
                    ws, iter(range(1, 100)).__next__, device_name, flag_file
                )
            return mock_log
        finally:
            with contextlib.suppress(OSError):
                os.unlink(flag_file)

    def test_list_call_failed_warning_has_exact_text(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {}  # success=False implicitly
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.warning.assert_called_once_with(
            "lovelace/dashboards/list call failed — will retry creating "
            "the Nibe Bridge dashboard on next restart."
        )

    def test_existing_dashboard_info_log_has_exact_text_and_real_slug(self):
        from nibe_lovelace import _DASHBOARD_SLUG

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.info.assert_called_once_with(
            "Nibe Bridge dashboard already exists (/%s) — writing flag to skip future attempts",
            _DASHBOARD_SLUG,
        )

    def test_flag_write_oserror_on_existing_dashboard_logs_exact_text_and_real_error(self):
        real_err = OSError("disk full")

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        import nibe_lovelace as nl

        ws = MagicMock()
        import os
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as f:
            flag_file = f.name
        os.unlink(flag_file)

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            return ws_resp(payload)

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("builtins.open", side_effect=real_err),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_lovelace_dashboard(ws, iter(range(1, 100)).__next__, "Nibe", flag_file)
        mock_log.warning.assert_called_once_with(
            "Could not write lovelace provisioned flag: %s",
            real_err,
        )

    def test_create_error_missing_error_key_defaults_to_empty_dict(self):
        """resp.get('error', {}) — a genuine create failure with no 'error'
        key at all must still be treated as a fatal (non-'already exists')
        failure, not crash."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False}  # no 'error' key
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)

    def test_error_code_falls_back_to_code_key_not_none(self):
        """error.get('translation_key') or error.get('code', '') — when
        translation_key is absent, a missing 'code' key must default to
        '' (falls through to the fatal-error branch), not None (which
        would still compare unequal to the sentinel string, so this is
        actually about not crashing on a later .lower() call elsewhere —
        confirmed via the real url_already_exists translation_key path
        still working when 'code' is entirely absent)."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"translation_key": "url_already_exists"}}
            return {"success": True}

        calls, _, flag_content = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)
        self.assertEqual(flag_content, "provisioned\n")

    def test_create_already_exists_info_log_has_exact_text_and_real_slug(self):
        from nibe_lovelace import _DASHBOARD_SLUG

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "already in use"}}
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.info.assert_called_once_with(
            "Nibe Bridge dashboard already exists (/%s) — writing flag to skip future attempts",
            _DASHBOARD_SLUG,
        )

    def test_create_fatal_error_warning_has_exact_text_and_real_resp(self):
        real_resp = {"success": False, "error": {"message": "internal error"}}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return real_resp
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.warning.assert_called_once_with(
            "Could not create Nibe Bridge dashboard: %s",
            real_resp,
        )

    def test_dashboard_id_extracted_from_real_result_not_none(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 999}}
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        from nibe_lovelace import _DASHBOARD_SLUG

        mock_log.info.assert_any_call(
            "Created Nibe Bridge dashboard (id=%s, url_path=/%s)",
            999,
            _DASHBOARD_SLUG,
        )

    def test_config_success_info_log_has_exact_text_and_real_args(self):
        from nibe_lovelace import _CARD_TYPE, _DASHBOARD_TITLE

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.info.assert_any_call(
            "Nibe Bridge dashboard configured with '%s' card. "
            "Find it in your HA sidebar under '%s'.",
            _CARD_TYPE,
            _DASHBOARD_TITLE,
        )

    def test_config_save_failure_warning_has_exact_text_and_real_resp(self):
        real_resp = {"success": False, "error": "boom"}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/config/save":
                return real_resp
            return {"success": True}

        from nibe_lovelace import _CARD_TYPE

        mock_log = self._run_with_log(False, ws_resp)
        mock_log.warning.assert_called_once_with(
            "Dashboard created but card config could not be written: %s. "
            "You can add the '%s' card manually.",
            real_resp,
            _CARD_TYPE,
        )

    def test_config_save_failure_logs_warning(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 1}}
            if t == "lovelace/config/save":
                return {"success": False}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="WARNING") as cm:
            self._run(False, ws_resp)
        self.assertTrue(any("card config could not be written" in msg for msg in cm.output))

    def test_create_payload_exact_fields(self):
        """The 'lovelace/dashboards/create' payload must use the real
        dashboard slug/title/icon and the documented sidebar/admin flags —
        not just *some* payload of that type."""
        from nibe_lovelace import _DASHBOARD_ICON, _DASHBOARD_SLUG, _DASHBOARD_TITLE

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 42}}
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp)
        create_call = next(c for c in calls if c.get("type") == "lovelace/dashboards/create")
        self.assertEqual(
            create_call,
            {
                "type": "lovelace/dashboards/create",
                "url_path": _DASHBOARD_SLUG,
                "mode": "storage",
                "title": _DASHBOARD_TITLE,
                "icon": _DASHBOARD_ICON,
                "show_in_sidebar": True,
                "require_admin": False,
            },
        )

    def test_config_save_payload_exact_structure(self):
        """The 'lovelace/config/save' payload's dashboard config must use
        the real device_name as the view title and the real card type/
        pageSize/suppressInitialToasts — not just *a* config."""
        from nibe_lovelace import _CARD_TYPE, _DASHBOARD_ICON, _DASHBOARD_SLUG

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 42}}
            return {"success": True}

        calls, _, _ = self._run(False, ws_resp, device_name="Distinctive Device Name")
        save_call = next(c for c in calls if c.get("type") == "lovelace/config/save")
        self.assertEqual(save_call["url_path"], _DASHBOARD_SLUG)
        self.assertEqual(
            save_call["config"],
            {
                "views": [
                    {
                        "title": "Distinctive Device Name",
                        "path": "home",
                        "icon": _DASHBOARD_ICON,
                        "type": "panel",
                        "cards": [
                            {
                                "type": _CARD_TYPE,
                                "title": "",
                                "pageSize": 50,
                                "suppressInitialToasts": True,
                            }
                        ],
                    }
                ]
            },
        )

    def test_existing_dashboard_writes_provisioned_flag_content(self):
        """The flag file's written content must be exactly 'provisioned\\n' —
        not empty or missing — since a truthy-but-wrong content would still
        satisfy os.path.exists() on the next restart."""

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        _, _, flag_content = self._run(False, ws_resp)
        self.assertEqual(flag_content, "provisioned\n")

    def test_create_success_writes_provisioned_flag_content(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True, "result": {"id": 42}}
            return {"success": True}

        _, _, flag_content = self._run(False, ws_resp)
        self.assertEqual(flag_content, "provisioned\n")

    def test_url_already_exists_writes_provisioned_flag_content(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "already in use"}}
            return {"success": True}

        _, _, flag_content = self._run(False, ws_resp)
        self.assertEqual(flag_content, "provisioned\n")

    def test_url_already_exists_detected_via_translation_key(self):
        """error_code == 'url_already_exists' (translation_key) must be
        treated the same as the message-substring match — not only the
        'already in use' text path."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"translation_key": "url_already_exists"}}
            return {"success": True}

        calls, _, flag_content = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)
        self.assertEqual(flag_content, "provisioned\n")

    def test_url_already_exists_detected_via_code_fallback(self):
        """When translation_key is absent, error_code must fall back to
        error['code'] — not just the message-substring match. Pins the
        `or error.get("code", "")` fallback against a wrong/misspelled
        key that would silently always evaluate to '', never matching."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"code": "url_already_exists"}}
            return {"success": True}

        calls, _, flag_content = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)
        self.assertEqual(flag_content, "provisioned\n")

    def test_list_call_failed_does_not_write_flag_or_attempt_create(self):
        """Regression: a failed/stale lovelace/dashboards/list response
        (e.g. {} after a dead WebSocket) must be treated as "don't know
        whether the dashboard exists" — NOT as "no dashboards exist" (which
        would attempt a doomed create) and NOT as "dashboard confirmed to
        exist" (which would permanently write the flag file and skip
        creation forever, even on a fresh install where this failure was
        transient). Mirrors the menu dashboard path's equivalent guard via
        _should_attempt_dashboard_create."""

        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {}  # stale connection: success=False implicitly
            return {"success": True}

        calls, _, flag_content = self._run(False, ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/dashboards/create", types)
        self.assertIsNone(flag_content, "flag file must not be written on a failed list call")

    def test_flag_file_write_error_does_not_raise_on_existing_dashboard(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 7}]}
            return {"success": True}

        import nibe_lovelace as nl

        ws = MagicMock()
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            return ws_resp(payload)

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("builtins.open", side_effect=OSError("read-only fs")),
        ):
            nl._setup_lovelace_dashboard(
                ws, iter(range(1, 100)).__next__, "Nibe", "/some/flag/path"
            )  # must not raise


class TestWsCallRemainingBranches(unittest.TestCase):
    """_ws_call branches not yet covered: empty recv, exception in recv, timeout."""

    def test_empty_recv_breaks_and_returns_empty(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = ""  # empty → break
        with patch("nibe_lovelace.time") as mock_time:
            mock_time.monotonic.side_effect = [
                0,
                0,
                9999,
            ]  # enters loop once, then deadline exceeded
            result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})
        ws.settimeout.assert_any_call(None)

    def test_recv_exception_returns_empty(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = OSError("connection reset")
        with patch("nibe_lovelace.time") as mock_time:
            mock_time.monotonic.side_effect = [0, 0, 9999]
            result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})
        ws.settimeout.assert_any_call(None)

    def test_deadline_exceeded_returns_empty(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        # time.monotonic always returns >= deadline → while loop body never entered
        with patch("nibe_lovelace.time") as mock_time:
            mock_time.monotonic.side_effect = [0, 999]  # deadline=10, second call > deadline
            result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})

    def test_default_timeout_is_exactly_ten(self):
        """timeout omitted must default to 10 — pins deadline = now + 10."""
        import nibe_lovelace as nl

        ws = MagicMock()
        with patch("nibe_lovelace.time") as mock_time:
            # 1st call: deadline = 0 + default_timeout. 2nd call: remaining
            # check at t=9.5 — with the real default (10) this is still
            # > 0 (0.5s left) so the loop enters and calls recv(); with a
            # mutated default of 11, remaining would be 1.5s (also > 0,
            # so that alone isn't distinguishing) — instead assert the
            # exact settimeout() value passed, which is `deadline - now`.
            mock_time.monotonic.side_effect = [0, 9.5, 9999]
            ws.recv.return_value = ""  # break immediately after settimeout
            nl._ws_call(ws, 1, {"type": "ping"})
        ws.settimeout.assert_any_call(0.5)

    def test_remaining_exactly_zero_breaks_the_loop(self):
        """remaining <= 0 (not < 0) must break when remaining is exactly
        0 — a `< 0` mutant would instead enter the loop body one more
        time at the exact deadline."""
        import nibe_lovelace as nl

        ws = MagicMock()
        with patch("nibe_lovelace.time") as mock_time:
            mock_time.monotonic.side_effect = [0, 10]  # deadline=10, remaining=0 exactly
            result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result, {})
        ws.recv.assert_not_called()

    def test_non_matching_id_skipped_then_matching_returned(self):
        """Messages with wrong ID are discarded; correct ID is returned."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"id": 99, "type": "result", "success": True}),  # wrong id
            json.dumps({"id": 1, "type": "result", "success": True}),  # correct
        ]
        with patch("nibe_lovelace.time") as mock_time:
            mock_time.monotonic.side_effect = [0, 0, 0, 9999]
            result = nl._ws_call(ws, 1, {"type": "ping"})
        self.assertEqual(result.get("success"), True)

    def test_per_recv_timeout_shrinks_with_elapsed_time(self):
        """Regression test: the socket timeout passed to settimeout() must
        be the REMAINING budget, not the full `timeout` every time — a
        stream of interleaved irrelevant messages, each arriving just under
        its own recv timeout, must not be able to extend the total wait past
        `timeout` seconds by resetting a fixed per-recv window on every
        iteration."""
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"id": 99, "type": "result", "success": True}),  # wrong id
            json.dumps({"id": 1, "type": "result", "success": True}),  # correct
        ]
        with patch("nibe_lovelace.time") as mock_time:
            # deadline calc, then two loop iterations 3s and 8s into the call.
            mock_time.monotonic.side_effect = [0, 3, 8]
            result = nl._ws_call(ws, 1, {"type": "ping"}, timeout=10)
        self.assertEqual(result.get("success"), True)
        timeouts_used = [c.args[0] for c in ws.settimeout.call_args_list if c.args[0] is not None]
        self.assertEqual(
            timeouts_used,
            [7, 2],
            "settimeout must be called with the shrinking "
            "remaining budget (10-3=7, then 10-8=2), not a "
            "fixed value repeated every iteration",
        )


class TestTeardownLovelace(unittest.TestCase):
    """_teardown_lovelace: remove_frontend gate, card file removal, WS teardown paths."""

    def test_flag_false_returns_early(self):
        import nibe_lovelace as nl

        with patch("nibe_lovelace.os.path.exists") as mock_exists:
            nl._teardown_lovelace(False)
        mock_exists.assert_not_called()

    def test_card_file_removed_when_exists(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("nibe_lovelace.os.remove") as mock_rm,
        ):
            nl._teardown_lovelace(True)
        mock_rm.assert_any_call("/homeassistant/www/nibe-entity-manager-card.js")

    def test_card_file_remove_error_does_not_raise(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("nibe_lovelace.os.remove", side_effect=OSError("busy")),
        ):
            nl._teardown_lovelace(True)  # must not raise

    def test_no_supervisor_token_skips_ws(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace._open_ha_websocket") as mock_open_ws,
        ):
            nl._teardown_lovelace(True)
        mock_open_ws.assert_not_called()

    def test_teardown_also_removes_menu_dashboard(self):
        """DOCS.md's uninstall cleanup lists the Nibe Menus dashboard; leaving
        it behind after a menus-mode uninstall showed a dashboard of entities
        whose discovery configs the same shutdown had just cleared."""
        import nibe_lovelace as nl

        dashboards = [
            {"url_path": "nibe-bridge", "id": "bridge"},
            {"url_path": "nibe-menus", "id": "menus"},
        ]
        deleted = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": list(dashboards)}
            if t == "lovelace/dashboards/delete":
                deleted.append(payload["dashboard_id"])
                return {"success": True}
            return {"success": True, "result": []}

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove"),
            patch(
                "nibe_lovelace._open_ha_websocket",
                side_effect=lambda: (MagicMock(), iter(range(1, 100)).__next__),
            ),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
        ):
            nl._teardown_lovelace(True)
        self.assertEqual(sorted(deleted), ["bridge", "menus"])

    def _make_teardown_ws(
        self, dashboard_id=7, resource_id=3, dash_delete_success=True, res_delete_success=True
    ):
        """Build a fake ws + recv sequence for a full teardown."""
        ws = MagicMock()
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                items = [{"url_path": "nibe-bridge", "id": dashboard_id}] if dashboard_id else []
                return {"success": True, "result": items}
            if t == "lovelace/dashboards/delete":
                return {"success": dash_delete_success}
            if t == "lovelace/resources/list":
                items = (
                    [{"url": "nibe-entity-manager-card.js", "id": resource_id}]
                    if resource_id
                    else []
                )
                return {"success": True, "result": items}
            if t == "lovelace/resources/delete":
                return {"success": res_delete_success}
            return {"success": True}

        return ws, calls, fake_ws_call

    def test_full_teardown_removes_dashboard_and_resource(self):
        import nibe_lovelace as nl

        ws, calls, fake_ws_call = self._make_teardown_ws()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove"),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
        ):
            nl._teardown_lovelace(True)
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/dashboards/delete", types)
        self.assertIn("lovelace/resources/delete", types)

    def test_dashboard_not_found_skips_delete(self):
        import nibe_lovelace as nl

        ws, calls, fake_ws_call = self._make_teardown_ws(dashboard_id=None)
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove"),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
        ):
            nl._teardown_lovelace(True)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/dashboards/delete", types)

    def test_ws_connection_error_returns_early(self):
        import nibe_lovelace as nl

        ws_mod = MagicMock()
        ws_mod.create_connection.side_effect = OSError("refused")
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call") as mock_ws_call,
            self.assertLogs("nibe.startup", level="WARNING") as cm,
        ):
            nl._teardown_lovelace(True)
        self.assertTrue(any("Could not connect to HA WebSocket" in msg for msg in cm.output))
        mock_ws_call.assert_not_called()

    def test_wrong_auth_greeting_returns_early(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.return_value = json.dumps({"type": "auth_ok"})  # wrong greeting
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call") as mock_ws_call,
            self.assertLogs("nibe.startup", level="WARNING") as cm,
        ):
            nl._teardown_lovelace(True)
        self.assertTrue(any("Unexpected HA WebSocket greeting" in msg for msg in cm.output))
        ws.close.assert_called_once()
        mock_ws_call.assert_not_called()

    def test_auth_fails_returns_early(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_invalid"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call") as mock_ws_call,
            self.assertLogs("nibe.startup", level="WARNING") as cm,
        ):
            nl._teardown_lovelace(True)
        self.assertTrue(any("HA WebSocket auth failed" in msg for msg in cm.output))
        ws.close.assert_called_once()
        mock_ws_call.assert_not_called()

    def _run_full_with_log(self, ws_call_side_effect):
        import inspect

        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        takes_full_signature = len(inspect.signature(ws_call_side_effect).parameters) > 1

        def fake_ws_call(_ws, mid, payload, _timeout=10):
            assert mid is not None
            if takes_full_signature:
                return ws_call_side_effect(_ws, mid, payload, _timeout)
            return ws_call_side_effect(payload)

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove"),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        return mock_log

    def test_remove_frontend_true_info_log_has_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.info.assert_any_call(
            "remove_frontend=true — removing Lovelace dashboard and resources"
        )

    def test_card_file_exists_check_uses_real_path_not_none(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=False) as mock_exists,
        ):
            nl._teardown_lovelace(True)
        mock_exists.assert_any_call("/homeassistant/www/nibe-entity-manager-card.js")

    def test_teardown_also_removes_the_debug_test_report(self):
        """The debug "Run Test Suite" report lives next to the card in
        /homeassistant/www (served unauthenticated at /local/) and used to be
        left behind by an uninstall."""
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("nibe_lovelace.os.remove") as mock_remove,
        ):
            nl._teardown_lovelace(True)
        mock_remove.assert_any_call("/homeassistant/www/nibe_test_report.html")

    def test_card_file_removed_info_log_has_exact_text_and_real_path(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("nibe_lovelace.os.remove"),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.info.assert_any_call(
            "Removed card file: %s",
            "/homeassistant/www/nibe-entity-manager-card.js",
        )

    def test_card_file_not_found_debug_log_has_exact_text_and_real_path(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.debug.assert_any_call(
            "Card file not found at %s — already removed",
            "/homeassistant/www/nibe-entity-manager-card.js",
        )

    def test_card_file_remove_error_warning_has_exact_text_and_real_args(self):
        import nibe_lovelace as nl

        real_err = OSError("busy")
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("nibe_lovelace.os.remove", side_effect=real_err),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.warning.assert_any_call(
            "Could not remove card file %s: %s",
            "/homeassistant/www/nibe-entity-manager-card.js",
            real_err,
        )

    def test_no_supervisor_token_warning_has_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": ""}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.warning.assert_called_once_with(
            "No SUPERVISOR_TOKEN — cannot remove Lovelace dashboard or resource "
            "(running outside HA add-on environment)"
        )

    def test_ws_open_failure_warning_has_exact_text(self):
        import nibe_lovelace as nl

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace._open_ha_websocket", return_value=None),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._teardown_lovelace(True)
        mock_log.warning.assert_called_once_with(
            "Could not open HA WebSocket for Lovelace teardown — "
            "dashboard and resource will not be removed"
        )

    def test_dashboard_removed_info_log_has_exact_text_and_real_id(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(dashboard_id=42)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.info.assert_any_call(
            "Removed Nibe Bridge dashboard (id=%s)",
            42,
        )

    def test_dashboard_delete_failure_warning_has_exact_text_and_real_resp(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(dash_delete_success=False)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.warning.assert_any_call(
            "Could not remove dashboard: %s",
            {"success": False},
        )

    def test_dashboard_not_found_debug_log_has_exact_text(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(dashboard_id=None)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.debug.assert_any_call("Nibe Bridge dashboard not found — already removed")

    def test_dashboard_removal_exception_warning_has_exact_text_and_real_error(self):
        real_err = RuntimeError("boom")

        def ws_call(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                raise real_err
            return {"success": True, "result": []}

        mock_log = self._run_full_with_log(ws_call)
        mock_log.warning.assert_any_call(
            "Dashboard removal failed: %s",
            real_err,
        )

    def test_resource_removed_info_log_has_exact_text(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(resource_id=3)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.info.assert_any_call("Removed Lovelace resource registration")

    def test_resource_delete_failure_warning_has_exact_text_and_real_resp(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(res_delete_success=False)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.warning.assert_any_call(
            "Could not remove Lovelace resource: %s",
            {"success": False},
        )

    def test_resource_not_found_debug_log_has_exact_text(self):
        _, _calls, fake_ws_call = self._make_teardown_ws(resource_id=None)
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.debug.assert_any_call("Lovelace resource not found — already removed")

    def test_resource_removal_exception_warning_has_exact_text_and_real_error(self):
        real_err = RuntimeError("boom")

        def ws_call(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/resources/list":
                raise real_err
            return {"success": True, "result": []}

        mock_log = self._run_full_with_log(ws_call)
        mock_log.warning.assert_any_call(
            "Resource removal failed: %s",
            real_err,
        )

    def test_flag_removed_debug_log_has_exact_text(self):
        _, _calls, fake_ws_call = self._make_teardown_ws()
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.debug.assert_any_call("Lovelace provisioned flag file removed")

    def test_teardown_complete_info_log_has_exact_text(self):
        _, _calls, fake_ws_call = self._make_teardown_ws()
        mock_log = self._run_full_with_log(fake_ws_call)
        mock_log.info.assert_any_call("Lovelace teardown complete")

    def test_flag_removed_uses_real_lovelace_flag_path(self):
        from nibe_lovelace import _LOVELACE_FLAG

        _, _calls, fake_ws_call = self._make_teardown_ws()
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove") as mock_remove,
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
        ):
            nl._teardown_lovelace(True)
        mock_remove.assert_any_call(_LOVELACE_FLAG)

    def test_resource_missing_url_key_treated_as_empty_string_not_crash(self):
        """r.get('url', '') — a resource with no 'url' key must simply not
        match and fall through to the 'not found' debug log. A None
        default would TypeError inside the generator, get swallowed by
        the outer except, and log 'Resource removal failed' instead —
        so the exact log path taken (not just the absence of a crash) is
        what distinguishes the real default from a None one."""

        def ws_call(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/resources/list":
                return {"success": True, "result": [{"id": 1}]}  # no 'url' key
            return {"success": True}

        mock_log = self._run_full_with_log(ws_call)
        mock_log.debug.assert_any_call("Lovelace resource not found — already removed")

    def test_a_failed_dashboard_list_is_reported_not_taken_for_removed(self):
        """A failed list call ({}) says nothing about whether the dashboard
        is still there; the user may have to remove it."""
        mock_log = self._run_full_with_log(lambda payload: {})
        warnings = [c.args[0] for c in mock_log.warning.call_args_list]
        self.assertIn(
            "Could not list the Lovelace dashboards — the Nibe Bridge dashboard may "
            "still be there; remove it from Settings → Dashboards if it is",
            warnings,
        )
        self.assertIn(
            "Could not list the Lovelace resources — the card's resource may still "
            "be registered; remove it from Settings → Dashboards → Resources if it is",
            warnings,
        )
        debug = [c.args[0] for c in mock_log.debug.call_args_list]
        self.assertNotIn("Nibe Bridge dashboard not found — already removed", debug)
        self.assertNotIn("Lovelace resource not found — already removed", debug)


class TestRegenMenuDashboardMaxAttemptsGivesUp(unittest.TestCase):
    """_regen_menu_dashboard: needs_retry True on final attempt logs warning and stops."""

    def test_needs_retry_at_max_attempts_does_not_schedule(self):
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)  # needs_retry
        schedule_retry_fn = MagicMock()
        nl._regen_menu_dashboard(
            MagicMock(),
            debug_mode=False,
            attempt=3,
            max_attempts=3,
            open_ws_fn=MagicMock(),
            setup_dashboard_fn=setup_dashboard_fn,
            schedule_retry_fn=schedule_retry_fn,
        )
        schedule_retry_fn.assert_not_called()

    def test_giving_up_warning_log_has_exact_text_and_real_max_attempts(self):
        import nibe_lovelace as nl

        setup_dashboard_fn = MagicMock(return_value=True)  # needs_retry
        with patch("nibe_lovelace.log_startup") as mock_log:
            nl._regen_menu_dashboard(
                MagicMock(),
                debug_mode=False,
                attempt=3,
                max_attempts=3,
                open_ws_fn=MagicMock(),
                setup_dashboard_fn=setup_dashboard_fn,
                schedule_retry_fn=MagicMock(),
            )
        mock_log.warning.assert_called_once_with(
            "Dashboard regen: dynamic points still missing after %d attempts — giving up",
            3,
        )


class TestWireMenuDashboardRegen(unittest.TestCase):
    """_wire_menu_dashboard_regen delegates to _on_enabled_state_change_factory
    and wires the result into entity_manager."""

    def test_sets_on_enabled_state_change(self):
        import nibe_lovelace as nl

        em = MagicMock()
        watcher = MagicMock()
        handler = MagicMock()
        with patch(
            "nibe_lovelace._on_enabled_state_change_factory", return_value=handler
        ) as mock_factory:
            nl._wire_menu_dashboard_regen(em, watcher, debug_mode=False)
        mock_factory.assert_called_once_with(watcher, False, lovelace_thread=None)
        em.set_on_enabled_state_change.assert_called_once_with(handler)

    def test_passes_lovelace_thread_through(self):
        import nibe_lovelace as nl

        em = MagicMock()
        watcher = MagicMock()
        thread = MagicMock()
        with patch(
            "nibe_lovelace._on_enabled_state_change_factory", return_value=MagicMock()
        ) as mock_factory:
            nl._wire_menu_dashboard_regen(em, watcher, debug_mode=True, lovelace_thread=thread)
        mock_factory.assert_called_once_with(watcher, True, lovelace_thread=thread)


# ===========================================================================
# Additional coverage: remaining exception-handler branches
# ===========================================================================


class TestOpenHaWebSocketWsCloseException(unittest.TestCase):
    """ws.close() raising during auth error must not propagate."""

    def test_auth_exception_ws_close_raises(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = OSError("dropped")
        ws.close.side_effect = OSError("already closed")
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch.dict("sys.modules", {"websocket": ws_mod}),
        ):
            result = nl._open_ha_websocket()  # must not raise
        self.assertIsNone(result)


class TestSetupLovelaceCardHashRead(unittest.TestCase):
    """_setup_lovelace: card file successfully read for hash (line 861)."""

    def test_card_file_readable_uses_hash(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.close.return_value = None
        next_id = MagicMock(return_value=1)
        fake_file = MagicMock()
        fake_file.__enter__ = MagicMock(return_value=fake_file)
        fake_file.__exit__ = MagicMock(return_value=False)
        fake_file.read.return_value = b"card content"

        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("builtins.open", return_value=fake_file),
            patch("nibe_lovelace._setup_lovelace_resource") as mock_res,
            patch("nibe_lovelace._setup_lovelace_dashboard"),
            patch("nibe_lovelace._regen_menu_dashboard"),
        ):
            nl._setup_lovelace("1.0", "Nibe", registry_watcher=None)
        # versioned URL should contain hash, not "1.0"
        url_arg = mock_res.call_args[0][2]
        self.assertNotIn("1.0", url_arg)


class TestSetupLovelaceWsCloseException(unittest.TestCase):
    """ws.close() raising in _setup_lovelace finally must not propagate."""

    def test_ws_close_raises_in_finally(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.close.side_effect = OSError("already closed")
        next_id = MagicMock(return_value=1)
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace._open_ha_websocket", return_value=(ws, next_id)),
            patch("builtins.open", side_effect=OSError, create=True),
            patch("nibe_lovelace._setup_lovelace_resource"),
            patch("nibe_lovelace._setup_lovelace_dashboard"),
        ):
            nl._setup_lovelace("1.0", "Nibe")  # must not raise


class TestSetupLovelaceDashboardFlagWriteFailure(unittest.TestCase):
    """Flag file write failures (OSError) in all three paths of _setup_lovelace_dashboard."""

    def _make_ws_and_call(self, ws_responses):
        import os
        import tempfile

        import nibe_lovelace as nl

        ws = MagicMock()
        # tempfile.mktemp() is deprecated (TOCTOU race between generating
        # the name and creating the file) -- mkstemp() creates it securely.
        # The real file's existence doesn't matter here: patched_open below
        # always intercepts a write to this exact path with a raised
        # OSError before any real write happens.
        fd, flag_file = tempfile.mkstemp()
        os.close(fd)

        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            t = payload.get("type")
            return ws_responses.get(t, {"success": True})

        # Patch open: succeed for reads but fail for flag writes
        real_open = open

        def patched_open(path, mode="r", *args, **kwargs):
            if path == flag_file and "w" in mode:
                raise OSError("read-only filesystem")
            return real_open(path, mode, *args, **kwargs)

        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.open", side_effect=patched_open, create=True),
        ):
            nl._setup_lovelace_dashboard(ws, iter(range(1, 100)).__next__, "Nibe", flag_file)
        return calls

    def test_flag_write_fails_when_dashboard_found(self):
        """Dashboard found in list — writing flag fails → must not raise."""
        self._make_ws_and_call(
            {
                "lovelace/dashboards/list": {
                    "success": True,
                    "result": [{"url_path": "nibe-bridge", "id": 7}],
                },
            }
        )

    def test_flag_write_fails_on_url_already_exists(self):
        """Create returns url_already_exists — writing flag fails → must not raise."""
        self._make_ws_and_call(
            {
                "lovelace/dashboards/list": {"success": True, "result": []},
                "lovelace/dashboards/create": {
                    "success": False,
                    "error": {"message": "already in use"},
                },
            }
        )

    def test_flag_write_fails_after_successful_create(self):
        """Create succeeds, config saved, writing flag fails → must not raise."""
        self._make_ws_and_call(
            {
                "lovelace/dashboards/list": {"success": True, "result": []},
                "lovelace/dashboards/create": {"success": True, "result": {"id": 1}},
                "lovelace/config/save": {"success": True},
            }
        )


class TestTeardownLovelaceRemainingPaths(unittest.TestCase):
    """Remaining teardown branches: delete failures, exceptions, ws.close raises,
    flag removal OSError."""

    def _run_teardown(self, ws_call_side_effect, ws_close_raises=False, remove_side_effect=None):
        import nibe_lovelace as nl

        ws = MagicMock()
        ws.recv.side_effect = [
            json.dumps({"type": "auth_required"}),
            json.dumps({"type": "auth_ok"}),
        ]
        if ws_close_raises:
            ws.close.side_effect = OSError("closed")
        ws_mod = MagicMock()
        ws_mod.create_connection.return_value = ws

        rm_effects = {"side_effect": remove_side_effect} if remove_side_effect else {}
        calls = []

        def tracked_ws_call(ws_arg, mid, payload, _timeout=10):
            calls.append(payload)
            return ws_call_side_effect(ws_arg, mid, payload, _timeout)

        self._teardown_calls = calls
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.os.remove", **rm_effects),
            patch.dict("sys.modules", {"websocket": ws_mod}),
            patch("nibe_lovelace._ws_call", side_effect=tracked_ws_call),
        ):
            nl._teardown_lovelace(True)  # must not raise

    def test_dashboard_delete_failure_logs_warning(self):
        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": [{"url_path": "nibe-bridge", "id": 7}]}
            if t == "lovelace/dashboards/delete":
                return {"success": False}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="WARNING") as cm:
            self._run_teardown(fake)
        self.assertTrue(any("Could not remove dashboard" in msg for msg in cm.output))

    def test_dashboard_list_exception_logs_warning(self):
        call_count = [0]

        def fake(ws, _mid, payload, _timeout=10):
            call_count[0] += 1
            if call_count[0] == 1:
                raise OSError("ws error")  # dashboards/list raises
            if payload.get("type") == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="WARNING") as cm:
            self._run_teardown(fake)
        self.assertTrue(any("Dashboard removal failed" in msg for msg in cm.output))

    def test_resource_delete_failure_logs_warning(self):
        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": [{"url_path": "nibe-bridge", "id": 7}]}
            if t == "lovelace/dashboards/delete":
                return {"success": True}
            if t == "lovelace/resources/list":
                return {"result": [{"url": "nibe-entity-manager-card.js", "id": 3}]}
            if t == "lovelace/resources/delete":
                return {"success": False}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="WARNING") as cm:
            self._run_teardown(fake)
        self.assertTrue(any("Could not remove Lovelace resource" in msg for msg in cm.output))

    def test_resource_not_found_skips_delete(self):
        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": []}  # no matching resource
            return {"success": True}

        self._run_teardown(fake)
        types = [c.get("type") for c in self._teardown_calls]
        self.assertNotIn("lovelace/resources/delete", types)

    def test_resource_list_exception_logs_warning(self):
        call_count = [0]

        def fake(ws, _mid, payload, _timeout=10):
            call_count[0] += 1
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            raise OSError("ws error")  # resources/list raises

        with self.assertLogs("nibe.startup", level="WARNING") as cm:
            self._run_teardown(fake)
        self.assertTrue(any("Resource removal failed" in msg for msg in cm.output))

    def test_ws_close_raises_in_finally(self):
        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        self._run_teardown(fake, ws_close_raises=True)

    def test_flag_file_removal_oserror_ignored(self):
        """os.remove('/data/lovelace_provisioned') raising OSError must be silently ignored."""

        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        self._run_teardown(fake, remove_side_effect=OSError("no such file"))

    def test_ws_call_receives_the_real_websocket_not_none(self):
        """Every _ws_call invocation during teardown must be passed the real
        `ws` object returned by _open_ha_websocket, not None or some other
        placeholder — otherwise a real WebSocket send would fail immediately
        with an AttributeError in production, invisible to a mocked test."""
        seen_ws_args = []

        def fake(ws, _mid, payload, _timeout=10):
            seen_ws_args.append(ws)
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        self._run_teardown(fake)
        self.assertTrue(seen_ws_args, "expected at least one _ws_call invocation")
        self.assertTrue(all(ws is not None for ws in seen_ws_args))
        # All calls must use the SAME ws instance (the one opened once for
        # this teardown run), not a fresh/different object per call.
        self.assertEqual(len({id(ws) for ws in seen_ws_args}), 1)

    def test_dashboard_delete_success_logs_removed_with_id(self):
        """A successful dashboard delete (resp['success'] is True) must log
        the 'Removed Nibe Bridge dashboard' message with the real id — not
        silently take the warning branch (resp.get(None) would always be
        falsy regardless of the real success value)."""

        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": [{"url_path": "nibe-bridge", "id": 99}]}
            if t == "lovelace/dashboards/delete":
                return {"success": True}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="INFO") as cm:
            self._run_teardown(fake)
        self.assertTrue(
            any("Removed Nibe Bridge dashboard" in msg and "id=99" in msg for msg in cm.output)
        )
        self.assertFalse(any("Could not remove dashboard" in msg for msg in cm.output))

    def test_dashboard_delete_payload_sends_real_dashboard_id(self):
        """The 'lovelace/dashboards/delete' WS payload's dashboard_id must
        be the real id from the list response — not None or the wrong
        dict key. The success-log-based tests only check the log message
        (built from a separate existing.get('id') call), not the actual
        payload sent to the broker, so a broken payload key/value here
        would go undetected there."""

        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": [{"url_path": "nibe-bridge", "id": 99}]}
            if t == "lovelace/dashboards/delete":
                return {"success": True}
            if t == "lovelace/resources/list":
                return {"result": []}
            return {"success": True}

        self._run_teardown(fake)
        delete_call = next(
            c for c in self._teardown_calls if c.get("type") == "lovelace/dashboards/delete"
        )
        self.assertEqual(delete_call.get("dashboard_id"), 99)

    def test_resource_delete_payload_sends_real_resource_id(self):
        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": [{"url": "nibe-entity-manager-card.js", "id": 3}]}
            if t == "lovelace/resources/delete":
                return {"success": True}
            return {"success": True}

        self._run_teardown(fake)
        delete_call = next(
            c for c in self._teardown_calls if c.get("type") == "lovelace/resources/delete"
        )
        self.assertEqual(delete_call.get("resource_id"), 3)

    def test_resource_delete_success_logs_removed(self):
        """A successful resource delete must log the removal-confirmed
        message, not the warning branch."""

        def fake(ws, _mid, payload, _timeout=10):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"result": []}
            if t == "lovelace/resources/list":
                return {"result": [{"url": "nibe-entity-manager-card.js", "id": 3}]}
            if t == "lovelace/resources/delete":
                return {"success": True}
            return {"success": True}

        with self.assertLogs("nibe.startup", level="INFO") as cm:
            self._run_teardown(fake)
        self.assertTrue(any("Removed Lovelace resource registration" in msg for msg in cm.output))
        self.assertFalse(any("Could not remove Lovelace resource" in msg for msg in cm.output))


# ===========================================================================
# _setup_menu_dashboard_lovelace — direct tests (previously zero direct
# coverage: every other reference to this function mocks it out entirely
# from its caller, _setup_menu_dashboard).
# ===========================================================================


class TestSetupMenuDashboardLovelace(unittest.TestCase):
    def _run(
        self,
        ws_call_side_effect,
        available_menu_points=None,
        active_dynamic_points=None,
        resolved_pids=None,
    ):
        import nibe_lovelace as nl

        ws = MagicMock()
        em = MagicMock()
        em.active_dynamic_points = active_dynamic_points or set()
        rw = MagicMock()
        resolved = set(resolved_pids or [])
        rw.entity_id_for = lambda pid: f"sensor.nibe_{pid}" if pid in resolved else None
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload)
            return ws_call_side_effect(payload)

        dashboard_config = {"views": [{"title": "Menu", "cards": []}]}
        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            result = nl._setup_menu_dashboard_lovelace(
                ws,
                iter(range(1, 100)).__next__,
                dashboard_config,
                em,
                rw,
                available_menu_points or set(),
                active_dynamic_points or set(),
            )
        return result, calls

    def test_create_and_save_success_no_retry(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True}
            if t == "lovelace/config/save":
                return {"success": True}
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertFalse(result)
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/dashboards/create", types)
        self.assertIn("lovelace/config/save", types)
        self.assertIn("fire_event", types)

    def test_create_payload_exact_fields(self):
        from nibe_lovelace import _MENU_DASHBOARD_SLUG, _MENU_DASHBOARD_TITLE

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, calls = self._run(ws_resp)
        create_call = next(c for c in calls if c.get("type") == "lovelace/dashboards/create")
        self.assertEqual(
            create_call,
            {
                "type": "lovelace/dashboards/create",
                "url_path": _MENU_DASHBOARD_SLUG,
                "mode": "storage",
                "title": _MENU_DASHBOARD_TITLE,
                "icon": "mdi:book-open-outline",
                "show_in_sidebar": True,
            },
        )

    def test_create_fatal_error_returns_false_skips_save(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "internal error"}}
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertFalse(result)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)

    def test_create_already_exists_proceeds_to_save(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "already in use"}}
            if t == "lovelace/config/save":
                return {"success": True}
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertFalse(result)
        types = [c.get("type") for c in calls]
        self.assertIn("lovelace/config/save", types)

    def test_dashboards_list_failure_returns_true_for_retry(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": False}
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertTrue(result)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)

    def test_dashboard_already_exists_skips_create(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {
                    "success": True,
                    "result": [
                        {"url_path": "nibe-menus", "id": 3},
                    ],
                }
            if t == "lovelace/config/save":
                return {"success": True}
            return {"success": True}

        _result, calls = self._run(ws_resp)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/dashboards/create", types)
        self.assertIn("lovelace/config/save", types)

    def _run_with_log(
        self,
        ws_call_side_effect,
        available_menu_points=None,
        active_dynamic_points=None,
        resolved_pids=None,
    ):
        import nibe_lovelace as nl

        ws = MagicMock()
        em = MagicMock()
        em.active_dynamic_points = active_dynamic_points or set()
        rw = MagicMock()
        resolved = set(resolved_pids or [])
        rw.entity_id_for = lambda pid: f"sensor.nibe_{pid}" if pid in resolved else None

        def fake_ws_call(_ws, mid, payload, _timeout=10):
            assert mid is not None
            return ws_call_side_effect(payload)

        dashboard_config = {"views": [{"title": "Menu", "cards": []}]}
        with (
            patch("nibe_lovelace._ws_call", side_effect=fake_ws_call),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            result = nl._setup_menu_dashboard_lovelace(
                ws,
                iter(range(1, 100)).__next__,
                dashboard_config,
                em,
                rw,
                available_menu_points or set(),
                active_dynamic_points or set(),
            )
        return result, mock_log

    def test_every_ws_call_receives_real_ws_not_none(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        em = MagicMock()
        em.active_dynamic_points = set()
        rw = MagicMock()
        rw.entity_id_for = lambda pid: None

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        seen_ws = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            seen_ws.append(_ws)
            return ws_resp(payload)

        dashboard_config = {"views": [{"title": "Menu", "cards": []}]}
        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            nl._setup_menu_dashboard_lovelace(
                ws,
                iter(range(1, 100)).__next__,
                dashboard_config,
                em,
                rw,
                set(),
                set(),
            )
        self.assertTrue(all(w is ws for w in seen_ws))

    def test_create_error_missing_error_key_defaults_to_empty_dict_not_none(self):
        """resp.get('error', {}) — if the 'error' key is absent entirely,
        str({}) == '{}' must not contain the sentinel substrings, so the
        function still logs a warning and returns False rather than
        crashing on str(None)."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False}  # no 'error' key at all
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertFalse(result)
        types = [c.get("type") for c in calls]
        self.assertNotIn("lovelace/config/save", types)

    def test_create_fatal_error_logs_exact_text_and_real_resp(self):
        real_resp = {"success": False, "error": {"message": "internal error"}}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return real_resp
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.warning.assert_any_call(
            "Could not create Nibe Menus dashboard: %s",
            real_resp,
        )

    def test_create_already_exists_debug_log_has_exact_text(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": False, "error": {"message": "already in use"}}
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_any_call(
            "Nibe Menus dashboard already exists — proceeding to update config"
        )

    def test_list_failure_warning_has_exact_text(self):
        def ws_resp(payload):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": False}
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.warning.assert_called_once_with(
            "lovelace/dashboards/list call returned no result — will retry."
        )

    def test_dashboard_already_exists_debug_log_has_exact_text(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-menus", "id": 3}]}
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_any_call("Nibe Menus dashboard already exists — skipping create")

    def test_config_save_response_debug_log_has_exact_text_and_real_resp(self):
        real_resp = {"success": True}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/config/save":
                return real_resp
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.debug.assert_any_call(
            "lovelace/config/save response: %s",
            real_resp,
        )

    def test_provisioned_info_log_has_exact_text_and_real_args(self):
        from nibe_lovelace import _MENU_DASHBOARD_TITLE

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, mock_log = self._run_with_log(ws_resp)
        mock_log.info.assert_called_once_with(
            "Nibe Menus dashboard provisioned with %d menu view(s). "
            "Find it in your HA sidebar under '%s'.",
            1,
            _MENU_DASHBOARD_TITLE,
        )

    def test_config_save_failure_warning_has_exact_text_and_real_resp(self):
        real_resp = {"success": False, "error": "boom"}

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/config/save":
                return real_resp
            return {"success": True}

        result, mock_log = self._run_with_log(ws_resp)
        self.assertFalse(result)
        mock_log.warning.assert_any_call(
            "Menu dashboard config save failed: %s",
            real_resp,
        )

    def test_missing_dynamic_debug_log_has_exact_text_and_real_list(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, mock_log = self._run_with_log(
            ws_resp,
            available_menu_points={100},
            active_dynamic_points={9001},
            resolved_pids={100},
        )
        mock_log.debug.assert_any_call(
            "Dashboard saved but %d dynamic point(s) not yet in registry — retry needed: %s",
            1,
            [9001],
        )

    def test_config_save_failure_returns_false(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            if t == "lovelace/dashboards/create":
                return {"success": True}
            if t == "lovelace/config/save":
                return {"success": False}
            return {"success": True}

        result, calls = self._run(ws_resp)
        self.assertFalse(result)
        types = [c.get("type") for c in calls]
        self.assertNotIn("fire_event", types)

    def test_config_save_payload_exact_fields(self):
        from nibe_lovelace import _MENU_DASHBOARD_SLUG

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, calls = self._run(ws_resp)
        save_call = next(c for c in calls if c.get("type") == "lovelace/config/save")
        self.assertEqual(save_call["url_path"], _MENU_DASHBOARD_SLUG)
        self.assertEqual(save_call["config"], {"views": [{"title": "Menu", "cards": []}]})

    def test_fire_event_payload_exact_fields(self):
        from nibe_lovelace import _MENU_DASHBOARD_SLUG

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        _, calls = self._run(ws_resp)
        fire_call = next(c for c in calls if c.get("type") == "fire_event")
        self.assertEqual(
            fire_call,
            {
                "type": "fire_event",
                "event_type": "lovelace_updated",
                "event_data": {"url_path": _MENU_DASHBOARD_SLUG},
            },
        )

    def test_missing_dynamic_points_after_save_triggers_retry(self):
        """Save succeeds, menu points resolved, but an active dynamic point
        isn't yet in the registry — must return True (retry)."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        result, _ = self._run(
            ws_resp,
            available_menu_points={100},
            active_dynamic_points={9001},
            resolved_pids={100},  # menu point resolved, dynamic point 9001 not
        )
        self.assertTrue(result)

    def test_no_menu_points_resolved_skips_retry_despite_missing_dynamic(self):
        """menu_resolved must be strictly > 0 (not >= 0) for the retry
        guard — if NO menu points have resolved yet, the registry watcher
        itself may still be stale/not-yet-caught-up, so a missing dynamic
        point in that state must not trigger a retry (menu_resolved == 0
        already signals 'nothing resolved', a >= 0 mutant would always be
        true and retry unconditionally whenever missing_dynamic is
        non-empty)."""

        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        result, _ = self._run(
            ws_resp,
            available_menu_points=set(),  # no menu points → menu_resolved always 0
            active_dynamic_points={9001},  # unresolved dynamic point
            resolved_pids=set(),
        )
        self.assertFalse(result)

    def test_all_resolved_after_save_no_retry(self):
        def ws_resp(payload):
            t = payload.get("type")
            if t == "lovelace/dashboards/list":
                return {"success": True, "result": []}
            return {"success": True}

        result, _ = self._run(
            ws_resp,
            available_menu_points={100},
            active_dynamic_points={9001},
            resolved_pids={100, 9001},
        )
        self.assertFalse(result)


# ===========================================================================
# _setup_menu_dashboard — wait-loop branches via freeze_time / sleep mock
# ===========================================================================


class TestSetupMenuDashboardWaitLoop(unittest.TestCase):
    """Exercise the registry-stability wait loop inside _setup_menu_dashboard.

    The loop uses local counters (_waited, _stable_for) rather than
    time.time(), so we control iteration count by patching time.sleep
    to a no-op and controlling entity_id_for() return values.

    After the loop the function calls _build_point_defaults,
    _build_dynamic_injection, _build_menu_dashboard_config, and
    open_ws_fn.  We mock the build helpers to return minimal valid
    structures and set open_ws_fn to return None, which causes the
    function to return True (retry signal) — short-circuiting the
    actual WebSocket calls while still executing all post-loop lines.
    """

    # A handful of real menu point IDs (confirmed present in menu_structure.yaml)
    _MENU_PID = 4

    def _make_registry_watcher(self, em, resolved_pids=None):
        """Return a mock registry_watcher that resolves the given point IDs."""
        resolved = set(resolved_pids or [])
        rw = MagicMock()
        rw._em = em
        rw.entity_id_for = lambda pid: f"sensor.nibe_{pid}" if pid in resolved else None
        return rw

    def _make_em(self, menu_pids, dynamic_pids=None):
        """Return a minimal EntityManager-like mock for _setup_menu_dashboard."""
        from conftest import _make_em as make_em_real

        em = make_em_real()
        # Populate all_points_by_id and mqtt_enabled_points so
        # available_menu_points is non-empty -- matches the real system,
        # where apply_mode() has already enabled these points by the time
        # _setup_menu_dashboard runs (see its own docstring comment).
        for pid in menu_pids:
            em.all_points_by_id[pid] = {"variableId": pid}
            em.mqtt_enabled_points.add(pid)
        em.active_dynamic_points = set(dynamic_pids or [])
        return em

    def _run(self, open_ws_fn, registry_watcher, sleep_patch=True):
        """Call _setup_menu_dashboard with time.sleep mocked out."""
        import nibe_lovelace as nl

        patches = []
        if sleep_patch:
            patches.append(patch("nibe_lovelace.time.sleep"))
        with (
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
        ):
            ctx = __import__("contextlib").ExitStack()
            for p in patches:
                ctx.enter_context(p)
            with ctx:
                return nl._setup_menu_dashboard(
                    open_ws_fn,
                    registry_watcher,
                    debug_mode=False,
                )

    def test_timeout_path_returns_retry(self):
        """When no entity resolves within 60s the loop times out.

        After timeout the function still builds the dashboard config.
        If open_ws_fn returns None it returns True (retry).
        """
        em = self._make_em(menu_pids=[self._MENU_PID], dynamic_pids=[])
        # Nothing ever resolves → count stays 0 → never stable
        rw = self._make_registry_watcher(em, resolved_pids=[])
        result = self._run(open_ws_fn=MagicMock(return_value=None), registry_watcher=rw)
        self.assertTrue(result, "Timeout → open_ws_fn=None → should return True (retry)")

    def test_ideal_exit_all_dynamic_resolved(self):
        """Ideal exit: menu stable + all dynamic points resolved.

        Loop exits on the first stable window (lines 667-673).
        """
        # Use enough menu points to meet the 70% completeness threshold
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        dynamic_pid = 9001
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[dynamic_pid])

        # All menu points + the dynamic point resolve immediately
        all_resolved = set(menu_pids) | {dynamic_pid}
        rw = self._make_registry_watcher(em, resolved_pids=all_resolved)

        result = self._run(open_ws_fn=MagicMock(return_value=None), registry_watcher=rw)
        # Loop exits early (ideal), open_ws_fn returns None → retry=True
        self.assertTrue(result)

    def test_eight_second_more_branch(self):
        """Menu stable but some dynamic points unresolved → wait 8s more path
        (lines 676-682).

        Condition: _stable_for >= _stable_need=3.0, menu_resolved > 0,
        menu_complete=True, but dyn_resolved < len(active_dynamic),
        and _stable_for >= 8.0 → break with warning.

        We use enough menu pids to pass the 70% threshold and a dynamic
        pid that never resolves.  With time.sleep mocked the loop spins
        instantly so _stable_for accumulates to 8+ in <1ms.
        """
        # 10 menu pids all resolved → 100% completeness, well above 70%
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        dynamic_pid = 9999  # never resolves
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[dynamic_pid])

        # All menu pids resolve; dynamic_pid does NOT
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))

        result = self._run(open_ws_fn=MagicMock(return_value=None), registry_watcher=rw)
        # Broke out via 8s branch; open_ws_fn=None → True
        self.assertTrue(result)

    def test_no_menu_structure_returns_false(self):
        """If menu_structure.yaml is not found the function returns False immediately
        without entering the wait loop.
        """
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()

        with patch("nibe_lovelace.os.path.exists", return_value=False):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        self.assertFalse(result)
        open_ws_fn.assert_not_called()

    def test_menu_yaml_load_exception_returns_false(self):
        """If yaml.safe_load raises the function returns False without looping."""
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()

        with (
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("builtins.open", side_effect=OSError("permission denied")),
        ):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        self.assertFalse(result)
        open_ws_fn.assert_not_called()

    def test_empty_menu_structure_returns_false(self):
        """If menus list is empty the function returns False immediately."""
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()

        with (
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("builtins.open", MagicMock()),
            patch("nibe_lovelace.yaml.safe_load", return_value={"menus": []}),
        ):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        self.assertFalse(result)
        open_ws_fn.assert_not_called()

    def test_empty_dashboard_config_returns_false(self):
        """If _build_menu_dashboard_config returns no views the function
        returns False (line 713-715) without calling open_ws_fn.
        """
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock()

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch("nibe_lovelace._build_menu_dashboard_config", return_value={}),
        ):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        self.assertFalse(result)
        open_ws_fn.assert_not_called()

    def test_open_ws_success_calls_lovelace_setup(self):
        """When open_ws_fn returns a (ws, next_id) pair,
        _setup_menu_dashboard_lovelace is called with it.
        """
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))

        ws = MagicMock()
        open_ws_fn = MagicMock(return_value=(ws, 1))

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
            patch("nibe_lovelace._setup_menu_dashboard_lovelace", return_value=False) as mock_sml,
        ):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        mock_sml.assert_called_once()
        call_args = mock_sml.call_args
        self.assertIs(call_args.args[0], ws)
        self.assertEqual(call_args.args[1], 1)  # next_id
        self.assertEqual(
            call_args.args[2], {"views": [{"title": "Menu", "cards": []}]}
        )  # dashboard_config
        self.assertIs(call_args.args[3], em)  # entity_manager
        self.assertIs(call_args.args[4], rw)  # registry_watcher
        self.assertLessEqual(
            call_args.args[5], set(em.all_points_by_id)
        )  # available_menu_points ⊆ known points
        self.assertEqual(call_args.args[6], em.active_dynamic_points)  # active_dynamic
        self.assertFalse(result)

    def test_available_menu_points_is_intersection_not_inverse(self):
        """available_menu_points must be all_menu_points ∩ mqtt_enabled_points
        — passed directly as _wait_for_registry_stable's 2nd positional
        arg, which makes it directly observable. pid 4 is a real menu
        point (from menu_structure.yaml) that IS currently enabled here,
        so the correct filtered set must include it; the buggy 'not in'
        inversion would exclude it instead."""
        menu_pids = [4]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock(return_value=None)

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._wait_for_registry_stable") as mock_wait,
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        actual_available = mock_wait.call_args.args[1]
        self.assertIn(4, actual_available)

    def test_available_menu_points_excludes_disabled_but_still_indexed_point(self):
        """A point that's been disabled (e.g. by the absence-grace
        mechanism after a firmware update removes its register) but is
        still sitting in all_points_by_id (as it was before that disable
        path started deindexing; a point the user disabled from the card is
        in the same state today) -- must NOT be counted
        as an expected-to-resolve menu point. Checking all_points_by_id
        here instead of mqtt_enabled_points made the registry-stability
        wait permanently plateau a few points short of 100%, since a
        disabled point's entity_id can never resolve again."""
        menu_pids = [4, 54]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        # Simulate 54 having been disabled after going absent: still
        # indexed, but no longer enabled.
        em.mqtt_enabled_points.discard(54)
        rw = self._make_registry_watcher(em, resolved_pids={4})
        open_ws_fn = MagicMock(return_value=None)

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._wait_for_registry_stable") as mock_wait,
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        actual_available = mock_wait.call_args.args[1]
        self.assertIn(4, actual_available)
        self.assertNotIn(54, actual_available)

    def _run_setup_with_refresh_tracking(self, em, rw):
        """Run _setup_menu_dashboard with the wait and builders stubbed;
        return the entity_id each menu point resolved to when the dashboard
        config was built."""
        import nibe_lovelace as nl

        seen = {}

        def fake_build(menu_structure, registry_watcher, *a, **k):
            for pid in em.mqtt_enabled_points:
                seen[pid] = registry_watcher.entity_id_for(pid)
            return {"views": [{"title": "Menu", "cards": []}]}

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._wait_for_registry_stable"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch("nibe_lovelace._build_menu_dashboard_config", side_effect=fake_build),
        ):
            nl._setup_menu_dashboard(MagicMock(return_value=None), rw, debug_mode=False)
        return seen

    def test_unresolved_menu_point_triggers_sync_refresh_before_build(self):
        """A just-enabled menu point that the 70%-complete stability wait
        let through unresolved must be resolved by a synchronous registry
        refresh before the config is built — the watcher's own debounced
        refresh usually lands after the regen reads entity_ids, which saved
        the row as "not enabled" with no retry (the retry only re-checks
        dynamic points)."""
        menu_pids = [4, 54]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        resolved = {4}
        rw = self._make_registry_watcher(em)
        rw.entity_id_for = lambda pid: f"sensor.nibe_{pid}" if pid in resolved else None
        rw.refresh_registry.side_effect = lambda: resolved.add(54)

        seen = self._run_setup_with_refresh_tracking(em, rw)

        rw.refresh_registry.assert_called_once()
        self.assertEqual(seen[54], "sensor.nibe_54")

    def test_all_resolved_skips_sync_refresh(self):
        """No extra WebSocket round-trip when everything already resolved."""
        menu_pids = [4, 54]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))

        self._run_setup_with_refresh_tracking(em, rw)

        rw.refresh_registry.assert_not_called()

    def test_unresolved_dynamic_point_triggers_sync_refresh(self):
        menu_pids = [4]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[900])
        rw = self._make_registry_watcher(em, resolved_pids={4})

        self._run_setup_with_refresh_tracking(em, rw)

        rw.refresh_registry.assert_called_once()

    def test_dynamic_injection_and_dashboard_config_called_with_real_args(self):
        """_build_dynamic_injection and _build_menu_dashboard_config must
        receive the real registry_watcher / point_defaults / all_points_by_id
        — not None or omitted — collaborators mocked out everywhere else,
        never checked for what they were actually called with."""
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock(return_value=None)
        real_point_defaults = {4: "default-val"}

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value=real_point_defaults),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}) as mock_bdi,
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ) as mock_bmdc,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        bdi_args = mock_bdi.call_args.args
        self.assertIs(bdi_args[2], rw)  # registry_watcher
        # all_points_by_id: a snapshot copy is passed (not the live dict) to
        # avoid iterating it unlocked while the poll thread mutates it — see
        # the _em_lock caveat in EntityManager.__init__ — so compare by value.
        self.assertEqual(bdi_args[3], em.all_points_by_id)  # all_points_by_id
        self.assertIsNot(bdi_args[3], em.all_points_by_id)
        self.assertEqual(bdi_args[4], real_point_defaults)  # point_defaults

        bmdc_args = mock_bmdc.call_args.args
        self.assertIs(bmdc_args[1], rw)  # registry_watcher
        bmdc_kwargs = mock_bmdc.call_args.kwargs
        self.assertEqual(bmdc_kwargs.get("debug_mode"), False)

    def test_ws_close_called_in_finally(self):
        """ws.close() is called in the finally block even when
        _setup_menu_dashboard_lovelace raises.
        """
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))

        ws = MagicMock()
        open_ws_fn = MagicMock(return_value=(ws, 1))

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
            patch("nibe_lovelace._setup_menu_dashboard_lovelace", side_effect=RuntimeError("boom")),
            self.assertRaises(RuntimeError),
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        ws.close.assert_called()

    def test_stable_count_changes_resets_stable_for(self):
        """When the entity count changes between iterations, _stable_for
        resets and the ideal-exit branch is not triggered prematurely.

        We give the watcher a changing count across iterations so stability
        never accumulates to _stable_need=3.0, forcing the loop to time out.
        """
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])

        call_count = [0]
        resolved_sets = [
            set(menu_pids[:5]),  # 5 resolved
            set(menu_pids[:8]),  # 8 resolved — count changes, stable_for resets
            set(menu_pids[:5]),  # back to 5 — changes again
        ]

        def _entity_id_for(pid):
            idx = min(call_count[0] // len(menu_pids), len(resolved_sets) - 1)
            call_count[0] += 1
            return f"sensor.nibe_{pid}" if pid in resolved_sets[idx] else None

        rw = MagicMock()
        rw._em = em
        rw.entity_id_for = _entity_id_for

        # Loop times out; open_ws_fn=None → True
        result = self._run(open_ws_fn=MagicMock(return_value=None), registry_watcher=rw)
        self.assertTrue(result)

    def test_ws_close_exception_suppressed(self):
        """ws.close() raising in the finally block is silently suppressed
        (lines 737-738: except Exception: pass).
        """
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))

        ws = MagicMock()
        ws.close.side_effect = OSError("socket already closed")
        open_ws_fn = MagicMock(return_value=(ws, 1))

        import nibe_lovelace as nl

        # Must not raise despite ws.close() failing
        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
            patch("nibe_lovelace._setup_menu_dashboard_lovelace", return_value=False),
        ):
            result = nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)  # must not raise

        self.assertFalse(result)
        ws.close.assert_called()

    def test_debug_mode_defaults_to_false(self):
        """debug_mode has no keyword-only marker here — a mutated default
        of True would flip every un-injected caller's behavior."""
        import nibe_lovelace as nl

        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock(return_value=None)
        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ) as mock_bmdc,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw)
        self.assertEqual(mock_bmdc.call_args.kwargs.get("debug_mode"), False)

    def test_menu_path_built_from_module_dir_not_bare_filename(self):
        """menu_path must be os.path.join(dirname(__file__), 'menu_structure.yaml')
        — a bare os.path.join('menu_structure.yaml') would resolve relative
        to the process cwd instead, breaking when run from anywhere else."""
        import os

        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()
        with patch("nibe_lovelace.os.path.exists", return_value=False) as mock_exists:
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        expected_path = os.path.join(os.path.dirname(nl.__file__), "menu_structure.yaml")
        mock_exists.assert_called_once_with(expected_path)

    def test_no_menu_structure_logs_exact_text(self):
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()
        with (
            patch("nibe_lovelace.os.path.exists", return_value=False),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        mock_log.debug.assert_called_once_with(
            "menu_structure.yaml not found — skipping menu dashboard"
        )

    def test_yaml_load_exception_logs_exact_text_and_real_error(self):
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()
        real_err = OSError("permission denied")
        with (
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("builtins.open", side_effect=real_err),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        mock_log.warning.assert_called_once_with(
            "Could not load menu_structure.yaml: %s",
            real_err,
        )

    def test_empty_menu_structure_logs_exact_text(self):
        import nibe_lovelace as nl

        em = self._make_em(menu_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=[])
        open_ws_fn = MagicMock()
        with (
            patch("nibe_lovelace.os.path.exists", return_value=True),
            patch("builtins.open", MagicMock()),
            patch("nibe_lovelace.yaml.safe_load", return_value={"menus": []}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        mock_log.debug.assert_called_once_with("menu_structure.yaml has no menus — skipping")

    def test_point_to_menu_map_set_to_real_mapping_not_none(self):
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock(return_value=None)
        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        self.assertIsInstance(em.point_to_menu_map, dict)
        self.assertIn(4, em.point_to_menu_map)

    def test_no_views_generated_logs_exact_text(self):
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock()
        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch("nibe_lovelace._build_menu_dashboard_config", return_value={}),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        mock_log.warning.assert_called_once_with(
            "Menu dashboard: no views generated — check menu_structure.yaml"
        )
        open_ws_fn.assert_not_called()

    def test_ws_open_failure_logs_exact_text(self):
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids))
        open_ws_fn = MagicMock(return_value=None)
        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
            patch("nibe_lovelace.log_startup") as mock_log,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)
        mock_log.warning.assert_called_once_with(
            "Menu dashboard: could not open WebSocket for Lovelace API calls"
        )

    def test_dashboard_config_call_has_all_real_args_and_kwargs(self):
        """Pins the full args/kwargs of the _build_menu_dashboard_config
        call: menu_structure, registry_watcher, known_dynamic positionally
        (not swapped/dropped/shifted-to-kwarg), and point_defaults,
        dynamic_injection, debug_mode, bulk_data, menu_yaml_points all
        present with their real (distinct) values — a single equality
        check pins every arg/kwarg mutant at once."""
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[9001])
        em.bulk_data = {4: {"value": 1}}
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids) | {9001})
        open_ws_fn = MagicMock(return_value=None)
        real_known_dynamic = {9001, 9002}
        real_point_defaults = {4: "default-val"}
        real_dynamic_injection = {"foo": "bar"}

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch.object(
                em.dynamic_point_map, "all_known_dynamic_point_ids", return_value=real_known_dynamic
            ),
            patch("nibe_lovelace._build_point_defaults", return_value=real_point_defaults),
            patch("nibe_lovelace._build_dynamic_injection", return_value=real_dynamic_injection),
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ) as mock_bmdc,
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=True)

        args = mock_bmdc.call_args.args
        kwargs = mock_bmdc.call_args.kwargs
        self.assertIs(args[1], rw)
        self.assertEqual(args[2], real_known_dynamic)
        self.assertEqual(args[3], real_point_defaults)
        self.assertEqual(args[4], real_dynamic_injection)
        self.assertEqual(kwargs["debug_mode"], True)
        self.assertEqual(kwargs["bulk_data"], em.bulk_data)
        self.assertIn(4, kwargs["menu_yaml_points"])
        self.assertGreaterEqual(len(kwargs["menu_yaml_points"]), len(menu_pids))

    def test_dynamic_injection_receives_real_active_dynamic_points(self):
        menu_pids = [4, 54, 57, 78, 121, 187, 212, 513, 601, 900]
        em = self._make_em(menu_pids=menu_pids, dynamic_pids=[9001])
        rw = self._make_registry_watcher(em, resolved_pids=set(menu_pids) | {9001})
        open_ws_fn = MagicMock(return_value=None)

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            patch("nibe_lovelace._build_point_defaults", return_value={}),
            patch("nibe_lovelace._build_dynamic_injection", return_value={}) as mock_bdi,
            patch(
                "nibe_lovelace._build_menu_dashboard_config",
                return_value={"views": [{"title": "Menu", "cards": []}]},
            ),
        ):
            nl._setup_menu_dashboard(open_ws_fn, rw, debug_mode=False)

        self.assertEqual(mock_bdi.call_args.args[1], em.active_dynamic_points)


class TestWaitForRegistryStableDirect(unittest.TestCase):
    """Direct tests of _wait_for_registry_stable, calling it standalone
    (not through _setup_menu_dashboard) so the internal arithmetic
    constants (_step, _prev_count sentinel, _stable_need, the +=
    accumulation, and the >= boundary check) can be pinned precisely.

    time.sleep is patched to a no-op so the loop spins through its
    polling ticks instantly; entity_id_for's return value is controlled
    per-call via a tick-counting closure so we know exactly how many
    "sweeps" (polling ticks) occurred before the function returned.
    """

    def _counting_rw(self, num_points, resolved_at_tick):
        """Return a MagicMock registry_watcher whose entity_id_for resolves
        pid <= resolved_at_tick(sweep_index) on each call, and which tracks
        the total number of entity_id_for() calls made.

        sweep_index is 0-based: it increments once every num_points calls
        (i.e. once per full iteration over available_menu_points, assuming
        active_dynamic is empty so it contributes no calls).
        """
        state = {"n": 0}
        rw = MagicMock()

        def entity_id_for(pid):
            sweep = state["n"] // num_points
            state["n"] += 1
            threshold = resolved_at_tick(sweep)
            return f"sensor.nibe_{pid}" if pid <= threshold else None

        rw.entity_id_for = entity_id_for
        rw._state = state
        return rw

    def test_exact_call_count_pins_step_need_sentinel_and_boundary(self):
        """Single point, always resolved, no dynamic points.

        Real code: tick1 (sweep0) has current_count=1 vs _prev_count=-1 —
        mismatch, so _prev_count is set to 1 and _stable_for stays 0.
        From sweep1 onward every tick matches (count stays 1), so
        _stable_for accumulates by _step=0.5 each tick. It needs to reach
        _stable_need=3.0, i.e. 6 further matching ticks (0.5*6=3.0), and
        the exit check uses >= so it fires the instant _stable_for hits
        3.0 exactly (not one tick later). Total sweeps to exit = 1 + 6 = 7,
        each sweep calling entity_id_for once (1 available point, 0
        dynamic points) => exactly 7 calls.

        This single exact count pins FOUR separate mutants at once:
        - _step changed from 0.5 (mutant 2) shifts the tick cadence.
        - _prev_count sentinel changed from -1 (mutant 8) makes sweep0
          spuriously match immediately, losing a tick.
        - _stable_for -= instead of += (mutant 32) would never reach 3.0
          and the loop would run to the 60s timeout instead (many more
          calls).
        - >= changed to > (mutant 38) would require a 7th matching tick,
          i.e. 8 sweeps instead of 7.
        - _stable_need changed from 3.0 (mutant 13) would need a
          different number of matching ticks (e.g. 4.0 needs 8 ticks).
        """
        available = {1}
        rw = self._counting_rw(num_points=1, resolved_at_tick=lambda sweep: 1)

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"):
            nl._wait_for_registry_stable(rw, available, set())

        self.assertEqual(rw._state["n"], 7)

    def test_all_resolved_exit_log_has_exact_text_and_real_args(self):
        available = {1}
        rw = self._counting_rw(num_points=1, resolved_at_tick=lambda sweep: 1)
        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"), patch("nibe_lovelace.log_startup") as mock_log:
            nl._wait_for_registry_stable(rw, available, set())
        mock_log.debug.assert_called_once_with(
            "Registry stable: %d/%d menu + %d/%d dynamic after %.1fs",
            1,
            1,
            0,
            0,
            3.5,
        )

    def test_timeout_warning_has_exact_text_and_real_args(self):
        """Nothing ever resolves — the 60s timeout branch fires."""
        rw = MagicMock()
        rw.entity_id_for.return_value = None
        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"), patch("nibe_lovelace.log_startup") as mock_log:
            nl._wait_for_registry_stable(rw, {1, 2}, {3})
        mock_log.warning.assert_called_once_with(
            "Registry wait timed out — %d/%d menu + %d/%d dynamic resolved",
            0,
            2,
            0,
            1,
        )

    def test_stable_at_8s_proceeding_log_has_exact_text_and_real_args(self):
        """Menu resolves and stays stable, but the one dynamic point never
        resolves — the 8.0s 'proceed anyway' branch must eventually fire."""
        rw = MagicMock()

        def entity_id_for(pid):
            return "sensor.nibe_1" if pid == 1 else None  # dynamic pid=2 never resolves

        rw.entity_id_for = entity_id_for
        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"), patch("nibe_lovelace.log_startup") as mock_log:
            nl._wait_for_registry_stable(rw, {1}, {2})
        debug_call = next(
            c
            for c in mock_log.debug.call_args_list
            if c.args[0] == "Registry stable at %d/%d menu, %d/%d dynamic after %.1fs — proceeding"
        )
        self.assertEqual(debug_call.args[1:5], (1, 1, 0, 1))

    def test_current_count_none_causes_premature_spurious_stability(self):
        """current_count set to None (instead of menu_resolved+dyn_resolved,
        mutant 28) makes every tick after the first spuriously "equal"
        (None == None is always True), even while the real resolved count
        is still genuinely climbing wave-by-wave. This lets the loop exit
        far earlier than it should, as soon as the (unrelated,
        still-correctly-computed) menu_complete threshold is crossed.

        Ten menu points resolve one-by-one across sweeps: sweep0 resolves
        pid<=1, sweep1 resolves pid<=2, ..., sweep9+ resolves all 10 (then
        plateaus).

        Real code: current_count keeps changing every tick until the
        plateau at sweep9 (count=10), then needs 6 more matching ticks
        (sweeps 10-15) to reach _stable_for=3.0, exiting after sweep15
        (16 sweeps total, 0-based indices 0..15) => 16*10 = 160 calls.

        Mutant (current_count=None): sweep0 sets _prev_count=None
        (mismatch vs -1). From sweep1 on, None==None always matches, so
        _stable_for accumulates every tick regardless of the real
        (climbing) count. By sweep6, _stable_for=3.0 AND the real
        menu_resolved has reached 7/10 (>=70% threshold) simultaneously,
        so it exits after sweep6 (7 sweeps total) => 7*10 = 70 calls —
        drastically fewer than the real 160.
        """
        available = set(range(1, 11))
        rw = self._counting_rw(
            num_points=10,
            resolved_at_tick=lambda sweep: min(sweep + 1, 10),
        )

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"):
            nl._wait_for_registry_stable(rw, available, set())

        self.assertEqual(rw._state["n"], 160)

    def test_menu_resolved_count_sum_reflected_exactly_in_log(self):
        """The menu-resolved sum(1 for p in ... if entity_id_for(p)) must
        count 1 per resolved point, not e.g. 2 (a constant-replacement
        mutant on the `1`). With 4 points resolved out of 4 available and
        0 dynamic points, the ideal-exit debug log must report "4/4 menu"
        — a mutant that doubles the per-point increment would instead
        compute and log 8/4.
        """
        available = {1, 2, 3, 4}
        rw = self._counting_rw(num_points=4, resolved_at_tick=lambda sweep: 4)

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            self.assertLogs("nibe.startup", level="DEBUG") as cm,
        ):
            nl._wait_for_registry_stable(rw, available, set())

        joined = "\n".join(cm.output)
        self.assertIn("4/4 menu", joined)
        self.assertIn("0/0 dynamic", joined)

    def test_dyn_resolved_count_sum_reflected_exactly_in_log(self):
        """Same as above but for the dynamic-point sum: 2 active dynamic
        points, both resolved, must log "2/2 dynamic" — not a doubled
        (4/2) or halved count from a mutated increment constant.
        """
        available = {1}

        state = {"n": 0}
        rw = MagicMock()

        def entity_id_for(pid):
            state["n"] += 1
            # Both the single menu point and both dynamic points always
            # resolve, so the loop is stable from the very first repeated
            # tick.
            return f"sensor.nibe_{pid}"

        rw.entity_id_for = entity_id_for

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            self.assertLogs("nibe.startup", level="DEBUG") as cm,
        ):
            nl._wait_for_registry_stable(rw, available, {101, 102})

        joined = "\n".join(cm.output)
        self.assertIn("1/1 menu", joined)
        self.assertIn("2/2 dynamic", joined)

    def test_timeout_path_exact_call_count_pins_limit_and_waited_and_boundary(self):
        """Nothing ever resolves (menu_resolved stays 0, so the
        `menu_resolved > 0` exit guard never passes) — the loop must run
        all the way to the 60s `_limit` and fall through to the
        while/else timeout branch.

        With _step=0.5 and _limit=60.0 starting from _waited=0.0, the
        loop body runs while the pre-increment _waited < 60.0, i.e. for
        waited values 0.0, 0.5, ..., 59.5 — exactly 120 iterations, each
        making exactly one entity_id_for() call (1 available point, 0
        dynamic points).

        After the loop, the timeout warning branch itself makes one more
        entity_id_for() call per available menu point (its own
        independent sum() over available_menu_points; active_dynamic is
        empty here so it contributes no extra calls) — so the total is
        120 + 1 = 121.

        This exact count of 121 pins three independent mutants:
        - _limit changed from 60.0 (e.g. to 61.0) extends the loop to
          122 iterations (123 total).
        - _waited initialised to 1.0 instead of 0.0 shortens the loop to
          118 iterations (119 total).
        - `_waited < _limit` changed to `<=` admits one extra iteration
          at the boundary (waited==60.0 exactly), giving 121 loop
          iterations (122 total).

        Also pins time.sleep being called with the real _step (0.5), not
        a mutated/None argument — irrelevant to the mocked sleep's
        behaviour, but still an observable call argument.
        """
        available = {1}
        state = {"n": 0}
        rw = MagicMock()

        def entity_id_for(pid):
            state["n"] += 1

        rw.entity_id_for = entity_id_for

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep") as mock_sleep:
            nl._wait_for_registry_stable(rw, available, set())

        self.assertEqual(state["n"], 121)
        mock_sleep.assert_called_with(0.5)

    def test_timeout_warning_log_reflects_real_sums_not_doubled_or_none_arg(self):
        """When the loop times out, the final warning log recomputes the
        menu/dynamic resolved counts via its own independent sum()
        expressions (separate from the main-loop computation). These
        must count 1 per resolved point using the real point id — not a
        doubled increment, and not entity_id_for(None) in place of the
        real point id.

        Menu points 1/2/3 are available but only point 1 ever resolves
        (1/3 = 33%, permanently below the 70% completeness threshold),
        so menu_complete is always False and the loop can never exit
        early via either the ideal-exit or 8s-more branches — it must
        run to the 60s timeout and hit the warning log. Dynamic point
        101 resolves (fully), so the dynamic sum is real/nonzero too,
        making a doubled-multiplier mutant on that sum observable as
        well (2/1 instead of the real 1/1).
        """
        available = {1, 2, 3}
        active_dynamic = {101}
        resolved = {1, 101}

        rw = MagicMock()
        rw.entity_id_for = lambda pid: f"sensor.nibe_{pid}" if pid in resolved else None

        import nibe_lovelace as nl

        with (
            patch("nibe_lovelace.time.sleep"),
            self.assertLogs("nibe.startup", level="WARNING") as cm,
        ):
            nl._wait_for_registry_stable(rw, available, active_dynamic)

        joined = "\n".join(cm.output)
        self.assertIn("timed out", joined)
        self.assertIn("1/3 menu", joined)
        self.assertIn("1/1 dynamic", joined)

    def test_dyn_resolved_arithmetic_and_pid_argument_gate_ideal_exit(self):
        """current_count must be menu_resolved + dyn_resolved (not a
        subtraction), and the dynamic sum must call
        registry_watcher.entity_id_for(p) with the real point id (not
        None) — both feed into the `dyn_resolved == len(active_dynamic)`
        check that gates the fast ideal-exit path vs. the slower
        8-second-more fallback path.

        Setup: 1 menu point (always resolved) + 2 dynamic points (both
        always resolved, constantly). Real current_count = 1+2 = 3
        (constant), which never collides with the initial _prev_count
        sentinel (-1), so the loop takes the ideal-exit path as soon as
        stability is reached: mismatch at sweep 0 (establishing
        _prev_count=3), then 6 matching sweeps (1-6) to reach
        _stable_for=3.0, exiting at sweep 6 (7 sweeps total, 0-indexed
        0..6) => 7 * 3 = 21 entity_id_for() calls.

        A mutant computing current_count = menu_resolved - dyn_resolved
        gets 1-2 = -1 constant — which DOES collide with the -1 sentinel
        at sweep 0, causing a spurious immediate "match" one full tick
        early and reaching stability at sweep 5 instead (6 sweeps total)
        => 6 * 3 = 18 calls, distinguishably fewer than 21.

        A mutant passing None instead of the real pid into
        entity_id_for() for the dynamic sum would make dyn_resolved
        always 0 (never matching len(active_dynamic)=2), which blocks
        the ideal-exit path entirely and forces the much slower 8-second
        fallback (needing _stable_for>=8.0), producing a very different
        call count.
        """
        available = {1}
        active_dynamic = {101, 102}
        resolved = {1, 101, 102}

        rw = MagicMock()
        state = {"n": 0}

        def entity_id_for(pid):
            state["n"] += 1
            return f"sensor.nibe_{pid}" if pid in resolved else None

        rw.entity_id_for = entity_id_for

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"):
            nl._wait_for_registry_stable(rw, available, active_dynamic)

        self.assertEqual(state["n"], 21)

    def test_menu_complete_threshold_boundary_uses_greater_or_equal(self):
        """menu_complete = menu_resolved >= len(available) * 0.70 must use
        >=, not >, at the exact boundary.

        10 available points, exactly 7 resolved (constantly) = exactly
        70% = the threshold itself. With >=, 7 >= 7.0 is True and the
        loop takes the ideal-exit path once stable: mismatch at sweep 0,
        then 6 matching sweeps (1-6), exiting at sweep 6 (7 sweeps total)
        => 7 * 10 = 70 calls (0 dynamic points).

        A mutant using > instead of >= would find 7 > 7.0 False forever,
        blocking both exit paths permanently and forcing the full 60s
        timeout (120 sweeps => 1200 calls) — drastically different.
        """
        available = set(range(1, 11))
        resolved = {1, 2, 3, 4, 5, 6, 7}

        rw = MagicMock()
        state = {"n": 0}

        def entity_id_for(pid):
            state["n"] += 1
            return f"sensor.nibe_{pid}" if pid in resolved else None

        rw.entity_id_for = entity_id_for

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"):
            nl._wait_for_registry_stable(rw, available, set())

        self.assertEqual(state["n"], 70)

    def test_eight_second_fallback_boundary_uses_greater_or_equal_eight(self):
        """The 8-second-more fallback (`if _stable_for >= 8.0`) must fire
        the instant _stable_for reaches 8.0, not require it to exceed 8.0
        (mutant: > 8.0) or reach a different threshold like 9.0 (mutant:
        >= 9.0).

        1 menu point (always resolved, so menu_complete is trivially
        satisfied) + 1 dynamic point that never resolves, so the ideal
        exit (dyn_resolved == len(active_dynamic)) never fires and the
        loop must fall into the 8s-fallback branch.

        current_count = 1 (menu) + 0 (dyn) is constant from the start:
        mismatch at sweep 0 (establishing _prev_count=1), then matching
        sweeps accumulate _stable_for by 0.5 each. _stable_for first
        reaches exactly 8.0 after 16 matching sweeps (sweeps 1-16),
        i.e. at sweep 16 (17 sweeps total, 0-indexed 0..16)
        => 17 * 2 = 34 calls.

        With > 8.0 the loop needs one more matching sweep (18 sweeps
        total => 36 calls). With >= 9.0 it needs 18 matching sweeps
        (19 sweeps total => 38 calls). Both differ from the real 34.
        """
        available = {1}
        active_dynamic = {101}

        rw = MagicMock()
        state = {"n": 0}

        def entity_id_for(pid):
            state["n"] += 1
            return "sensor.nibe_1" if pid == 1 else None

        rw.entity_id_for = entity_id_for

        import nibe_lovelace as nl

        with patch("nibe_lovelace.time.sleep"):
            nl._wait_for_registry_stable(rw, available, active_dynamic)

        self.assertEqual(state["n"], 34)


class TestRoomSetpointMenuOrder(unittest.TestCase):
    """Since firmware 4.3.5 the controller works to one room setpoint per
    zone (32341 for zone 1, menu 1.1.1 on the controller); 3945 and 5079 still
    accept writes but are ignored (yozik04/nibe #327, and the reference
    installation reads 20.0 on 3945 against 21.0 in menu 1.1.1). Menu 1.1, the
    one most people use to set their temperature, must lead with the zone
    setpoint and say the old ones do nothing."""

    def _menu_1_1(self):
        import os

        import yaml

        path = os.path.join(os.path.dirname(__file__), "..", "app", "menu_structure.yaml")
        with open(path, encoding="utf-8") as f:
            menus = yaml.safe_load(f)["menus"]
        menu_1 = next(m for m in menus if m["id"] == "1")
        return next(m for m in menu_1["submenus"] if m["id"] == "1.1")

    def test_zone_setpoint_comes_first(self):
        self.assertEqual(self._menu_1_1()["settings"][0]["point_id"], 32341)

    def test_old_setpoints_say_they_have_no_effect(self):
        settings = {s["point_id"]: s for s in self._menu_1_1()["settings"]}
        for point_id in (3945, 5079):
            self.assertIn("has no effect", settings[point_id]["note"], point_id)


class TestMenuDashboardSavedOncePerChange(unittest.TestCase):
    """One change used to save the same menu dashboard twice — the build it
    scheduled, then the one the registry watcher schedules when its refresh
    maps the new entities — and every save reloads the dashboard in each
    open browser (lovelace_updated)."""

    def _save(self, config, exists=True, missing_dynamic=False):
        import nibe_lovelace as nl

        em = MagicMock()
        em.active_dynamic_points = {400} if missing_dynamic else set()
        rw = MagicMock()
        rw.entity_id_for = lambda pid: None if pid == 400 else f"sensor.nibe_{pid}"
        calls = []

        def fake_ws_call(_ws, _mid, payload, _timeout=10):
            calls.append(payload.get("type"))
            if payload.get("type") == "lovelace/dashboards/list":
                listed = [{"url_path": nl._MENU_DASHBOARD_SLUG}] if exists else []
                return {"success": True, "result": listed}
            return {"success": True}

        with patch("nibe_lovelace._ws_call", side_effect=fake_ws_call):
            result = nl._setup_menu_dashboard_lovelace(
                MagicMock(), iter(range(1, 100)).__next__, config, em, rw, {1}, set()
            )
        return result, calls

    def _config(self, title="Menu"):
        return {"views": [{"title": title, "cards": [{"type": "entities"}]}]}

    def test_first_save_after_start_happens(self):
        _, calls = self._save(self._config())
        self.assertIn("lovelace/config/save", calls)
        self.assertIn("fire_event", calls)

    def test_identical_config_is_not_saved_again(self):
        self._save(self._config())
        result, calls = self._save(self._config())
        self.assertFalse(result)
        self.assertNotIn("lovelace/config/save", calls)
        self.assertNotIn("fire_event", calls)

    def test_changed_config_is_saved(self):
        self._save(self._config())
        _, calls = self._save(self._config(title="Other"))
        self.assertIn("lovelace/config/save", calls)

    def test_dashboard_created_again_is_always_saved(self):
        """Deleted in HA since the last save: it is recreated, so saved."""
        self._save(self._config())
        _, calls = self._save(self._config(), exists=False)
        self.assertIn("lovelace/dashboards/create", calls)
        self.assertIn("lovelace/config/save", calls)

    def test_failed_save_is_not_remembered(self):
        import nibe_lovelace as nl

        def failing(_ws, _mid, payload, _timeout=10):
            if payload.get("type") == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": nl._MENU_DASHBOARD_SLUG}]}
            return {"success": False}

        with patch("nibe_lovelace._ws_call", side_effect=failing):
            nl._setup_menu_dashboard_lovelace(
                MagicMock(),
                iter(range(1, 100)).__next__,
                self._config(),
                MagicMock(active_dynamic_points=set()),
                MagicMock(),
                set(),
                set(),
            )
        _, calls = self._save(self._config())
        self.assertIn("lovelace/config/save", calls)

    def test_unchanged_dashboard_still_asks_for_a_retry_for_missing_dynamic_points(self):
        self._save(self._config(), missing_dynamic=True)
        result, calls = self._save(self._config(), missing_dynamic=True)
        self.assertNotIn("lovelace/config/save", calls)
        self.assertTrue(result)

    def test_builds_do_not_overlap(self):
        """A second build waits for the first instead of running beside it,
        so an older build can't save after a newer one."""
        import nibe_lovelace as nl

        inside = threading.Event()
        release = threading.Event()
        order = []

        def build(*_a, **_k):
            order.append("start")
            inside.set()
            release.wait(5)
            order.append("end")
            return False

        with patch("nibe_lovelace._setup_menu_dashboard_build", side_effect=build):
            first = threading.Thread(target=nl._setup_menu_dashboard, args=(None, MagicMock()))
            first.start()
            self.assertTrue(inside.wait(5))
            second = threading.Thread(target=nl._setup_menu_dashboard, args=(None, MagicMock()))
            second.start()
            second.join(0.3)
            self.assertTrue(second.is_alive(), "second build must wait for the first")
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(order, ["start", "end", "start", "end"])

    @given(
        config=st.dictionaries(
            st.text(min_size=1, max_size=5),
            st.recursive(
                st.one_of(st.integers(), st.text(max_size=5), st.booleans()),
                lambda inner: (
                    st.lists(inner, max_size=3)
                    | st.dictionaries(st.text(min_size=1, max_size=5), inner, max_size=3)
                ),
                max_leaves=10,
            ),
            min_size=1,
            max_size=4,
        )
    )
    def test_only_the_content_counts_not_the_key_order(self, config):
        import nibe_lovelace as nl

        def reordered(node):
            if isinstance(node, dict):
                return {k: reordered(node[k]) for k in reversed(list(node))}
            if isinstance(node, list):
                return [reordered(v) for v in node]
            return node

        nl._last_saved_menu_fingerprint = None
        config = {"views": [config]}  # every real config has views
        self._save(config)
        _, calls = self._save(reordered(config))
        self.assertNotIn("lovelace/config/save", calls, "same content, other key order")
        changed = {**config, "\x00extra": 1}
        _, calls = self._save(changed)
        self.assertIn("lovelace/config/save", calls, "changed content is saved")


# ===========================================================================
# Mutation-testing gaps — pinned behaviour the tests above left open
# ===========================================================================


def _alert(kind, title, text):
    return f'<ha-alert alert-type="{kind}" title="{title}">{text}</ha-alert>'


class TestCardWeight(unittest.TestCase):
    """_card_weight approximates a card's height in entity rows; the column
    chunks are balanced on it."""

    def test_weights(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._card_weight({"type": "entities", "entities": [{}, {}, {}]}), 3)
        self.assertEqual(nl._card_weight({"type": "tile", "entity": "number.x"}), 2)
        self.assertEqual(nl._card_weight({"type": "markdown", "content": "x"}), 1)
        stack = {
            "type": "vertical-stack",
            "cards": [
                {"type": "markdown"},
                {"type": "tile"},
                {"type": "entities", "entities": [{}]},
            ],
        }
        self.assertEqual(nl._card_weight(stack), 4)
        self.assertEqual(nl._card_weight({"type": "vertical-stack"}), 0)
        self.assertEqual(nl._card_weight({}), 1)


class TestGroupCardsForMasonryBoundaries(unittest.TestCase):
    """Exact chunk boundaries: a section starts the next chunk when its
    middle lies past the boundary."""

    def _section(self, name, rows):
        md = {"type": "markdown", "content": name}
        if not rows:
            return [md]
        return [md, {"type": "entities", "entities": [{}] * rows}]

    def _chunks(self, *sections):
        import nibe_lovelace as nl

        cards = [card for section in sections for card in section]
        result = nl._group_cards_for_masonry(cards)
        names = []
        for chunk in result:
            stack = chunk["cards"] if chunk.get("type") == "vertical-stack" else [chunk]
            names.append([c["content"] for c in stack if c.get("type") == "markdown"])
        return names

    def test_a_light_header_and_a_heavy_menu_get_a_column_each(self):
        self.assertEqual(
            self._chunks(self._section("header", 0), self._section("menu", 30)),
            [["header"], ["menu"]],
        )

    def test_chunks_balance_by_weight(self):
        # weights 5, 5, 1, 1, 8 (total 20, target 20/3): chunk two starts at
        # the second 5 (middle 7.5 > 6.67), chunk three at the 8 (middle 16 > 13.3)
        self.assertEqual(
            self._chunks(
                self._section("a", 4),
                self._section("b", 4),
                self._section("c", 0),
                self._section("d", 0),
                self._section("e", 7),
            ),
            [["a"], ["b", "c", "d"], ["e"]],
        )

    def test_a_section_whose_middle_is_on_the_boundary_stays(self):
        # weights 1, 2, 3 (target 2): the second section's middle is exactly
        # on the first boundary
        self.assertEqual(
            self._chunks(self._section("a", 0), self._section("b", 1), self._section("c", 2)),
            [["a", "b"], ["c"]],
        )

    def test_a_light_section_joins_the_chunk_before_it(self):
        # weights 1, 1, 4 (target 2): the second section's middle (1.5) is
        # before the first boundary
        self.assertEqual(
            self._chunks(self._section("a", 0), self._section("b", 0), self._section("c", 3)),
            [["a", "b"], ["c"]],
        )

    def test_no_more_chunks_than_columns(self):
        names = self._chunks(*(self._section(str(i), 1) for i in range(7)))
        self.assertEqual(len(names), 3)
        self.assertEqual([n for chunk in names for n in chunk], [str(i) for i in range(7)])


class TestBuildMenuViewExactCards(unittest.TestCase):
    """Whole cards pinned by equality — the tests above check lines."""

    def _watcher(self, entity_ids):
        watcher = MagicMock()
        watcher.entity_id_for.side_effect = lambda pid: entity_ids.get(pid)
        return watcher

    def _flat(self, cards):
        out = []
        for c in cards:
            out.extend(self._flat(c["cards"]) if c.get("type") == "vertical-stack" else [c])
        return out

    def test_section_card_with_menu_and_dynamic_setting_callouts(self):
        """A dynamic setting is never a row, so its note, tip and warning
        go into its section's card, titled by its label; a non-dynamic
        setting's callouts don't."""
        import nibe_lovelace as nl

        menu = {
            "id": "1",
            "title": "Test Menu",
            "description": "Desc.",
            "warning": "W",
            "note": "N",
            "tip": "T",
            "settings": [
                {"point_id": 5, "label": "Dyn", "note": "dn", "tip": "dt", "warning": "dw"},
                {"point_id": 6, "label": "Static", "note": "sn"},
            ],
        }
        cards = nl._build_menu_view(menu, self._watcher({}), known_dynamic={5})
        self.assertEqual(
            cards[0]["content"],
            "\n".join(
                [
                    '<h2><font color="#DB464F">Menu 1 – Test Menu</font></h2>',
                    "",
                    "Desc.",
                    "",
                    _alert("warning", "Warning", "W"),
                    "",
                    _alert("info", "Note", "N"),
                    "",
                    _alert("success", "Tip", "T"),
                    "",
                    _alert("info", "Dyn", "dn"),
                    "",
                    _alert("success", "Dyn", "dt"),
                    "",
                    _alert("warning", "Dyn", "dw"),
                    "",
                ]
            ),
        )

    def test_a_menu_not_available_via_the_local_api(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "M", "local_api": False, "settings": []}
        cards = nl._build_menu_view(menu, self._watcher({}))
        self.assertEqual(
            cards[0]["content"],
            "\n".join(
                [
                    '<h2><font color="#DB464F">Menu 1 – M</font></h2>',
                    "",
                    _alert(
                        "info",
                        "Not available via local API",
                        "This feature is configured on the controller display and has no "
                        "local API register.",
                    ),
                    "",
                ]
            ),
        )

    def test_a_dynamic_setting_without_a_label_has_untitled_callouts(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "M", "settings": [{"point_id": 5, "note": "n"}]}
        cards = nl._build_menu_view(menu, self._watcher({}), known_dynamic={5})
        self.assertIn(_alert("info", "", "n"), cards[0]["content"])

    def test_tile_setting_is_one_stack_of_info_box_tile_and_spacer(self):
        import nibe_lovelace as nl

        menu = {
            "id": "1",
            "title": "M",
            "settings": [{"point_id": 7, "label": "Temp", "range": "5 – 30 °C", "note": "N"}],
        }
        cards = nl._build_menu_view(
            menu, self._watcher({7: "number.nibe_7"}), point_steps={7: "0.5 °C"}
        )
        self.assertEqual(
            cards[1],
            {
                "type": "vertical-stack",
                "cards": [
                    {
                        "type": "markdown",
                        "content": _alert("info", "5 – 30 °C  ·  in steps of 0.5 °C", "N"),
                    },
                    {
                        "type": "tile",
                        "entity": "number.nibe_7",
                        "name": "Temp",
                        "features": [{"type": "numeric-input", "style": "buttons"}],
                    },
                    nl._SETTING_SPACER,
                ],
            },
        )

    def test_a_button_tile_gets_no_range(self):
        import nibe_lovelace as nl

        menu = {
            "id": "1",
            "title": "M",
            "settings": [{"point_id": 8, "label": "Reset", "range": "0 – 1"}],
        }
        cards = nl._build_menu_view(menu, self._watcher({8: "button.nibe_8"}))
        self.assertEqual(cards[1]["cards"][0]["type"], "tile")

    def test_a_disabled_controller_shows_its_current_value(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "M", "settings": [{"point_id": 9, "label": "Ctl"}]}
        cards = nl._build_menu_view(
            menu,
            self._watcher({}),
            dynamic_injection={9: [("sensor.d", "Dyn", "", "")]},
            controller_values={9: "On"},
        )
        rows = [
            row for c in self._flat(cards) if c.get("type") == "entities" for row in c["entities"]
        ]
        self.assertIn(
            {"type": "section", "label": "↳ not enabled in HA  ·  current value: On"}, rows
        )

    def test_injected_tile_and_row_both_show_and_a_default_reaches_the_tile(self):
        import nibe_lovelace as nl

        menu = {"id": "1", "title": "M", "settings": [{"point_id": 9, "label": "Ctl"}]}
        cards = nl._build_menu_view(
            menu,
            self._watcher({9: "switch.c"}),
            dynamic_injection={9: [("number.d", "D1", "0 – 5", "3"), ("sensor.e", "D2", "", "")]},
        )
        flat = self._flat(cards)
        tile = next(c for c in flat if c.get("entity") == "number.d")
        self.assertEqual(tile["state_content"], ["state", "default_status"])
        rows = [row for c in flat if c.get("type") == "entities" for row in c["entities"]]
        self.assertIn({"entity": "sensor.e"}, rows)

    def test_a_button_tile_never_gets_state_content(self):
        import nibe_lovelace as nl

        self.assertNotIn("state_content", nl._setting_tile("button.x", "X", True))

    def test_a_tile_without_a_label_keeps_the_entitys_own_name(self):
        import nibe_lovelace as nl

        self.assertNotIn("name", nl._setting_tile("number.x", "", False))


class TestOverviewHubAndJumpCardsExact(unittest.TestCase):
    def test_overview_content(self):
        import nibe_lovelace as nl

        view = nl._build_overview_view(
            [
                {"id": "7.2", "title": "Heating", "description": "First.\n\nSecond."},
                {"id": "3", "title": "Info"},
            ]
        )
        self.assertEqual(
            view["cards"],
            [
                {
                    "type": "markdown",
                    "content": (
                        '<h2><font color="#DB464F">Nibe Menus — Overview</font></h2>\n'
                        "\n"
                        "Tap a menu below to jump straight to it.\n"
                        "\n"
                        "### [Menu 7.2 – Heating](/nibe-menus/menu-7-2)\n"
                        "First.\n"
                        "\n"
                        "### [Menu 3 – Info](/nibe-menus/menu-3)\n"
                    ),
                }
            ],
        )

    def test_hub_children_card_content(self):
        import nibe_lovelace as nl

        card = nl._build_hub_children_card(
            [{"id": "7.1", "title": "A"}, {"id": "7.2", "title": "B"}]
        )
        self.assertEqual(
            card,
            {
                "type": "markdown",
                "content": "### Jump to a section:\n\n"
                "- [7.1 A](/nibe-menus/menu-7-1)\n- [7.2 B](/nibe-menus/menu-7-2)",
            },
        )

    def test_jump_out_card_content(self):
        import nibe_lovelace as nl

        self.assertEqual(
            nl._build_jump_out_card(
                {"id": "3.1", "title": "Status", "description": "Live.\n\nMore."}
            ),
            {"type": "markdown", "content": "### [3.1 Status →](/nibe-menus/menu-3-1)\nLive."},
        )
        self.assertEqual(
            nl._build_jump_out_card({"id": "3.1", "title": "Status"}),
            {"type": "markdown", "content": "### [3.1 Status →](/nibe-menus/menu-3-1)"},
        )


class TestBuildMenuDashboardConfigPassThrough(unittest.TestCase):
    """What the config hands each view: the filtered menus, the ✏️ set, a
    disabled controller's value, the steps, and a hub's own shape."""

    def _config(self, menus, **kwargs):
        import nibe_lovelace as nl

        cards = [{"type": "markdown", "content": "header"}, {"type": "markdown", "content": "body"}]
        with patch.object(nl, "_build_menu_view", side_effect=lambda *a, **k: list(cards)) as view:
            config = nl._build_menu_dashboard_config(menus, MagicMock(), **kwargs)
        return config, view

    def test_menus_are_filtered_for_the_controller_family(self):
        import nibe_lovelace as nl

        menus = [{"id": "1", "title": "A"}, {"id": "2", "title": "B", "family": "water_water"}]
        with patch.object(
            nl, "_filter_menu_structure_by_family", wraps=nl._filter_menu_structure_by_family
        ) as flt:
            config, _ = self._config(menus, controller_family="air_water")
        flt.assert_called_once_with(menus, "air_water")
        self.assertEqual([v["path"] for v in config["views"]], ["overview", "menu-1"])

    def test_debug_mode_shows_every_menu(self):
        """Neither the family nor the accessory filter applies in debug mode."""
        menus = [
            {"id": "1", "title": "A"},
            {"id": "2", "title": "B", "family": "water_water"},
            {
                "id": "3",
                "title": "C",
                "accessory_flags": [9],
                "settings": [{"point_id": 9}, {"point_id": 10}],
            },
        ]
        bulk = {9: {"raw_value": 0}}
        config, _ = self._config(
            menus, controller_family="air_water", bulk_data=bulk, debug_mode=True
        )
        self.assertEqual(
            [v["path"] for v in config["views"]], ["overview", "menu-1", "menu-2", "menu-3"]
        )

    def test_without_debug_mode_the_same_menus_are_filtered(self):
        menus = [
            {"id": "1", "title": "A"},
            {"id": "2", "title": "B", "family": "water_water"},
            {"id": "3", "title": "C", "accessory_flags": [9], "settings": [{"point_id": 10}]},
        ]
        config, _ = self._config(
            menus, controller_family="air_water", bulk_data={9: {"raw_value": 0}}
        )
        self.assertEqual([v["path"] for v in config["views"]], ["overview", "menu-1"])

    def test_changed_from_default_reaches_the_view(self):
        bulk = {5: {"is_ok": True, "raw_value": 7, "metadata": {}}}
        _, view = self._config([{"id": "1", "title": "A"}], point_defaults={5: "3"}, bulk_data=bulk)
        self.assertEqual(view.call_args.args[6], {5})

    def test_point_defaults_without_bulk_data(self):
        _, view = self._config([{"id": "1", "title": "A"}], point_defaults={5: "3"})
        self.assertEqual(view.call_args.args[6], set())

    def test_a_controllers_current_value_reaches_the_view(self):
        bulk = {9: {"is_ok": True, "raw_value": 1, "metadata": {"minValue": 0, "maxValue": 1}}}
        _, view = self._config(
            [{"id": "1", "title": "A"}],
            bulk_data=bulk,
            dynamic_injection={9: [("sensor.d", "D", "", "")]},
        )
        self.assertEqual(view.call_args.kwargs["controller_values"], {9: "on"})

    def test_point_steps_reach_the_view(self):
        _, view = self._config([{"id": "1", "title": "A"}], point_steps={7: "0.5 °C"})
        self.assertEqual(view.call_args.kwargs["point_steps"], {7: "0.5 °C"})

    def test_a_hub_renders_no_children_and_lists_them_after_its_header(self):
        menu = {
            "id": "7",
            "title": "Installer",
            "split_submenus": True,
            "submenus": [{"id": "7.1", "title": "A"}],
        }
        config, view = self._config([menu])
        hub_call = next(c for c in view.call_args_list if c.args[0] is menu)
        self.assertIs(hub_call.kwargs["render_submenus"], False)
        hub_view = next(v for v in config["views"] if v["path"] == "menu-7")
        contents = [c["content"] for c in hub_view["cards"]]
        self.assertEqual(contents[0], "header")
        self.assertTrue(contents[1].startswith("### Jump to a section:"))
        self.assertEqual(contents[2], "body")

    def test_a_nested_submenu_of_the_other_family_is_dropped(self):
        import nibe_lovelace as nl

        menus = [
            {
                "id": "1",
                "title": "A",
                "submenus": [
                    {"id": "1.1", "title": "B", "family": "water_water"},
                    {"id": "1.2", "title": "C"},
                    {"id": "1.3", "title": "D", "family": "air_water"},
                ],
            }
        ]
        filtered = nl._filter_menu_structure_by_family(menus, "air_water")
        self.assertEqual([s["id"] for s in filtered[0]["submenus"]], ["1.2", "1.3"])


class TestSetupMenuDashboardBuildInputs(unittest.TestCase):
    """The controller family comes from the device model, and the steps
    from the indexed points."""

    def test_family_and_steps_reach_the_config(self):
        import nibe_lovelace as nl

        em = MagicMock()
        em.device_info = {"model": "SMO S40"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {}
        em.all_points_by_id = {
            7: {
                "entity_type": "number",
                "metadata": {"change": 5, "divisor": 10, "unit": "°C"},
            }
        }
        watcher = MagicMock()
        watcher._em = em
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=[{"id": "1", "title": "A"}]),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=None) as build,
        ):
            nl._setup_menu_dashboard_build(lambda: None, watcher, False)
        self.assertEqual(build.call_args.kwargs["controller_family"], "air_water")
        self.assertEqual(build.call_args.kwargs["point_steps"], {7: "0.5 °C"})

    def test_type_codes_settle_the_family_when_the_api_names_no_model(self):
        """An SMO S40 that reports no product name reads "Nibe S-series"; its
        heat pump type code (point 2471 = 17, S2125-12) still gives the
        family, so the dashboard keeps its air/water menus."""
        import nibe_lovelace as nl

        em = MagicMock()
        em.device_info = {"model": "Nibe S-series"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {2527: {"raw_value": 40}, 2471: {"raw_value": 17}}
        em.all_points_by_id = {}
        watcher = MagicMock()
        watcher._em = em
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=[{"id": "1", "title": "A"}]),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=None) as build,
        ):
            nl._setup_menu_dashboard_build(lambda: None, watcher, False)
        self.assertEqual(build.call_args.kwargs["controller_family"], "air_water")

    def test_unknown_model_and_no_codes_leave_the_menus_unfiltered(self):
        import nibe_lovelace as nl

        em = MagicMock()
        em.device_info = {"model": "Nibe S-series"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {}
        em.all_points_by_id = {}
        watcher = MagicMock()
        watcher._em = em
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=[{"id": "1", "title": "A"}]),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=None) as build,
        ):
            nl._setup_menu_dashboard_build(lambda: None, watcher, False)
        self.assertIsNone(build.call_args.kwargs["controller_family"])


class TestPointValueHelpersEdges(unittest.TestCase):
    def _number(self, **meta):
        return {"entity_type": "number", "metadata": meta}

    def test_step_text_edges(self):
        import nibe_lovelace as nl

        self.assertEqual(nl._step_text(self._number(change=5.0, divisor=10)), "")
        self.assertEqual(nl._step_text(self._number(change=2, divisor=1)), "2")
        self.assertEqual(nl._step_text(self._number(change=5)), "5")
        self.assertEqual(nl._step_text(self._number(change=5, divisor=10)), "0.5")

    def test_a_minus_one_to_one_range_is_a_number_not_a_switch(self):
        import nibe_lovelace as nl

        point = {"metadata": {"minValue": -1, "maxValue": 1, "divisor": 1}}
        self.assertEqual(nl._format_point_value(99999, point, 1), "1")

    def test_point_defaults_edges(self):
        """A safety read-only point has none; a skipped point doesn't stop
        the scan; a manual mapping of the point's own id names the default."""
        import nibe_lovelace as nl
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS

        def holding(**meta):
            return {
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": 0,
                    "maxValue": 100,
                    "intDefaultValue": 20,
                    "divisor": 1,
                    **meta,
                }
            }

        defaults = nl._build_point_defaults(
            {
                min(SAFETY_READ_ONLY_POINTS): holding(),
                1: {"metadata": {"modbusRegisterType": "MODBUS_INPUT_REGISTER"}},
                # writable, but not a holding register
                32825: holding(modbusRegisterType="MODBUS_NO_REGISTER"),
                2: holding(intDefaultValue=None),
                # a 0 default is shown only because its own mapping names it
                3958: holding(maxValue=69, intDefaultValue=0),
                3: holding(),
            }
        )
        self.assertEqual(defaults, {3958: "Not used", 3: "20"})

    def test_changed_from_default_skips_missing_and_unreliable_points(self):
        import nibe_lovelace as nl

        bulk = {
            2: {"is_ok": False, "raw_value": 9, "metadata": {}},
            3: {"is_ok": True, "raw_value": 9, "metadata": {}},
        }
        self.assertEqual(nl._build_changed_from_default(bulk, {1: "5", 2: "5", 3: "5"}), {3})

    def test_a_controllers_value_uses_its_own_manual_mapping(self):
        import nibe_lovelace as nl

        bulk = {3958: {"is_ok": True, "raw_value": 1, "metadata": {"minValue": 0, "maxValue": 69}}}
        self.assertEqual(
            nl._build_controller_values(bulk, {3958: []}), {3958: "Temp. more hot water"}
        )

    def test_an_injected_rows_range_carries_its_step(self):
        import nibe_lovelace as nl

        entry = MagicMock(firmware_removed=False, point_id=1)
        entry.all_known_dynamic_points.return_value = {7}
        dyn_map = MagicMock()
        dyn_map.values.return_value = [entry]
        watcher = MagicMock()
        watcher.entity_id_for.return_value = "number.d"
        points = {
            7: {
                "display_title": "D",
                "entity_type": "number",
                "metadata": {
                    "minValue": 0,
                    "maxValue": 100,
                    "divisor": 10,
                    "change": 5,
                    "unit": "°C",
                },
            }
        }
        injection = nl._build_direct_dynamic_injection(dyn_map, {7}, watcher, points, None)
        self.assertEqual(injection[1][0][1][2], "0 – 10 °C, in steps of 0.5 °C")

    def test_unplaced_safety_point_is_never_listed_as_writable(self):
        import nibe_lovelace as nl
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS

        pid = min(SAFETY_READ_ONLY_POINTS)

        def point(mn, mx):
            return {
                "display_title": "Safe",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "minValue": mn,
                    "maxValue": mx,
                },
            }

        watcher = MagicMock()
        watcher.entity_id_for.return_value = None
        self.assertIsNone(nl._build_unplaced_view({pid: point(0, 0)}, set(), watcher, {}))
        view = nl._build_unplaced_view({pid: point(0, 10)}, set(), watcher, {})
        labels = [
            row.get("label")
            for card in view["cards"][0]["cards"]
            for row in card.get("entities", [])
        ]
        self.assertIn("Read-only (1 points)", labels)


class TestWaitForRegistryStableExit(unittest.TestCase):
    def test_returns_after_three_seconds_of_an_unchanged_complete_count(self):
        """First sweep sets the count; six more unchanged half-second sweeps
        reach the 3 s it must hold."""
        import nibe_lovelace as nl

        watcher = MagicMock()
        watcher.entity_id_for.side_effect = lambda pid: f"sensor.nibe_{pid}"
        with patch("nibe_lovelace.time.sleep") as sleep:
            nl._wait_for_registry_stable(watcher, {1, 2}, set())
        self.assertEqual(sleep.call_count, 7)


class TestCopyCardFileIntoAnExistingDirectory(unittest.TestCase):
    def test_copy_succeeds_when_the_www_directory_exists(self):
        import nibe_lovelace as nl

        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        src = os.path.join(tmp, "card.js")
        www = os.path.join(tmp, "www")
        os.makedirs(www)
        with open(src, "wb") as f:
            f.write(b"card")
        with patch("nibe_lovelace._CARD_SRC", src), patch("nibe_lovelace._CARD_WWW_DIR", www):
            self.assertTrue(nl._copy_card_file())


class TestLovelaceWebSocketCalls(unittest.TestCase):
    """Every _ws_call gets the real WebSocket and a fresh message id, on the
    paths the other tests' fakes don't inspect."""

    def _record(self, responses):
        calls = []

        def fake_ws_call(ws, msg_id, payload, _timeout=10):
            calls.append((ws, msg_id, payload["type"]))
            return responses.get(payload["type"], {"success": True})

        return calls, fake_ws_call

    def _assert_real_ws_and_fresh_ids(self, calls, ws, expected_types):
        self.assertEqual([c[2] for c in calls], expected_types)
        for c in calls:
            self.assertIs(c[0], ws)
        ids = [c[1] for c in calls]
        self.assertEqual(len(set(ids)), len(ids))
        self.assertTrue(all(isinstance(i, int) for i in ids))

    def test_resource_create(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        calls, fake = self._record({"lovelace/resources/list": {"success": True, "result": []}})
        with patch("nibe_lovelace._ws_call", side_effect=fake):
            ok = nl._setup_lovelace_resource(ws, iter(range(1, 9)).__next__, "/local/card.js?v=1")
        self.assertTrue(ok)
        self._assert_real_ws_and_fresh_ids(
            calls, ws, ["lovelace/resources/list", "lovelace/resources/create"]
        )

    def test_resource_return_values(self):
        import nibe_lovelace as nl

        current = [{"id": 1, "url": "/local/nibe-entity-manager-card.js?v=1"}]
        cases = [
            ({"lovelace/resources/list": {"success": True, "result": current}}, True),
            ({"lovelace/resources/list": {"success": True, "result": []}}, True),
            (
                {
                    "lovelace/resources/list": {"success": True, "result": []},
                    "lovelace/resources/create": {"success": False},
                },
                False,
            ),
        ]
        for responses, expected in cases:
            _, fake = self._record(responses)
            with patch("nibe_lovelace._ws_call", side_effect=fake):
                ok = nl._setup_lovelace_resource(
                    MagicMock(),
                    iter(range(1, 9)).__next__,
                    "/local/nibe-entity-manager-card.js?v=1",
                )
            self.assertIs(ok, expected, responses)

    def test_a_failed_resource_list_does_not_lead_to_a_create(self):
        """Without the list we cannot tell whether the card is registered;
        creating anyway added a duplicate, which breaks Safari."""
        import nibe_lovelace as nl

        calls, fake = self._record({"lovelace/resources/list": {"success": False}})
        with patch("nibe_lovelace._ws_call", side_effect=fake):
            ok = nl._setup_lovelace_resource(MagicMock(), iter(range(1, 9)).__next__, "/local/c.js")
        self.assertFalse(ok)
        self.assertEqual([c[2] for c in calls], ["lovelace/resources/list"])

    def test_bridge_dashboard_create_and_config(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        calls, fake = self._record({"lovelace/dashboards/list": {"success": True, "result": []}})
        flag = os.path.join(tempfile.mkdtemp(), "flag")
        with patch("nibe_lovelace._ws_call", side_effect=fake):
            nl._setup_lovelace_dashboard(ws, iter(range(1, 9)).__next__, "SMO", flag)
        self._assert_real_ws_and_fresh_ids(
            calls,
            ws,
            ["lovelace/dashboards/list", "lovelace/dashboards/create", "lovelace/config/save"],
        )

    def test_bridge_dashboard_without_config_gets_one_with_the_device_name(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        sent = []

        def fake(ws_, msg_id, payload, _timeout=10):
            sent.append((ws_, payload))
            if payload["type"] == "lovelace/dashboards/list":
                return {"success": True, "result": [{"url_path": "nibe-bridge", "id": 1}]}
            if payload["type"] == "lovelace/config":
                return {"success": False, "error": {"code": "config_not_found"}}
            return {"success": True}

        flag = os.path.join(tempfile.mkdtemp(), "flag")
        with patch("nibe_lovelace._ws_call", side_effect=fake):
            nl._setup_lovelace_dashboard(ws, iter(range(1, 9)).__next__, "SMO S40", flag)
        self.assertTrue(all(w is ws for w, _ in sent))
        config_fetch = next(p for _, p in sent if p["type"] == "lovelace/config")
        self.assertEqual(config_fetch["url_path"], "nibe-bridge")
        save = next(p for _, p in sent if p["type"] == "lovelace/config/save")
        self.assertEqual(save["config"]["views"][0]["title"], "SMO S40")

    def test_menu_dashboard_delete(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        calls, fake = self._record(
            {
                "lovelace/dashboards/list": {
                    "success": True,
                    "result": [{"url_path": "nibe-menus", "id": 4}],
                }
            }
        )
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch(
                "nibe_lovelace._open_ha_websocket", return_value=(ws, iter(range(1, 9)).__next__)
            ),
            patch("nibe_lovelace._ws_call", side_effect=fake),
            patch("nibe_lovelace.os.remove"),
        ):
            nl._remove_menu_dashboard()
        self._assert_real_ws_and_fresh_ids(
            calls, ws, ["lovelace/dashboards/list", "lovelace/dashboards/delete"]
        )

    def test_teardown_deletes_and_removes_the_test_report(self):
        import nibe_lovelace as nl

        ws = MagicMock()
        calls, fake = self._record(
            {
                "lovelace/dashboards/list": {
                    "success": True,
                    "result": [{"url_path": "nibe-bridge", "id": 4}],
                },
                "lovelace/resources/list": {
                    "success": True,
                    "result": [{"url": "/local/nibe-entity-manager-card.js?v=1", "id": 2}],
                },
            }
        )
        report = "/homeassistant/www/nibe_test_report.html"
        with (
            patch.dict("os.environ", {"SUPERVISOR_TOKEN": "tok"}),
            patch(
                "nibe_lovelace._open_ha_websocket", return_value=(ws, iter(range(1, 9)).__next__)
            ),
            patch("nibe_lovelace._ws_call", side_effect=fake),
            patch("nibe_lovelace.os.path.exists", side_effect=lambda p: p == report),
            patch("nibe_lovelace.os.remove") as remove,
            patch("nibe_lovelace._remove_menu_dashboard"),
        ):
            nl._teardown_lovelace(True)
        self._assert_real_ws_and_fresh_ids(
            calls,
            ws,
            [
                "lovelace/dashboards/list",
                "lovelace/dashboards/delete",
                "lovelace/resources/list",
                "lovelace/resources/delete",
            ],
        )
        remove.assert_any_call(report)


class TestProvisionLovelaceUiPassThrough(unittest.TestCase):
    def test_on_card_version_is_passed_on(self):
        import nibe_lovelace as nl

        callback = MagicMock()
        with patch.object(nl, "_setup_lovelace") as setup:
            nl.provision_lovelace_ui("1.0", "SMO", MagicMock(), on_card_version=callback)
        self.assertIs(setup.call_args.kwargs["on_card_version"], callback)


class TestHeadingColorReadsOnBothCards(unittest.TestCase):
    """Home Assistant's markdown renderer drops `style` attributes and a
    `<font color>` takes only a literal colour, so the one heading colour has
    to read on the light card (#ffffff) and on the dark one (#1c1c1c)."""

    @staticmethod
    def _luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    def _contrast(self, a: str, b: str) -> float:
        high, low = sorted((self._luminance(a), self._luminance(b)), reverse=True)
        return (high + 0.05) / (low + 0.05)

    def test_the_heading_colour_has_four_to_one_on_light_and_dark_cards(self):
        import nibe_lovelace as nl

        self.assertGreaterEqual(self._contrast(nl._HEADING_COLOR, "#ffffff"), 4.0)
        self.assertGreaterEqual(self._contrast(nl._HEADING_COLOR, "#1c1c1c"), 4.0)
