"""
test_entity_manager_state.py
============================
Per-entity state processing and publishing tests for nibe_entity_manager.py — split out of test_entity_manager.py
for file-size/maintainability. Shared fixtures are in conftest.py.
"""

import time
import unittest
from typing import ClassVar
from unittest.mock import MagicMock, patch

from conftest import (
    NoCheckThenRead,
    _make_em,
    _set_window,
)
from hypothesis import assume, example, given
from hypothesis import strategies as st


class TestStateDeduplication(unittest.TestCase):
    def _setup(self):
        em = _make_em()
        pid = 500
        ei = {
            "point_id": pid,
            "entity_type": "sensor",
            "point_data": {},
            "entity_id": f"nibe_{pid}",
            "state_topic": f"homeassistant/sensor/nibe_{pid}/state",
            "availability_topic": f"homeassistant/sensor/nibe_{pid}/avail",
            "command_topic": None,
            "is_writable": False,
            "display_title": "Outdoor temp",
            "metadata": {
                "minValue": -300,
                "maxValue": 300,
                "divisor": 10,
                "isWritable": False,
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "variableType": "integer",
                "intDefaultValue": 0,
                "unit": "°C",
                "shortUnit": "°C",
            },
        }
        em.active_entities_by_id[pid] = ei
        em.bulk_data[pid] = {
            "raw_value": 206,
            "is_ok": True,
            "string_value": "",
            "metadata": ei["metadata"],
            "display_title": "Outdoor temp",
        }
        return em, pid

    def _state_publish_count(self, em, pid):
        """Count publishes to the state topic only (not availability)."""
        topic = f"homeassistant/sensor/nibe_{pid}/state"
        return sum(
            1
            for c in em.mqtt.publish.call_args_list
            if c.args[0] == topic or (c.args and c.args[0] == topic)
        )

    def test_first_call_publishes(self):
        em, pid = self._setup()
        em._update_entity_state(em.active_entities_by_id[pid])
        self.assertGreater(self._state_publish_count(em, pid), 0)

    def test_same_value_not_republished(self):
        em, pid = self._setup()
        em._update_entity_state(em.active_entities_by_id[pid])
        count = self._state_publish_count(em, pid)
        em._update_entity_state(em.active_entities_by_id[pid])
        self.assertEqual(
            self._state_publish_count(em, pid),
            count,
            "Identical state value must not be republished to state topic",
        )

    def test_changed_value_republished(self):
        em, pid = self._setup()
        em._update_entity_state(em.active_entities_by_id[pid])
        count = self._state_publish_count(em, pid)
        em.bulk_data[pid]["raw_value"] = 210
        em._update_entity_state(em.active_entities_by_id[pid])
        self.assertGreater(self._state_publish_count(em, pid), count)


