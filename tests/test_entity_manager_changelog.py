"""
test_entity_manager_changelog.py
================================
Changelog and dynamic-point history tests for nibe_entity_manager.py — split out of test_entity_manager.py
for file-size/maintainability. Shared fixtures are in conftest.py.
"""

import json
import time
import unittest
from collections import deque
from unittest.mock import MagicMock, patch

from conftest import (
    NoCheckThenRead,
    _make_em,
)
from hypothesis import given
from hypothesis import strategies as st


class TestPruneChangelog(unittest.TestCase):
    def setUp(self):
        self.em = _make_em()
        self.em._last_prune_time = 0.0

    def _entry(self, age_days=0):
        return {
            "timestamp": time.time() - age_days * 86400,
            "iso_timestamp": "2024-01-01",
            "added": [],
            "removed": [],
        }

    def test_runs_when_due(self):
        self.assertTrue(self.em._prune_changelog_if_due())

    def test_skipped_when_recent(self):
        self.em._prune_changelog_if_due()
        self.assertFalse(self.em._prune_changelog_if_due())

    def test_old_entries_removed(self):
        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        self.em.changelog_retention_days = 30
        # Use more recent entries than the floor so the floor does not
        # confound the result.  All entries beyond the floor+recent count
        # should be evicted.
        n_recent = _CHANGELOG_MIN_ENTRIES + 5  # safely above the floor
        n_old = 10
        recent = [self._entry(1) for _ in range(n_recent)]
        old = [self._entry(60) for _ in range(n_old)]
        self.em.change_history = deque(recent + old, maxlen=500)
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), n_recent)

    def test_floor_preserved(self):
        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        self.em.changelog_retention_days = 1
        self.em.change_history = deque(
            [self._entry(10) for _ in range(_CHANGELOG_MIN_ENTRIES + 5)], maxlen=500
        )
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), _CHANGELOG_MIN_ENTRIES)

    def test_invalid_entries_dropped(self):
        self.em.change_history = deque([self._entry(1), {"not": "valid"}, "not a dict"], maxlen=500)
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), 1)

    def test_partially_malformed_entries_dropped(self):
        """The validity check requires ALL FOUR of added/removed/timestamp/
        iso_timestamp to be present (AND, not OR) — an entry missing just
        one of them must still be dropped. The existing 'invalid entries'
        test above uses entries missing EVERY field, which can't
        distinguish and/or: both connectives agree when all operands are
        false. These entries have some-but-not-all fields to actually
        exercise that distinction."""
        # Has added/removed/timestamp but not iso_timestamp — distinguishes
        # a mutation of the final `and` to `or` in the validity check.
        missing_timestamps = {"added": [1], "removed": [], "timestamp": 1.0}
        missing_added_removed = {"timestamp": 1.0, "iso_timestamp": "x"}  # no added/removed
        self.em.change_history = deque(
            [self._entry(1), missing_timestamps, missing_added_removed], maxlen=500
        )
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), 1)

    def test_maxlen_preserved(self):
        ml = self.em.change_history.maxlen
        self.em.change_history = deque([self._entry()], maxlen=ml)
        self.em._prune_changelog_if_due()
        self.assertEqual(self.em.change_history.maxlen, ml)

    def test_all_recent_kept(self):
        self.em.changelog_retention_days = 90
        self.em.change_history = deque([self._entry(1) for _ in range(10)], maxlen=500)
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), 10)

    def test_empty_does_not_crash(self):
        self.em.change_history = deque(maxlen=500)
        self.em._prune_changelog_if_due()
        self.assertEqual(len(self.em.change_history), 0)


class TestPruneChangelogProperties(unittest.TestCase):
    """Hypothesis properties for _prune_changelog_if_due."""

    def _make_fresh_em(self):
        em = _make_em()
        em._last_prune_time = 0.0
        return em

    def _add_entries(self, em, n, age_days=0):
        """Add n valid entries to change_history with given age in days."""
        import time as _time

        ts = _time.time() - age_days * 86400
        for i in range(n):
            em.change_history.appendleft(
                {
                    "timestamp": ts,
                    "iso_timestamp": "2020-01-01 00:00:00",
                    "added": [],
                    "removed": [],
                    "id": f"e{i}",
                    "unread": True,
                    "source": "test",
                    "triggered_by": None,
                }
            )

    @given(st.integers(min_value=1, max_value=200))
    def test_always_keeps_at_least_50_entries(self, n_entries):
        """After pruning, at least min(50, original) entries always remain."""
        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = self._make_fresh_em()
        self._add_entries(em, n_entries, age_days=9999)
        em._prune_changelog_if_due()
        expected_min = min(_CHANGELOG_MIN_ENTRIES, n_entries)
        self.assertGreaterEqual(len(em.change_history), expected_min)

    @given(st.integers(min_value=51, max_value=200))
    def test_old_entries_beyond_50_are_pruned(self, n_entries):
        """Entries older than retention_days (beyond the 50-entry floor) are removed."""
        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = self._make_fresh_em()
        em.changelog_retention_days = 1
        self._add_entries(em, n_entries, age_days=999)
        result = em._prune_changelog_if_due()
        self.assertTrue(result, "Expected prune to run")
        self.assertEqual(len(em.change_history), _CHANGELOG_MIN_ENTRIES)

    @given(st.integers(min_value=1, max_value=100))
    def test_recent_entries_never_pruned(self, n_entries):
        """Entries within retention period must never be pruned."""
        em = self._make_fresh_em()
        em.changelog_retention_days = 90
        self._add_entries(em, n_entries, age_days=1)
        em._prune_changelog_if_due()
        self.assertEqual(len(em.change_history), n_entries)

    def test_returns_false_when_called_too_soon(self):
        """Second call within _CHANGELOG_PRUNE_S returns False."""
        em = self._make_fresh_em()
        em._prune_changelog_if_due()  # first call — runs
        result = em._prune_changelog_if_due()  # too soon
        self.assertFalse(result)

    def test_returns_true_when_due(self):
        em = self._make_fresh_em()
        result = em._prune_changelog_if_due()
        self.assertTrue(result)

    @given(st.integers(min_value=0, max_value=200))
    def test_never_raises(self, n_entries):
        em = self._make_fresh_em()
        self._add_entries(em, n_entries, age_days=100)
        em._prune_changelog_if_due()  # must not raise


class TestMarkChangelogReadProperties(unittest.TestCase):
    """Hypothesis properties for mark_changelog_read."""

    def _make_fresh_em(self):
        return _make_em()

    def _add_unread(self, em, n):
        import time as _time

        for i in range(n):
            em.change_history.appendleft(
                {
                    "timestamp": _time.time(),
                    "iso_timestamp": "2020-01-01 00:00:00",
                    "added": [],
                    "removed": [],
                    "id": f"e{i}",
                    "unread": True,
                    "source": "test",
                    "triggered_by": None,
                }
            )

    @given(st.integers(min_value=0, max_value=50))
    def test_all_entries_marked_unread_false(self, n):
        """After mark_changelog_read, all entries have unread=False."""
        em = self._make_fresh_em()
        self._add_unread(em, n)
        em.mark_changelog_read()
        for entry in em.change_history:
            self.assertFalse(entry["unread"])

    @given(st.integers(min_value=0, max_value=50))
    def test_seq_incremented(self, n):
        """_history_seq must increment by at least 1."""
        em = self._make_fresh_em()
        self._add_unread(em, n)
        seq_before = em._history_seq
        em.mark_changelog_read()
        self.assertGreater(em._history_seq, seq_before)

    @given(st.integers(min_value=0, max_value=50))
    def test_publishes_zero_unread_count(self, n):
        """CHANGELOG_UNREAD publish must have unread_count=0."""
        import json as _json

        from nibe_mqtt_publisher import BrowserTopic

        em = self._make_fresh_em()
        self._add_unread(em, n)
        em.mark_changelog_read()
        calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == BrowserTopic.CHANGELOG_UNREAD
        ]
        self.assertTrue(calls)
        payload = _json.loads(calls[-1].args[1])
        self.assertEqual(payload["unread_count"], 0)

    @given(st.integers(min_value=0, max_value=50))
    def test_never_raises(self, n):
        em = self._make_fresh_em()
        self._add_unread(em, n)
        em.mark_changelog_read()  # must not raise

    @given(st.integers(min_value=1, max_value=50))
    def test_last_published_seq_updated(self, n):
        """_last_published_seq must match _history_seq after mark_changelog_read."""
        em = self._make_fresh_em()
        self._add_unread(em, n)
        em.mark_changelog_read()
        self.assertEqual(em._last_published_seq, em._history_seq)


class TestUpdateChangelogHistoryProperties(unittest.TestCase):
    """Hypothesis properties for _update_changelog_history."""

    _event_strategy = st.fixed_dictionaries(
        {
            "added": st.lists(st.integers(min_value=1, max_value=9999), max_size=5),
            "removed": st.lists(st.integers(min_value=1, max_value=9999), max_size=5),
            "source": st.sampled_from(["firmware", "user", "bridge", "api"]),
        }
    )

    @given(_event_strategy)
    def test_new_entry_always_unread(self, event):
        """Every new changelog entry must have unread=True."""
        em = _make_em()
        em._update_changelog_history(event)
        self.assertTrue(em.change_history[0]["unread"])

    @given(_event_strategy)
    def test_new_entry_id_starts_with_change(self, event):
        """Entry id must always start with 'change_'."""
        em = _make_em()
        em._update_changelog_history(event)
        self.assertTrue(em.change_history[0]["id"].startswith("change_"))

    @given(_event_strategy)
    def test_new_entry_is_first_in_history(self, event):
        """New entry must always be prepended (appendleft)."""
        em = _make_em()
        em._update_changelog_history(event)
        first = em.change_history[0]
        self.assertEqual(first["source"], event["source"])

    def test_provided_timestamp_is_preserved_not_overridden(self):
        """A caller-provided 'timestamp' must be used as-is — .get('timestamp',
        time.time()) only falls back to the current time when the key is
        absent. Previously untested: the Hypothesis strategy here never
        included a 'timestamp' key, so a mutation ignoring the provided
        value and always using time.time() went uncaught."""
        em = _make_em()
        provided_ts = 1_600_000_000.0
        event = {"added": [1], "removed": [], "source": "firmware", "timestamp": provided_ts}
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["timestamp"], provided_ts)

    def test_provided_iso_timestamp_is_preserved_not_overridden(self):
        em = _make_em()
        event = {
            "added": [1],
            "removed": [],
            "source": "firmware",
            "iso_timestamp": "2020-01-01T00:00:00",
        }
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["iso_timestamp"], "2020-01-01T00:00:00")

    @given(_event_strategy)
    def test_seq_always_increments(self, event):
        em = _make_em()
        seq_before = em._history_seq
        em._update_changelog_history(event)
        self.assertGreater(em._history_seq, seq_before)

    @given(_event_strategy)
    def test_added_preserved_exactly(self, event):
        em = _make_em()
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["added"], event["added"])

    @given(_event_strategy)
    def test_removed_preserved_exactly(self, event):
        em = _make_em()
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["removed"], event["removed"])

    @given(_event_strategy)
    def test_source_preserved(self, event):
        em = _make_em()
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["source"], event["source"])

    @given(_event_strategy)
    def test_default_source_is_firmware(self, event):
        """When source is absent, defaults to 'firmware'."""
        em = _make_em()
        event_no_source = {k: v for k, v in event.items() if k != "source"}
        em._update_changelog_history(event_no_source)
        self.assertEqual(em.change_history[0]["source"], "firmware")

    @given(_event_strategy)
    def test_default_added_is_empty_list(self, event):
        """When added is absent, defaults to []."""
        em = _make_em()
        event_no_added = {k: v for k, v in event.items() if k != "added"}
        em._update_changelog_history(event_no_added)
        self.assertEqual(em.change_history[0]["added"], [])

    @given(_event_strategy)
    def test_history_length_increases(self, event):
        """History length must increase by 1 (unless at maxlen)."""
        em = _make_em()
        before = len(em.change_history)
        em._update_changelog_history(event)
        self.assertEqual(len(em.change_history), before + 1)

    @given(_event_strategy)
    def test_unread_count_in_payload_matches_history(self, event):
        """unread_count in CHANGELOG_HISTORY payload must match actual count."""
        import json as _json

        from nibe_entity_manager import _decompress_payload
        from nibe_mqtt_publisher import BrowserTopic

        em = _make_em()
        em._update_changelog_history(event)
        calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == BrowserTopic.CHANGELOG_HISTORY
        ]
        self.assertTrue(calls)
        raw = _decompress_payload(calls[-1].args[1])
        payload = _json.loads(raw)
        actual_unread = sum(1 for e in em.change_history if e.get("unread", False))
        self.assertEqual(payload["unread_count"], actual_unread)

    @given(_event_strategy)
    def test_never_raises(self, event):
        em = _make_em()
        em._update_changelog_history(event)  # must not raise


class TestUpdateChangelogHistoryDefaultsAndPayload(unittest.TestCase):
    """Targeted (non-Hypothesis) tests for default values and MQTT payload
    structure of _update_changelog_history, closing survivors the property
    tests above don't reach: default 'iso_timestamp'/'removed' when the key
    is absent from the event, the 'id' timestamp scaling, exact-by-one seq
    increments, unread-count default semantics, and dict-key/retain
    fidelity of both published payloads."""

    def test_default_iso_timestamp_used_when_absent(self):
        """When 'iso_timestamp' is absent from the event, the entry must get
        a real formatted timestamp (_fmt_ts()), not None. A mutant changing
        the default to None would go uncaught by the 'preserved when
        provided' test, since that test always supplies the key."""
        em = _make_em()
        event = {"added": [1], "removed": [], "source": "firmware"}
        em._update_changelog_history(event)
        iso_ts = em.change_history[0]["iso_timestamp"]
        self.assertIsInstance(iso_ts, str)
        self.assertTrue(len(iso_ts) > 0)

    def test_default_removed_is_empty_list_when_absent(self):
        """Mirror of test_default_added_is_empty_list for 'removed' — not
        covered by the Hypothesis suite above, which always includes
        'removed' via the fixed_dictionaries strategy."""
        em = _make_em()
        event = {"added": [1], "source": "firmware"}
        em._update_changelog_history(event)
        self.assertEqual(em.change_history[0]["removed"], [])

    def test_id_computed_from_time_times_1000(self):
        """'id' must be f"change_{int(time.time() * 1000)}" — verified
        against an independently-mocked, fixed time.time() value rather
        than read back from the entry itself. Catches both '/1000' and
        '*1001' scaling mutants."""
        from unittest.mock import patch as _patch

        em = _make_em()
        fixed_time = 1_700_000_123.456
        with _patch("nibe_entity_manager.time.time", return_value=fixed_time):
            em._update_changelog_history({"added": [], "removed": [], "source": "firmware"})
        expected_id = f"change_{int(fixed_time * 1000)}"
        self.assertEqual(em.change_history[0]["id"], expected_id)

    def test_seq_increments_by_exactly_one(self):
        """Distinguishes '+= 1' from '+= 2' — starting from a non-zero seq
        so the two can't coincidentally agree."""
        em = _make_em()
        em._history_seq = 100
        em._update_changelog_history({"added": [], "removed": [], "source": "firmware"})
        self.assertEqual(em._history_seq, 101)

    def test_history_payload_has_all_expected_keys_with_correct_values(self):
        """Every key of history_payload (history/total_entries/unread_count/
        last_updated/_seq) must survive under its real name with the right
        value — catches key-rename mutants that the narrower per-field
        Hypothesis checks above don't target."""
        from nibe_entity_manager import _decompress_payload

        em = _make_em()
        em._history_seq = 7
        em._update_changelog_history({"added": [1], "removed": [], "source": "firmware"})
        history_calls = [c for c in em.mqtt.publish.call_args_list if "history" in c[0][0]]
        payload = json.loads(_decompress_payload(history_calls[-1].args[1]))
        self.assertEqual(len(payload["history"]), len(em.change_history))
        self.assertEqual(payload["total_entries"], len(em.change_history))
        self.assertEqual(payload["unread_count"], 1)
        self.assertIn("last_updated", payload)
        self.assertEqual(payload["_seq"], 8)

    def test_changelog_history_publish_topic_and_retain(self):
        """The CHANGELOG_HISTORY publish call must use the real topic and
        retain=True (not False/None/omitted)."""
        from nibe_entity_manager import BrowserTopic

        em = _make_em()
        em._update_changelog_history({"added": [], "removed": [], "source": "firmware"})
        calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == BrowserTopic.CHANGELOG_HISTORY
        ]
        self.assertTrue(calls)
        call = calls[-1]
        retain = call.kwargs.get("retain", call.args[2] if len(call.args) > 2 else None)
        self.assertIs(retain, True)

    def test_changelog_unread_publish_topic_payload_and_retain(self):
        """The CHANGELOG_UNREAD publish call must use the real topic, a
        parseable payload with the correct unread_count and a present
        'last_change' key, and retain=True."""
        from nibe_entity_manager import BrowserTopic

        em = _make_em()
        em._update_changelog_history({"added": [], "removed": [], "source": "firmware"})
        calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == BrowserTopic.CHANGELOG_UNREAD
        ]
        self.assertTrue(calls)
        call = calls[-1]
        payload = json.loads(call.args[1])
        self.assertEqual(payload["unread_count"], 1)
        self.assertIn("last_change", payload)
        retain = call.kwargs.get("retain", call.args[2] if len(call.args) > 2 else None)
        self.assertIs(retain, True)


class TestChangelogConsistencyProperties(unittest.TestCase):
    """Hypothesis properties for changelog data integrity."""

    def _em_with_entries(self, n_entries, age_days=0):
        import time as _time

        em = _make_em()
        em._last_prune_time = _time.time()
        ts = _time.time() - age_days * 86400
        for i in range(n_entries):
            em.change_history.appendleft(
                {
                    "timestamp": ts,
                    "iso_timestamp": "2024-01-01",
                    "added": [],
                    "removed": [],
                    "id": f"change_{i}",
                    "unread": True,
                    "source": "test",
                    "triggered_by": None,
                }
            )
        return em

    @given(st.integers(min_value=0, max_value=50))
    def test_seq_never_decreases(self, n_entries):
        """_history_seq must never decrease after operations."""
        em = self._em_with_entries(n_entries)
        seq_before = em._history_seq
        em.mark_changelog_read()
        self.assertGreaterEqual(em._history_seq, seq_before)

    @given(st.integers(min_value=0, max_value=50))
    def test_last_published_seq_leq_history_seq(self, n_entries):
        """_last_published_seq must never exceed _history_seq."""
        em = self._em_with_entries(n_entries)
        em.mark_changelog_read()
        self.assertLessEqual(em._last_published_seq, em._history_seq)

    @given(st.integers(min_value=0, max_value=50))
    def test_unread_count_consistent_after_mark_read(self, n_entries):
        """After mark_changelog_read, unread count must be 0."""
        em = self._em_with_entries(n_entries)
        em.mark_changelog_read()
        actual_unread = sum(1 for e in em.change_history if e.get("unread"))
        self.assertEqual(actual_unread, 0)

    @given(st.integers(min_value=1, max_value=50))
    def test_update_always_increments_seq(self, n_events):
        """Each _update_changelog_history call must increment _history_seq."""
        import time as _time

        em = _make_em()
        em._last_prune_time = _time.time()
        seqs = [em._history_seq]
        for i in range(n_events):
            em._update_changelog_history({"added": [i], "removed": [], "source": "test"})
            seqs.append(em._history_seq)
        # Must be strictly increasing
        self.assertEqual(seqs, sorted(set(seqs)))


class TestChangelogConsistency(unittest.TestCase):
    """Tests for changelog data integrity across publish, prune, and restart."""

    def setUp(self):
        self.em = _make_em()
        self.em._last_prune_time = time.time()  # prevent auto-prune in tests

    def _entry(self, age_days=0, seq=None):
        return {
            "timestamp": time.time() - age_days * 86400,
            "iso_timestamp": "2024-01-01",
            "added": [{"id": 6983, "title": "T", "type": "number"}],
            "removed": [],
            "id": f"change_{seq or int(time.time() * 1000)}",
            "unread": True,
        }

    def test_last_published_seq_updated_after_publish(self):
        """_last_published_seq must be set after the publish call, not before.
        This ensures a crash before publish leaves the seq guard in a state
        where the incoming retained message is not filtered on restart."""
        publish_call_count = [0]
        seq_at_publish = [None]
        original_seq = self.em._last_published_seq

        def capture_publish(topic, payload, retain=False):
            publish_call_count[0] += 1
            # Capture whether _last_published_seq has been set yet
            if publish_call_count[0] == 1:
                seq_at_publish[0] = self.em._last_published_seq

        self.em.mqtt.publish.side_effect = capture_publish

        change_event = {
            "added": [{"id": 6983, "title": "T", "type": "number"}],
            "removed": [],
            "source": "firmware",
            "triggered_by": None,
        }
        self.em._update_changelog_history(change_event)

        # At the moment of the first publish call, _last_published_seq
        # should still be the original value (updated after, not before)
        self.assertEqual(
            seq_at_publish[0], original_seq, "_last_published_seq must not be set before publish"
        )
        # After the call returns it should be updated
        self.assertGreater(self.em._last_published_seq, original_seq)

    def test_a_non_integer_seq_still_loads_the_entries(self):
        """An odd _seq (a string, written by hand or by an old version) can't
        be compared; the history still loads instead of being cleared."""
        from nibe_entity_manager import EntityManager, _compress_payload

        self.em._last_published_seq = 5
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)
        msg = MagicMock()
        msg.payload = _compress_payload({"history": [self._entry()], "_seq": "7"}).encode("utf-8")
        self.em._on_history_message(None, None, msg)
        self.assertEqual(len(self.em.change_history), 1)

    def test_seq_guard_allows_load_when_seq_differs(self):
        """on_history_message must load the payload when incoming_seq differs
        from _last_published_seq — the normal restart case, where this
        process hasn't published yet and the retained copy carries the
        previous process's _seq."""
        from nibe_entity_manager import EntityManager, _compress_payload

        self.em._last_published_seq = 0
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)

        payload_data = {
            "history": [self._entry()],
            "_seq": 3,  # the previous process's
        }
        msg = MagicMock()
        msg.payload = _compress_payload(payload_data).encode("utf-8")
        self.em._on_history_message(None, None, msg)

        self.assertEqual(len(self.em.change_history), 1)

    def test_restart_keeps_a_firmware_update_s_versions_and_changed_points(self):
        """A firmware update entry read back from the retained history after
        a restart keeps its note (the versions) and its changed points.
        Loading used to rebuild each entry from a fixed list of fields that
        left both out, so the next restart wiped the versions from the
        changelog for good."""
        from nibe_entity_manager import EntityManager, _decompress_payload

        changed = [{"id": 3745, "title": "Language", "changes": "max 25 → 30"}]
        note = "Version (EB100): 4.13 → 4.14"
        self.em._update_changelog_history(
            {
                "added": [{"id": 2499, "title": "Low pressure (EB101-BP8)", "type": "sensor"}],
                "removed": [],
                "changed": changed,
                "source": "firmware_change",
                "note": note,
            }
        )
        published = [
            c.args[1] for c in self.em.mqtt.publish.call_args_list if c.args[0].endswith("history")
        ][-1]

        # The restart: a fresh process reads the retained copy back.
        self.em._last_published_seq = 0
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)
        msg = MagicMock()
        msg.payload = published.encode("utf-8")
        self.em._on_history_message(None, None, msg)

        entry = self.em.change_history[0]
        self.assertEqual(entry["source"], "firmware_change")
        self.assertEqual(entry.get("note"), note)
        self.assertEqual(entry.get("changed"), changed)
        # ... and the history it republishes still carries them.
        self.em._update_changelog_history({"added": [], "removed": [], "source": "firmware"})
        republished = [
            c.args[1] for c in self.em.mqtt.publish.call_args_list if c.args[0].endswith("history")
        ][-1]
        restored = json.loads(_decompress_payload(republished))["history"][-1]
        self.assertEqual(restored.get("note"), note)
        self.assertEqual(restored.get("changed"), changed)

    def test_restart_continues_the_restored_seq(self):
        """The card discards a history whose _seq isn't above the last one it
        saw. Restarting the sequence at 1 on every bridge restart left an
        open card ignoring every changelog update until it was reloaded."""
        from nibe_entity_manager import EntityManager, _compress_payload, _decompress_payload

        self.em._last_published_seq = 0
        self.em._history_seq = 0
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)
        msg = MagicMock()
        msg.payload = _compress_payload({"history": [self._entry()], "_seq": 5}).encode("utf-8")
        self.em._on_history_message(None, None, msg)

        self.em._update_changelog_history(
            {"added": [{"id": 1, "title": "T", "type": "sensor"}], "removed": []}
        )
        history_publishes = [
            c for c in self.em.mqtt.publish.call_args_list if c.args[0].endswith("history")
        ]
        published = json.loads(_decompress_payload(history_publishes[-1].args[1].encode()))
        self.assertEqual(published["_seq"], 6)

    def test_late_echo_of_an_earlier_publish_does_not_roll_history_back(self):
        """Two publishes in quick succession: the first one's echo arriving
        after the second used to reload the older history over the newer,
        and the next publish then lost the latest entry for good."""
        from nibe_entity_manager import EntityManager

        self.em._last_published_seq = 0
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)

        def event(pid):
            return {"added": [{"id": pid, "title": "T", "type": "sensor"}], "removed": []}

        self.em._update_changelog_history(event(10))
        first = [c for c in self.em.mqtt.publish.call_args_list if c.args[0].endswith("history")]
        echo = MagicMock()
        echo.payload = first[-1].args[1].encode("utf-8")
        self.em._update_changelog_history(event(11))
        self.em._on_history_message(None, None, echo)

        ids = [a["id"] for e in self.em.change_history for a in e["added"]]
        self.assertIn(11, ids)

    def test_seq_guard_skips_load_when_seq_matches(self):
        """on_history_message must skip loading when incoming_seq matches
        _last_published_seq — this prevents overwriting fresh in-memory
        history with the just-published retained copy."""
        from nibe_entity_manager import EntityManager, _compress_payload

        self.em._last_published_seq = 7
        self.em.change_history.clear()
        EntityManager._setup_history_loading(self.em)

        payload_data = {
            "history": [self._entry()],
            "_seq": 7,  # matches _last_published_seq
        }
        msg = MagicMock()
        msg.payload = _compress_payload(payload_data).encode("utf-8")
        self.em._on_history_message(None, None, msg)

        # History should remain empty — load was skipped
        self.assertEqual(len(self.em.change_history), 0)

    def test_changelog_entry_structure_is_valid_after_append(self):
        """Every entry appended by _update_changelog_history must have all
        required fields that _prune_changelog_if_due checks for."""
        change_event = {
            "added": [{"id": 6983, "title": "T", "type": "number"}],
            "removed": [],
            "source": "firmware",
            "triggered_by": None,
        }
        self.em._update_changelog_history(change_event)
        self.assertEqual(len(self.em.change_history), 1)
        entry = next(iter(self.em.change_history))
        for required_key in ("timestamp", "iso_timestamp", "added", "removed"):
            self.assertIn(required_key, entry, f"Entry missing required key: {required_key}")

    def test_unread_count_matches_unread_entries(self):
        """The unread_count published to MQTT must match the actual number
        of unread entries in change_history."""
        published_payloads = {}

        def capture(topic, payload, retain=False):
            published_payloads[topic] = payload

        self.em.mqtt.publish.side_effect = capture

        # Seed two unread entries
        self.em.change_history.appendleft({**self._entry(), "unread": True})
        self.em.change_history.appendleft({**self._entry(), "unread": True})

        change_event = {
            "added": [{"id": 6984, "title": "S", "type": "switch"}],
            "removed": [],
            "source": "firmware",
            "triggered_by": None,
        }
        self.em._update_changelog_history(change_event)

        from nibe_entity_manager import BrowserTopic

        unread_payload = published_payloads.get(str(BrowserTopic.CHANGELOG_UNREAD))
        if unread_payload:
            data = json.loads(unread_payload)
            actual_unread = sum(1 for e in self.em.change_history if e.get("unread", False))
            self.assertEqual(data["unread_count"], actual_unread)

    def test_deque_maxlen_prevents_unbounded_growth(self):
        """The deque hard cap must prevent the changelog from growing beyond
        _CHANGELOG_MAX_ENTRIES even without time-based pruning."""
        from nibe_entity_manager import _CHANGELOG_MAX_ENTRIES

        self.em._last_prune_time = time.time() + 86400  # suppress prune

        for i in range(_CHANGELOG_MAX_ENTRIES + 50):
            event = {
                "added": [{"id": i, "title": "T", "type": "sensor"}],
                "removed": [],
                "source": "firmware",
                "triggered_by": None,
            }
            self.em.change_history.appendleft(event)

        self.assertLessEqual(len(self.em.change_history), _CHANGELOG_MAX_ENTRIES)

    def test_prune_does_not_delete_below_minimum_floor(self):
        """Even with an aggressive retention setting, _CHANGELOG_MIN_ENTRIES
        must always be preserved."""
        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        self.em.changelog_retention_days = 1
        self.em._last_prune_time = 0.0

        # All entries are 10 days old — all expired
        for _ in range(_CHANGELOG_MIN_ENTRIES + 20):
            self.em.change_history.appendleft(self._entry(age_days=10))

        self.em._prune_changelog_if_due()
        self.assertGreaterEqual(len(self.em.change_history), _CHANGELOG_MIN_ENTRIES)