class TestProcessAndPublishState(unittest.TestCase):
    """Runs once per active entity on every poll cycle — converts a raw
    firmware value into the string published to HA. Contains real,
    hand-derived domain knowledge specific to this installation's firmware
    (the point 2022 status bitfield, EB101/SMO firmware version encoding,
    the periodic-increase date conversion) alongside the general-purpose
    entity-type dispatch. Zero coverage before this despite running
    continuously in production. Worked examples below were hand-traced
    against the function's own logic before being asserted, not guessed."""

    _UNSET = object()

    def _entity_info(
        self,
        point_id=100,
        entity_type="sensor",
        point_data=None,
        state_topic=_UNSET,
        availability_topic=_UNSET,
    ):
        return {
            "point_id": point_id,
            "entity_type": entity_type,
            "point_data": point_data or {},
            "state_topic": (
                f"nibe/state/{point_id}" if state_topic is self._UNSET else state_topic
            ),
            "availability_topic": (
                f"nibe/avail/{point_id}"
                if availability_topic is self._UNSET
                else availability_topic
            ),
        }

    def _metadata(self, variable_size="", divisor=1, change=0, **extra):
        m = {"variableSize": variable_size, "divisor": divisor, "change": change}
        m.update(extra)
        return m

    # -- availability ----------------------------------------------------

    def test_always_publishes_online_availability_first(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="switch"),
            1,
            "",
            self._metadata(),
        )
        em.mqtt.publish.assert_any_call("nibe/avail/100", "online", retain=True)

    # -- sentinel handling -------------------------------------------------

    def test_sentinel_s16_binary_sensor_goes_offline(self):
        """A sentinel value (sensor disconnected/faulted) on a binary_sensor
        marks the entity offline rather than publishing a misleading state."""
        em = _make_em()
        info = self._entity_info(entity_type="binary_sensor")
        em._process_and_publish_state(info, -32768, "", self._metadata(variable_size="s16"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear any stale retained state, not publish a new value.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_sentinel_s16_sensor_publishes_offline_not_zero(self):
        """A sentinel value on any entity type (including regular sensor)
        must publish offline on the availability topic and return without
        publishing a state value. Previously only binary_sensor got this
        treatment and sensors fell through to state '0', showing a
        misleading 0°C in HA for disconnected sensors like BT71."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, -32768, "", self._metadata(variable_size="s16"))
        # Must publish offline on the availability topic
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not publish a real value —
        # otherwise a stale reading from before this sensor was recognized
        # as a sentinel would keep re-triggering HA's own MQTT validation
        # on every future reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_sentinel_u16_sensor_publishes_offline_not_garbage_value(self):
        """The u16 sentinel (65535) was previously completely untested —
        a mutation to the sentinel_values dict's 'u16' key went uncaught.
        A disconnected u16 sensor must go offline, not silently publish
        the raw sentinel integer as a misleading real value."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, 65535, "", self._metadata(variable_size="u16"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_sentinel_s32_sensor_publishes_offline_not_garbage_value(self):
        """The s32 sentinel (-2147483648) was previously completely untested."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, -2147483648, "", self._metadata(variable_size="s32"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_unset_manual_price_publishes_offline(self):
        """A manual hourly price never entered reads 2147483647 (the s32
        maximum, not the s32 sentinel): unavailable, not a 2-billion price."""
        em = _make_em()
        info = self._entity_info(point_id=26817, entity_type="sensor")
        em._process_and_publish_state(info, 2147483647, "", self._metadata(variable_size="s32"))
        em.mqtt.publish.assert_any_call(info["availability_topic"], "offline", retain=True)
        em.mqtt.publish.assert_any_call(info["state_topic"], "", retain=True)

    def test_int32_max_on_other_points_is_a_value(self):
        """Only the manual price points treat the maximum as unset."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, 2147483647, "", self._metadata(variable_size="s32"))
        published = [c.args for c in em.mqtt.publish.call_args_list]
        self.assertNotIn((info["availability_topic"], "offline"), published)

    def test_sentinel_u32_sensor_publishes_offline_not_garbage_value(self):
        """The u32 sentinel (4294967295) was previously completely untested."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, 4294967295, "", self._metadata(variable_size="u32"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_sentinel_u8_sensor_publishes_offline_not_garbage_value(self):
        """The u8 sentinel (255) was previously missing entirely — 652 of
        this bridge's own reference-dump points are u8/s8, 266 of them
        read-only sensors, so a disconnected one would have silently
        published 255 as a real value instead of going unavailable."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, 255, "", self._metadata(variable_size="u8"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    def test_sentinel_s8_sensor_publishes_offline_not_garbage_value(self):
        """The s8 sentinel (-128) was previously missing entirely."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, -128, "", self._metadata(variable_size="s8"))
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)

    # -- out-of-declared-range "number" values (a second sentinel form) ----

    def test_number_zero_sentinel_goes_offline_without_warning(self):
        """An unconfigured zone's 'desired room temperature' reports 0 while
        the firmware itself declares a 5.0-35.0 °C valid range — passing
        that straight through made HA's own MQTT number platform log
        'Invalid value ... range 5.0 - 35.0' every poll. Must go offline
        instead, the same as any other sentinel — and since 0 is this
        firmware's well-established "unconfigured" convention, silently
        (no warning-level log), not as an anomaly to investigate."""
        em = _make_em()
        info = self._entity_info(entity_type="number")
        with patch("nibe_entity_manager.log_entities.warning") as mock_warn:
            em._process_and_publish_state(
                info, 0, "", self._metadata(minValue=50, maxValue=350, divisor=10)
            )
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)
        mock_warn.assert_not_called()

    def test_number_above_declared_max_goes_offline_and_warns(self):
        """A non-zero out-of-range value doesn't match the recognised 0
        sentinel, so it still goes offline (protecting HA from the same
        rejection) but also logs a warning, since it's an unrecognised
        condition worth investigating rather than an understood one."""
        em = _make_em()
        info = self._entity_info(entity_type="number")
        with patch("nibe_entity_manager.log_entities.warning") as mock_warn:
            em._process_and_publish_state(
                info, 999, "", self._metadata(minValue=50, maxValue=350, divisor=10)
            )
        em.mqtt.publish.assert_any_call("nibe/avail/100", "offline", retain=True)
        # Must clear the retained state topic, not leave a stale value that
        # would keep re-triggering HA's own MQTT validation on every future
        # reconnect/restart.
        em.mqtt.publish.assert_any_call("nibe/state/100", "", retain=True)
        mock_warn.assert_called_once()

    def test_number_above_max_warning_does_not_repeat_across_polls(self):
        """Without a dedup gate this would fire on every poll for as long
        as the anomaly persists -- the exact log-spam problem this whole
        fix exists to eliminate, just moved from HA's logger to ours."""
        em = _make_em()
        info = self._entity_info(entity_type="number")
        metadata = self._metadata(minValue=50, maxValue=350, divisor=10)
        with patch("nibe_entity_manager.log_entities.warning") as mock_warn:
            em._process_and_publish_state(info, 999, "", metadata)
            em._process_and_publish_state(info, 999, "", metadata)
            em._process_and_publish_state(info, 999, "", metadata)
        mock_warn.assert_called_once()

    def test_number_within_declared_range_publishes_normally(self):
        em = _make_em()
        info = self._entity_info(entity_type="number")
        em._process_and_publish_state(
            info, 210, "", self._metadata(minValue=50, maxValue=350, divisor=10)
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "21", retain=True)

    def test_number_degenerate_range_min_equals_max_not_treated_as_out_of_range(self):
        """minValue == maxValue (both 0) is this firmware's own convention
        for 'no fixed bounds declared' on many legitimate sensors — must
        not be misread as a 0-0 valid range that flags every real value as
        out of bounds."""
        em = _make_em()
        info = self._entity_info(entity_type="number")
        em._process_and_publish_state(
            info, 279, "", self._metadata(minValue=0, maxValue=0, divisor=10)
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "27.9", retain=True)

    def test_missing_min_max_metadata_does_not_crash_number_entity(self):
        em = _make_em()
        info = self._entity_info(entity_type="number")
        em._process_and_publish_state(info, 100, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/100", "100", retain=True)

    def test_out_of_range_check_not_applied_to_non_number_entity_types(self):
        """A 'select' or other non-number entity legitimately reporting a
        raw value outside metadata's minValue/maxValue must still publish
        its raw fallback rather than going offline -- only 'number' hits
        HA's own enforced-bounds rejection this fix addresses."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(
            info, 999, "", self._metadata(minValue=50, maxValue=350, divisor=10)
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "99.9", retain=True)

    def test_non_sentinel_value_not_treated_as_sentinel(self):
        """A value that happens to be large but isn't the exact sentinel
        constant must be processed normally, not misidentified."""
        em = _make_em()
        info = self._entity_info(entity_type="switch")
        em._process_and_publish_state(info, 1, "", self._metadata(variable_size="s16"))
        em.mqtt.publish.assert_any_call("nibe/state/100", "1", retain=True)

    # -- basic entity-type dispatch -----------------------------------------

    def test_switch_truthy_value_is_on(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="switch"), 1, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "1", retain=True)

    def test_switch_zero_value_is_off(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="switch"), 0, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "0", retain=True)

    def test_binary_sensor_zero_is_off_string(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="binary_sensor"), 0, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "OFF", retain=True)

    def test_binary_sensor_nonzero_is_on_string(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="binary_sensor"), 1, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "ON", retain=True)

    def test_text_passes_through_string_value(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="text"),
            0,
            "Hello firmware",
            self._metadata(),
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "Hello firmware", retain=True)

    def test_time_seconds_converted_to_hhmmss(self):
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="time"), 9015, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "02:30:00", retain=True)

    def test_switch_ignores_divisor_unlike_sensor_path(self):
        """mutants 66/67: entity_type == 'switch' literal corrupted to
        'XXswitchXX' / 'SWITCH'. With divisor=1 (the default used by every
        other switch test here), the switch branch ("1"/"0") and the
        fall-through divisor branch (apply_divisor(1, 1) == "1") produce
        the same output, masking the mutation. Using divisor=10 makes them
        diverge: the switch branch must still emit "1" while the
        fall-through divisor branch would emit "0.1"."""
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="switch"),
            1,
            "",
            self._metadata(divisor=10),
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "1", retain=True)

    def test_time_wraps_past_midnight(self):
        """raw_value % 86400 — a value of exactly one day must wrap to 00:00:00,
        not overflow into a 25-hour-style display."""
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="time"), 86400, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "00:00:00", retain=True)

    def test_time_non_numeric_raw_value_falls_back_to_raw_string(self):
        """A non-numeric raw_value must not crash the poll cycle — falls
        back to str(raw_value) instead of raising out of int(raw_value)."""
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="time"),
            "not-a-number",
            "",
            self._metadata(),
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "not-a-number", retain=True)

    def test_time_hour_divisor_exact_boundary(self):
        """mutant 90: secs // 3600 -> secs // 3601. At exactly 3600s
        (1 hour), the real hour divisor gives 3600//3600=1 ('01'), while
        the mutant's 3600//3601=0 ('00')."""
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="time"), 3600, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "01:00:00", retain=True)

    def test_time_minute_modulo_exact_boundary(self):
        """mutant 93: (secs % 3600) // 60 -> (secs % 3601) // 60. At 3660s
        (1h 1m), the real code gives (3660%3600)//60 = 60//60 = 1 ('01'),
        while the mutant gives (3660%3601)//60 = 59//60 = 0 ('00')."""
        em = _make_em()
        em._process_and_publish_state(
            self._entity_info(entity_type="time"), 3660, "", self._metadata()
        )
        em.mqtt.publish.assert_any_call("nibe/state/100", "01:01:00", retain=True)

    def test_plain_sensor_applies_divisor(self):
        em = _make_em()
        info = self._entity_info(point_id=999, entity_type="sensor")
        em._process_and_publish_state(info, 348, "", self._metadata(divisor=10))
        em.mqtt.publish.assert_any_call("nibe/state/999", "34.8", retain=True)

    # -- availability is sent on change only --------------------------------

    def _avail_and_clears(self, em):
        return [
            (c.args[0], c.args[1])
            for c in em.mqtt.publish.call_args_list
            if c.args[0] in ("nibe/avail/100", "nibe/state/100")
            and c.args[1] in ("online", "offline", "")
        ]

    def test_steady_value_sends_availability_once(self):
        """Every poll used to send each entity's "online" again — about 900
        messages a poll for HA to process."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        for _ in range(3):
            em._process_and_publish_state(info, 21, "", self._metadata(), force=True)
        self.assertEqual(self._avail_and_clears(em), [("nibe/avail/100", "online")])

    def test_steady_sentinel_goes_offline_and_clears_once_without_flipping(self):
        """A disconnected sensor used to flip online → offline and have its
        state cleared on every poll: two HA state changes each time."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        for _ in range(3):
            em._process_and_publish_state(info, -32768, "", self._metadata(variableSize="s16"))
        self.assertEqual(
            self._avail_and_clears(em), [("nibe/avail/100", "offline"), ("nibe/state/100", "")]
        )

    def test_each_transition_is_sent(self):
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        meta = self._metadata(variableSize="s16")
        for raw in (-32768, 21, -32768):
            em._process_and_publish_state(info, raw, "", meta, force=True)
        self.assertEqual(
            self._avail_and_clears(em),
            [
                ("nibe/avail/100", "offline"),
                ("nibe/state/100", ""),
                ("nibe/avail/100", "online"),
                ("nibe/avail/100", "offline"),
                ("nibe/state/100", ""),
            ],
        )

    def test_reconnect_sends_everything_again(self):
        """republish_availability (after a reconnect: the broker may have lost
        it all) forgets what was sent; the next poll sends the real state."""
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em.active_entities_by_id[100] = info
        meta = self._metadata(variableSize="s16")
        em._process_and_publish_state(info, -32768, "", meta)
        em.republish_availability()
        em._process_and_publish_state(info, -32768, "", meta)
        self.assertEqual(
            self._avail_and_clears(em),
            [
                ("nibe/avail/100", "offline"),
                ("nibe/state/100", ""),
                ("nibe/avail/100", "online"),
                ("nibe/avail/100", "offline"),
                ("nibe/state/100", ""),
            ],
        )

    def test_resubscribe_after_reconnect_resends_availability(self):
        em = _make_em()
        info = self._entity_info(entity_type="sensor")
        em._process_and_publish_state(info, 21, "", self._metadata())
        # _make_em skips the handler setup that resubscribe_all re-registers.
        for handler in (
            "_on_history_message",
            "_on_unread_message",
            "_on_dynamic_map_message",
            "_on_active_dynamic_message",
        ):
            setattr(em, handler, MagicMock())
        em.resubscribe_all()
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 21, "", self._metadata())
        self.assertEqual(self._avail_and_clears(em), [("nibe/avail/100", "online")])

    # -- point-specific firmware decoding ------------------------------------

    def test_point_2685_periodic_increase_date_conversion(self):
        """Days-since-2010-01-01 -> ISO date. 5000 days after 2010-01-01."""
        from datetime import date, timedelta

        expected = (date(2010, 1, 1) + timedelta(days=5000)).isoformat()
        em = _make_em()
        info = self._entity_info(point_id=2685, entity_type="sensor")
        em._process_and_publish_state(info, 5000, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2685", expected, retain=True)

    def test_point_2685_invalid_value_falls_back_to_raw_string(self):
        """An absurd day count that would overflow datetime's range must
        not crash — falls back to the raw value as a string."""
        em = _make_em()
        info = self._entity_info(point_id=2685, entity_type="sensor")
        em._process_and_publish_state(info, 99999999, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2685", "99999999", retain=True)

    def test_point_2453_eb101_firmware_version_decoding(self):
        """Confirmed worked example from the source comment: 12481 -> 3.3.1
        (this installation's actual S2125-12 firmware version)."""
        em = _make_em()
        info = self._entity_info(point_id=2453, entity_type="sensor")
        em._process_and_publish_state(info, 12481, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2453", "3.3.1", retain=True)

    def test_point_14987_inverter_version_published_as_plain_number(self):
        """14987 (inverter version, u8) is a plain number — 61 on a real
        S2125-12, also shown as 61 in myUplink — not the 2453 encoding."""
        em = _make_em()
        info = self._entity_info(point_id=14987, entity_type="sensor")
        em._process_and_publish_state(info, 61, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/14987", "61", retain=True)

    def test_point_2509_smo_firmware_version_decoding(self):
        """Confirmed worked example: 1035 (0x040B) -> 4.11."""
        em = _make_em()
        info = self._entity_info(point_id=2509, entity_type="sensor")
        em._process_and_publish_state(info, 1035, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2509", "4.11", retain=True)

    def test_point_2453_non_numeric_raw_value_falls_back_to_raw_string(self):
        """A non-numeric raw_value (e.g. firmware sending a stray string)
        must not crash the poll cycle — falls back to str(raw_value)."""
        em = _make_em()
        info = self._entity_info(point_id=2453, entity_type="sensor")
        em._process_and_publish_state(info, "not-a-number", "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2453", "not-a-number", retain=True)

    def test_point_2509_non_numeric_raw_value_falls_back_to_raw_string(self):
        em = _make_em()
        info = self._entity_info(point_id=2509, entity_type="sensor")
        em._process_and_publish_state(info, "not-a-number", "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2509", "not-a-number", retain=True)

    def test_point_56150_operating_prio_shows_observed_labels(self):
        """56150 reports 0/1/2 on a live controller — idle, heating, cooling,
        in step with its other status entities (the reference dump's 2
        coincides with 2022 decoding as Cooling). An unobserved value stays
        a plain number."""
        em = _make_em()
        info = self._entity_info(point_id=56150, entity_type="sensor")
        for raw, shown in ((0, "Idle"), (1, "Heating"), (2, "Cooling"), (20, "20")):
            em.mqtt.publish.reset_mock()
            em._process_and_publish_state(info, raw, "", self._metadata(), force=True)
            em.mqtt.publish.assert_any_call("nibe/state/56150", shown, retain=True)

    def test_cloud_labelled_points_show_their_labels(self):
        """55000 (Priority), 10897 (charge pump) and 14952 (operating
        priority) carry the labels of the myUplink cloud's own option lists,
        including the values never seen locally (25, 41, 50, -1, 6)."""
        em = _make_em()
        cases = {
            55000: ((25, "Ext. hot water"), (41, "Pool 2"), (50, "Transfer"), (60, "Cooling")),
            10897: ((-1, "Calibration"), (1, "On")),
            14952: ((5, "Pool 2"), (6, "Preheating")),
        }
        for pid, pairs in cases.items():
            info = self._entity_info(point_id=pid, entity_type="sensor")
            for raw, shown in pairs:
                em.mqtt.publish.reset_mock()
                em._process_and_publish_state(info, raw, "", self._metadata(), force=True)
                em.mqtt.publish.assert_any_call(f"nibe/state/{pid}", shown, retain=True)

    def test_point_2022_heating_and_compressor_running(self):
        """Hand-traced worked example: bit12 (Heating) + bit2+bit4 (compressor
        running) -> 'Heating (Running)'."""
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = (1 << 12) | (1 << 2) | (1 << 4)
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Heating (Running)", retain=True)

    def test_point_2022_compressor_starting_and_preheating_are_translated(self):
        em = _make_em()
        em._value_translations = {
            "Heating": "Verwarmen",
            "Starting": "Opstarten",
            "Preheating": "Voorverwarmen",
        }
        info = self._entity_info(point_id=2022, entity_type="sensor")
        em._process_and_publish_state(info, (1 << 12) | (1 << 4), "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Verwarmen (Opstarten)", retain=True)
        em._process_and_publish_state(info, 1 << 12, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Verwarmen (Voorverwarmen)", retain=True)

    def test_a_number_at_exactly_its_maximum_is_published(self):
        em = _make_em()
        info = self._entity_info(entity_type="number")
        em._process_and_publish_state(info, 100, "", self._metadata(minValue=0, maxValue=100))
        em.mqtt.publish.assert_any_call("nibe/state/100", "100", retain=True)
        self.assertNotIn(
            ("nibe/avail/100", "offline"),
            [c.args[:2] for c in em.mqtt.publish.call_args_list],
        )

    def test_select_and_sensor_labels_are_translated(self):
        em = _make_em()
        em._value_translations = {"Auto": "Automatisch"}
        select = self._entity_info(point_id=101, entity_type="select")
        select["value_mapping"] = {0: "Auto", 1: "Manual"}
        sensor = self._entity_info(point_id=102, entity_type="sensor")
        sensor["value_mapping"] = {1: "Auto"}
        em._process_and_publish_state(select, 0, "", self._metadata())
        em._process_and_publish_state(sensor, 1, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/101", "Automatisch", retain=True)
        em.mqtt.publish.assert_any_call("nibe/state/102", "Automatisch", retain=True)

    def test_a_value_outside_the_options_warns_once_per_point(self):
        """And it doesn't silence another point's out-of-range warning."""
        em = _make_em()
        select = self._entity_info(point_id=101, entity_type="select")
        select["value_mapping"] = {0: "Auto"}
        number = self._entity_info(point_id=103, entity_type="number")
        with self.assertLogs("nibe.entities", level="WARNING") as logs:
            em._process_and_publish_state(select, 5, "", self._metadata())
            em._process_and_publish_state(select, 5, "", self._metadata())
            em._process_and_publish_state(number, 500, "", self._metadata(minValue=0, maxValue=100))
        option_warnings = [m for m in logs.output if "not one of its select options" in m]
        self.assertEqual(len(option_warnings), 1)
        self.assertTrue(
            any("Point 103" in m and "outside firmware range" in m for m in logs.output)
        )

    def test_a_selects_default_status_follows_its_value(self):
        """Its default is checked against its options: a 0 default that is
        one of them counts. A safety read-only point has no default."""
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS

        em = _make_em()
        meta = self._metadata(
            modbusRegisterType="MODBUS_HOLDING_REGISTER",
            minValue=0,
            maxValue=2,
            intDefaultValue=0,
        )
        select = self._entity_info(point_id=104, entity_type="select")
        select["value_mapping"] = {0: "Off", 1: "A", 2: "B"}
        em._process_and_publish_state(select, 2, "", meta)
        em._pub.update_default_status.assert_called_once_with(104, True)
        em._pub.update_default_status.reset_mock()
        safety = self._entity_info(point_id=min(SAFETY_READ_ONLY_POINTS), entity_type="select")
        safety["value_mapping"] = {0: "Off", 1: "A", 2: "B"}
        em._process_and_publish_state(safety, 2, "", meta)
        em._pub.update_default_status.assert_not_called()

    def test_point_2022_non_numeric_raw_value_falls_back_to_raw_string(self):
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        em._process_and_publish_state(info, "not-a-number", "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "not-a-number", retain=True)

    def test_point_1021_pv_panels_operating_mode_labels(self):
        """1021 uses the SG Ready four-state encoding (yozik04/nibe PR #325,
        an SMO S40 on 4.13.12); 10 and 40 observed in GitHub issue #29."""
        from nibe_entity_detection import mapping_status

        em = _make_em()
        info = self._entity_info(point_id=1021, entity_type="sensor")
        for raw, shown in ((10, "Normal"), (20, "Block"), (30, "Low price"), (40, "Boost")):
            em.mqtt.publish.reset_mock()
            em._process_and_publish_state(info, raw, "", self._metadata(), force=True)
            em.mqtt.publish.assert_any_call("nibe/state/1021", shown, retain=True)
        self.assertEqual(mapping_status(1021), "partial")

    def test_point_3097_protection_mode_labels(self):
        """3097 (Protection mode EB101): 0 reads Off on the controller; 1 is
        inferred from the defrost family. There is no value 2."""
        from nibe_entity_detection import mapping_status

        em = _make_em()
        info = self._entity_info(point_id=3097, entity_type="sensor")
        for raw, shown in ((0, "Off"), (1, "Active")):
            em.mqtt.publish.reset_mock()
            em._process_and_publish_state(info, raw, "", self._metadata(), force=True)
            em.mqtt.publish.assert_any_call("nibe/state/3097", shown, retain=True)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 2, "", self._metadata(), force=True)
        em.mqtt.publish.assert_any_call("nibe/state/3097", "2", retain=True)
        self.assertEqual(mapping_status(3097), "inferred")

    def test_point_3260_sg_ready_status_labels(self):
        """3260 (Operating mode SG Ready) under NIBE's own names for the four
        states, each switched through on an S1155 (GitHub issue #82)."""
        from nibe_entity_detection import detect_entity_type, mapping_status

        em = _make_em()
        info = self._entity_info(point_id=3260, entity_type="sensor")
        for raw, shown in (
            (10, "Normal"),
            (20, "Blocking"),
            (30, "Low price"),
            (40, "Overcapacity"),
        ):
            em.mqtt.publish.reset_mock()
            em._process_and_publish_state(info, raw, "", self._metadata(), force=True)
            em.mqtt.publish.assert_any_call("nibe/state/3260", shown, retain=True)
        self.assertEqual(mapping_status(3260), "confirmed")
        point = {
            "variableId": 3260,
            "title": "Operating mode (SG Ready)",
            "description": "",
            "metadata": {
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "variableSize": "u8",
                "minValue": 0,
                "maxValue": 0,
                "unit": "",
            },
        }
        self.assertEqual(detect_entity_type(point)[0], "sensor")

    def test_point_2022_reference_dump_value_decodes_to_cooling_running(self):
        """The reference dump's real value, 5242909 (0x50001D: bits 0, 2, 3,
        4, 20, 22), was read while 56150 reported 2 = Cooling. Decoded by the
        bitfield alone — 2022 has no VALUE_MAPPINGS entry, as its value is
        not an enum."""
        from nibe_entity_detection import get_value_mapping

        self.assertIsNone(get_value_mapping(2022, {}))
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        em._process_and_publish_state(info, 5242909, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Cooling (Running)", retain=True)

    def test_point_2022_idle_when_no_mode_bits_set(self):
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        em._process_and_publish_state(info, 0, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Idle", retain=True)

    def test_point_2022_compressor_starting_no_running_bit(self):
        """bit4 set without bit2 -> 'Starting', not 'Running'."""
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = (1 << 12) | (1 << 4)
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Heating (Starting)", retain=True)

    def test_point_2022_mode_active_no_compressor_bits_is_preheating(self):
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = 1 << 13  # Hot water mode, no compressor bits
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Hot water (Preheating)", retain=True)

    def test_point_2022_multiple_modes_combined_with_plus(self):
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = (1 << 13) | (1 << 12) | (1 << 2) | (1 << 4)  # Hot water + Heating, running
        em._process_and_publish_state(info, v, "", self._metadata())
        published = [
            c.args[1] for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/2022"
        ]
        self.assertEqual(len(published), 1)
        self.assertIn("Hot water", published[0])
        self.assertIn("Heating", published[0])
        self.assertIn("+", published[0])
        self.assertIn("(Running)", published[0])

    def test_point_2022_cooling_mode_bit20(self):
        """mutants 172-175: bit 20 -> 21 / label text corruption. Bit 20
        alone (no compressor bits) must decode to 'Cooling (Preheating)'.
        With the mutant's key renamed to 21, bit 20 matches nothing and
        the whole thing falls through to 'Idle' instead."""
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = 1 << 20
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Cooling (Preheating)", retain=True)

    def test_point_2022_hot_water_boost_mode_bit14(self):
        """mutants 176-179: bit 14 -> 15 / label text corruption. Bit 14
        alone must decode to 'Hot water boost (Preheating)'. With the
        mutant's key renamed to 15, bit 14 matches nothing and the result
        falls through to 'Idle'."""
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = 1 << 14
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call(
            "nibe/state/2022", "Hot water boost (Preheating)", retain=True
        )

    def test_point_2471_heat_pump_type_adds_the_compressor_size(self):
        """The type's label is the series; point 2472 gives the size, so an
        S2125 reading a size of 12 shows "S2125-12" and one with no size
        read yet the series alone."""
        em = _make_em()
        info = self._entity_info(point_id=2471, entity_type="sensor")
        info["value_mapping"] = {17: "S2125", 21: "F2040/F2050"}
        meta = self._metadata(variable_size="u8")
        em.bulk_data = {}
        em._process_and_publish_state(info, 17, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/2471", "S2125", retain=True)
        em.bulk_data = {2472: {"raw_value": 12}}
        em._process_and_publish_state(info, 17, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/2471", "S2125-12", retain=True)
        em.bulk_data = {2472: {"raw_value": 6}}
        em._process_and_publish_state(info, 21, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/2471", "F2040/F2050-6", retain=True)

    def test_point_661_compressor_restrictions_lists_the_named_limits(self):
        """661 is a bitmask of limits: no bit reads "No limitations", each
        set bit its name, in bit order, comma-separated."""
        em = _make_em()
        info = self._entity_info(point_id=661, entity_type="sensor")
        for raw, expected in (
            (0, "No limitations"),
            (1, "Inverter"),
            (1 | 4 | 16384, "Inverter, High phase current, External power limiting"),
            (
                2 | 32 | 2048,
                "Low brine temperature, Low evaporator temperature, Low pressure frost protection",
            ),
        ):
            em._process_and_publish_state(info, raw, "", self._metadata(variable_size="u32"))
            em.mqtt.publish.assert_any_call("nibe/state/661", expected, retain=True)

    def test_point_661_bits_without_a_name_show_as_a_number(self):
        """Bits 8, 64 and 512 are named in some firmware lists and not in
        others, so they have no name: alone they show as the number, beside
        a named limit they follow it."""
        em = _make_em()
        info = self._entity_info(point_id=661, entity_type="sensor")
        meta = self._metadata(variable_size="u32")
        em._process_and_publish_state(info, 8, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/661", "8", retain=True)
        em._process_and_publish_state(info, 1 | 8 | 64, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/661", "Inverter, 72", retain=True)

    def test_point_661_labels_are_translated_one_by_one(self):
        em = _make_em()
        em._value_translations = {
            "Inverter": "Omvormer",
            "High phase current": "Hoge fasestroom",
            "No limitations": "Geen beperkingen",
        }
        info = self._entity_info(point_id=661, entity_type="sensor")
        meta = self._metadata(variable_size="u32")
        em._process_and_publish_state(info, 1 | 4, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/661", "Omvormer, Hoge fasestroom", retain=True)
        em._process_and_publish_state(info, 0, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/661", "Geen beperkingen", retain=True)

    def test_point_2022_multiple_modes_exact_join_separator(self):
        """mutant 221: ' + '.join(modes) -> 'XX + XX'.join(modes). The
        existing 'combined_with_plus' test only checks assertIn('+', ...),
        which the mutant's separator ('XX + XX') also satisfies (it still
        contains a '+'). This test pins the full expected string —
        independently constructed from the known dict iteration order
        (20, 14, 13, 12) — so only the exact ' + ' separator passes."""
        em = _make_em()
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = (1 << 13) | (1 << 12) | (1 << 2) | (1 << 4)  # Hot water + Heating, running
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call(
            "nibe/state/2022", "Hot water + Heating (Running)", retain=True
        )

    def test_point_2022_translates_each_component_when_configured(self):
        """This point used to assign raw English literals straight to
        state_value, bypassing self._value_translations entirely — unlike
        every other sensor/select state in this method, which falls back
        to translated text via that same dict. Each piece (mode label and
        compressor state) must be translated independently and composed
        afterwards, since the translation table is keyed by single English
        words, not by the full "X + Y (Z)" sentence this point composes."""
        em = _make_em()
        em._value_translations = {
            "Heating": "Verwarmen",
            "Hot water": "Warm water",
            "Running": "Draait",
            "Preheating": "Voorverwarmen",
            "Idle": "Inactief",
        }
        info = self._entity_info(point_id=2022, entity_type="sensor")

        v = (1 << 13) | (1 << 12) | (1 << 2) | (1 << 4)  # Hot water + Heating, running
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call(
            "nibe/state/2022", "Warm water + Verwarmen (Draait)", retain=True
        )

        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 1 << 12, "", self._metadata())  # Heating, preheating
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Verwarmen (Voorverwarmen)", retain=True)

        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 0, "", self._metadata())  # no mode bits set
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Inactief", retain=True)

    def test_point_2022_falls_back_to_english_for_untranslated_component(self):
        """A language whose translation table is missing one of this
        point's words (e.g. a newly-added language file not yet covering
        'Running') must still produce a usable, if partially English,
        state -- not crash or silently drop the whole value. Matches
        _value_translations.get(label, label)'s fallback used everywhere
        else in this method."""
        em = _make_em()
        em._value_translations = {"Heating": "Verwarmen"}  # "Running" deliberately absent
        info = self._entity_info(point_id=2022, entity_type="sensor")
        v = (1 << 12) | (1 << 2) | (1 << 4)  # Heating, running
        em._process_and_publish_state(info, v, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/2022", "Verwarmen (Running)", retain=True)

    # -- select / sensor value-mapping ----------------------------------------

    def test_select_mapped_value_shows_label(self):
        em = _make_em()
        info = self._entity_info(
            point_id=555, entity_type="select", point_data={"description": "0 = Off, 1 = Auto"}
        )
        with patch("nibe_entity_manager.get_value_mapping", return_value={0: "Off", 1: "Auto"}):
            em._process_and_publish_state(info, 1, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/555", "Auto", retain=True)

    def test_select_unmapped_value_publishes_unavailable(self):
        """A raw value that isn't one of the select's options (e.g. firmware
        added an enum value our table lacks): HA rejects such a state with a
        warning every poll and keeps showing the last value, so it is
        published unavailable instead — like an out-of-range number."""
        em = _make_em()
        info = self._entity_info(point_id=555, entity_type="select")
        with patch("nibe_entity_manager.get_value_mapping", return_value={0: "Off", 1: "Auto"}):
            em._process_and_publish_state(info, 99, "", self._metadata())
        topics = [(c.args[0], c.args[1]) for c in em.mqtt.publish.call_args_list]
        self.assertIn((info["availability_topic"], "offline"), topics)
        self.assertNotIn(("nibe/state/555", "99"), topics)

    def test_sensor_with_mapping_shows_label(self):
        em = _make_em()
        info = self._entity_info(point_id=556, entity_type="sensor")
        with patch("nibe_entity_manager.get_value_mapping", return_value={10: "Heating"}):
            em._process_and_publish_state(info, 10, "", self._metadata())
        em.mqtt.publish.assert_any_call("nibe/state/556", "Heating", retain=True)

    def test_sensor_without_mapping_applies_divisor(self):
        em = _make_em()
        info = self._entity_info(point_id=557, entity_type="sensor")
        with patch("nibe_entity_manager.get_value_mapping", return_value=None):
            em._process_and_publish_state(info, 205, "", self._metadata(divisor=10))
        em.mqtt.publish.assert_any_call("nibe/state/557", "20.5", retain=True)

    # -- publish gating ----------------------------------------------------

    def test_missing_state_topic_logs_and_skips_publish(self):
        """An entity_info missing state_topic must not crash — logs a
        warning and skips the state publish (availability is still sent)."""
        em = _make_em()
        info = self._entity_info(entity_type="switch", state_topic=None)
        em._process_and_publish_state(info, 1, "", self._metadata())
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/100"]
        self.assertEqual(state_calls, [])

    def test_unchanged_value_not_republished(self):
        """Calling twice in immediate succession with the same value must
        only publish the state once: an unchanged value isn't sent again."""
        em = _make_em()
        info = self._entity_info(point_id=222, entity_type="sensor")
        em._process_and_publish_state(info, 100, "", self._metadata(divisor=1))
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 100, "", self._metadata(divisor=1))
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/222"]
        self.assertEqual(state_calls, [])

    def test_force_true_always_republishes(self):
        em = _make_em()
        info = self._entity_info(point_id=223, entity_type="sensor")
        em._process_and_publish_state(info, 100, "", self._metadata(divisor=1))
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 100, "", self._metadata(divisor=1), force=True)
        em.mqtt.publish.assert_any_call("nibe/state/223", "100", retain=True)

    def test_last_states_updated_after_publish(self):
        em = _make_em()
        info = self._entity_info(point_id=224, entity_type="switch")
        em._process_and_publish_state(info, 1, "", self._metadata())
        self.assertEqual(em.last_states[224], "1")

    def test_a_sent_state_is_recorded_for_its_own_point(self):
        """Sending point A's state must not count as sending B's: B's
        unchanged state after a reconnect is still resent."""
        em = _make_em()
        info_a = self._entity_info(point_id=301, entity_type="sensor")
        info_b = self._entity_info(point_id=302, entity_type="sensor")
        meta = self._metadata(divisor=1, change=1)
        em._process_and_publish_state(info_b, 50, "", meta)
        em._state_sent.clear()  # what a reconnect does (resubscribe_all)
        em._process_and_publish_state(info_a, 999, "", meta)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info_b, 50, "", meta)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/302"]
        self.assertEqual([c.args[1] for c in state_calls], ["50"])


class TestProcessAndPublishStateProperties(unittest.TestCase):
    """Hypothesis property tests for _process_and_publish_state.

    Key invariants that must hold across all entity types and all raw values:

      1. availability_topic always published 'online' for non-sentinel values
      2. availability_topic published 'offline' for the s16 sentinel (-32768)
      3. binary_sensor state is always 'ON' or 'OFF' — never a numeric string
      4. state_topic payload is always a string (never int, float, None)

    These are the invariants most likely to be broken by a future change that
    adds a new entity type or special-case decoding without updating the
    sentinel check, binary_sensor dispatch, or divisor path.
    """

    _ENTITY_TYPES: ClassVar[list] = [
        "sensor",
        "switch",
        "binary_sensor",
        "number",
        "select",
        "time",
    ]

    def _entity_info(self, point_id=100, entity_type="sensor"):
        return {
            "point_id": point_id,
            "entity_type": entity_type,
            "state_topic": f"nibe/state/{point_id}",
            "availability_topic": f"nibe/avail/{point_id}",
            "point_data": {"entity_type": entity_type, "entity_category": "diagnostic"},
            "value_mapping": None,
        }

    def _em(self):
        """An EntityManager whose publisher answers a republish (a binary
        sensor seeing a value other than 0/1 becomes a sensor) the way the
        real one does: a sensor entity_info carrying its point."""
        em = _make_em()

        def republish(point, _bulk_data):
            info = self._entity_info(entity_type=point["entity_type"])
            info["state_topic"] = f"nibe/{point['entity_type']}/state/100"
            info["point_data"] = point
            return info

        em._pub.publish_entity_discovery.side_effect = republish
        return em

    def _metadata(self, **kw):
        m = {
            "variableSize": "u8",
            "divisor": 1,
            "change": 0,
            "decimal": 0,
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "minValue": 0,
            "maxValue": 100,
        }
        m.update(kw)
        return m

    def test_a_label_state_also_reports_its_raw_number(self):
        """A select, a mapped sensor and the status bitfield 2022 show a
        label, so the publisher is told the number behind it — on every poll,
        also when two values share a label and the state doesn't change. A
        number, a switch, a binary sensor or an unmapped sensor shows the
        number already and isn't."""
        em = self._em()
        meta = self._metadata(modbusRegisterType="MODBUS_HOLDING_REGISTER", maxValue=10)
        select = self._entity_info(entity_type="select")
        select["value_mapping"] = {0: "Off", 2: "Comfort", 3: "Comfort"}
        em._process_and_publish_state(select, 2, "", meta)
        em._process_and_publish_state(select, 3, "", meta)
        self.assertEqual(
            [c.args for c in em._pub.update_raw_value.call_args_list],
            [(100, 2), (100, 3)],
        )
        em._pub.update_raw_value.reset_mock()
        mapped = self._entity_info(entity_type="sensor")
        mapped["value_mapping"] = {10: "Off", 30: "Active"}
        em._process_and_publish_state(mapped, 30, "", self._metadata())
        self.assertEqual(em._pub.update_raw_value.call_args.args, (100, 30))
        em._pub.update_raw_value.reset_mock()
        em._process_and_publish_state(
            self._entity_info(point_id=2022), 1 << 12, "", self._metadata(maxValue=2**30)
        )
        self.assertEqual(em._pub.update_raw_value.call_args.args, (2022, 1 << 12))
        em._pub.update_raw_value.reset_mock()
        em._process_and_publish_state(
            self._entity_info(point_id=661), 5, "", self._metadata(maxValue=0)
        )
        self.assertEqual(em._pub.update_raw_value.call_args.args, (661, 5))
        em._pub.update_raw_value.reset_mock()
        for kind in ("number", "switch", "binary_sensor"):
            em._process_and_publish_state(self._entity_info(entity_type=kind), 1, "", meta)
        em._process_and_publish_state(self._entity_info(), 1, "", self._metadata())
        em._pub.update_raw_value.assert_not_called()

    def test_number_reports_whether_it_differs_from_its_default(self):
        """Every value of a number setting with a meaningful default tells
        the publisher whether it differs from it (the tile's live
        default_status); a sensor, or a number without one, doesn't."""
        em = _make_em()
        meta = self._metadata(
            modbusRegisterType="MODBUS_HOLDING_REGISTER",
            minValue=50,
            maxValue=350,
            intDefaultValue=200,
        )
        number = self._entity_info(entity_type="number")
        em._process_and_publish_state(number, 200, "", meta)
        em._process_and_publish_state(number, 215, "", meta)
        self.assertEqual(
            [c.args for c in em._pub.update_default_status.call_args_list],
            [(100, False), (100, True)],
        )
        em._pub.update_default_status.reset_mock()
        switch_meta = self._metadata(
            modbusRegisterType="MODBUS_HOLDING_REGISTER", minValue=0, maxValue=1, intDefaultValue=0
        )
        em._process_and_publish_state(self._entity_info(entity_type="switch"), 1, "", switch_meta)
        self.assertEqual(em._pub.update_default_status.call_args.args, (100, True))
        em._pub.update_default_status.reset_mock()
        em._process_and_publish_state(self._entity_info(entity_type="sensor"), 215, "", meta)
        em._process_and_publish_state(number, 215, "", self._metadata())
        em._pub.update_default_status.assert_not_called()

    @given(
        entity_type=st.sampled_from(_ENTITY_TYPES),
        # Excludes the u8 sentinel (255) of _metadata's variableSize; the
        # s16 one (-32768) is outside the range anyway.
        raw_value=st.integers(min_value=-32767, max_value=32767).filter(lambda v: v != 255),
    )
    @example(entity_type="sensor", raw_value=0)
    @example(entity_type="binary_sensor", raw_value=0)
    @example(entity_type="switch", raw_value=1)
    @example(entity_type="time", raw_value=9015)  # 02:30:00
    @example(entity_type="number", raw_value=50)
    def test_non_sentinel_always_publishes_online_availability(self, entity_type, raw_value):
        """For any non-sentinel value the entity ends up 'online', sent once
        — except a number outside its declared range, which is unavailable.
        Checked on the entity's current topic: a binary sensor reporting
        neither 0 nor 1 is reclassified, and gets a new one. Regression
        guard: a new entity type added without updating the sentinel check
        would skip the online publish."""
        # A binary sensor reporting neither 0 nor 1 is reclassified, which
        # rebuilds the entity from the (here mocked) publisher — covered by
        # the reclassification tests instead.
        assume(entity_type != "binary_sensor" or raw_value in (0, 1))
        em = _make_em()
        info = self._entity_info(entity_type=entity_type)
        metadata = self._metadata()
        with patch("nibe_entity_manager.get_value_mapping", return_value=None):
            em._process_and_publish_state(info, raw_value, "", metadata)
        topic = info["availability_topic"]
        avail = [c.args[1] for c in em.mqtt.publish.call_args_list if c.args[0] == topic]
        lo, hi = metadata.get("minValue"), metadata.get("maxValue")
        out_of_range = (
            info["entity_type"] == "number"
            and lo is not None
            and hi is not None
            and lo != hi
            and not lo <= raw_value <= hi
        )
        expected = "offline" if out_of_range else "online"
        self.assertEqual(avail, [expected], f"entity_type={entity_type!r}, raw={raw_value}")

    @given(entity_type=st.sampled_from(_ENTITY_TYPES))
    @example(entity_type="sensor")
    @example(entity_type="binary_sensor")
    @example(entity_type="switch")
    def test_s16_sentinel_publishes_offline_availability(self, entity_type):
        """The s16 sentinel value (-32768) must publish 'offline' for all
        entity types — the sentinel means the sensor is disconnected."""
        em = _make_em()
        info = self._entity_info(entity_type=entity_type)
        em._process_and_publish_state(info, -32768, "", self._metadata(variableSize="s16"))
        avail_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/avail/100"]
        self.assertTrue(avail_calls, "Sentinel value must still publish to availability topic")
        # The LAST availability publish must be 'offline'
        self.assertEqual(
            avail_calls[-1].args[1], "offline", "Sentinel value must publish 'offline'"
        )

    @given(raw_value=st.integers(min_value=-32767, max_value=32767))
    @example(raw_value=0)
    @example(raw_value=1)
    @example(raw_value=255)
    def test_binary_sensor_state_always_on_or_off(self, raw_value):
        """binary_sensor state must always be 'ON' or 'OFF' — never a
        numeric string.  This is an HA protocol requirement: binary_sensor
        entities must report ON/OFF, not 0/1."""
        em = self._em()
        info = self._entity_info(entity_type="binary_sensor")
        em._process_and_publish_state(info, raw_value, "", self._metadata())
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/100"]
        if state_calls:
            state = state_calls[-1].args[1]
            # An empty payload is the sentinel-triggered retained-state
            # clear (raw_value == 255, this class's u8 sentinel), not a
            # real binary_sensor value -- it's exempt from the ON/OFF
            # requirement by design.
            if state != "":
                self.assertIn(
                    state, ("ON", "OFF"), f"binary_sensor state {state!r} is not ON or OFF"
                )

    @given(
        entity_type=st.sampled_from(_ENTITY_TYPES),
        raw_value=st.integers(min_value=-32767, max_value=32767),
    )
    def test_state_payload_always_string(self, entity_type, raw_value):
        """State topic payload must always be a str — paho MQTT requires
        string payloads, and HA's MQTT integration expects string values."""
        em = self._em()
        info = self._entity_info(entity_type=entity_type)
        with patch("nibe_entity_manager.get_value_mapping", return_value=None):
            em._process_and_publish_state(info, raw_value, "", self._metadata())
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/100"]
        for call in state_calls:
            self.assertIsInstance(
                call.args[1], str, f"state payload {call.args[1]!r} is not a string"
            )

    @given(raw_value=st.integers(min_value=-100_000, max_value=100_000))
    @example(raw_value=0)  # 00:00:00 — midnight
    @example(raw_value=3600)  # 01:00:00 — hour boundary (kills secs // 3601 mutants)
    @example(raw_value=3660)  # 01:01:00 — minute boundary (kills % 3601 mutants)
    @example(raw_value=86400)  # 00:00:00 — wraps exactly one day forward
    @example(raw_value=86399)  # 23:59:00 — last minute before the wrap
    @example(raw_value=-3600)  # negative raw_value must still wrap into 0..86399
    def test_time_hhmmss_decoding_invariants(self, raw_value):
        """'time' entity_type decoding (secs = raw_value % 86400, then
        secs // 3600 : (secs % 3600) // 60 : 00) must hold for any raw_value:
        the emitted string is always HH:MM:00 with 0 <= HH <= 23 and
        0 <= MM <= 59, and it must match Python's own reference computation
        of the same formula — not just "looks like a time string"."""
        em = _make_em()
        info = self._entity_info(entity_type="time")
        # variableSize must be realistic for a seconds-since-midnight
        # register (up to 86399, never fits u8/s16/u16) -- the class
        # default of "u8" has a sentinel of 255, which collides with this
        # test's own -100_000..100_000 raw_value range and made the test
        # flaky (raw_value == 255 hit the sentinel branch, which publishes
        # 'offline' and skips the state publish this test asserts on).
        em._process_and_publish_state(info, raw_value, "", self._metadata(variableSize="s32"))
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/100"]
        self.assertTrue(state_calls, "time entity_type produced no state publish")
        state = state_calls[-1].args[1]

        secs = raw_value % 86400
        expected = f"{secs // 3600:02d}:{(secs % 3600) // 60:02d}:00"
        self.assertEqual(state, expected)

        hh, mm, ss = state.split(":")
        self.assertTrue(0 <= int(hh) <= 23, f"hour {hh!r} out of range")
        self.assertTrue(0 <= int(mm) <= 59, f"minute {mm!r} out of range")
        self.assertEqual(ss, "00")


class TestChangeMetadataIsNoPublishThreshold(unittest.TestCase):
    """The firmware's 'change' metadata doesn't affect which states are
    published: every changed value goes out and an unchanged one doesn't.

    Point 1708 (Calculated supply climate system 1) is the reference:
      divisor=10, change=5, decimal=1, unit="°C".
    """

    def _entity_info(self, point_id=1708):
        return {
            "point_id": point_id,
            "entity_type": "sensor",
            "state_topic": f"nibe/state/{point_id}",
            "availability_topic": f"nibe/avail/{point_id}",
            "point_data": {},
        }

    def _metadata(self, change=5, divisor=10):
        return {"variableSize": "s16", "divisor": divisor, "change": change}

    @example(first=200, change=10)  # S2125 point 1708
    @example(first=228, change=10)  # S2125 point 4 (BT1 outdoor)
    @given(
        first=st.integers(min_value=0, max_value=10000),
        change=st.integers(min_value=1, max_value=50),
    )
    def test_same_value_is_not_published_again(self, first, change):
        """A second publish with the same raw value is suppressed."""
        em = _make_em()
        em.bulk_interval = 0
        info = self._entity_info()
        meta = self._metadata(change=change, divisor=1)
        em._process_and_publish_state(info, first, "", meta)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, first, "", meta)  # identical value
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1708"]
        self.assertEqual(
            state_calls, [], f"Identical value with change {change}: must be suppressed"
        )

    @example(first=200, second=201, change=5)  # S2125 point 1708: less than 'change'
    @example(first=228, second=234, change=5)  # S2125 point 4 (BT1 outdoor): more than 'change'
    @given(
        first=st.integers(min_value=0, max_value=9000),
        second=st.integers(min_value=0, max_value=10000),
        change=st.integers(min_value=1, max_value=50),
    )
    def test_changed_value_is_published_whatever_change_says(self, first, second, change):
        """A second publish fires for any difference, smaller than 'change' too."""
        assume(second != first)
        em = _make_em()
        em.bulk_interval = 0
        info = self._entity_info()
        meta = self._metadata(change=change)
        em._process_and_publish_state(info, first, "", meta)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, second, "", meta)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1708"]
        self.assertGreater(
            len(state_calls), 0, f"Δ{abs(second - first)} with change {change}: publish must fire"
        )

    def test_zero_change_publishes_changes_only(self):
        """change=0 (most points) counts any change, but an unchanged value
        isn't sent again: the state is retained, and with menus mode's ~900
        entities the repeats were hundreds of identical messages a poll."""
        em = _make_em()
        em.bulk_interval = 0
        info = self._entity_info()
        meta = self._metadata(change=0)
        em._process_and_publish_state(info, 100, "", meta)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 100, "", meta)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1708"]
        self.assertEqual(state_calls, [], "change=0: an unchanged value must not be sent again")
        em._process_and_publish_state(info, 101, "", meta)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1708"]
        self.assertEqual(len(state_calls), 1)

    def test_every_real_change_is_published_whatever_change_says(self):
        """'change' is a setting's step, not a publish threshold: the
        controller shows the THS-10 (change 5, divisor 10) in 0.1 °C steps,
        so Home Assistant gets every one of them."""
        em = _make_em()
        em.bulk_interval = 0
        info = self._entity_info()
        meta = self._metadata(change=5)
        for raw in (203, 204, 205, 206, 207, 208):
            em.mqtt.publish.reset_mock()
            em._process_and_publish_state(info, raw, "", meta)
            em.mqtt.publish.assert_any_call("nibe/state/1708", str(raw / 10), retain=True)

    def test_missing_change_field_still_publishes(self):
        """Metadata without a 'change' key must not raise KeyError."""
        em = _make_em()
        em.bulk_interval = 0
        info = self._entity_info()
        meta = {"variableSize": "s16", "divisor": 10}  # no 'change' key
        em._process_and_publish_state(info, 100, "", meta)
        em.mqtt.publish.reset_mock()
        em._process_and_publish_state(info, 101, "", meta)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1708"]
        self.assertGreater(len(state_calls), 0)


class TestPublishDeviceModesEarlyReturn(unittest.TestCase):
    """_publish_device_modes returns early when api_consecutive_failures > 0."""

    def test_returns_early_on_api_failure(self):
        from nibe_ha_integration import _publish_device_modes

        em = MagicMock()
        pub = MagicMock()
        em.api_consecutive_failures = 1
        _publish_device_modes(em, pub)
        pub.publish_device_modes.assert_not_called()


class TestUpdateEntityStateButtonEarlyReturn(unittest.TestCase):
    """_update_entity_state returns early for button entities (just publishes online)."""

    def test_button_publishes_online_and_returns(self):
        em = _make_em()
        entity_info = {
            "point_id": 100,
            "entity_type": "button",
            "availability_topic": "nibe/avail/100",
            "state_topic": "nibe/state/100",
            "command_topic": None,
            "point_data": {},
        }
        em.bulk_data[100] = {
            "raw_value": 0,
            "string_value": "",
            "is_ok": True,
            "metadata": {},
            "title": "Test",
        }
        em._update_entity_state(entity_info)
        em.mqtt.publish.assert_called_once_with("nibe/avail/100", "online", retain=True)


class TestUpdateEntityStateNoValueMappingsDivisorPath(unittest.TestCase):
    """_update_entity_state falls through to divisor path when no value_mappings."""

    def test_no_value_mappings_uses_divisor(self):
        em = _make_em()
        entity_info = {
            "point_id": 200,
            "entity_type": "number",
            "availability_topic": "nibe/avail/200",
            "state_topic": "nibe/state/200",
            "command_topic": None,
            "point_data": {},
        }
        em.bulk_data[200] = {
            "raw_value": 250,
            "string_value": "",
            "is_ok": True,
            "metadata": {"variableSize": "s16", "divisor": 10},
            "title": "Test",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/200"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "25")

    def test_divisor_key_absent_defaults_to_one(self):
        """metadata entirely missing 'divisor' must default to 1 (raw value
        unscaled) — a wrong default (e.g. 2) would silently halve every
        number/sensor state value for firmware that omits the field."""
        em = _make_em()
        entity_info = {
            "point_id": 201,
            "entity_type": "number",
            "availability_topic": "nibe/avail/201",
            "state_topic": "nibe/state/201",
            "command_topic": None,
            "point_data": {},
        }
        em.bulk_data[201] = {
            "raw_value": 250,
            "string_value": "",
            "is_ok": True,
            "metadata": {"variableSize": "s16"},
            "title": "Test",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/201"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "250")

    def _active_entity(self, em, entity_info):
        from contextlib import contextmanager

        @contextmanager
        def ctx():
            em.active_entities_by_id[entity_info["point_id"]] = entity_info
            em.mqtt_enabled_points.add(entity_info["point_id"])
            try:
                yield
            finally:
                em.active_entities_by_id.pop(entity_info["point_id"], None)
                em.mqtt_enabled_points.discard(entity_info["point_id"])

        return ctx()


class TestUpdateEntityStateMissingStateTopicWarningDedup(unittest.TestCase):
    """A point with no state_topic must warn once (not on every poll) —
    dedup tracked via self._missing_state_topic_warned."""

    def _entity_info(self, point_id):
        return {
            "point_id": point_id,
            "entity_type": "sensor",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": None,  # deliberately missing
            "command_topic": None,
            "point_data": {},
        }

    def _bulk(self, point_id):
        return {
            "raw_value": 5,
            "string_value": "",
            "is_ok": True,
            "metadata": {"variableSize": "s16", "divisor": 1},
            "title": "Test",
        }

    def test_first_occurrence_warns_and_is_recorded(self):
        em = _make_em()
        point_id = 500
        entity_info = self._entity_info(point_id)
        em.bulk_data[point_id] = self._bulk(point_id)
        with self.assertLogs("nibe.entities", level="WARNING") as cm:
            em.active_entities_by_id[point_id] = entity_info
            em.mqtt_enabled_points.add(point_id)
            em._update_entity_state(entity_info)
        self.assertTrue(any("no state_topic" in m for m in cm.output))
        self.assertIn(point_id, em._missing_state_topic_warned)

    def test_second_occurrence_does_not_re_warn(self):
        em = _make_em()
        point_id = 501
        entity_info = self._entity_info(point_id)
        em.bulk_data[point_id] = self._bulk(point_id)
        em.active_entities_by_id[point_id] = entity_info
        em.mqtt_enabled_points.add(point_id)
        em._update_entity_state(entity_info)  # first call: warns
        with self.assertNoLogs("nibe.entities", level="WARNING"):
            em._update_entity_state(entity_info)  # second call: must not re-warn

    def test_button_does_not_warn(self):
        """A button has no state_topic by design (build_button_config), so
        the warning was noise: "Point 3478 (button): no state_topic — cannot
        publish state" after every press. Only its availability is
        published, no state."""
        em = _make_em()
        point_id = 502
        entity_info = {**self._entity_info(point_id), "entity_type": "button"}
        em.bulk_data[point_id] = self._bulk(point_id)
        em.active_entities_by_id[point_id] = entity_info
        em.mqtt_enabled_points.add(point_id)
        with self.assertNoLogs("nibe.entities", level="WARNING"):
            em._update_entity_state(entity_info)
        self.assertNotIn(point_id, em._missing_state_topic_warned)
        topics = [c.args[0] for c in em.mqtt.publish.call_args_list]
        self.assertEqual(topics, [f"nibe/avail/{point_id}"])


class TestButtonWithoutStateTopicInTheStatePublisher(unittest.TestCase):
    """The publisher itself, reached without the early return for buttons
    (a republish), must not warn about the state topic a button never has."""

    def test_a_button_does_not_warn_but_a_sensor_does(self):
        em = _make_em()
        meta = {"variableSize": "s16", "divisor": 1, "change": 0}
        for entity_type, warns in (("button", False), ("sensor", True)):
            with self.subTest(entity_type=entity_type):
                info = {
                    "point_id": 610,
                    "entity_type": entity_type,
                    "availability_topic": "nibe/avail/610",
                    "state_topic": None,
                    "point_data": {},
                }
                em._missing_state_topic_warned.discard(610)
                if warns:
                    with self.assertLogs("nibe.entities", level="WARNING"):
                        em._process_and_publish_state(info, 5, "", meta)
                    self.assertIn(610, em._missing_state_topic_warned)
                else:
                    with self.assertNoLogs("nibe.entities", level="WARNING"):
                        em._process_and_publish_state(info, 5, "", meta)
                    self.assertNotIn(610, em._missing_state_topic_warned)

    def test_a_compressor_value_that_cannot_be_decoded_shows_as_its_number(self):
        em = _make_em()
        info = {
            "point_id": 661,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/661",
            "state_topic": "nibe/state/661",
            "point_data": {},
        }
        meta = {"variableSize": "u32", "divisor": 1, "change": 0}
        with patch("nibe_entity_manager.decode_compressor_limits", side_effect=ValueError):
            em._process_and_publish_state(info, 5, "", meta)
        em.mqtt.publish.assert_any_call("nibe/state/661", "5", retain=True)


class TestUpdateEntityStateAbsentNoPostWrite(unittest.TestCase):
    """When _post_write_active is False, a point missing from the bulk
    response is reported unavailable immediately but only disabled once it
    has been continuously absent for _ABSENT_GRACE_S.

    Disabling is destructive: it clears the retained discovery config, so
    Home Assistant deletes the entity and resets its history. A controller
    reboot or firmware update serves an incomplete point list for a while —
    observed on real hardware during a 4.13.12 update, where every
    cooling-related point (BT25 among them) vanished for about a minute
    across four polls and then returned. Disabling on the first miss deleted
    all of them and broke the dashboards referencing them."""

    def _entity_info(self, point_id=9999):
        return {
            "point_id": point_id,
            "entity_type": "sensor",
            "point_data": {},
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }

    def _absent_past_grace(self, em, entity_info):
        """Drive two absent polls far enough apart that the grace period has
        expired by the second one, which is where the disable happens."""
        import nibe_entity_manager as nem

        t0 = 1_700_000_000.0
        with patch("nibe_entity_manager.time.time", return_value=t0):
            em._update_entity_state(entity_info)
        with patch("nibe_entity_manager.time.time", return_value=t0 + nem._ABSENT_GRACE_S + 1):
            em._update_entity_state(entity_info)

    def test_absent_for_exactly_the_grace_period_is_disabled(self):
        import nibe_entity_manager as nem

        em = _make_em()
        em._window = None
        em.mqtt_enabled_points.add(9999)
        info = self._entity_info()
        t0 = 1_700_000_000.0
        with patch("nibe_entity_manager.time.time", return_value=t0):
            em._update_entity_state(info)
        with (
            patch("nibe_entity_manager.time.time", return_value=t0 + nem._ABSENT_GRACE_S),
            patch.object(em, "disable_entity") as disable,
        ):
            em._update_entity_state(info)
        disable.assert_called_once_with(9999, remove_from_wanted=False)

    def test_the_absence_is_logged_once(self):
        em = _make_em()
        em._window = None
        em.mqtt_enabled_points.add(9999)
        info = self._entity_info()
        t0 = 1_700_000_000.0
        with (
            self.assertLogs("nibe.entities", level="INFO") as logs,
            patch("nibe_entity_manager.time.time", return_value=t0),
        ):
            em._update_entity_state(info)  # the first absent poll says so
        self.assertEqual(sum("marking unavailable" in line for line in logs.output), 1)
        with (
            patch("nibe_entity_manager.time.time", return_value=t0 + 15),
            self.assertNoLogs("nibe.entities", level="INFO"),
        ):
            em._update_entity_state(info)

    def test_a_present_point_while_another_is_absent(self):
        em = _make_em()
        em._window = None
        em._absent_since[1234] = 1_700_000_000.0
        em.mqtt_enabled_points.add(9999)
        em.bulk_data[9999] = {"raw_value": 1, "string_value": "", "is_ok": True, "metadata": {}}
        em._update_entity_state(self._entity_info())
        self.assertIn(1234, em._absent_since)

    def test_disabling_an_absent_entity_forgets_its_absence(self):
        """A disabled entity isn't polled, so its point reappearing never
        cleared the absence record. Re-enabled later, the next brief absence
        was measured from that stale first miss and the entity was destroyed
        at once instead of after the grace period."""
        import nibe_entity_manager as nem

        em = _make_em()
        em._window = None
        point_id = 9999
        self._seed_point(em, point_id)
        em.mqtt_enabled_points.add(point_id)
        t0 = 1_700_000_000.0
        with patch("nibe_entity_manager.time.time", return_value=t0):
            em._update_entity_state(self._entity_info(point_id))  # first miss
        em.disable_entity(point_id)
        self.assertNotIn(point_id, em._absent_since)

        # Much later: re-enabled, and absent again for one poll.
        em.mqtt_enabled_points.add(point_id)
        later = t0 + nem._ABSENT_GRACE_S * 10
        with (
            patch("nibe_entity_manager.time.time", return_value=later),
            patch.object(em, "disable_entity") as mock_disable,
        ):
            em._update_entity_state(self._entity_info(point_id))
        mock_disable.assert_not_called()

    def test_absent_point_is_not_disabled_immediately(self):
        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        with patch.object(em, "disable_entity") as mock_disable:
            em._update_entity_state(self._entity_info(point_id))
        mock_disable.assert_not_called()

    def test_absent_point_is_published_unavailable_immediately(self):
        """Honest and non-destructive: HA shows it unavailable and keeps the
        entity, its history, and every reference to it."""
        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        em._update_entity_state(self._entity_info(point_id))
        em.mqtt.publish.assert_any_call(f"nibe/avail/{point_id}", "offline", retain=True)

    def test_absent_point_is_disabled_once_the_grace_period_elapses(self):
        import nibe_entity_manager as nem

        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        info = self._entity_info(point_id)

        t0 = 1_700_000_000.0
        with patch("nibe_entity_manager.time.time", return_value=t0):
            em._update_entity_state(info)
        with (
            patch("nibe_entity_manager.time.time", return_value=t0 + nem._ABSENT_GRACE_S + 1),
            patch.object(em, "disable_entity") as mock_disable,
        ):
            em._update_entity_state(info)
        mock_disable.assert_called_once_with(point_id, remove_from_wanted=False)

    def test_reappearing_within_grace_resets_the_absence_clock(self):
        """A point that comes back must not carry its old absence forward, or
        a second brief gap would disable it almost immediately."""
        import nibe_entity_manager as nem

        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        info = self._entity_info(point_id)

        t0 = 1_700_000_000.0
        with patch("nibe_entity_manager.time.time", return_value=t0):
            em._update_entity_state(info)
        self.assertIn(point_id, em._absent_since)

        # Point returns.
        em.bulk_data[point_id] = {
            "raw_value": 1,
            "string_value": "",
            "is_ok": True,
            "metadata": {"divisor": 1},
        }
        with patch("nibe_entity_manager.time.time", return_value=t0 + 10):
            em._update_entity_state(info)
        self.assertNotIn(point_id, em._absent_since)

        # Absent again, just after the original grace window would have
        # expired. The clock restarted, so this must not disable it.
        del em.bulk_data[point_id]
        with (
            patch("nibe_entity_manager.time.time", return_value=t0 + nem._ABSENT_GRACE_S + 5),
            patch.object(em, "disable_entity") as mock_disable,
        ):
            em._update_entity_state(info)
        mock_disable.assert_not_called()

    def _seed_point(self, em, point_id=9999):
        em.all_points_by_id[point_id] = {
            "variableId": point_id,
            "display_title": f"Point {point_id}",
            "entity_type": "sensor",
            "entity_category": "diagnostic",
            "is_writable": False,
            "is_dynamic": False,
            "metadata": {},
        }

    def test_grace_disable_deindexes_and_tells_the_card(self):
        """After the grace period the firmware no longer serves the point, so
        it must stop being presented as one that exists: removed from
        all_points_by_id, its per-point card metadata cleared and a fresh
        point_list published — same cleanup as a dynamic disappearance."""
        from nibe_mqtt_publisher import BrowserTopic

        em = _make_em()
        em._window = None
        point_id = 9999
        self._seed_point(em, point_id)
        em.mqtt_enabled_points.add(point_id)
        with patch.object(em, "_persist_wanted_points"):
            em._wanted_points.add(point_id)
            self._absent_past_grace(em, self._entity_info(point_id))

        self.assertNotIn(point_id, em.all_points_by_id)
        em.mqtt.publish.assert_any_call(
            BrowserTopic.META_TEMPLATE.format(id=point_id), "", retain=True
        )
        published = em._pub.publish_point_list.call_args.args[0]
        self.assertNotIn(point_id, published)
        # all_metadata as well (once per poll): a stale discovery-time copy
        # reaching a freshly loaded card after point_list would otherwise add
        # the point back.
        em._flush_point_catalog()
        catalog = em._pub.publish_all_metadata.call_args.args[0]
        self.assertNotIn(point_id, [p["variableId"] for p in catalog])
        # Still wanted, so it is re-enabled if it ever comes back.
        self.assertIn(point_id, em._wanted_points)

    def test_point_catalog_is_published_once_per_poll(self):
        """all_metadata is about half a megabyte and some callers mark it
        changed once per point, so many changes in one poll must still
        publish it once; the small point list goes out every time."""
        em = _make_em()
        for _ in range(30):
            em._point_catalog_changed()
        self.assertEqual(em._pub.publish_point_list.call_count, 30)
        em._pub.publish_all_metadata.assert_not_called()
        em._flush_point_catalog()
        em._flush_point_catalog()
        em._pub.publish_all_metadata.assert_called_once()

    def test_every_poll_flushes_the_point_catalog(self):
        """Including a poll with no active entities, which returns early."""
        em = _make_em()
        em.last_bulk_fetch = time.time()  # no fetch due
        em.active_entities_by_id.clear()
        em._point_catalog_changed()
        em.update_all_states()
        em._pub.publish_all_metadata.assert_called_once()

        em._pub.publish_all_metadata.reset_mock()
        em.active_entities_by_id[1] = self._entity_info(1)
        em._point_catalog_changed()
        with patch.object(em, "_update_entity_state"):
            em.update_all_states()
        em._pub.publish_all_metadata.assert_called_once()

    def test_grace_disabled_point_can_no_longer_be_enabled(self):
        """Left indexed, enable_entity treated a firmware-removed point as
        existing and created an entity that could only go unavailable."""
        em = _make_em()
        em._window = None
        point_id = 9999
        self._seed_point(em, point_id)
        em.mqtt_enabled_points.add(point_id)
        self._absent_past_grace(em, self._entity_info(point_id))
        em._pub.publish_entity_discovery.reset_mock()

        self.assertFalse(em.enable_entity(point_id))
        em._pub.publish_entity_discovery.assert_not_called()

    def test_grace_disable_decrements_stats_before_deindexing(self):
        em = _make_em()
        em._window = None
        point_id = 9999
        self._seed_point(em, point_id)
        em._increment_stats(em.all_points_by_id[point_id])
        em.mqtt_enabled_points.add(point_id)
        self._absent_past_grace(em, self._entity_info(point_id))
        self.assertEqual(em._stats_type_counts.get("sensor"), 0)

    def test_returning_point_is_reindexed_and_announced_without_detect_changes(self):
        """With detect_changes=False (no known dynamic points, no scan
        window), a point deindexed by the grace disable is re-indexed
        silently by _fetch_bulk_data — it must also be announced to the card
        again, or it comes back enabled but missing from the card."""
        em = _make_em()
        em.initial_discovery_complete = True
        point_id = 9999
        em._api.fetch_bulk_points.return_value = {
            str(point_id): {
                "title": "Returned",
                "description": "",
                "metadata": {"variableType": "integer"},
                "value": {"integerValue": 5, "stringValue": "5", "isOk": True},
            }
        }

        em._fetch_bulk_data(detect_changes=False)

        self.assertIn(point_id, em.all_points_by_id)
        em._pub.publish_point_metadata.assert_called_once_with(em.all_points_by_id[point_id])
        self.assertIn(point_id, em._pub.publish_point_list.call_args.args[0])

    def test_already_indexed_points_are_not_reannounced_every_poll(self):
        em = _make_em()
        em.initial_discovery_complete = True
        point_id = 9999
        self._seed_point(em, point_id)
        em._api.fetch_bulk_points.return_value = {
            str(point_id): {
                "title": "Point",
                "description": "",
                "metadata": {},
                "value": {"integerValue": 5, "stringValue": "5", "isOk": True},
            }
        }

        em._fetch_bulk_data(detect_changes=False)

        em._pub.publish_point_metadata.assert_not_called()
        em._pub.publish_point_list.assert_not_called()

    def test_absent_point_is_discarded_from_baseline_point_ids(self):
        """A point that disappears outside a post-write scan must be removed
        from baseline_point_ids — otherwise, if it was ever indexed as a
        static point (e.g. it first appeared before its real controlling
        switch/select was learned), it would permanently fail the
        `point_id not in self.baseline_point_ids` appearance-detection guard
        in _fetch_bulk_data and could never be routed through the dynamic-
        learning path again, even after a correct HA-driven write to its
        controlling point re-opens a scan window."""
        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        em.baseline_point_ids.add(point_id)
        entity_info = self._entity_info(point_id)
        with patch.object(em, "disable_entity"):
            self._absent_past_grace(em, entity_info)
        self.assertNotIn(point_id, em.baseline_point_ids)

    def test_absent_point_stays_wanted_and_reappears_on_next_fetch(self):
        """Regression test for GitHub issue #21: a user-enabled point that
        disappears from bulk data outside a post-write scan (e.g. flipped by
        the controller itself, not tracked as a dynamic child) must stay in
        _wanted_points across the automatic disable, then be re-enabled the
        moment it reappears in a later bulk fetch."""
        em = _make_em()
        em._window = None
        point_id = 9999
        em.mqtt_enabled_points.add(point_id)
        em._wanted_points.add(point_id)
        entity_info = self._entity_info(point_id)
        self._absent_past_grace(em, entity_info)
        self.assertIn(point_id, em._wanted_points)
        self.assertNotIn(point_id, em.mqtt_enabled_points)

        with patch.object(em, "_enable_entity_locked", return_value=True) as mock_enable:
            em._reconcile_wanted_points({point_id})
        mock_enable.assert_called_once_with(point_id)


class TestUpdateEntityStateValueMappingSelfHealing(unittest.TestCase):
    """_update_entity_state self-healing value_mapping paths."""

    def _active_entity(self, em, entity_info):
        from contextlib import contextmanager

        @contextmanager
        def ctx():
            em.active_entities_by_id[entity_info["point_id"]] = entity_info
            em.mqtt_enabled_points.add(entity_info["point_id"])
            try:
                yield
            finally:
                em.active_entities_by_id.pop(entity_info["point_id"], None)
                em.mqtt_enabled_points.discard(entity_info["point_id"])

        return ctx()

    def test_value_mapping_written_back_into_entity_info_on_cache_miss(self):
        """Self-healing: absent value_mapping triggers get_value_mapping() and
        writes the result back so subsequent polls avoid the lookup.
        Uses point 3745 (language select, MODBUS_HOLDING_REGISTER).
        """
        em = _make_em()
        entity_info = {
            "point_id": 3745,
            "entity_type": "select",
            "availability_topic": "nibe/avail/3745",
            "state_topic": "nibe/state/3745",
            "command_topic": "nibe/cmd/3745",
            "point_data": {},
        }
        em.bulk_data[3745] = {
            "raw_value": 9,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "modbusRegisterID": 3745,
                "isWritable": True,
                "minValue": 0,
                "maxValue": 23,
            },
            "title": "Language",
        }
        self.assertNotIn("value_mapping", entity_info)
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertIn(
            "value_mapping", entity_info, "value_mapping must be written back after a cache miss"
        )
        self.assertIsInstance(entity_info["value_mapping"], dict)
        self.assertIn(9, entity_info["value_mapping"])
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/3745"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Nederlands")

    def test_select_uses_real_point_data_not_default_for_description_mapping(self):
        """When no manual mapping exists for the point, get_value_mapping()
        must fall back to parsing entity_info['point_data']['description']
        — using the empty-dict .get() default instead of the real point_data
        would silently lose the description and the enum label."""
        em = _make_em()
        point_id = 77771  # not in the manual mapping table
        entity_info = {
            "point_id": point_id,
            "entity_type": "select",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
            "command_topic": f"nibe/cmd/{point_id}",
            "point_data": {"description": "0 = Off, 1 = Auto"},
        }
        em.bulk_data[point_id] = {
            "raw_value": 1,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "modbusRegisterID": point_id,
                "isWritable": True,
                "minValue": 0,
                "maxValue": 1,
            },
            "title": "Test select",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{point_id}"
        ]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Auto")

    def test_sensor_uses_real_point_data_not_default_for_description_mapping(self):
        """Same guarantee as the select case, for the 'sensor' entity_type
        branch's own get_value_mapping() call and value_mapping cache
        write-back."""
        em = _make_em()
        point_id = 77772  # not in the manual mapping table
        entity_info = {
            "point_id": point_id,
            "entity_type": "sensor",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
            "command_topic": None,
            "point_data": {"description": "0 = Off, 1 = Auto"},
        }
        em.bulk_data[point_id] = {
            "raw_value": 1,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "modbusRegisterID": point_id,
                "isWritable": False,
                "minValue": 0,
                "maxValue": 1,
            },
            "title": "Test sensor",
        }
        self.assertNotIn("value_mapping", entity_info)
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertIn("value_mapping", entity_info)
        self.assertEqual(entity_info["value_mapping"], {0: "Off", 1: "Auto"})
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{point_id}"
        ]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Auto")

    def test_sensor_uses_the_real_point_id_for_the_manual_mapping_lookup(self):
        """The 'sensor' branch's get_value_mapping(point_id, ...) call must
        use this entity's own point_id — a mutation to that argument (e.g.
        None) would make _lookup_manual_mapping miss point 1762's real
        manual VALUE_MAPPINGS entry, silently falling back to
        parse_description_mapping instead. The existing 'sensor' coverage
        (test_sensor_uses_real_point_data_not_default_for_description_
        mapping) deliberately uses a point_id NOT in the manual table, so a
        None point_id there misses the manual lookup exactly the same way
        the real point_id does — it can't distinguish this mutation. Point
        1762 IS in VALUE_MAPPINGS['input'], mirroring how the 'select'
        branch's equivalent test above (point 3745) is structured."""
        em = _make_em()
        entity_info = {
            "point_id": 1762,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/1762",
            "state_topic": "nibe/state/1762",
            "point_data": {},
        }
        em.bulk_data[1762] = {
            "raw_value": 20,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "modbusRegisterID": 1762,
                "isWritable": False,
                "minValue": 0,
                "maxValue": 30,
            },
            "title": "Test sensor",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertEqual(
            entity_info.get("value_mapping"), {10: "Off", 20: "Opening", 30: "Closing"}
        )
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/1762"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Opening")

    def test_select_no_mapping_falls_through_to_raw_str(self):
        """select where get_value_mapping() returns None falls through to
        str(raw_value) — branch 1271→1278 / 1247→1254."""
        em = _make_em()
        entity_info = {
            "point_id": 9999,
            "entity_type": "select",
            "availability_topic": "nibe/avail/9999",
            "state_topic": "nibe/state/9999",
            "command_topic": "nibe/cmd/9999",
            "point_data": {},
        }
        em.bulk_data[9999] = {
            "raw_value": 2,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "modbusRegisterID": 9999,
                "isWritable": True,
                "minValue": 0,
                "maxValue": 3,
            },
            "title": "Unknown select",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertNotIn("value_mapping", entity_info)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/9999"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "2")

    def test_select_raw_value_not_in_mapping_falls_through_to_raw_str(self):
        """select where mapping exists but raw_value not in it — branch 1275→1278."""
        em = _make_em()
        entity_info = {
            "point_id": 3745,
            "entity_type": "select",
            "availability_topic": "nibe/avail/3745",
            "state_topic": "nibe/state/3745",
            "command_topic": "nibe/cmd/3745",
            "point_data": {},
        }
        em.bulk_data[3745] = {
            "raw_value": 99,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "modbusRegisterID": 3745,
                "isWritable": True,
                "minValue": 0,
                "maxValue": 23,
            },
            "title": "Language",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertIn("value_mapping", entity_info)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/3745"]
        self.assertEqual(state_calls, [])  # not a valid option: unavailable instead
        em.mqtt.publish.assert_any_call("nibe/avail/3745", "offline", retain=True)

    def test_sensor_no_mapping_falls_through_to_divisor(self):
        """sensor where get_value_mapping() returns None falls through to
        apply_divisor — branch 1284→1291."""
        em = _make_em()
        entity_info = {
            "point_id": 9998,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/9998",
            "state_topic": "nibe/state/9998",
            "command_topic": None,
            "point_data": {},
        }
        em.bulk_data[9998] = {
            "raw_value": 123,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 10,
                "decimal": 1,
                "unit": "°C",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "modbusRegisterID": 9998,
                "isWritable": False,
                "minValue": -400,
                "maxValue": 400,
            },
            "title": "Unknown sensor",
        }
        with self._active_entity(em, entity_info):
            em._update_entity_state(entity_info)
        self.assertNotIn("value_mapping", entity_info)
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/9998"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "12.3")


class TestUpdateEntityStateAbsentNotInMqttEnabled(unittest.TestCase):
    """_update_entity_state absent-from-bulk: 1145→1166 False branch.

    When point_id is absent from bulk_data AND not in mqtt_enabled_points,
    the method must return immediately without disabling anything — the point
    was never enabled in the first place.
    """

    def test_absent_point_not_mqtt_enabled_returns_without_disabling(self):
        em = _make_em()
        em.initial_discovery_complete = True
        em.baseline_point_ids.add(999)
        # 999 is in baseline but NOT in mqtt_enabled_points
        entity_info = {
            "point_id": 999,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/999",
            "state_topic": "nibe/state/999",
        }
        em.active_entities_by_id[999] = entity_info
        # bulk_data deliberately does not contain 999
        with patch.object(em, "disable_entity") as mock_disable:
            em._update_entity_state(entity_info)
        mock_disable.assert_not_called()


class TestUpdateEntityStatePostWriteKnownAbsent(unittest.TestCase):
    """_update_entity_state: 1151→1166 — post-write active but point is
    already in known_dynamic - active_dynamic (expected-absent).

    A point that is known_dynamic AND currently absent (in known_dynamic -
    active_dynamic) during a post-write scan is already accounted for — it
    should NOT be re-routed through _publish_dynamic_changes again.
    """

    def test_known_absent_dynamic_during_post_write_not_rerouted(self):
        em = _make_em()
        em.initial_discovery_complete = True
        em.baseline_point_ids.add(500)
        em.mqtt_enabled_points.add(500)
        _set_window(em)
        # Make point known-dynamic but NOT active (i.e. in the absent set)
        em.dynamic_point_map.all_known_dynamic_point_ids = MagicMock(return_value={500})
        em.active_dynamic_points = set()  # 500 is absent: in known - active
        entity_info = {
            "point_id": 500,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/500",
            "state_topic": "nibe/state/500",
        }
        em.active_entities_by_id[500] = entity_info
        # bulk_data does not contain 500
        with patch.object(em, "_publish_dynamic_changes") as mock_pub_dyn:
            em._update_entity_state(entity_info)
        mock_pub_dyn.assert_not_called()


class TestUpdateEntityStateValueMappingAlreadyCached(unittest.TestCase):
    """_update_entity_state: 1271→1278 and 1284→1291 False branches.

    When entity_info already has 'value_mapping' set (from a previous poll),
    the 'if mapping is None' guard is False — the cache-miss lookup is
    skipped entirely and the existing mapping is used directly.
    """

    def _active_entity(self, em, entity_info):
        from contextlib import contextmanager

        @contextmanager
        def ctx():
            em.active_entities_by_id[entity_info["point_id"]] = entity_info
            em.mqtt_enabled_points.add(entity_info["point_id"])
            try:
                yield
            finally:
                em.active_entities_by_id.pop(entity_info["point_id"], None)
                em.mqtt_enabled_points.discard(entity_info["point_id"])

        return ctx()

    def test_select_pre_cached_mapping_skips_lookup(self):
        """1271→1278: mapping already in entity_info → is None False branch."""
        em = _make_em()
        entity_info = {
            "point_id": 3745,
            "entity_type": "select",
            "availability_topic": "nibe/avail/3745",
            "state_topic": "nibe/state/3745",
            "command_topic": "nibe/cmd/3745",
            "point_data": {},
            "value_mapping": {9: "Nederlands"},  # pre-cached from previous poll
        }
        em.bulk_data[3745] = {
            "raw_value": 9,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "modbusRegisterID": 3745,
                "isWritable": True,
                "minValue": 0,
                "maxValue": 23,
            },
            "title": "Language",
        }
        with (
            self._active_entity(em, entity_info),
            patch("nibe_entity_manager.get_value_mapping") as mock_gvm,
        ):
            em._update_entity_state(entity_info)
        # The cached mapping must be used; get_value_mapping must NOT be called
        mock_gvm.assert_not_called()
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/3745"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Nederlands")

    def test_sensor_pre_cached_mapping_skips_lookup(self):
        """1284→1291: mapping already in entity_info → is None False branch."""
        em = _make_em()
        entity_info = {
            "point_id": 9998,
            "entity_type": "sensor",
            "availability_topic": "nibe/avail/9998",
            "state_topic": "nibe/state/9998",
            "command_topic": None,
            "point_data": {},
            "value_mapping": {5: "Cool"},  # pre-cached
        }
        em.bulk_data[9998] = {
            "raw_value": 5,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "u8",
                "divisor": 1,
                "decimal": 0,
                "unit": "",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "modbusRegisterID": 9998,
                "isWritable": False,
                "minValue": 0,
                "maxValue": 10,
            },
            "title": "Sensor with mapping",
        }
        with (
            self._active_entity(em, entity_info),
            patch("nibe_entity_manager.get_value_mapping") as mock_gvm,
        ):
            em._update_entity_state(entity_info)
        mock_gvm.assert_not_called()
        state_calls = [c for c in em.mqtt.publish.call_args_list if c.args[0] == "nibe/state/9998"]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], "Cool")