class TestMarkChangelogRead(unittest.TestCase):
    """mark_changelog_read flips all entries to unread=False and publishes
    the updated changelog with unread_count=0."""

    def _seed_history(self, em, count=3):
        from collections import deque

        em.change_history = deque(maxlen=500)
        for i in range(count):
            em.change_history.appendleft(
                {
                    "timestamp": float(i),
                    "iso_timestamp": f"2024-0{i + 1}-01T00:00:00Z",
                    "added": [i],
                    "removed": [],
                    "id": f"change_{i}",
                    "unread": True,
                    "source": "firmware",
                    "triggered_by": None,
                }
            )

    def test_all_entries_marked_read(self):
        em = _make_em()
        self._seed_history(em, 3)
        em.mark_changelog_read()
        for entry in em.change_history:
            self.assertFalse(entry["unread"])

    def test_unread_topic_published_with_zero_count(self):
        import json

        em = _make_em()
        self._seed_history(em, 2)
        em.mark_changelog_read()
        unread_calls = [c for c in em.mqtt.publish.call_args_list if "unread" in c[0][0]]
        self.assertTrue(len(unread_calls) > 0)
        payload = json.loads(unread_calls[0][0][1])
        self.assertEqual(payload["unread_count"], 0)

    def test_history_topic_published(self):
        em = _make_em()
        self._seed_history(em, 2)
        em.mark_changelog_read()
        history_calls = [c for c in em.mqtt.publish.call_args_list if "history" in c[0][0]]
        self.assertTrue(len(history_calls) > 0)

    def test_history_payload_decompresses_to_real_content(self):
        """The published history payload must actually contain the real
        history/total_entries/_seq fields the frontend card reads — not
        just 'something was published'. A mutation to
        _compress_payload(None) (publishing null instead of the real
        payload) or a renamed key would previously go uncaught."""
        import json

        from nibe_entity_manager import _decompress_payload

        em = _make_em()
        self._seed_history(em, 3)
        em.mark_changelog_read()
        history_calls = [c for c in em.mqtt.publish.call_args_list if "history" in c[0][0]]
        payload = json.loads(_decompress_payload(history_calls[0].args[1]))
        self.assertEqual(payload["total_entries"], 3)
        self.assertEqual(len(payload["history"]), 3)
        self.assertEqual(payload["_seq"], em._history_seq)

    def test_history_and_unread_topics_published_with_retain(self):
        """Both changelog topics must be retained — a caller/card that
        connects after this runs must still see the up-to-date state."""
        em = _make_em()
        self._seed_history(em, 2)
        em.mark_changelog_read()
        relevant_calls = [
            c for c in em.mqtt.publish.call_args_list if "history" in c[0][0] or "unread" in c[0][0]
        ]
        self.assertTrue(relevant_calls)
        for c in relevant_calls:
            retain = c.kwargs.get("retain", c.args[2] if len(c.args) > 2 else None)
            self.assertTrue(retain, f"Expected retain=True for {c.args[0]!r}")

    def test_unread_payload_contains_last_change_timestamp(self):
        import json

        em = _make_em()
        self._seed_history(em, 2)
        em.mark_changelog_read()
        unread_calls = [c for c in em.mqtt.publish.call_args_list if "unread" in c[0][0]]
        payload = json.loads(unread_calls[0].args[1])
        self.assertIn("last_change", payload)

    def test_seq_incremented(self):
        em = _make_em()
        self._seed_history(em, 1)
        before = em._history_seq
        em.mark_changelog_read()
        self.assertGreater(em._history_seq, before)

    def test_unread_flag_set_to_false_not_none(self):
        """entry['unread'] must become the literal False, not merely a falsy
        value. assertFalse(x) can't distinguish False from None — a mutant
        that sets entry['unread'] = None would still pass assertFalse checks
        elsewhere, so this uses assertIs against the literal False."""
        em = _make_em()
        self._seed_history(em, 3)
        em.mark_changelog_read()
        for entry in em.change_history:
            self.assertIs(entry["unread"], False)

    def test_history_seq_increments_by_exactly_one(self):
        """_history_seq += 1 must add exactly 1, not some other constant.
        Seeding a non-zero starting seq distinguishes '+= 1' from '= 1'
        (both would coincidentally pass if starting from 0)."""
        em = _make_em()
        self._seed_history(em, 1)
        em._history_seq = 41
        em.mark_changelog_read()
        self.assertEqual(em._history_seq, 42)

    def test_history_payload_contains_correct_unread_count_key(self):
        """The CHANGELOG_HISTORY payload (not just CHANGELOG_UNREAD) must
        carry an 'unread_count' key equal to 0 after marking read. A mutant
        that renames this key, or sets its value to something other than 0,
        is not exercised by the total_entries/history/_seq checks in
        test_history_payload_decompresses_to_real_content."""
        from nibe_entity_manager import _decompress_payload

        em = _make_em()
        self._seed_history(em, 3)
        em.mark_changelog_read()
        history_calls = [c for c in em.mqtt.publish.call_args_list if "history" in c[0][0]]
        payload = json.loads(_decompress_payload(history_calls[0].args[1]))
        self.assertIn("unread_count", payload)
        self.assertEqual(payload["unread_count"], 0)

    def test_history_payload_contains_last_updated_key(self):
        """A mutant that renames the 'last_updated' key in the
        CHANGELOG_HISTORY payload is not caught by any existing assertion —
        confirm the key survives under its real name."""
        from nibe_entity_manager import _decompress_payload

        em = _make_em()
        self._seed_history(em, 2)
        em.mark_changelog_read()
        history_calls = [c for c in em.mqtt.publish.call_args_list if "history" in c[0][0]]
        payload = json.loads(_decompress_payload(history_calls[0].args[1]))
        self.assertIn("last_updated", payload)

    def test_last_published_seq_updated_after_publish(self):
        """_last_published_seq must be set after the MQTT publish calls,
        not before — mirrors _update_changelog_history's own crash-safety
        test. Setting it before publish (a real bug, since fixed) meant a
        broker reconnect racing this publish (resubscribe_all() replays
        the same retained-topic callbacks on reconnect, not just on a full
        process restart) could redeliver the still-old retained message
        with a _seq that no longer matched the already-bumped
        _last_published_seq — the seq guard would then wrongly treat that
        stale message as fresh and let it clobber the just-cleared unread
        state with the old unread flags."""
        em = _make_em()
        self._seed_history(em, 3)

        publish_call_count = [0]
        seq_at_first_publish = [None]
        original_seq = em._last_published_seq

        def capture_publish(topic, payload, retain=False):
            publish_call_count[0] += 1
            if publish_call_count[0] == 1:
                seq_at_first_publish[0] = em._last_published_seq

        em.mqtt.publish.side_effect = capture_publish
        em.mark_changelog_read()

        self.assertEqual(
            seq_at_first_publish[0],
            original_seq,
            "_last_published_seq must not be set before the publish calls",
        )
        self.assertGreater(em._last_published_seq, original_seq)