class TestUpdateEntityStatePendingWriteEviction(unittest.TestCase):
    """Covers the stale-pending-write eviction branch and the
    write-confirmed-by-API branch inside _update_entity_state.

    Mutants surviving here: `pending_entry.get('timestamp', 0)` -> default 1
    (mutant 30), `self.bulk_data.get(point_id, {})` -> default None
    (mutant 60), and `pending_entry = None` -> `pending_entry = ""` after a
    confirmed write (mutant 92).
    """

    def _entity_info(self, point_id):
        return {
            "point_id": point_id,
            "entity_type": "sensor",
            "point_data": {},
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }

    def _add_unconfirmed_pending(self, em, point_id, entry):
        """Register `entry` as a pending write whose value deliberately does
        not match the bulk raw_value below, so the confirmed-by-API branch
        cannot clear it — isolating the stale-age eviction under test."""
        em.pending_writes[point_id] = entry
        em.bulk_data[point_id] = {
            "raw_value": 5,
            "string_value": "",
            "is_ok": True,
            "metadata": {"divisor": 1},
        }

    def test_stale_pending_write_that_started_is_evicted(self):
        """A write the executor picked up and never finished must go stale,
        be evicted, and let normal state publishing resume."""
        import nibe_entity_manager as nem

        em = _make_em()
        point_id = 700
        self._add_unconfirmed_pending(
            em, point_id, {"cmd_id": "abc", "value": 999, "timestamp": 0, "started_at": 0}
        )
        info = self._entity_info(point_id)
        with patch.object(nem.time, "time", return_value=nem._STALE_WRITE_AGE_S + 1):
            em._update_entity_state(info)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{point_id}"
        ]
        self.assertTrue(
            state_calls,
            "age (61) > _STALE_WRITE_AGE_S (60) must evict the entry and "
            "allow normal state publishing to resume",
        )
        self.assertNotIn(point_id, em.pending_writes)

    def test_pending_write_still_queued_is_not_evicted_or_published(self):
        """A write with no started_at has not left the single-worker queue
        yet. However old the command is, it is not stale — evicting it would
        drop the write guard and republish the pre-write value, flipping the
        HA entity back before the write has even been attempted."""
        import nibe_entity_manager as nem

        em = _make_em()
        point_id = 700
        # No 'started_at': still queued behind other writes' detection windows.
        self._add_unconfirmed_pending(em, point_id, {"cmd_id": "abc", "value": 999, "timestamp": 0})
        info = self._entity_info(point_id)
        with patch.object(nem.time, "time", return_value=nem._STALE_WRITE_AGE_S * 10):
            em._update_entity_state(info)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{point_id}"
        ]
        self.assertFalse(
            state_calls,
            "a queued-but-not-started write must keep holding its guard, "
            "not republish the pre-write value",
        )
        self.assertIn(point_id, em.pending_writes)

    def test_bulk_data_missing_point_during_pending_check_no_crash(self):
        """mutant 60: self.bulk_data.get(point_id, {}) -> default None.

        A non-stale pending write for a point currently absent from
        bulk_data must not crash: bulk_raw resolves to None via the {}
        default, and the function should simply fall through to the
        'point_id not in self.bulk_data' branch below without raising.
        """
        import time as _time

        em = _make_em()
        point_id = 701
        em.pending_writes[point_id] = {
            "cmd_id": "xyz",
            "value": 9,
            "timestamp": _time.time(),
        }
        # point_id deliberately absent from em.bulk_data
        em.mqtt_enabled_points.add(point_id)
        em._window = None
        info = self._entity_info(point_id)
        with patch.object(em, "disable_entity") as mock_disable:
            # Must not raise AttributeError (None has no .get) — mutant 60 crashes here.
            em._update_entity_state(info)
        # Original 'value' (9) never matched bulk_raw (None) -> pending
        # write remains active -> function returns before reaching the
        # absent-point/disable branch below.
        mock_disable.assert_not_called()
        self.assertIn(point_id, em.pending_writes)

    def test_confirmed_write_pending_entry_cleared_resumes_publishing(self):
        """mutant 92: pending_entry = None -> pending_entry = "" after a
        confirmed write. `"" is not None` is True, so the mutant keeps
        `pending` True and the function returns early, never publishing
        state. The real code sets None, `pending` becomes False, and
        publishing resumes.
        """
        import time as _time

        em = _make_em()
        point_id = 702
        em.pending_writes[point_id] = {
            "cmd_id": "confirmed",
            "value": 42,
            "timestamp": _time.time(),
        }
        em.bulk_data[point_id] = {
            "raw_value": 42,
            "string_value": "",
            "is_ok": True,
            "metadata": {"divisor": 1},
        }
        info = self._entity_info(point_id)
        em._update_entity_state(info)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{point_id}"
        ]
        self.assertTrue(
            state_calls,
            "A confirmed write must clear the pending entry and let normal state publishing resume",
        )
        self.assertNotIn(point_id, em.pending_writes)