class TestPruneChangelogIfDue(unittest.TestCase):
    """_prune_changelog_if_due removes entries older than retention_days,
    keeping at least 50 regardless of age. Runs at most once per hour."""

    def _entry(self, timestamp, unread=True):
        return {
            "timestamp": timestamp,
            "iso_timestamp": "2024-01-01T00:00:00Z",
            "added": [1],
            "removed": [],
            "id": "x",
            "unread": unread,
            "source": "firmware",
            "triggered_by": None,
        }

    def test_returns_false_when_not_due(self):
        em = _make_em()
        em._last_prune_time = time.time()  # just ran
        result = em._prune_changelog_if_due()
        self.assertFalse(result)

    def test_returns_true_when_due(self):
        em = _make_em()
        em._last_prune_time = 0  # never ran
        result = em._prune_changelog_if_due()
        self.assertTrue(result)

    def test_old_entries_removed(self):
        from collections import deque

        em = _make_em()
        em._last_prune_time = 0
        em.changelog_retention_days = 1  # 1 day retention
        now = time.time()
        em.change_history = deque(maxlen=500)
        # Add 55 recent and 10 old entries — total > 50 so old ones get pruned
        for _ in range(55):
            em.change_history.appendleft(self._entry(now - 100))  # recent
        for _ in range(10):
            em.change_history.appendleft(self._entry(now - 200000))  # old (>2 days)
        em._prune_changelog_if_due()
        remaining_ts = [e["timestamp"] for e in em.change_history]
        # All remaining entries should be recent (within 1 day)
        cutoff = now - 86400
        self.assertTrue(all(ts >= cutoff for ts in remaining_ts))

    def test_minimum_50_entries_kept_regardless_of_age(self):
        from collections import deque

        em = _make_em()
        em._last_prune_time = 0
        em.changelog_retention_days = 0  # expire everything
        em.change_history = deque(maxlen=500)
        # Add 60 very old entries
        for _i in range(60):
            em.change_history.appendleft(self._entry(1.0))  # epoch — very old
        em._prune_changelog_if_due()
        self.assertGreaterEqual(len(em.change_history), 50)

    def test_no_prune_when_all_entries_recent(self):
        from collections import deque

        em = _make_em()
        em._last_prune_time = 0
        em.changelog_retention_days = 90
        now = time.time()
        em.change_history = deque(maxlen=500)
        for _ in range(10):
            em.change_history.appendleft(self._entry(now - 100))
        em._prune_changelog_if_due()
        self.assertEqual(len(em.change_history), 10)

    def test_last_prune_time_updated(self):
        em = _make_em()
        em._last_prune_time = 0
        before = time.time()
        em._prune_changelog_if_due()
        self.assertGreaterEqual(em._last_prune_time, before)

    def test_due_check_boundary_is_strict_less_than(self):
        """'now - last_prune_time < _CHANGELOG_PRUNE_S' must use a strict
        '<' — at exactly the threshold, prune must run (return True), not
        be skipped. A mutant changing this to '<=' would incorrectly skip
        pruning at the exact boundary.

        The original version of this test set _last_prune_time from one
        time.time() call and let _prune_changelog_if_due() take its own
        'now' from a second, later time.time() call — the two are never
        bit-for-bit equal (real clock time always advances between the two
        calls), so 'now - last_prune_time' was always slightly ABOVE
        _CHANGELOG_PRUNE_S rather than exactly equal to it, meaning '<' and
        '<=' behaved identically and the mutant passed undetected. Mocking
        time.time() to return the exact same value for both makes the
        boundary land precisely on _CHANGELOG_PRUNE_S."""
        from unittest.mock import patch as _patch

        from nibe_entity_manager import _CHANGELOG_PRUNE_S

        em = _make_em()
        fixed_now = 1_700_000_000.0
        em._last_prune_time = fixed_now - _CHANGELOG_PRUNE_S
        with _patch("nibe_entity_manager.time.time", return_value=fixed_now):
            result = em._prune_changelog_if_due()
        self.assertTrue(result, "Prune must run at exactly the PRUNE_S boundary")

    def test_retention_cutoff_uses_86400_seconds_per_day(self):
        """cutoff_ts = now - retention_days * 86400. An entry timestamped
        just under one full day old (now - 86400.5s) must be pruned under
        a 1-day retention; a mutant multiplying by 86401 would instead
        treat it as still-recent, since now - 86401 < now - 86400.5."""
        from collections import deque

        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = _make_em()
        em._last_prune_time = 0.0
        em.changelog_retention_days = 1
        now = time.time()
        # Entries just past the 1-day boundary (old) plus enough recent
        # entries to exceed the floor, so pruning of the old ones is visible.
        recent = [self._entry(now - 10) for _ in range(_CHANGELOG_MIN_ENTRIES + 5)]
        old = [self._entry(now - 86400.5) for _ in range(5)]
        em.change_history = deque(recent + old, maxlen=500)
        em._prune_changelog_if_due()
        self.assertEqual(
            len(em.change_history),
            len(recent),
            "Entries just past the 86400s/day boundary must be pruned",
        )

    def test_recent_old_boundary_entry_counted_exactly_once(self):
        """An entry with timestamp exactly equal to cutoff_ts must land in
        'recent' (>= cutoff_ts) and NOT also in 'old' (< cutoff_ts) — the
        two filters must partition entries, not overlap. A mutant changing
        '>=' to '>' would drop the boundary entry from recent (losing it if
        the floor is small); one changing '<' to '<=' would put it in both
        lists, so it would appear twice in the final kept list.

        The original version computed cutoff_ts from its own time.time()
        call, then let _prune_changelog_if_due() recompute cutoff_ts from a
        second, later time.time() call — the two never matched exactly (real
        clock time advances between calls), so the "boundary" entry actually
        landed clearly inside 'old', never testing the boundary at all.
        Mocking time.time() makes both cutoff_ts computations use the exact
        same value."""
        from collections import deque
        from unittest.mock import patch as _patch

        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = _make_em()
        em._last_prune_time = 0.0
        em.changelog_retention_days = 1
        fixed_now = 1_700_000_000.0
        cutoff_ts = fixed_now - 1 * 86400
        boundary_entry = self._entry(0)
        boundary_entry["timestamp"] = cutoff_ts
        boundary_entry["id"] = "boundary"
        # Enough other very-old entries that the floor doesn't mask pruning,
        # and enough total that "kept" isn't trivially "everything".
        filler = [self._entry(fixed_now - 999 * 86400 - 100) for _ in range(_CHANGELOG_MIN_ENTRIES)]
        em.change_history = deque([boundary_entry] + filler, maxlen=500)
        with _patch("nibe_entity_manager.time.time", return_value=fixed_now):
            em._prune_changelog_if_due()
        boundary_count = sum(1 for e in em.change_history if e.get("id") == "boundary")
        self.assertEqual(
            boundary_count,
            1,
            "Boundary entry must be kept exactly once (via 'recent'), not dropped or duplicated",
        )

    def test_an_entry_exactly_at_the_cutoff_survives_without_the_floor(self):
        """With enough recent entries the floor keeps nothing old: an entry
        exactly at the cutoff must count as recent, or it is pruned."""
        from collections import deque
        from unittest.mock import patch as _patch

        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = _make_em()
        em._last_prune_time = 0.0
        em.changelog_retention_days = 1
        fixed_now = 1_700_000_000.0
        boundary = self._entry(0)
        boundary["timestamp"] = fixed_now - 86400
        boundary["id"] = "boundary"
        recent = [self._entry(fixed_now - 10) for _ in range(_CHANGELOG_MIN_ENTRIES)]
        em.change_history = deque([*recent, boundary], maxlen=500)
        with _patch("nibe_entity_manager.time.time", return_value=fixed_now):
            em._prune_changelog_if_due()
        self.assertIn("boundary", [e.get("id") for e in em.change_history])

    def test_no_reassignment_or_log_when_nothing_pruned(self):
        """When pruned == len(history) - len(kept) is 0, the deque must not
        be reassigned and the debug log must not fire. A mutant computing
        'pruned' via '+' instead of '-' (or relaxing 'pruned > 0' to '>= 0')
        would make this branch fire even when nothing was actually removed;
        since the reassigned content would be identical, only the log call
        distinguishes correct from mutant behaviour here."""
        from unittest.mock import patch as _patch

        em = _make_em()
        em._last_prune_time = 0.0
        em.changelog_retention_days = 90  # nothing expires
        for _ in range(5):
            em.change_history.appendleft(self._entry(0))
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._prune_changelog_if_due()
            mock_log.debug.assert_not_called()

    def test_maxlen_preserved_after_actual_pruning(self):
        """When pruning actually removes entries (pruned > 0), the
        replacement deque must keep the original maxlen. The existing
        'test_maxlen_preserved' test only has 1 entry, so pruned == 0 and
        the reassignment branch (where the maxlen mutation lives) never
        executes — this test forces real pruning to occur."""
        from collections import deque

        from nibe_entity_manager import _CHANGELOG_MIN_ENTRIES

        em = _make_em()
        em._last_prune_time = 0.0
        em.changelog_retention_days = 1
        now = time.time()
        ml = 500
        recent = [self._entry(now - 10) for _ in range(_CHANGELOG_MIN_ENTRIES + 5)]
        old = [self._entry(now - 999 * 86400) for _ in range(10)]
        em.change_history = deque(recent + old, maxlen=ml)
        em._prune_changelog_if_due()
        self.assertLess(
            len(em.change_history),
            len(recent) + len(old),
            "Sanity check: pruning must actually have removed entries",
        )
        self.assertEqual(em.change_history.maxlen, ml)


class TestSetupHistoryLoadingCallbacks(unittest.TestCase):
    """_setup_history_loading: empty payload, exception path."""

    def _make_message(self, payload):
        msg = MagicMock()
        msg.payload = payload
        return msg

    def test_empty_payload_returns_without_loading(self):
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em._on_history_message(None, None, self._make_message(b""))
        # change_history should be untouched
        self.assertEqual(len(em.change_history), 0)

    def test_bad_payload_resets_history(self):
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em._on_history_message(None, None, self._make_message(b"not valid json or gzip"))
        # Should reset to empty deque rather than crash
        self.assertEqual(len(em.change_history), 0)


class TestSetupHistoryLoadingUnreadCallback(unittest.TestCase):
    """on_unread_message: empty payload, valid payload, exception."""

    def _make_message(self, payload):
        msg = MagicMock()
        msg.payload = payload
        return msg

    def test_empty_payload_does_not_crash(self):
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em._on_unread_message(None, None, self._make_message(b""))

    def test_valid_unread_marks_entries(self):
        """Regression: appendleft(1) then appendleft(2) makes change_history
        = [2, 1] (2 is newest, at index 0). unread_count=1 must mark the
        NEWEST entry (id=2, index 0) unread — not the oldest (id=1, index -1),
        which is what the pre-fix list(...)[-n:] slice incorrectly selected."""
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"unread": False, "id": 1})
        em.change_history.appendleft({"unread": False, "id": 2})
        payload = json.dumps({"unread_count": 1}).encode()
        em._on_unread_message(None, None, self._make_message(payload))
        entries = list(em.change_history)
        self.assertTrue(entries[0]["unread"], "newest entry (id=2) must be marked unread")
        self.assertFalse(entries[-1]["unread"], "oldest entry (id=1) must stay read")

    def test_bad_unread_payload_does_not_crash(self):
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em._on_unread_message(None, None, self._make_message(b"NOT JSON"))


class TestHistoryLoadingEntryValidation(unittest.TestCase):
    """_on_history_message: skip non-dict and malformed entries."""

    def _make_message(self, payload):
        msg = MagicMock()
        msg.payload = payload
        return msg

    def _compress(self, data):
        from nibe_entity_manager import _compress_payload

        return _compress_payload(data).encode("utf-8")

    def _valid_entry(self):
        return {
            "timestamp": 1700000000.0,
            "iso_timestamp": "2024-01-01",
            "added": [{"id": 100, "title": "T", "type": "sensor"}],
            "removed": [],
            "id": "change_1",
            "unread": False,
            "source": "firmware",
        }

    def test_non_dict_entry_skipped_valid_entry_kept(self):
        """Non-dict history entries must be skipped; valid ones retained."""
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        payload_data = {
            "history": ["not a dict", 42, self._valid_entry()],
        }
        em._on_history_message(None, None, self._make_message(self._compress(payload_data)))
        self.assertEqual(len(em.change_history), 1)
        self.assertEqual(em.change_history[0]["id"], "change_1")

    def test_entry_with_non_list_added_skipped(self):
        """Entry where 'added' is not a list must be skipped."""
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        bad = dict(self._valid_entry())
        bad["added"] = "should_be_a_list"
        payload_data = {"history": [bad, self._valid_entry()]}
        em._on_history_message(None, None, self._make_message(self._compress(payload_data)))
        self.assertEqual(len(em.change_history), 1)

    def test_entry_with_non_list_removed_skipped(self):
        """Entry where 'removed' is not a list must be skipped."""
        em = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        bad = dict(self._valid_entry())
        bad["removed"] = {"wrong": "type"}
        payload_data = {"history": [bad, self._valid_entry()]}
        em._on_history_message(None, None, self._make_message(self._compress(payload_data)))
        self.assertEqual(len(em.change_history), 1)


class TestOnHistoryMessageMissingHistoryKey(unittest.TestCase):
    """on_history_message: 2620→exit — payload has no 'history' key
    (or it is not a list).

    The handler must silently return without touching change_history.
    """

    def _make_message(self, payload_str):
        """Wrap a string payload (the bridge uses 'gzip1:<base64>' format)."""
        msg = MagicMock()
        msg.payload = payload_str.encode() if isinstance(payload_str, str) else payload_str
        return msg

    def _pack(self, data):
        """Produce a valid bridge-format payload using _compress_payload."""
        from nibe_entity_manager import _compress_payload

        return _compress_payload(data)

    def test_missing_history_key_does_not_touch_change_history(self):
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"id": 1, "unread": False})
        # Payload with 'incoming_seq' but no 'history' key
        em._on_history_message(None, None, self._make_message(self._pack({"incoming_seq": 99})))
        # change_history must be untouched — 'history' key absent
        self.assertEqual(len(em.change_history), 1)
        self.assertEqual(next(iter(em.change_history))["id"], 1)

    def test_history_not_a_list_does_not_touch_change_history(self):
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"id": 2, "unread": False})
        # 'history' present but wrong type (string instead of list)
        em._on_history_message(
            None, None, self._make_message(self._pack({"incoming_seq": 5, "history": "not a list"}))
        )
        self.assertEqual(len(em.change_history), 1)