class TestUpdateEntityStatePostWriteDynamicDisappearance(unittest.TestCase):
    """Covers the branch where an absent point during a post-write scan is
    routed through _publish_dynamic_changes (not disable_entity).

    Kills mutants that corrupt the arguments passed through: the snapshot
    of _post_write_controlling_point (mutant 98/113), the point removed
    from baseline_point_ids (mutant 110), and the empty-list first arg
    to _publish_dynamic_changes (mutant 111).
    """

    def test_static_point_absent_during_post_write_gets_the_absence_grace(self):
        """Within 90s of a write, a static point missing from the bulk data
        (a controller restart, a partial response) used to be taken for a
        dynamic disappearance and disabled on the spot — its HA entity and
        history deleted. It now goes unavailable and gets _ABSENT_GRACE_S."""
        em = _make_em()
        point_id = 800
        em.baseline_point_ids.add(point_id)
        em.mqtt_enabled_points.add(point_id)
        _set_window(em, point=12345)
        em.dynamic_point_map.all_known_dynamic_point_ids = MagicMock(return_value=set())
        em.active_dynamic_points = set()
        info = {
            "point_id": point_id,
            "entity_type": "sensor",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }
        em.active_entities_by_id[point_id] = info
        with (
            patch.object(em, "_publish_dynamic_changes") as mock_pub_dyn,
            patch.object(em, "disable_entity") as mock_disable,
        ):
            em._update_entity_state(info)
        mock_pub_dyn.assert_not_called()
        mock_disable.assert_not_called()
        self.assertIn(point_id, em._absent_since)
        em.mqtt.publish.assert_any_call(f"nibe/avail/{point_id}", "offline", retain=True)
        self.assertIn(point_id, em.mqtt_enabled_points)

    def test_active_dynamic_point_absent_during_post_write_routes_through_publish_dynamic_changes(
        self,
    ):
        em = _make_em()
        point_id = 800
        other_point = 801
        controlling_point = 12345  # distinctive, independent of point_id/other_point
        em.baseline_point_ids.add(point_id)
        em.baseline_point_ids.add(other_point)
        em.mqtt_enabled_points.add(point_id)
        _set_window(em, point=controlling_point)
        # An active dynamic point -> routes through _publish_dynamic_changes.
        em.dynamic_point_map.all_known_dynamic_point_ids = MagicMock(return_value={point_id})
        em.active_dynamic_points = {point_id}
        info = {
            "point_id": point_id,
            "entity_type": "sensor",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }
        em.active_entities_by_id[point_id] = info
        # point_id deliberately absent from em.bulk_data
        with patch.object(em, "_publish_dynamic_changes") as mock_pub_dyn:
            em._update_entity_state(info)
        mock_pub_dyn.assert_called_once_with(
            [], {point_id}, controlling_point, controller_side=False
        )
        self.assertNotIn(
            point_id,
            em.baseline_point_ids,
            "The disappearing point must be discarded from baseline_point_ids",
        )
        self.assertIn(
            other_point,
            em.baseline_point_ids,
            "Only the disappearing point should be discarded, not others",
        )


class TestBulkDataChangingDuringARead(unittest.TestCase):
    """A Force Poll fetches on another thread, without holding anything the
    readers take, so a point can go or appear at any moment."""

    def test_entity_state_reads_its_entry_once(self):
        em = _make_em()
        info = {
            "point_id": 900,
            "entity_type": "sensor",
            "point_data": {},
            "availability_topic": "nibe/avail/900",
            "state_topic": "nibe/state/900",
        }
        em.bulk_data = NoCheckThenRead(
            {900: {"raw_value": 7, "string_value": "", "is_ok": True, "metadata": {}}}
        )
        em._update_entity_state(info)
        em.mqtt.publish.assert_any_call("nibe/state/900", "7", retain=True)

    def test_reconcile_survives_a_point_appearing_while_it_reads(self):
        em = _make_em()
        em.initial_discovery_complete = True

        class Entry(dict):
            def __getitem__(self, key):
                em.bulk_data[901] = {"raw_value": 0}
                return super().__getitem__(key)

        em.bulk_data = {900: Entry(raw_value=1)}
        em._reconcile_dynamic_points()
        self.assertIn(901, em.bulk_data)

    def test_firmware_identity_survives_a_point_appearing_while_it_reads(self):
        em = _make_em()

        class Entry(dict):
            def get(self, key, default=None):
                em.bulk_data[901] = {"metadata": {}}
                return super().get(key, default)

        em.bulk_data = {900: Entry(metadata={}), 902: {"metadata": {}}}
        em._check_firmware_update({900, 902})
        self.assertIn(901, em.bulk_data)