class TestOnUnreadMessageZeroCount(unittest.TestCase):
    """on_unread_message: 2661→exit — unread_count=0 with non-empty history.

    When the count is 0, the 'if unread_count > 0 and change_history' guard
    is False so no entries are marked as unread.  All entries must remain
    with unread=False.
    """

    def _make_message(self, payload_bytes):
        msg = MagicMock()
        msg.payload = payload_bytes
        return msg

    def test_zero_unread_count_leaves_entries_unread_false(self):
        import json as _json

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"unread": False, "id": 1})
        em.change_history.appendleft({"unread": False, "id": 2})
        payload = _json.dumps({"unread_count": 0}).encode()
        em._on_unread_message(None, None, self._make_message(payload))
        for entry in em.change_history:
            self.assertFalse(entry["unread"], "unread_count=0 must not mark any entry as unread")

    def test_negative_unread_count_leaves_entries_unread_false(self):
        """A negative unread_count (malformed/adversarial retained payload)
        must not mark any entry as unread either. The guard is written as
        `if unread_count > 0 and change_history:` — if it were `or`
        instead of `and`, a negative count would still enter the branch
        (since change_history is truthy), and safe_count = min(negative, len)
        stays negative, so list(...)[:safe_count] silently excludes only the
        last |n| entries via Python's negative-slice semantics — marking
        nearly the WHOLE history unread instead of none."""
        import json as _json

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        for i in range(5):
            em.change_history.appendleft({"unread": False, "id": i})
        payload = _json.dumps({"unread_count": -3}).encode()
        em._on_unread_message(None, None, self._make_message(payload))
        for entry in em.change_history:
            self.assertFalse(
                entry["unread"], "negative unread_count must not mark any entry as unread"
            )


class TestUnreadCountOverfillGuard(unittest.TestCase):
    """on_unread_message: unread_count larger than len(change_history)
    must not over-mark entries.

    E5 regression: before the fix, list[-n:] with n > len returned the full
    list, marking every entry as unread regardless of the claimed count.
    The broker's retained count can exceed the in-memory history length after
    a prune; the fix caps safe_count = min(unread_count, len(change_history)).
    """

    def _make_message(self, payload_bytes):
        msg = MagicMock()
        msg.payload = payload_bytes
        return msg

    def test_oversized_unread_count_marks_at_most_all_entries(self):
        """unread_count=10 with only 2 history entries marks both, not a crash."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"unread": False, "id": 1})
        em.change_history.appendleft({"unread": False, "id": 2})
        self.assertEqual(len(em.change_history), 2)

        payload = json.dumps({"unread_count": 10}).encode()
        em._on_unread_message(None, None, self._make_message(payload))

        unread = [e for e in em.change_history if e.get("unread")]
        self.assertEqual(
            len(unread), 2, "unread_count > len(history) should mark all entries, not crash"
        )

    def test_unread_count_less_than_history_marks_newest_only(self):
        """unread_count=2 with 5 history entries marks only the 2 newest.

        Regression: entries are appendleft()-ed everywhere in this module
        (_update_changelog_history), so index 0 is the NEWEST entry and the
        deque's tail is the OLDEST. The fix must select the newest N via
        list(...)[:n] (the head) — the previous list(...)[-n:] (the tail)
        marked the OLDEST entries unread instead, which this test's
        predecessor (asserting only a count, not which entries) never
        caught."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        for i in range(5):
            em.change_history.appendleft({"unread": False, "id": i})
        # appendleft(0..4) in order -> change_history is [4,3,2,1,0] (newest first)

        payload = json.dumps({"unread_count": 2}).encode()
        em._on_unread_message(None, None, self._make_message(payload))

        unread_ids = {e["id"] for e in em.change_history if e.get("unread")}
        self.assertEqual(
            unread_ids,
            {4, 3},
            "unread_count=2 must mark the 2 NEWEST entries (ids 4, 3), not the 2 oldest (ids 0, 1)",
        )

    def test_unread_count_zero_marks_nothing(self):
        """unread_count=0 must leave all entries as unread=False."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        for i in range(3):
            em.change_history.appendleft({"unread": False, "id": i})

        payload = json.dumps({"unread_count": 0}).encode()
        em._on_unread_message(None, None, self._make_message(payload))

        for entry in em.change_history:
            self.assertFalse(entry["unread"], "unread_count=0 must not mark any entry as unread")


class TestSetupHistoryLoadingCleanedEntryFields(unittest.TestCase):
    """on_history_message builds a 'cleaned' dict per incoming history entry
    with 8 fields, each pulled via entry.get(key, default). These tests
    close survivors in that field-by-field construction using two
    independent scenarios per field:
      - Scenario A: every source key present with a distinct sentinel value
        -> catches any mutation to the *lookup key* or the *output dict
          key* (both cause the sentinel to be lost).
      - Scenario B: source entry deliberately empty -> catches any mutation
        to the *default value* (only observable when the key is absent).
    Neither scenario alone would catch both mutation families; together
    they do, without any tautological readback from the mock under test.
    """

    def _make_message(self, payload_str):
        msg = MagicMock()
        msg.payload = payload_str.encode() if isinstance(payload_str, str) else payload_str
        return msg

    def _pack(self, data):
        from nibe_entity_manager import _compress_payload

        return _compress_payload(data)

    def _load_and_get_first(self, em, history_entry):
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(em)
        em._on_history_message(
            None, None, self._make_message(self._pack({"history": [history_entry]}))
        )
        self.assertEqual(
            len(em.change_history),
            1,
            "Entry must have been accepted (added/removed must resolve to lists)",
        )
        return em.change_history[0]

    def test_all_fields_preserved_when_present(self):
        """Scenario A: every field present with a distinct sentinel value.
        Any lookup-key or output-key mutation replaces the sentinel with
        something else (often the default, sometimes None/KeyError)."""
        em = _make_em()
        source_entry = {
            "timestamp": 12345.5,
            "iso_timestamp": "ISO_SENTINEL",
            "added": [111],
            "removed": [222],
            "id": "ID_SENTINEL",
            "unread": True,
            "source": "SRC_SENTINEL",
            "triggered_by": "TRIG_SENTINEL",
        }
        cleaned = self._load_and_get_first(em, source_entry)
        self.assertEqual(cleaned["timestamp"], 12345.5)
        self.assertEqual(cleaned["iso_timestamp"], "ISO_SENTINEL")
        self.assertEqual(cleaned["added"], [111])
        self.assertEqual(cleaned["removed"], [222])
        self.assertEqual(cleaned["id"], "ID_SENTINEL")
        self.assertIs(cleaned["unread"], True)
        self.assertEqual(cleaned["source"], "SRC_SENTINEL")
        self.assertEqual(cleaned["triggered_by"], "TRIG_SENTINEL")

    def test_defaults_applied_when_fields_absent(self):
        """Scenario B: source entry has none of the optional fields. Each
        cleaned field must fall back to its real default, not None and not
        some other placeholder. 'added'/'removed' default to [] (a list),
        which is required for the entry to even be kept — so this also
        implicitly confirms those defaults are correct."""
        em = _make_em()
        cleaned = self._load_and_get_first(em, {})
        self.assertIsInstance(cleaned["timestamp"], float)
        self.assertGreater(cleaned["timestamp"], 0)
        self.assertIsInstance(cleaned["iso_timestamp"], str)
        self.assertGreater(len(cleaned["iso_timestamp"]), 0)
        self.assertEqual(cleaned["added"], [])
        self.assertEqual(cleaned["removed"], [])
        self.assertTrue(cleaned["id"].startswith("change_"))
        self.assertIs(cleaned["unread"], False)
        self.assertEqual(cleaned["source"], "firmware")
        self.assertIsNone(cleaned["triggered_by"])

    def test_default_id_computed_from_time_times_1000(self):
        """When 'id' is absent, it must be f"change_{int(time.time()*1000)}"
        — checked against an independently fixed, mocked time value (not
        read back from the entry), to catch '*1001'/'/1000' scaling
        mutants that a mere 'startswith(change_)' check would miss."""
        from unittest.mock import patch as _patch

        em = _make_em()
        fixed_time = 1_650_000_777.25
        with _patch("nibe_entity_manager.time.time", return_value=fixed_time):
            cleaned = self._load_and_get_first(em, {"added": [], "removed": []})
        expected_id = f"change_{int(fixed_time * 1000)}"
        self.assertEqual(cleaned["id"], expected_id)


class TestSetupHistoryLoadingSeqGuard(unittest.TestCase):
    """The incoming_seq guard: 'if incoming_seq != -1 and incoming_seq ==
    self._last_published_seq: return'. -1 is the sentinel meaning 'unknown
    seq, always load'. These tests exercise the default (-1) applied when
    '_seq' is absent, and the '-1' literal in the comparison itself."""

    def _make_message(self, payload_str):
        msg = MagicMock()
        msg.payload = payload_str.encode() if isinstance(payload_str, str) else payload_str
        return msg

    def _pack(self, data):
        from nibe_entity_manager import _compress_payload

        return _compress_payload(data)

    def test_missing_seq_key_always_loads_regardless_of_last_published_seq(self):
        """When '_seq' is absent from the payload, incoming_seq must default
        to -1, and per the guard's own special-casing of -1, loading must
        proceed no matter what _last_published_seq happens to be — even if
        it coincidentally equals a wrong default a mutant might introduce
        (None, 1, or -2)."""
        from nibe_entity_manager import EntityManager

        for wrong_default_lookalike in (None, 1, -2):
            with self.subTest(last_published_seq=wrong_default_lookalike):
                em = _make_em()
                em._last_published_seq = wrong_default_lookalike
                EntityManager._setup_history_loading(em)
                em._on_history_message(
                    None,
                    None,
                    self._make_message(self._pack({"history": [{"added": [], "removed": []}]})),
                )
                self.assertEqual(
                    len(em.change_history),
                    1,
                    "Missing '_seq' must always result in loading (default -1 short-circuits the guard)",
                )

    def test_seq_minus_one_always_loads_even_if_last_published_seq_is_minus_one(self):
        """The '-1' sentinel is special: even if incoming_seq == -1 happens
        to equal _last_published_seq == -1, the first clause of the AND
        ('incoming_seq != -1') is False, so the guard must NOT skip loading.
        A mutant changing '!= -1' to '!= 1' or '!= -2' would incorrectly
        skip this exact case, since -1 != 1 and -1 != -2 are both True."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        em._last_published_seq = -1
        EntityManager._setup_history_loading(em)
        em._on_history_message(
            None,
            None,
            self._make_message(self._pack({"_seq": -1, "history": [{"added": [], "removed": []}]})),
        )
        self.assertEqual(
            len(em.change_history),
            1,
            "incoming_seq == -1 must always load, regardless of _last_published_seq",
        )