class TestUpdateEntityStateDataFlowFields(unittest.TestCase):
    """Covers the fields extracted from bulk_data and forwarded to
    _process_and_publish_state (raw_value, string_value, metadata).

    Kills mutants 143 (string_value -> None), 148/150 (metadata default
    {} -> None / missing), and 155 (string_value arg -> None).
    """

    def test_string_value_flows_through_to_text_entity(self):
        """A 'text' entity publishes string_value verbatim — if
        string_value were replaced with None, publish would receive None
        instead of the real firmware string."""
        em = _make_em()
        point_id = 900
        entity_info = {
            "point_id": point_id,
            "entity_type": "text",
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }
        em.bulk_data[point_id] = {
            "raw_value": 0,
            "string_value": "Firmware string XYZ",
            "is_ok": True,
            "metadata": {},
        }
        em._update_entity_state(entity_info)
        em.mqtt.publish.assert_any_call(
            f"nibe/state/{point_id}", "Firmware string XYZ", retain=True
        )

    def test_missing_metadata_key_defaults_to_empty_dict_not_none(self):
        """When bulk_data lacks a 'metadata' key entirely, the default {}
        must be used so metadata.get(...) calls inside
        _process_and_publish_state don't raise AttributeError on None."""
        em = _make_em()
        point_id = 901
        entity_info = {
            "point_id": point_id,
            "entity_type": "sensor",
            "point_data": {},
            "availability_topic": f"nibe/avail/{point_id}",
            "state_topic": f"nibe/state/{point_id}",
        }
        em.bulk_data[point_id] = {
            "raw_value": 100,
            "string_value": "",
            "is_ok": True,
            # deliberately no 'metadata' key
        }
        # Must not raise — mutant's None default would crash on metadata.get('variableSize', '')
        em._update_entity_state(entity_info)
        em.mqtt.publish.assert_any_call(f"nibe/state/{point_id}", "100", retain=True)


class TestAbsentAtStartup(unittest.TestCase):
    """An enabled point missing from the bulk response at startup can't be
    restored (no metadata) but keeps its retained discovery config, in case
    the controller is still coming up. It used to be dropped and then never
    looked at again: the runtime absence-grace path only covers active
    entities, so a point removed while the bridge was down stayed an
    unavailable entity in HA forever — and, not being wanted, wasn't
    re-enabled if it did come back."""

    POINT = 9999

    def _restored_em(self):
        em = _make_em()
        em.bulk_data = {100: {"raw_value": 1}}  # a successful fetch happened
        em.mqtt_enabled_points.add(self.POINT)
        with (
            patch("nibe_entity_manager.time.time", return_value=1_700_000_000.0),
            patch.object(em, "_persist_wanted_points"),
        ):
            em.restore_from_mqtt()
        return em

    def _config_clears(self, em):
        return [
            c.args[0]
            for c in em.mqtt.publish.call_args_list
            if c.args[0].endswith(f"nibe_{self.POINT}/config") and c.args[1] == ""
        ]

    def test_restore_tracks_the_point_and_marks_it_wanted(self):
        em = self._restored_em()
        self.assertNotIn(self.POINT, em.mqtt_enabled_points)
        self.assertEqual(em._absent_at_startup, {self.POINT: 1_700_000_000.0})
        self.assertIn(self.POINT, em._wanted_points)
        self.assertEqual(self._config_clears(em), [], "config must be kept for now")

    def test_no_bulk_data_at_all_starts_no_grace_clock(self):
        """Controller unreachable at startup: every point looks missing.
        Timing them from now would let an incomplete first answer after a
        long outage delete everything it omits at once."""
        em = _make_em()
        em.mqtt_enabled_points.add(self.POINT)
        with patch.object(em, "_persist_wanted_points"):
            em.restore_from_mqtt()
        self.assertEqual(em._absent_at_startup, {})
        # Not marked wanted either, yet: deferred discovery runs the restore
        # again once the controller answers, and decides it then.

    def test_point_returning_within_grace_is_untracked_and_kept(self):
        import nibe_entity_manager as nem

        em = self._restored_em()
        with patch(
            "nibe_entity_manager.time.time",
            return_value=1_700_000_000.0 + nem._ABSENT_GRACE_S - 10,
        ):
            em._expire_absent_at_startup({self.POINT})
        self.assertEqual(em._absent_at_startup, {})
        self.assertEqual(self._config_clears(em), [])

    def test_still_absent_after_grace_clears_its_entity_but_stays_wanted(self):
        import nibe_entity_manager as nem

        em = self._restored_em()
        with patch(
            "nibe_entity_manager.time.time",
            return_value=1_700_000_000.0 + nem._ABSENT_GRACE_S + 1,
        ):
            em._expire_absent_at_startup(set())
        self.assertEqual(em._absent_at_startup, {})
        self.assertIn(f"homeassistant/sensor/nibe_{self.POINT}/config", self._config_clears(em))
        em._pub.invalidate_config_hash.assert_called_with(self.POINT)
        self.assertIn(self.POINT, em._wanted_points)

    def test_still_absent_within_grace_is_left_alone(self):
        em = self._restored_em()
        with patch("nibe_entity_manager.time.time", return_value=1_700_000_000.0 + 60):
            em._expire_absent_at_startup(set())
        self.assertIn(self.POINT, em._absent_at_startup)
        self.assertEqual(self._config_clears(em), [])

    def test_update_all_states_runs_the_expiry_on_a_successful_poll(self):
        em = self._restored_em()
        em.initial_discovery_complete = True
        em._api.fetch_bulk_points.return_value = {
            "100": {
                "title": "T",
                "description": "",
                "metadata": {},
                "value": {"integerValue": 1, "stringValue": "", "isOk": True},
            }
        }
        with patch.object(em, "_expire_absent_at_startup") as mock_expire:
            em.update_all_states()
        mock_expire.assert_called_once_with({100})