class TestSetupHistoryLoadingCleanHistoryMaxlen(unittest.TestCase):
    def test_maxlen_preserved_on_successful_load(self):
        """clean_history = deque(maxlen=self.change_history.maxlen) — a
        mutant setting maxlen=None would silently make the changelog
        unbounded after every restart."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        original_maxlen = em.change_history.maxlen
        self.assertIsNotNone(original_maxlen)
        EntityManager._setup_history_loading(em)
        msg = MagicMock()
        from nibe_entity_manager import _compress_payload

        msg.payload = _compress_payload({"history": [{"added": [], "removed": []}]}).encode("utf-8")
        em._on_history_message(None, None, msg)
        self.assertEqual(em.change_history.maxlen, original_maxlen)


class TestSetupHistoryLoadingUnreadCountLogging(unittest.TestCase):
    """After a successful load, the handler computes
    unread = sum(1 for e in self.change_history if e.get('unread', False))
    and logs it via log_history.info(...). Since 'unread' is always present
    on freshly-cleaned entries (set via .get(..., False/True) during
    cleaning), a wrong *default* here is unobservable — but a wrong *key*
    (looking up 'XXunreadXX'/'UNREAD'/None instead of 'unread') or a wrong
    per-item weight (sum(2 for ...) instead of sum(1 for ...)) changes the
    logged count, and the boundary '> 0' vs '>= 0' / '> 1' changes whether
    the second log line fires at all.
    """

    def _make_message(self, payload_str):
        msg = MagicMock()
        msg.payload = payload_str.encode() if isinstance(payload_str, str) else payload_str
        return msg

    def _pack(self, data):
        from nibe_entity_manager import _compress_payload

        return _compress_payload(data)

    def test_loaded_count_log_uses_real_format_and_length(self):
        """The 'Loaded %d historical changes from MQTT' log call must carry
        the exact literal format string and the real entry count — not a
        different arg shape (single positional int, missing second arg) or
        altered text."""
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        entries = [{"added": [i], "removed": []} for i in range(3)]
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_history_message(None, None, self._make_message(self._pack({"history": entries})))
            loaded_calls = [
                c
                for c in mock_log.info.call_args_list
                if c.args and isinstance(c.args[0], str) and c.args[0].startswith("Loaded")
            ]
        self.assertEqual(len(loaded_calls), 1)
        self.assertEqual(loaded_calls[0].args, ("Loaded %d historical changes from MQTT", 3))

    def test_unread_count_in_log_matches_actual_unread_entries(self):
        """One unread + one read entry loaded -> the '%d unread changes'
        log call must report exactly 1. A mutant looking up the wrong key
        ('XXunreadXX'/'UNREAD'/None) would always see 0 unread (since real
        entries only ever carry the real 'unread' key), suppressing this
        log line entirely; a mutant using sum(2 for ...) would report 2."""
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        entries = [
            {"added": [1], "removed": [], "unread": True},
            {"added": [2], "removed": [], "unread": False},
        ]
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_history_message(None, None, self._make_message(self._pack({"history": entries})))
            unread_calls = [
                c
                for c in mock_log.info.call_args_list
                if c.args and isinstance(c.args[0], str) and "unread changes" in c.args[0]
            ]
        self.assertEqual(
            len(unread_calls),
            1,
            "Exactly one unread entry must trigger exactly one '%d unread changes' log call",
        )
        self.assertEqual(unread_calls[0].args, ("%d unread changes", 1))

    def test_no_unread_log_line_when_zero_unread(self):
        """With zero unread entries, the '%d unread changes' log line must
        not fire at all — a mutant relaxing 'unread > 0' to 'unread >= 0'
        would log it unconditionally."""
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        entries = [{"added": [1], "removed": [], "unread": False}]
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_history_message(None, None, self._make_message(self._pack({"history": entries})))
            unread_calls = [
                c
                for c in mock_log.info.call_args_list
                if c.args and isinstance(c.args[0], str) and "unread changes" in c.args[0]
            ]
        self.assertEqual(len(unread_calls), 0)


class TestSetupHistoryLoadingExceptionPaths(unittest.TestCase):
    """Both on_history_message and on_unread_message wrap their body in a
    try/except Exception that logs a warning. These tests confirm the
    warning is logged with the real literal message and the real exception
    object (not None / a truncated arg list / altered text), and that the
    history-message exception handler resets change_history using the
    original maxlen (not None)."""

    def _make_message(self, payload_bytes):
        msg = MagicMock()
        msg.payload = payload_bytes
        return msg

    def test_history_message_exception_logs_real_warning_with_exception_object(self):
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_history_message(None, None, self._make_message(b"not valid json or gzip"))
            self.assertEqual(mock_log.warning.call_count, 1)
            call = mock_log.warning.call_args
        self.assertEqual(
            call.args[0],
            "Could not load changelog history from MQTT retained message "
            "(the message may be from an older bridge version): %s",
        )
        self.assertIsInstance(call.args[1], Exception)

    def test_history_message_exception_resets_maxlen_not_none(self):
        """The exception-path reset 'self.change_history = deque(maxlen=
        self.change_history.maxlen)' must preserve the real maxlen."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        original_maxlen = em.change_history.maxlen
        self.assertIsNotNone(original_maxlen)
        EntityManager._setup_history_loading(em)
        em._on_history_message(None, None, self._make_message(b"garbage"))
        self.assertEqual(em.change_history.maxlen, original_maxlen)

    def test_unread_message_exception_logs_real_warning_with_exception_object(self):
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_unread_message(None, None, self._make_message(b"not json"))
            self.assertEqual(mock_log.warning.call_count, 1)
            call = mock_log.warning.call_args
        self.assertEqual(call.args[0], "Could not restore changelog unread state from MQTT: %s")
        self.assertIsInstance(call.args[1], Exception)


class TestSetupHistoryLoadingUnreadDefaultAndResetKey(unittest.TestCase):
    """on_unread_message: the default for 'unread_count' when the key is
    absent, and the reset loop that sets entry['unread'] = False for every
    entry before re-marking a tail as unread."""

    def _make_message(self, payload_bytes):
        msg = MagicMock()
        msg.payload = payload_bytes
        return msg

    def test_missing_unread_count_key_defaults_to_zero_no_warning(self):
        """'unread_count' absent from payload must default to 0 (no entries
        marked, no exception/warning) — not None (which would raise
        TypeError on the '> 0' comparison, caught by the outer except and
        logged as a warning) and not some non-zero value (which would mark
        entries that shouldn't be marked)."""
        from unittest.mock import patch as _patch

        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        for i in range(3):
            em.change_history.appendleft({"unread": False, "id": i})
        with _patch("nibe_entity_manager.log_history") as mock_log:
            em._on_unread_message(None, None, self._make_message(json.dumps({}).encode()))
            mock_log.warning.assert_not_called()
        for entry in em.change_history:
            self.assertIs(entry["unread"], False)

    def test_reset_loop_sets_real_false_via_real_key(self):
        """Every entry must have its ACTUAL 'unread' key (not a renamed
        'XXunreadXX'/'UNREAD') set to the literal False during the reset
        pass. Seeding entries as unread=True first, then sending
        unread_count=0, makes a renamed-key mutant observable: the real
        'unread' key would be left untouched at True instead of being
        reset."""
        from nibe_entity_manager import EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)
        em.change_history.appendleft({"unread": True, "id": 1})
        em.change_history.appendleft({"unread": True, "id": 2})
        em._on_unread_message(
            None, None, self._make_message(json.dumps({"unread_count": 0}).encode())
        )
        for entry in em.change_history:
            self.assertIs(entry["unread"], False)


class TestSetupHistoryLoadingMqttWiring(unittest.TestCase):
    """_setup_history_loading must subscribe to both changelog topics and
    register the matching callback for each — using the real topics and the
    real (stored) callback functions, not None or the wrong pairing."""

    def test_subscribe_and_callback_wiring_uses_real_topics_and_callbacks(self):
        from nibe_entity_manager import BrowserTopic, EntityManager

        em = _make_em()
        EntityManager._setup_history_loading(em)

        subscribed_topics = [c.args[0] for c in em.mqtt.subscribe.call_args_list]
        self.assertIn(BrowserTopic.CHANGELOG_HISTORY, subscribed_topics)
        self.assertIn(BrowserTopic.CHANGELOG_UNREAD, subscribed_topics)

        callback_pairs = {c.args[0]: c.args[1] for c in em.mqtt.message_callback_add.call_args_list}
        self.assertEqual(callback_pairs.get(BrowserTopic.CHANGELOG_HISTORY), em._on_history_message)
        self.assertEqual(callback_pairs.get(BrowserTopic.CHANGELOG_UNREAD), em._on_unread_message)


class TestChangelogHistorySurvivesSimulatedRestart(unittest.TestCase):
    """_update_changelog_history() (writer) and _setup_history_loading()'s
    on_history_message (reader) are each thoroughly tested above — but
    always against hand-built payloads matching what the writer *would*
    produce, never a payload the real writer actually produced. This
    chains the two real functions together on a fresh EntityManager
    instance (a genuine restart simulation, not two calls on the same
    instance), with nothing hand-substituted in between."""

    def test_real_history_entry_survives_a_fresh_instance_restart(self):
        writer = _make_em()
        change_event = {
            "added": [{"id": 12345, "title": "New Point", "type": "sensor"}],
            "removed": [],
            "source": "firmware",
            "triggered_by": None,
        }
        writer._update_changelog_history(change_event)
        # Find the CHANGELOG_HISTORY publish call by its actual decompressed
        # content rather than matching on the topic name (BrowserTopic is an
        # enum, not a plain string, so string-matching it here would be
        # brittle) — the same technique both new tests in this class use.
        retained_payload = None
        for c in writer.mqtt.publish.call_args_list:
            try:
                from nibe_entity_manager import _decompress_payload

                decoded = json.loads(_decompress_payload(c.args[1]))
                if "history" in decoded:
                    retained_payload = c.args[1]
                    break
            except Exception:  # noqa: BLE001, S112 — scanning every publish()
                # call's payload, most of which aren't history payloads at
                # all (wrong topic, plain string, uncompressed JSON without
                # a 'history' key); any decode failure here just means "not
                # the one we want," not a real error to surface.
                continue
        self.assertIsNotNone(retained_payload, "writer never published a decodable history payload")

        reader = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(reader)
        msg = MagicMock()
        msg.payload = retained_payload
        reader._on_history_message(None, None, msg)

        self.assertEqual(len(reader.change_history), 1)
        restored_entry = reader.change_history[0]
        self.assertEqual(
            restored_entry["added"], [{"id": 12345, "title": "New Point", "type": "sensor"}]
        )
        self.assertEqual(restored_entry["source"], "firmware")
        self.assertTrue(restored_entry["unread"])

    def test_mark_read_by_writer_is_reflected_after_fresh_instance_restart(self):
        """The unread=False state set by a real mark_changelog_read() call
        must survive into a fresh instance's real on_history_message —
        not just the raw entries, but their unread flags too."""
        writer = _make_em()
        writer._update_changelog_history(
            {
                "added": [{"id": 1, "title": "P1", "type": "sensor"}],
                "removed": [],
                "source": "firmware",
                "triggered_by": None,
            }
        )
        writer.mqtt.publish.reset_mock()
        writer.mark_changelog_read()

        from nibe_entity_manager import _decompress_payload

        retained_payload = None
        for c in writer.mqtt.publish.call_args_list:
            try:
                decoded = json.loads(_decompress_payload(c.args[1]))
                if "history" in decoded:
                    retained_payload = c.args[1]
                    break
            except Exception:  # noqa: BLE001, S112 — same reasoning as the
                # identical scan in test_real_history_entry_survives_a_fresh_
                # instance_restart above.
                continue
        self.assertIsNotNone(retained_payload)

        reader = _make_em()
        from nibe_entity_manager import EntityManager

        EntityManager._setup_history_loading(reader)
        msg = MagicMock()
        msg.payload = retained_payload
        reader._on_history_message(None, None, msg)

        self.assertEqual(len(reader.change_history), 1)
        self.assertFalse(reader.change_history[0]["unread"])


class TestPruneKeepsFirmwareUpdates(unittest.TestCase):
    """Firmware update entries survive the age-based prune: they are rare,
    and the ordinary entries that would push them past the 50 kept would
    otherwise erase the record of when points appeared or changed."""

    def test_old_firmware_update_survives_newer_entries(self):
        em = _make_em()
        em._last_prune_time = 0.0
        now = time.time()

        def entry(age_days, source="firmware"):
            return {
                "timestamp": now - age_days * 86400,
                "iso_timestamp": "x",
                "added": [],
                "removed": [],
                "source": source,
            }

        recent = [entry(1) for _ in range(60)]
        old_update = entry(200, "firmware_change")
        old_other = entry(201)
        em.change_history = deque(recent + [old_update, old_other], maxlen=500)
        em._prune_changelog_if_due()
        self.assertIn(old_update, em.change_history)
        self.assertNotIn(old_other, em.change_history)
        self.assertEqual(list(em.change_history)[-1], old_update)


class TestFirmwareUpdateEntry(unittest.TestCase):
    """_check_firmware_update: one changelog entry per firmware update,
    taken only once the point set has been unchanged for _ABSENT_GRACE_S —
    a restarting controller serves a partial list for about a minute, the
    same list across several polls."""

    STATIC = frozenset({2509, 4, 10, 11})

    def setUp(self):
        from unittest.mock import patch

        import nibe_entity_manager as nem

        self.nem = nem
        self.em = _make_em()
        self.em._update_changelog_history = MagicMock()
        self.now = 1_000_000.0
        patcher = patch("nibe_entity_manager.time.time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.set_points(self.STATIC, version=1037)  # 4.13

    def set_points(self, ids, version, metadata=None):
        metadata = metadata or {}
        self.em.bulk_data = {
            pid: {"is_ok": True, "raw_value": 0, "metadata": metadata.get(pid, {})} for pid in ids
        }
        if 2509 in ids:
            self.em.bulk_data[2509]["raw_value"] = version
        self.em.all_points_by_id = {
            pid: {"display_title": f"Point title {pid}", "entity_type": "sensor"} for pid in ids
        }
        self.em.all_points_by_id.get(2509, {})["display_title"] = "Version (EB100)"

    def poll(self, ids, seconds_later):
        self.now += seconds_later
        self.em._check_firmware_update(set(ids))

    def settle(self, ids):
        """Two polls with the same point set, the grace period apart."""
        self.poll(ids, 15)
        self.poll(ids, self.nem._ABSENT_GRACE_S)

    def record(self):
        with open(self.nem._FIRMWARE_RECORD_FILE, encoding="utf-8") as f:
            return json.loads(f.read())

    def test_version_registers_are_read_once(self):
        """Another thread can remove a point between a check and a read."""
        self.em.bulk_data = NoCheckThenRead(self.em.bulk_data)
        with patch.object(self.em, "_describe_point", return_value=["t", "sensor", "f"]):
            self.settle(self.STATIC)
        self.assertEqual(self.record()["versions"], {"2509": 1037})

    def test_first_stable_list_is_recorded_without_an_entry(self):
        self.settle(self.STATIC)
        self.assertEqual(self.record()["versions"], {"2509": 1037})
        self.assertEqual(set(self.record()["points"]), {"2509", "4", "10", "11"})
        self.em._update_changelog_history.assert_not_called()

    def test_nothing_happens_before_the_list_is_stable(self):
        self.poll(self.STATIC, 15)
        self.poll(self.STATIC, self.nem._ABSENT_GRACE_S - 1)
        with self.assertRaises(OSError):
            self.record()

    def test_update_reports_versions_and_point_changes(self):
        self.settle(self.STATIC)
        new = (self.STATIC - {11}) | {12}
        self.set_points(new, version=1038)  # 4.14
        self.settle(new)
        self.em._update_changelog_history.assert_called_once()
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(entry["source"], "firmware_change")
        self.assertEqual(entry["note"], "Version (EB100): 4.13 → 4.14")
        self.assertEqual([e["id"] for e in entry["added"]], [12])
        self.assertEqual([e["id"] for e in entry["removed"]], [11])
        self.assertEqual(entry["removed"][0]["title"], "Point title 11")
        self.assertEqual(self.record()["versions"], {"2509": 1038})

    def test_update_reports_changed_register_descriptions(self):
        from nibe_entity_detection import apply_metadata_overrides

        before = {
            10: {"maxValue": 100, "unit": ""},
            3702: apply_metadata_overrides(3702, {"minValue": 55, "maxValue": 700}),
        }
        ids = self.STATIC | {3702}
        self.set_points(ids, version=1037, metadata=before)
        self.settle(ids)
        after = {
            10: {"maxValue": 200, "unit": "°C"},
            # NIBE fixing the minimum we override: the bridge's value stays
            # 550 either way, the firmware's own goes 55 → 550.
            3702: apply_metadata_overrides(3702, {"minValue": 550, "maxValue": 700}),
        }
        self.set_points(ids, version=1038, metadata=after)
        self.settle(ids)
        entry = self.em._update_changelog_history.call_args.args[0]
        changed = {e["id"]: e["changes"] for e in entry["changed"]}
        self.assertEqual(changed[10], "max 100 → 200, unit '' → '°C'")
        self.assertEqual(changed[3702], "min 55 → 550")
        self.assertEqual(set(changed), {10, 3702})

    def test_partial_list_during_the_restart_is_not_reported_as_removed(self):
        """The 4.13.12 update served 1145 of 1169 points for four polls. The
        entry must compare against the full list that follows."""
        self.settle(self.STATIC)
        self.set_points({2509, 4}, version=1038)
        for _ in range(4):
            self.poll({2509, 4}, 15)
        self.em._update_changelog_history.assert_not_called()
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual((entry["added"], entry["removed"]), ([], []))

    def dynamic(self, *pids):
        self.em.dynamic_point_map = MagicMock()
        self.em.dynamic_point_map.all_known_dynamic_point_ids.return_value = set(pids)

    def test_dynamic_point_is_recorded_the_poll_it_is_first_seen(self):
        self.dynamic(30)
        self.settle(self.STATIC)
        self.set_points(self.STATIC | {30}, version=1037, metadata={30: {"maxValue": 100}})
        self.poll(self.STATIC | {30}, 15)  # the point set just changed: not stable
        self.assertEqual(self.record()["dynamic"]["30"][2]["maxValue"], 100)
        self.assertNotIn("30", self.record()["points"])

    def test_point_change_without_a_version_change_only_renews_the_record(self):
        """Can't be told apart from a setting or connected hardware (or a
        patch-only release, which the version register doesn't show)."""
        self.settle(self.STATIC)
        self.set_points(self.STATIC | {20}, version=1037)
        self.settle(self.STATIC | {20})
        self.em._update_changelog_history.assert_not_called()
        self.assertIn("20", self.record()["points"])

    def test_changed_description_without_a_version_change_only_renews_the_record(self):
        self.set_points(self.STATIC, version=1037, metadata={10: {"maxValue": 100}})
        self.settle(self.STATIC)
        self.set_points(self.STATIC, version=1037, metadata={10: {"maxValue": 200}})
        self.settle(self.STATIC)
        self.em._update_changelog_history.assert_not_called()
        self.assertEqual(self.record()["points"]["10"][2]["maxValue"], 200)

    def test_a_later_update_reports_against_the_renewed_record(self):
        """An accessory installed between updates isn't reported as added by
        the next one."""
        self.settle(self.STATIC)
        self.set_points(self.STATIC | {20}, version=1037)
        self.settle(self.STATIC | {20})
        self.set_points(self.STATIC | {20, 21}, version=1038)
        self.settle(self.STATIC | {20, 21})
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual([e["id"] for e in entry["added"]], [21])

    def test_language_change_renews_the_record_silently(self):
        """Units follow the language ("DM" / "GRD MIN")."""
        self.em._api.language = "en"
        self.set_points(self.STATIC, version=1037, metadata={10: {"unit": "DM"}})
        self.settle(self.STATIC)
        self.em._api.language = "nl"
        self.set_points(self.STATIC, version=1037, metadata={10: {"unit": "GRD MIN"}})
        self.settle(self.STATIC)
        self.em._update_changelog_history.assert_not_called()
        self.assertEqual(self.record()["language"], "nl")

    def test_steady_polls_build_no_fingerprints(self):
        """The full comparison only runs after a change: on a steady poll the
        bulk data's metadata objects are the same ones, and nothing is built
        (it cost 26 ms a poll on an ODROID before)."""
        self.settle(self.STATIC)
        with patch.object(self.em, "_describe_point", wraps=self.em._describe_point) as spy:
            for _ in range(5):
                self.poll(self.STATIC, 15)
            self.assertEqual(spy.call_count, 0)
            self.set_points(self.STATIC, version=1037)  # fresh metadata objects
            self.settle(self.STATIC)
            self.assertGreater(spy.call_count, 0)

    def test_hidden_dynamic_point_stays_recorded(self):
        self.dynamic(30)
        self.set_points(self.STATIC | {30}, version=1037)
        self.settle(self.STATIC | {30})
        self.poll(self.STATIC | {30}, 15)  # recorded the poll after the baseline
        self.set_points(self.STATIC, version=1037)
        self.settle(self.STATIC)
        self.assertIn("30", self.record()["dynamic"])

    def test_dynamic_change_found_after_the_update_gets_its_own_entry(self):
        """Hidden during the update, the point is checked when it reappears:
        a setting can't change a register's description, the firmware did."""
        self.dynamic(30)
        ids = self.STATIC | {30}
        self.set_points(ids, version=1037, metadata={30: {"maxValue": 100}})
        self.settle(ids)
        self.poll(ids, 15)
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)  # the update's own entry, without 30
        self.assertEqual(self.em._update_changelog_history.call_count, 1)
        self.set_points(ids, version=1038, metadata={30: {"maxValue": 200}})
        self.settle(ids)
        self.assertEqual(self.em._update_changelog_history.call_count, 2)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(
            [(e["id"], e["changes"]) for e in entry["changed"]], [(30, "max 100 → 200")]
        )
        self.assertEqual(entry["note"], "Found when these dynamic points were shown again.")

    def test_dynamic_points_stay_out_of_the_static_list(self):
        self.dynamic(10)
        self.settle(self.STATIC)
        self.assertNotIn("10", self.record()["points"])
        self.assertEqual(self.record()["dynamic_present"], ["10"])

    def test_update_compares_which_dynamic_points_are_shown(self):
        """An update keeps the controller's settings, so a dynamic point
        shown before it and missing after was removed by it; one newly shown
        was added. 30 changed its description too."""
        self.dynamic(30, 31, 32)
        ids = self.STATIC | {30, 31}
        self.set_points(ids, version=1037, metadata={30: {"maxValue": 100}})
        self.settle(ids)
        self.poll(ids, 15)
        after = self.STATIC | {30, 32}
        self.set_points(after, version=1038, metadata={30: {"maxValue": 200}})
        self.settle(after)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(
            [(e["id"], e["changes"]) for e in entry["changed"]], [(30, "max 100 → 200")]
        )
        self.assertEqual([e["id"] for e in entry["added"]], [32])
        self.assertEqual([e["id"] for e in entry["removed"]], [31])

    def test_dynamic_point_shown_between_updates_is_a_setting(self):
        self.dynamic(30)
        self.settle(self.STATIC)
        self.set_points(self.STATIC | {30}, version=1037)
        self.settle(self.STATIC | {30})
        self.em._update_changelog_history.assert_not_called()
        self.assertEqual(self.record()["dynamic_present"], ["30"])

    def test_record_survives_a_restart(self):
        self.settle(self.STATIC)
        self.em = _make_em()
        self.em._update_changelog_history = MagicMock()
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        self.assertEqual(
            self.em._update_changelog_history.call_args.args[0]["note"],
            "Version (EB100): 4.13 → 4.14",
        )

    def write_record(self, record):
        """Replace the record on disk, read back as after a restart."""
        with open(self.nem._FIRMWARE_RECORD_FILE, "w", encoding="utf-8") as f:
            f.write(json.dumps(record))
        self.em._firmware_record_loaded = False

    def test_a_damaged_record_is_replaced_not_raised_on(self):
        """A record whose points, dynamic points or checksum have the wrong
        shape is read as no record: the check neither raises nor writes an
        entry, and the next one stores a fresh record."""
        self.settle(self.STATIC)
        with open(self.nem._FIRMWARE_RECORD_FILE, encoding="utf-8") as f:
            good = json.load(f)
        for key, damaged in (
            ("points", "x"),
            ("points", ["a"]),
            ("points", {"10": "x"}),
            ("points", {"a": ["T", "sensor", {}]}),
            ("points", {"10": ["T", "sensor", 5]}),
            ("dynamic", [1]),
            ("dynamic_present", "x"),
            ("checksum", 5),
        ):
            with self.subTest(key=key, damaged=damaged):
                self.write_record({**good, key: damaged})
                self.em._firmware_record = None  # as after a restart
                self.em._update_changelog_history.reset_mock()
                self.set_points(self.STATIC, version=1038)
                self.settle(self.STATIC)  # must not raise
                self.em._update_changelog_history.assert_not_called()
                with open(self.nem._FIRMWARE_RECORD_FILE, encoding="utf-8") as f:
                    replaced = json.load(f)
                self.assertTrue(self.nem._is_firmware_record(replaced))
                self.assertTrue(replaced["points"])

    def test_update_entry_items_are_complete_and_sorted(self):
        """Added and removed items carry title and type; a dynamic point
        sorting before a static one is still in id order."""
        self.dynamic(5)
        self.set_points(self.STATIC | {9}, version=1037, metadata={10: {"maxValue": 100}})
        self.settle(self.STATIC | {9})
        after = (self.STATIC | {5, 12}) - {11}
        self.set_points(after | {9}, version=1038, metadata={10: {"maxValue": 200}})
        self.settle(after | {9})
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(
            entry["added"],
            [
                {"id": 5, "title": "Point title 5", "type": "sensor"},
                {"id": 12, "title": "Point title 12", "type": "sensor"},
            ],
        )
        self.assertEqual(
            entry["removed"], [{"id": 11, "title": "Point title 11", "type": "sensor"}]
        )
        self.assertEqual(
            entry["changed"],
            [{"id": 10, "title": "Point title 10", "type": "sensor", "changes": "max 100 → 200"}],
        )

    def test_dynamic_points_hidden_by_an_update_use_their_recorded_description(self):
        """Its title and type come from the record; one never recorded reads
        "Point N", "unknown"."""
        self.dynamic(31, 33)
        ids = self.STATIC | {31}
        self.set_points(ids, version=1037)
        self.settle(ids)
        self.poll(ids, 15)  # 31 recorded
        record = self.record()
        record["dynamic_present"] = ["31", "33"]
        self.write_record(record)
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(
            entry["removed"],
            [
                {"id": 31, "title": "Point title 31", "type": "sensor"},
                {"id": 33, "title": "Point 33", "type": "unknown"},
            ],
        )

    def test_record_keeps_checksum_points_and_present_dynamic_points(self):
        from nibe_entity_manager import _fingerprint_checksum

        def check(points, present):
            record = self.record()
            self.assertEqual(set(record["points"]), {str(p) for p in points})
            self.assertEqual(record["checksum"], _fingerprint_checksum(record["points"]))
            self.assertEqual(record["dynamic_present"], present)

        self.dynamic(30)
        self.settle(self.STATIC)
        check(self.STATIC, [])
        self.set_points(self.STATIC | {20, 30}, version=1037)  # renewal
        self.settle(self.STATIC | {20, 30})
        check(self.STATIC | {20}, ["30"])
        self.set_points(self.STATIC | {21}, version=1038)  # update
        self.settle(self.STATIC | {21})
        check(self.STATIC | {21}, [])

    def test_a_check_finding_nothing_changed_does_not_rewrite_the_record(self):
        self.settle(self.STATIC)
        self.set_points(self.STATIC, version=1037)  # fresh, identical metadata
        with patch.object(self.em, "_write_firmware_record_file") as write:
            self.settle(self.STATIC)
        write.assert_not_called()

    def test_a_record_from_before_the_checksum_is_taken_as_the_reference(self):
        self.settle(self.STATIC)
        record = self.record()
        del record["checksum"]
        self.write_record(record)
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        self.em._update_changelog_history.assert_not_called()
        self.assertIn("checksum", self.record())

    def test_a_record_from_before_dynamic_presence_compares_static_points_only(self):
        self.dynamic(30)
        self.settle(self.STATIC | {30})
        record = self.record()
        del record["dynamic_present"]
        self.write_record(record)
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual((entry["added"], entry["removed"]), ([], []))

    def test_a_record_without_a_language_counts_as_the_current_one(self):
        self.em._api.language = "en"
        self.settle(self.STATIC)
        record = self.record()
        del record["language"]
        self.write_record(record)
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        self.em._update_changelog_history.assert_called_once()

    def test_a_language_change_with_a_version_change_rebaselines_silently(self):
        self.em._api.language = "en"
        self.settle(self.STATIC)
        self.em._api.language = "nl"
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        self.em._update_changelog_history.assert_not_called()
        self.assertEqual(self.record()["versions"], {"2509": 1038})

    def test_a_point_that_becomes_dynamic_with_a_new_description_gets_an_entry(self):
        """Its recorded dynamic description differs: reported once the point
        set is stable, though no full check is due."""
        self.set_points(self.STATIC, version=1037, metadata={10: {"maxValue": 200}})
        self.settle(self.STATIC)
        record = self.record()
        record["dynamic"] = {"10": ["Point title 10", "sensor", {"maxValue": 100}]}
        self.write_record(record)
        self.dynamic(10)
        self.poll(self.STATIC, 15)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual([e["id"] for e in entry["changed"]], [10])

    def test_a_dynamic_point_checked_earlier_stays_checked(self):
        """A point learned as dynamic later doesn't make the one checked
        before it be described again."""
        ids = self.STATIC | {30, 31}
        self.dynamic(30)
        self.set_points(ids, version=1037)
        self.settle(ids)  # recorded
        self.poll(ids, 15)  # 30 checked
        self.dynamic(30, 31)  # 31 learned as dynamic, point set unchanged
        self.poll(ids, 15)  # 31 checked
        with patch.object(self.em, "_describe_point", wraps=self.em._describe_point) as spy:
            self.poll(ids, 15)
        self.assertEqual(spy.call_count, 0)

    def test_checked_dynamic_points_are_not_described_again(self):
        self.dynamic(30, 31)
        ids = self.STATIC | {30, 31}
        self.set_points(ids, version=1037)
        self.settle(ids)
        self.poll(ids, 15)
        with patch.object(self.em, "_describe_point", wraps=self.em._describe_point) as spy:
            for _ in range(3):
                self.poll(ids, 15)
        self.assertEqual(spy.call_count, 0)

    def test_an_update_after_a_failed_version_read_is_still_reported(self):
        self.settle(self.STATIC)
        self.set_points(self.STATIC, version=1037)
        self.em.bulk_data[2509]["is_ok"] = False
        self.settle(self.STATIC)
        self.assertEqual(self.record()["versions"], {"2509": 1037})
        self.set_points(self.STATIC, version=1038)
        self.settle(self.STATIC)
        self.assertEqual(
            self.em._update_changelog_history.call_args.args[0]["note"],
            "Version (EB100): 4.13 → 4.14",
        )

    def test_a_changed_dynamic_point_carries_its_title_and_type(self):
        self.dynamic(30)
        ids = self.STATIC | {30}
        self.set_points(ids, version=1037, metadata={30: {"maxValue": 100}})
        self.settle(ids)
        self.poll(ids, 15)
        self.set_points(self.STATIC, version=1037)
        self.settle(self.STATIC)
        self.set_points(ids, version=1037, metadata={30: {"maxValue": 200}})
        self.settle(ids)
        entry = self.em._update_changelog_history.call_args.args[0]
        self.assertEqual(
            entry["changed"],
            [{"id": 30, "title": "Point title 30", "type": "sensor", "changes": "max 100 → 200"}],
        )

    def test_an_unchanged_dynamic_point_rechecked_does_not_rewrite_the_record(self):
        self.dynamic(30)
        ids = self.STATIC | {30}
        self.set_points(ids, version=1037)
        self.settle(ids)
        self.poll(ids, 15)  # recorded
        with patch.object(self.em, "_write_firmware_record_file") as write:
            self.em._check_dynamic_points({30})
        write.assert_not_called()

    def test_a_record_from_before_dynamic_points_gets_them_recorded(self):
        self.settle(self.STATIC)
        record = self.record()
        del record["dynamic"]
        self.write_record(record)
        self.dynamic(30)
        self.set_points(self.STATIC | {30}, version=1037, metadata={30: {"maxValue": 5}})
        self.poll(self.STATIC | {30}, 15)
        self.assertEqual(self.record()["dynamic"]["30"][2]["maxValue"], 5)