class TestApplyModeHandlesAbsentAtStartup(unittest.TestCase):
    """A mode change on the same restart as a startup absence: the absent
    point isn't in mqtt_enabled_points, so apply_mode's to_disable never
    covered it, and it stayed wanted with its retained config — to be
    re-enabled on return despite the new mode excluding it."""

    def test_replace_mode_drops_absent_point_outside_new_mode(self):
        em = _make_em()
        em.mode_switch_behavior = "replace"
        em._absent_at_startup = {9999: 1_700_000_000.0}
        with patch.object(em, "_persist_wanted_points"), patch.object(em, "_persist_applied_mode"):
            em._wanted_points = {9999}
            em.apply_mode("none")
        self.assertEqual(em._absent_at_startup, {})
        self.assertNotIn(9999, em._wanted_points)
        cleared = [
            c.args[0]
            for c in em.mqtt.publish.call_args_list
            if c.args[0].endswith("nibe_9999/config") and c.args[1] == ""
        ]
        self.assertTrue(cleared, "its retained config must be cleared")

    def test_replace_mode_forgets_an_absent_point_entirely(self):
        """Its config hash goes too (so a return republishes it), and it
        stops being wanted even when it is a known dynamic point, which the
        later wanted-point sweep leaves alone."""
        em = _make_em()
        em.mode_switch_behavior = "replace"
        em._absent_at_startup = {9999: 1_700_000_000.0}
        em.dynamic_point_map.all_known_dynamic_point_ids = lambda: {9999}
        with patch.object(em, "_persist_wanted_points"), patch.object(em, "_persist_applied_mode"):
            em._wanted_points = {9999}
            em.apply_mode("none")
        em._pub.invalidate_config_hash.assert_any_call(9999)
        self.assertNotIn(9999, em._wanted_points)

    def test_a_point_the_new_mode_disables_is_no_longer_wanted(self):
        em = _make_em()
        em.mqtt_enabled_points.add(4)
        em._wanted_points = {4}
        with (
            patch.object(em, "_persist_wanted_points"),
            patch.object(em, "_persist_applied_mode"),
            patch.object(em, "_disable_entity_locked"),
        ):
            em.apply_mode("none")
        self.assertNotIn(4, em._wanted_points)

    def test_replace_mode_drops_a_point_disabled_by_the_absence_grace(self):
        """Disabled after _ABSENT_GRACE_S, a point stays wanted but isn't
        enabled, so to_disable never covered it: on return it was re-enabled
        despite the new mode."""
        em = _make_em()
        em.mode_switch_behavior = "replace"
        with patch.object(em, "_persist_wanted_points"), patch.object(em, "_persist_applied_mode"):
            em._wanted_points = {9999}
            em.apply_mode("none")
        self.assertNotIn(9999, em._wanted_points)

    def test_replace_mode_leaves_known_dynamic_wanted_points_to_the_dynamic_path(self):
        em = _make_em()
        em.mode_switch_behavior = "replace"
        em.dynamic_point_map.all_known_dynamic_point_ids = lambda: {9999}
        with patch.object(em, "_persist_wanted_points"), patch.object(em, "_persist_applied_mode"):
            em._wanted_points = {9999}
            em.apply_mode("none")
        self.assertIn(9999, em._wanted_points)

    def test_merge_mode_leaves_absent_point_alone(self):
        em = _make_em()
        em.mode_switch_behavior = "merge"
        em._absent_at_startup = {9999: 1_700_000_000.0}
        with patch.object(em, "_persist_wanted_points"), patch.object(em, "_persist_applied_mode"):
            em._wanted_points = {9999}
            em.apply_mode("none")
        self.assertIn(9999, em._absent_at_startup)
        self.assertIn(9999, em._wanted_points)