class TestChangelogEntryNote(unittest.TestCase):
    def test_note_and_changed_are_kept_on_the_entry(self):
        em = _make_em()
        changed = [{"id": 10, "title": "T", "type": "number", "changes": "max 1 → 2"}]
        em._update_changelog_history(
            {
                "added": [],
                "removed": [],
                "changed": changed,
                "source": "firmware_change",
                "note": "x: 1 → 2",
            }
        )
        self.assertEqual(em.change_history[0]["note"], "x: 1 → 2")
        self.assertEqual(em.change_history[0]["changed"], changed)
        self.assertEqual(em.change_history[0]["source"], "firmware_change")


class TestEntityIdChangeNotification(unittest.TestCase):
    """_report_entity_id_changes: a type change gives an entity a new id in
    Home Assistant; one notification lists them, once the changes have
    settled and the registry knows the new ids."""

    def setUp(self):
        from unittest.mock import patch

        import nibe_entity_manager as nem

        self.nem = nem
        self.em = _make_em()
        self.em._pub.type_changes = deque()
        self.em._notify = MagicMock()
        self.ids = {}
        self.em.entity_id_resolver = lambda pid: self.ids.get(pid)
        self.now = 1_000_000.0
        patcher = patch("nibe_entity_manager.time.time", side_effect=lambda: self.now)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_at(self, seconds_later):
        self.now += seconds_later
        self.em._report_entity_id_changes()

    def message(self):
        self.em._notify.assert_called_once()
        return self.em._notify.call_args.kwargs["message"]

    def test_lists_old_and_new_ids_once_settled(self):
        self.em._pub.type_changes.append((2701, "binary_sensor", "sensor", "Status (ACS)"))
        self.run_at(1)
        self.ids[2701] = "sensor.smo_s40_status_acs"
        self.run_at(self.nem._ID_CHANGE_QUIET_S - 2)
        self.em._notify.assert_not_called()  # still within the quiet period
        self.run_at(2)
        self.assertIn(
            "- Status (ACS) (point 2701): `binary_sensor.smo_s40_status_acs` → "
            "`sensor.smo_s40_status_acs`",
            self.message(),
        )
        self.assertEqual(
            self.em._notify.call_args.kwargs["notification_id"], "nibe_entity_ids_changed"
        )

    def test_waits_for_the_registry_to_know_the_new_id(self):
        self.em._pub.type_changes.append((7022, "number", "select", "Blocking actions (ERS 3)"))
        self.run_at(1)  # picked up by a poll
        self.run_at(self.nem._ID_CHANGE_QUIET_S + 1)
        self.em._notify.assert_not_called()  # HA hasn't registered the select yet
        self.ids[7022] = "select.smo_s40_blocking_actions_ers_3"
        self.run_at(15)
        self.assertIn("`number.smo_s40_blocking_actions_ers_3` →", self.message())

    def test_old_id_from_the_registry_keeps_a_renamed_entity(self):
        """A runtime change, with the watcher running: the old id is the
        registry's own, renamed or not."""
        self.ids[998] = "binary_sensor.my_fan"
        self.em._pub.type_changes.append((998, "binary_sensor", "sensor", "Fan status"))
        self.run_at(1)
        self.ids[998] = "sensor.smo_s40_fan_status"
        self.run_at(self.nem._ID_CHANGE_QUIET_S)
        self.assertIn("`binary_sensor.my_fan` → `sensor.smo_s40_fan_status`", self.message())

    def test_gives_up_waiting_and_says_what_is_known(self):
        self.em._pub.type_changes.append((8060, "number", "switch", "Defrost Requested"))
        self.run_at(1)
        self.run_at(self.nem._ID_CHANGE_MAX_WAIT_S)
        self.assertIn("a `number` entity → a new `switch` entity", self.message())

    def test_one_notification_for_many_changes(self):
        for pid in (4969, 4970):
            self.em._pub.type_changes.append((pid, "number", "switch", f"block Freq {pid}"))
            self.ids[pid] = f"switch.smo_s40_block_freq_{pid}"
        self.run_at(1)  # picked up by a poll
        self.run_at(self.nem._ID_CHANGE_QUIET_S + 1)
        self.assertEqual(self.message().count("\n- "), 2)
        self.run_at(self.nem._ID_CHANGE_QUIET_S + 1)
        self.em._notify.assert_called_once()  # nothing new, nothing sent again

    def test_the_whole_notification(self):
        self.em._pub.type_changes.append((2701, "binary_sensor", "sensor", "Status (ACS)"))
        self.ids[2701] = "sensor.smo_s40_status_acs"
        self.run_at(1)
        self.run_at(self.nem._ID_CHANGE_QUIET_S)
        self.em._notify.assert_called_once_with(
            self.em.mqtt,
            title="Nibe Bridge: entity ids changed",
            message=(
                "These entities changed type, so Home Assistant gave them a new entity id. "
                "Update automations, scripts and dashboards that use the old one; the history "
                "continues under the new id from now on. If you had renamed one of these "
                "entities, its old id was the one you chose.\n\n"
                "- Status (ACS) (point 2701): `binary_sensor.smo_s40_status_acs` → "
                "`sensor.smo_s40_status_acs`"
            ),
            notification_id="nibe_entity_ids_changed",
        )

    def test_a_registry_id_already_in_the_new_domain_is_not_the_old_one(self):
        """The watcher may already hold the new id when the change is picked
        up; the old one is then derived from it."""
        self.ids[2701] = "sensor.renamed_status"
        self.em._pub.type_changes.append((2701, "binary_sensor", "sensor", "Status (ACS)"))
        self.run_at(1)
        self.run_at(self.nem._ID_CHANGE_QUIET_S)
        self.assertIn("`binary_sensor.renamed_status` → `sensor.renamed_status`", self.message())

    def test_without_a_registry_watcher_no_id_is_known(self):
        em = _make_em()
        em._pub.type_changes = deque([(8060, "number", "switch", "Defrost Requested")])
        em._notify = MagicMock()
        em._report_entity_id_changes()
        self.assertEqual(em._id_changes[8060]["old_id"], None)


class TestPublisherRecordsTypeChanges(unittest.TestCase):
    def test_clearing_an_old_domain_records_the_change(self):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(), device_info={}, device_id="t", device_name="T"
        )
        pub._point_retained_domains[2701] = {"binary_sensor"}
        point = {
            "variableId": 2701,
            "display_title": "Status (ACS)",
            "description": "",
            "entity_type": "sensor",
            "entity_category": "diagnostic",
            "is_writable": False,
            "metadata": {"unit": "", "divisor": 1, "modbusRegisterType": "MODBUS_INPUT_REGISTER"},
        }
        pub.publish_entity_discovery(point, {})
        self.assertEqual(
            list(pub.type_changes), [(2701, "binary_sensor", "sensor", "Status (ACS)")]
        )
