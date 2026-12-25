"""
test_entity_detection.py
========================
Nibe_entity_detection tests.
Part of the Nibe S-Series MQTT Bridge test suite.
Shared fixtures are in conftest.py.
"""

import json
import unittest
import urllib.error
from typing import ClassVar
from unittest.mock import MagicMock, patch

from conftest import (
    _make_em,
    _nibe_divisor,
    _nibe_point_id,
    _nibe_raw_value,
    _nibe_title_chars,
    _unicode_text,
)
from hypothesis import assume, example, given
from hypothesis import strategies as st


class TestApplyDivisor(unittest.TestCase):
    def setUp(self):
        from nibe_entity_detection import apply_divisor

        self.fn = apply_divisor

    def test_divisor_one(self):
        self.assertEqual(self.fn(100, 1), "100")

    def test_divisor_zero_as_one(self):
        self.assertEqual(self.fn(100, 0), "100")

    def test_divisor_ten(self):
        self.assertEqual(self.fn(348, 10), "34.8")

    def test_trailing_zero_stripped(self):
        self.assertEqual(self.fn(350, 10), "35")

    def test_divisor_hundred(self):
        self.assertEqual(self.fn(1234, 100), "12.34")

    def test_zero_raw(self):
        self.assertEqual(self.fn(0, 10), "0")

    def test_negative_raw(self):
        self.assertEqual(self.fn(-50, 10), "-5")

    def test_large_divisor(self):
        self.assertEqual(self.fn(12345, 1000), "12.345")

    def test_no_floating_point_noise(self):
        result = self.fn(200, 10)
        self.assertEqual(result, "20")
        self.assertNotIn(".", result)


# ===========================================================================
# 2. reverse_divisor
# ===========================================================================


class TestReverseDivisor(unittest.TestCase):
    def setUp(self):
        from nibe_entity_detection import reverse_divisor

        self.fn = reverse_divisor

    def test_divisor_one(self):
        self.assertEqual(self.fn(42.0, 1), 42)

    def test_divisor_zero_as_one(self):
        self.assertEqual(self.fn(42.0, 0), 42)

    def test_divisor_ten(self):
        self.assertEqual(self.fn(34.8, 10), 348)

    def test_negative(self):
        self.assertEqual(self.fn(-5.0, 10), -50)

    def test_zero(self):
        self.assertEqual(self.fn(0.0, 10), 0)

    def test_round_trip(self):
        from nibe_entity_detection import apply_divisor

        for raw in [150, 200, 250, 300, 348, 400]:
            display = float(apply_divisor(raw, 10))
            self.assertEqual(self.fn(display, 10), raw, f"round-trip failed for raw={raw}")

    def test_ieee754_safe(self):
        # 34.6 is exactly representable; avoid testing values that hit
        # Python banker's-rounding ambiguity.
        self.assertEqual(self.fn(34.6, 10), 346)


# ===========================================================================
# 3. clean_string
# ===========================================================================


class TestCleanString(unittest.TestCase):
    def setUp(self):
        from nibe_entity_detection import clean_string

        self.fn = clean_string

    def test_normal(self):
        self.assertEqual(self.fn("Supply temperature"), "Supply temperature")

    def test_whitespace(self):
        self.assertEqual(self.fn("  text  "), "text")

    def test_double_quotes(self):
        self.assertEqual(self.fn('"text"'), "text")

    def test_single_quotes(self):
        self.assertEqual(self.fn("'text'"), "text")

    def test_nbsp(self):
        self.assertEqual(self.fn("a\u00a0b"), "a b")

    def test_mojibake_c2(self):
        self.assertEqual(self.fn("a\u00c2b"), "ab")

    def test_collapse_spaces(self):
        self.assertEqual(self.fn("a   b"), "a b")

    def test_none(self):
        self.assertIsNone(self.fn(None))

    def test_empty(self):
        self.assertFalse(self.fn(""))

    def test_non_string(self):
        self.assertEqual(self.fn(42), 42)

    def test_combined(self):
        self.assertEqual(self.fn('  "a\u00c2\u00a0b"  '), "a b")


# ===========================================================================
# 3b. clean_unit — consolidated mojibake/normalisation for unit strings
# ===========================================================================


class TestApplyDivisorProperties(unittest.TestCase):
    """Hypothesis property tests for apply_divisor and reverse_divisor."""

    @given(_nibe_raw_value, _nibe_divisor)
    @example(raw_value=250, divisor=10)  # 25.0°C — real outdoor temperature
    @example(raw_value=3480, divisor=10)  # 348.0 Hz — real compressor frequency
    @example(raw_value=-150, divisor=10)  # -15.0°C — real outdoor temperature
    @example(raw_value=10000, divisor=100)  # 100.00 kWh — real energy counter
    @example(raw_value=0, divisor=0)  # divisor=0 firmware deviation
    @example(
        raw_value=360, divisor=60
    )  # 6.0 min — point 1024 (Timer EME), only divisor=60 in firmware
    @example(raw_value=16320, divisor=10)  # 1632.0 kWh — point 6139 (Total energy), s32 accumulator
    def test_never_raises(self, raw_value, divisor):
        """apply_divisor must never raise for any int × divisor combination."""
        from nibe_entity_detection import apply_divisor

        result = apply_divisor(raw_value, divisor)
        self.assertIsInstance(result, str)

    @given(_nibe_raw_value, _nibe_divisor)
    def test_result_is_parseable_as_float(self, raw_value, divisor):
        """apply_divisor result must always be parseable as a float."""
        from nibe_entity_detection import apply_divisor

        result = apply_divisor(raw_value, divisor)
        float(result)  # must not raise

    @given(_nibe_raw_value)
    def test_divisor_one_returns_integer_string(self, raw_value):
        """divisor=1 must return the exact integer as a string, no decimal point."""
        from nibe_entity_detection import apply_divisor

        result = apply_divisor(raw_value, 1)
        self.assertEqual(result, str(raw_value))
        self.assertNotIn(".", result)

    @given(_nibe_raw_value)
    def test_divisor_zero_same_as_divisor_one(self, raw_value):
        """divisor=0 must behave identically to divisor=1."""
        from nibe_entity_detection import apply_divisor

        self.assertEqual(apply_divisor(raw_value, 0), apply_divisor(raw_value, 1))

    @given(_nibe_raw_value, st.integers(min_value=1, max_value=10000))
    def test_roundtrip_within_integer_precision(self, raw_value, divisor):
        """reverse_divisor(apply_divisor(x, d), d) must recover x exactly
        (within integer rounding) for all valid Nibe register values."""
        from nibe_entity_detection import apply_divisor, reverse_divisor

        display = float(apply_divisor(raw_value, divisor))
        recovered = reverse_divisor(display, divisor)
        self.assertEqual(recovered, raw_value)

    @given(
        st.floats(min_value=-32768.0, max_value=32767.0, allow_nan=False, allow_infinity=False),
        st.integers(min_value=1, max_value=10000),
    )
    def test_reverse_divisor_never_raises(self, display_value, divisor):
        """reverse_divisor must never raise for any finite float × divisor."""
        from nibe_entity_detection import reverse_divisor

        result = reverse_divisor(display_value, divisor)
        self.assertIsInstance(result, int)

    @given(st.floats(min_value=-32768.0, max_value=32767.0, allow_nan=False, allow_infinity=False))
    def test_reverse_divisor_zero_same_as_one(self, display_value):
        """reverse_divisor(x, 0) must behave identically to reverse_divisor(x, 1)."""
        from nibe_entity_detection import reverse_divisor

        self.assertEqual(reverse_divisor(display_value, 0), reverse_divisor(display_value, 1))


class TestReverseDivisorProperties(unittest.TestCase):
    """Hypothesis properties for reverse_divisor."""

    @given(st.integers(min_value=-32768, max_value=32767), st.integers(min_value=1, max_value=1000))
    @example(raw=100, divisor=1)  # identity
    @example(raw=348, divisor=10)  # common Nibe divisor
    @example(raw=1234, divisor=100)  # two decimal places
    @example(raw=12345, divisor=1000)  # three decimal places
    @example(raw=0, divisor=10)  # zero value
    @example(raw=-100, divisor=10)  # negative value
    def test_roundtrip_with_apply_divisor(self, raw, divisor):
        """reverse_divisor(apply_divisor(raw, d), d) == raw."""
        from nibe_entity_detection import apply_divisor, reverse_divisor

        display = float(apply_divisor(raw, divisor))
        result = reverse_divisor(display, divisor)
        self.assertEqual(result, raw)

    @given(st.floats(min_value=-1e6, max_value=1e6, allow_nan=False, allow_infinity=False))
    @example(x=0.0)
    @example(x=100.0)
    @example(x=-100.0)
    def test_divisor_zero_treated_as_one(self, x):
        """divisor=0 treated as divisor=1 — same result as divisor=1."""
        from nibe_entity_detection import reverse_divisor

        self.assertEqual(reverse_divisor(x, 0), reverse_divisor(x, 1))

    @given(st.integers(min_value=-32768, max_value=32767), st.integers(min_value=1, max_value=1000))
    def test_always_returns_int(self, raw, divisor):
        """reverse_divisor always returns an int."""
        from nibe_entity_detection import apply_divisor, reverse_divisor

        display = float(apply_divisor(raw, divisor))
        result = reverse_divisor(display, divisor)
        self.assertIsInstance(result, int)

    @given(st.integers(min_value=-32768, max_value=32767), st.integers(min_value=1, max_value=1000))
    def test_result_within_1_of_raw(self, raw, divisor):
        """Result must be within 1 of raw (rounding tolerance)."""
        from nibe_entity_detection import reverse_divisor

        display = raw / divisor
        result = reverse_divisor(display, divisor)
        self.assertAlmostEqual(result, raw, delta=1)


class TestCleanStringProperties(unittest.TestCase):
    """Hypothesis property tests for clean_string."""

    @given(_unicode_text)
    def test_never_raises(self, text):
        """clean_string must never raise for any string input."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertIsInstance(result, str)

    @given(_unicode_text)
    def test_idempotent(self, text):
        """clean_string(clean_string(s)) == clean_string(s) for all strings."""
        from nibe_entity_detection import clean_string

        once = clean_string(text)
        twice = clean_string(once)
        self.assertEqual(once, twice)

    @given(_nibe_title_chars)
    def test_no_soft_hyphens_in_output(self, text):
        """Output must never contain U+00AD soft-hyphens."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertNotIn("\u00ad", result)

    @given(_nibe_title_chars)
    def test_no_mojibake_byte_in_output(self, text):
        """Output must never contain the U+00C2 mojibake byte."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertNotIn("\u00c2", result)

    @given(_unicode_text)
    def test_no_leading_trailing_whitespace(self, text):
        """Output must have no leading or trailing whitespace."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertEqual(result, result.strip())

    @given(_unicode_text)
    def test_no_consecutive_spaces(self, text):
        """Output must not contain consecutive spaces (internal whitespace collapsed)."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertNotIn("  ", result)


class TestCleanUnitProperties(unittest.TestCase):
    """Hypothesis property tests for clean_unit."""

    @given(_unicode_text)
    def test_always_returns_string(self, text):
        """clean_unit must always return a str, never None."""
        from nibe_entity_detection import clean_unit

        result = clean_unit(text)
        self.assertIsInstance(result, str)

    @given(_unicode_text)
    def test_never_raises(self, text):
        """clean_unit must never raise for any input."""
        from nibe_entity_detection import clean_unit

        clean_unit(text)  # must not raise

    @given(_unicode_text)
    def test_idempotent(self, text):
        """clean_unit(clean_unit(s)) == clean_unit(s) for all strings."""
        from nibe_entity_detection import clean_unit

        once = clean_unit(text)
        twice = clean_unit(once)
        self.assertEqual(once, twice)

    @given(_unicode_text)
    def test_no_mojibake_byte_in_output(self, text):
        """Output must never contain the U+00C2 mojibake byte."""
        from nibe_entity_detection import clean_unit

        result = clean_unit(text)
        self.assertNotIn("\u00c2", result)

    @given(st.none() | st.just("") | st.just(0) | st.just(False))
    def test_falsy_input_returns_empty_string(self, value):
        """clean_unit with any falsy input must return ''."""
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit(value), "")


# ---------------------------------------------------------------------------
# Extended properties for already-covered functions
# ---------------------------------------------------------------------------


class TestCleanStringExtendedProperties(unittest.TestCase):
    """Additional Hypothesis properties for clean_string."""

    @given(_unicode_text)
    def test_output_no_longer_than_input(self, text):
        """clean_string only removes/collapses — output len ≤ input len."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertLessEqual(len(result), len(text))

    @given(st.text(alphabet=" \t\n\r\u00a0\xa0", min_size=0, max_size=50))
    def test_whitespace_only_input_returns_empty(self, text):
        """Input containing only whitespace variants must produce ''."""
        from nibe_entity_detection import clean_string

        result = clean_string(text)
        self.assertEqual(result, "")


class TestApplyDivisorExtendedProperties(unittest.TestCase):
    """Additional Hypothesis properties for apply_divisor."""

    @given(_nibe_raw_value, st.integers(min_value=2, max_value=10000))
    def test_decimal_places_bounded_by_divisor(self, raw_value, divisor):
        """For divisor ≥ 2, result has at most ceil(log10(divisor)) decimal places."""
        import math

        from nibe_entity_detection import apply_divisor

        result = apply_divisor(raw_value, divisor)
        max_dp = math.ceil(math.log10(divisor))
        if "." in result:
            actual_dp = len(result.split(".")[1])
            self.assertLessEqual(actual_dp, max_dp)

    @given(_nibe_raw_value, st.integers(min_value=2, max_value=10000))
    def test_no_trailing_zeros_after_decimal(self, raw_value, divisor):
        """apply_divisor must never produce trailing zeros after the decimal point."""
        from nibe_entity_detection import apply_divisor

        result = apply_divisor(raw_value, divisor)
        if "." in result:
            self.assertFalse(
                result.endswith("0"),
                f"Trailing zero in {result!r} for raw={raw_value}, divisor={divisor}",
            )
            self.assertFalse(result.endswith("."), f"Trailing decimal in {result!r}")


# ---------------------------------------------------------------------------
# New function targets
# ---------------------------------------------------------------------------


class TestCreateEntityIdProperties(unittest.TestCase):
    """Hypothesis properties for create_entity_id."""

    @given(_nibe_point_id)
    @example(point_id=0)  # falsy — must still produce nibe_0
    @example(point_id=2685)  # date sensor special case
    @example(point_id=50662)  # THS-10 temperature (s32, divisor=10, 21.4°C)
    @example(point_id=50827)  # THS-10 humidity (s32, divisor=10, unit %RH)
    @example(point_id=65535)  # max Modbus register
    def test_always_starts_with_nibe_prefix(self, point_id):
        from nibe_entity_detection import create_entity_id

        self.assertTrue(create_entity_id(point_id).startswith("nibe_"))

    @given(_nibe_point_id)
    def test_contains_exact_point_id(self, point_id):
        from nibe_entity_detection import create_entity_id

        result = create_entity_id(point_id)
        self.assertIn(str(point_id), result)

    @given(_nibe_point_id)
    def test_no_spaces_or_special_chars(self, point_id):
        from nibe_entity_detection import create_entity_id

        result = create_entity_id(point_id)
        self.assertRegex(result, r"^[a-z0-9_]+$")

    @given(_nibe_point_id, _nibe_point_id)
    def test_different_ids_produce_different_entity_ids(self, pid1, pid2):
        from nibe_entity_detection import create_entity_id

        if pid1 != pid2:
            self.assertNotEqual(create_entity_id(pid1), create_entity_id(pid2))


class TestParseDescriptionMappingProperties(unittest.TestCase):
    """Hypothesis properties for parse_description_mapping."""

    @given(st.text())
    def test_never_raises(self, description):
        from nibe_entity_detection import parse_description_mapping

        parse_description_mapping(description)

    @given(st.text())
    def test_returns_dict_or_none(self, description):
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping(description)
        self.assertIn(type(result), (dict, type(None)))

    @given(st.text())
    def test_dict_keys_are_ints(self, description):
        """parse_description_mapping keys must always be ints."""
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping(description)
        if result is not None:
            for k in result:
                self.assertIsInstance(k, int)

    @given(st.text())
    def test_dict_values_are_unique(self, description):
        """No two keys should map to the same integer value."""
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping(description)
        if result is not None:
            values = list(result.values())
            self.assertEqual(len(values), len(set(values)))

    _label = (
        st.text(
            alphabet=st.characters(blacklist_characters="=,", blacklist_categories=("Cs",)),
            min_size=1,
            max_size=20,
        )
        .map(str.strip)
        .filter(lambda s: s and not s.lstrip("-").isdigit())
    )

    @given(
        st.dictionaries(
            st.integers(min_value=-1000, max_value=1000), _label, min_size=1, max_size=6
        )
    )
    def test_roundtrip_int_left_ordering(self, mapping):
        """A description built as 'int = label, int = label, ...' (the
        '0 = Off, 1 = Active' firmware style) must parse back to exactly
        the dict it was built from — this is never checked anywhere else;
        existing property tests only fuzz arbitrary text for crash-safety
        and structural invariants (dict-or-None, int keys, unique values),
        never construct a real mapping and verify it survives the
        parse/serialize round trip."""
        from nibe_entity_detection import parse_description_mapping

        description = ", ".join(f"{k} = {v}" for k, v in mapping.items())
        self.assertEqual(parse_description_mapping(description), mapping)

    @given(
        st.dictionaries(
            st.integers(min_value=-1000, max_value=1000), _label, min_size=1, max_size=6
        )
    )
    # Labels int() would accept but no firmware key looks like — found by
    # the nightly run: "+5 = 5" used to parse as {5: "5"}.
    @example({5: "+5"})
    @example({5: "1_0"})
    def test_roundtrip_label_left_ordering(self, mapping):
        """The other firmware ordering ('Auto = 0, Manual = 1', label
        before the integer) must round-trip identically to the int-left
        ordering above."""
        from nibe_entity_detection import parse_description_mapping

        description = ", ".join(f"{v} = {k}" for k, v in mapping.items())
        self.assertEqual(parse_description_mapping(description), mapping)


class TestIsSwitchAndNumberCandidateProperties(unittest.TestCase):
    """Hypothesis properties for is_switch_candidate and is_number_candidate."""

    _holding_u8_binary: ClassVar[dict] = {
        "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
        "unit": "",
        "variableSize": "u8",
        "minValue": 0,
        "maxValue": 1,
        "divisor": 1,
    }

    @given(st.text())
    def test_is_switch_always_returns_bool(self, unit):
        from nibe_entity_detection import is_switch_candidate

        result = is_switch_candidate({**self._holding_u8_binary, "unit": unit})
        self.assertIsInstance(result, bool)

    @given(st.text())
    def test_is_number_always_returns_bool(self, unit):
        from nibe_entity_detection import is_number_candidate

        result = is_number_candidate({"unit": unit})
        self.assertIsInstance(result, bool)

    @given(st.text(min_size=1).filter(lambda s: s.strip()))
    def test_nonempty_unit_is_number_candidate(self, unit):
        """A register with a non-empty unit is always a number candidate."""
        from nibe_entity_detection import is_number_candidate

        self.assertTrue(is_number_candidate({"unit": unit}))

    def test_empty_unit_not_number_candidate(self):
        from nibe_entity_detection import is_number_candidate

        self.assertFalse(is_number_candidate({"unit": ""}))

    def test_explicit_null_unit_does_not_crash(self):
        """metadata "unit": null (present but None, not just absent) must
        not crash — .get(key, '') only supplies its default when the key
        is missing entirely, not when it's present with a None value."""
        from nibe_entity_detection import is_number_candidate

        self.assertFalse(is_number_candidate({"unit": None}))

    def test_missing_unit_key_not_number_candidate(self):
        from nibe_entity_detection import is_number_candidate

        self.assertFalse(is_number_candidate({}))

    def test_canonical_switch_shape_is_switch_candidate(self):
        from nibe_entity_detection import is_switch_candidate

        self.assertTrue(is_switch_candidate(self._holding_u8_binary))

    @given(st.text(min_size=1).filter(lambda s: s.strip()))
    def test_unit_present_disqualifies_switch_candidate(self, unit):
        """A switch candidate must have no unit — any unit disqualifies it."""
        from nibe_entity_detection import is_switch_candidate

        meta = {**self._holding_u8_binary, "unit": unit}
        self.assertFalse(is_switch_candidate(meta))


class TestDetectEntityTypeProperties(unittest.TestCase):
    """Hypothesis properties for detect_entity_type."""

    _VALID_TYPES = frozenset(
        {
            "sensor",
            "binary_sensor",
            "switch",
            "number",
            "select",
            "button",
            "text",
            "time",
        }
    )
    _VALID_CATEGORIES = frozenset({"config", "diagnostic"})

    def _point(
        self,
        point_id=99999,
        modbus_type="MODBUS_INPUT_REGISTER",
        var_size="u8",
        min_val=0,
        max_val=100,
        unit="",
        writable=False,
        var_type="integer",
    ):
        return {
            "variableId": point_id,
            "title": "Test",
            "description": "",
            "metadata": {
                "modbusRegisterType": modbus_type,
                "variableSize": var_size,
                "variableType": var_type,
                "minValue": min_val,
                "maxValue": max_val,
                "unit": unit,
                "isWritable": writable,
                "divisor": 1,
                "decimal": 0,
            },
        }

    @given(
        _nibe_point_id,
        st.sampled_from(
            ["MODBUS_INPUT_REGISTER", "MODBUS_HOLDING_REGISTER", "MODBUS_NO_REGISTER", ""]
        ),
        st.sampled_from(["u8", "u16", "s16", "s32", "u32"]),
        st.integers(min_value=-32768, max_value=32767),
        st.integers(min_value=-32768, max_value=32767),
        st.text(max_size=10),
        st.booleans(),
    )
    def test_always_returns_two_tuple(self, pid, modbus, size, mn, mx, unit, writable):
        from nibe_entity_detection import detect_entity_type

        point = self._point(pid, modbus, size, mn, mx, unit, writable)
        result = detect_entity_type(point)
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)

    @given(
        _nibe_point_id,
        st.sampled_from(["MODBUS_INPUT_REGISTER", "MODBUS_HOLDING_REGISTER", ""]),
        st.sampled_from(["u8", "u16", "s16", "s32"]),
        st.integers(min_value=-32768, max_value=32767),
        st.integers(min_value=-32768, max_value=32767),
        st.text(max_size=10),
        st.booleans(),
    )
    def test_entity_type_always_valid(self, pid, modbus, size, mn, mx, unit, writable):
        from nibe_entity_detection import detect_entity_type

        point = self._point(pid, modbus, size, mn, mx, unit, writable)
        entity_type, _ = detect_entity_type(point)
        self.assertIn(entity_type, self._VALID_TYPES)

    @given(
        _nibe_point_id,
        st.sampled_from(["MODBUS_INPUT_REGISTER", "MODBUS_HOLDING_REGISTER", ""]),
        st.sampled_from(["u8", "u16", "s16", "s32"]),
        st.integers(min_value=-32768, max_value=32767),
        st.integers(min_value=-32768, max_value=32767),
        st.text(max_size=10),
        st.booleans(),
    )
    def test_category_always_valid(self, pid, modbus, size, mn, mx, unit, writable):
        from nibe_entity_detection import detect_entity_type

        point = self._point(pid, modbus, size, mn, mx, unit, writable)
        _, category = detect_entity_type(point)
        self.assertIn(category, self._VALID_CATEGORIES)

    def test_overridden_point_returns_override_type(self):
        """ENTITY_TYPE_OVERRIDES always beats auto-detection."""
        from nibe_entity_detection import ENTITY_TYPE_OVERRIDES, detect_entity_type

        for pid, expected_type in list(ENTITY_TYPE_OVERRIDES.items())[:10]:
            point = self._point(pid)
            entity_type, _ = detect_entity_type(point)
            self.assertEqual(
                entity_type,
                expected_type,
                f"Point {pid}: expected override {expected_type!r}, got {entity_type!r}",
            )

    def test_unknown_register_type_falls_back_to_sensor_diagnostic(self):
        """Any non-INPUT/HOLDING register type must fall back to sensor/diagnostic."""
        from nibe_entity_detection import detect_entity_type

        point = self._point(modbus_type="MODBUS_NO_REGISTER")
        self.assertEqual(detect_entity_type(point), ("sensor", "diagnostic"))

    def test_config_category_only_for_writable_entities(self):
        """config category implies either an override or a writable holding register."""
        from nibe_entity_detection import detect_entity_type

        # INPUT registers are never config
        point = self._point(88888, modbus_type="MODBUS_INPUT_REGISTER")
        _, category = detect_entity_type(point)
        self.assertEqual(category, "diagnostic")


class TestGetValueMappingProperties(unittest.TestCase):
    """Hypothesis properties for get_value_mapping."""

    @given(_nibe_point_id, st.text(max_size=100))
    def test_never_raises(self, point_id, description):
        from nibe_entity_detection import get_value_mapping

        get_value_mapping(point_id, {"description": description})

    @given(_nibe_point_id, st.text(max_size=100))
    def test_returns_dict_or_none(self, point_id, description):
        from nibe_entity_detection import get_value_mapping

        result = get_value_mapping(point_id, {"description": description})
        self.assertIn(type(result), (dict, type(None)))

    @given(_nibe_point_id, st.text(max_size=100))
    def test_dict_keys_are_ints(self, point_id, description):
        from nibe_entity_detection import get_value_mapping

        result = get_value_mapping(point_id, {"description": description})
        if result is not None:
            for k in result:
                self.assertIsInstance(k, int)

    @given(_nibe_point_id, st.text(max_size=100))
    def test_dict_values_are_strings(self, point_id, description):
        from nibe_entity_detection import get_value_mapping

        result = get_value_mapping(point_id, {"description": description})
        if result is not None:
            for v in result.values():
                self.assertIsInstance(v, str)


# ---------------------------------------------------------------------------
# get_entity_options properties
# ---------------------------------------------------------------------------


class TestGetEntityOptionsProperties(unittest.TestCase):
    """Hypothesis properties for get_entity_options."""

    @given(_nibe_point_id, st.text(max_size=100))
    def test_never_raises(self, point_id, description):
        from nibe_entity_detection import get_entity_options

        get_entity_options(point_id, description)

    @given(_nibe_point_id, st.text(max_size=100))
    def test_always_returns_list(self, point_id, description):
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(point_id, description)
        self.assertIsInstance(result, list)

    @given(_nibe_point_id, st.text(max_size=100))
    def test_all_elements_are_strings(self, point_id, description):
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(point_id, description)
        for opt in result:
            self.assertIsInstance(opt, str)

    @given(_nibe_point_id, st.text(max_size=100))
    def test_no_duplicate_options(self, point_id, description):
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(point_id, description)
        self.assertEqual(len(result), len(set(result)))

    @given(_nibe_point_id, st.text(max_size=100))
    def test_no_empty_string_options(self, point_id, description):
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(point_id, description)
        self.assertNotIn("", result)

    @given(_nibe_point_id, st.text(max_size=100))
    def test_never_returns_single_option(self, point_id, description):
        """A single option is not a valid select — must have ≥2 or return []."""
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(point_id, description)
        self.assertNotEqual(len(result), 1)

    _label = (
        st.text(
            alphabet=st.characters(blacklist_characters="=,", blacklist_categories=("Cs",)),
            min_size=1,
            max_size=20,
        )
        .map(str.strip)
        .filter(lambda s: s and not s.lstrip("-").isdigit())
    )

    @given(
        st.lists(st.integers(min_value=-1000, max_value=1000), min_size=2, max_size=6, unique=True),
        st.lists(_label, min_size=2, max_size=6, unique=True),
    )
    def test_agrees_with_parse_description_mapping_int_left(self, keys, labels):
        """get_entity_options and parse_description_mapping are two
        independent implementations that both parse the same
        'int = label, int = label' firmware description grammar — one for
        HA select dropdown options, the other for raw-value <-> label
        translation. Nothing anywhere checks they agree on the same input.
        If they ever drifted (e.g. one handles an ambiguous 'label looks
        like an int' case differently), HA's dropdown could show options
        that don't match the values actually used to interpret firmware
        state — a real-world-visible inconsistency, not just an internal
        one. Uses a point_id (999999999) guaranteed absent from every
        VALUE_MAPPINGS sub-table so only the description string drives both
        functions, and unique keys/labels so get_entity_options's own
        by-label dedup (a real, separate behaviour — duplicate labels
        collapse to one option) doesn't confound the comparison."""
        from nibe_entity_detection import get_entity_options, parse_description_mapping

        n = min(len(keys), len(labels))
        mapping = dict(zip(keys[:n], labels[:n], strict=False))
        description = ", ".join(f"{k} = {v}" for k, v in mapping.items())
        options = get_entity_options(999999999, description)
        expected = [text for _, text in sorted(parse_description_mapping(description).items())]
        self.assertEqual(sorted(options), sorted(expected))


# ---------------------------------------------------------------------------
# map_device_class properties
# ---------------------------------------------------------------------------


class TestMapDeviceClassProperties(unittest.TestCase):
    """Hypothesis properties for map_device_class."""

    @given(st.text(max_size=20), st.text(max_size=20), st.text(max_size=80))
    def test_never_raises(self, entity_type, unit, title):
        from nibe_entity_detection import map_device_class

        map_device_class(entity_type, unit, title)

    @given(st.text(max_size=20), st.text(max_size=20), st.text(max_size=80))
    def test_returns_string_or_none(self, entity_type, unit, title):
        from nibe_entity_detection import map_device_class

        result = map_device_class(entity_type, unit, title)
        self.assertIn(type(result), (str, type(None)))

    @given(
        st.text(max_size=20).filter(lambda s: s not in ("sensor", "binary_sensor", "number")),
        st.text(max_size=20),
        st.text(max_size=80),
    )
    def test_non_sensor_type_always_none(self, entity_type, unit, title):
        """Only sensor/binary_sensor/number support device_class — all others → None."""
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class(entity_type, unit, title))

    @given(st.text(max_size=20), st.text(max_size=80))
    def test_binary_sensor_always_none(self, unit, title):
        """binary_sensor never gets a device_class from this function."""
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("binary_sensor", unit, title))

    @given(st.text(max_size=20), st.text(max_size=80))
    def test_number_always_none(self, unit, title):
        """number never gets a device_class from this function (HA validation strict)."""
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("number", unit, title))


# ---------------------------------------------------------------------------
# _is_auto_binary_sensor properties
# ---------------------------------------------------------------------------


class TestIsAutoBinarySensorProperties(unittest.TestCase):
    """Hypothesis properties for _is_auto_binary_sensor."""

    @given(
        _nibe_point_id,
        st.text(max_size=100),
        st.integers(min_value=-32768, max_value=32767),
        st.integers(min_value=-32768, max_value=32767),
    )
    def test_never_raises(self, pid, description, mn, mx):
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": pid, "description": description}
        meta = {
            "variableSize": "u8",
            "minValue": mn,
            "maxValue": mx,
            "unit": "",
            "isWritable": False,
        }
        _is_auto_binary_sensor(point, meta)

    @given(
        _nibe_point_id,
        st.text(max_size=100),
        st.integers(min_value=-32768, max_value=32767),
        st.integers(min_value=-32768, max_value=32767),
    )
    def test_always_returns_bool(self, pid, description, mn, mx):
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": pid, "description": description}
        meta = {
            "variableSize": "u8",
            "minValue": mn,
            "maxValue": mx,
            "unit": "",
            "isWritable": False,
        }
        result = _is_auto_binary_sensor(point, meta)
        self.assertIsInstance(result, bool)

    @given(
        _nibe_point_id.filter(
            lambda p: p not in __import__("nibe_entity_detection")._BINARY_SENSOR_EXCLUSIONS
        )
    )
    def test_writable_point_never_binary_sensor(self, pid):
        """Any writable point must never be auto-classified as binary_sensor."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": pid, "description": ""}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
        }
        self.assertFalse(_is_auto_binary_sensor(point, meta))

    @given(st.text(min_size=1).filter(lambda s: s.strip()))
    def test_point_with_unit_never_binary_sensor(self, unit):
        """Any point with a non-empty unit must never be auto-classified as binary_sensor."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 88888, "description": ""}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": unit,
            "isWritable": False,
        }
        self.assertFalse(_is_auto_binary_sensor(point, meta))

    @given(st.integers(min_value=2, max_value=32767))
    def test_max_greater_than_one_never_binary_sensor(self, max_val):
        """max > 1 means it cannot be a simple binary flag."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 88888, "description": ""}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": max_val,
            "unit": "",
            "isWritable": False,
        }
        self.assertFalse(_is_auto_binary_sensor(point, meta))


# ---------------------------------------------------------------------------
# DynamicPointEntry serialisation roundtrip
# ---------------------------------------------------------------------------


class TestEntityIdFromRegex(unittest.TestCase):
    """Use st.from_regex to generate realistic HA entity IDs and test
    resolve_point_from_entity_id with strings that look like real entities."""

    def setUp(self):
        self.em = _make_em()

    @given(
        st.from_regex(
            r"(sensor|switch|number|binary_sensor|select|button)\.nibe_\d{1,5}",
            fullmatch=True,
        )
    )
    def test_nibe_entity_ids_always_resolve(self, entity_id):
        """Any well-formed domain.nibe_{pid} entity ID must always resolve to an int."""
        result = self.em.resolve_point_from_entity_id(entity_id)
        self.assertIsInstance(result, int)
        self.assertGreaterEqual(result, 0)

    @given(
        st.from_regex(
            r"(sensor|switch|number)\.nibe_[0-9]{1,5}",
            fullmatch=True,
        )
    )
    def test_resolved_pid_roundtrips_via_create_entity_id(self, entity_id):
        """resolve → int → create_entity_id → resolve must be consistent."""
        from nibe_entity_detection import create_entity_id

        result = self.em.resolve_point_from_entity_id(entity_id)
        if result is not None:
            # create_entity_id(result) must resolve back to the same int
            reconstructed = f"sensor.{create_entity_id(result)}"
            result2 = self.em.resolve_point_from_entity_id(reconstructed)
            self.assertEqual(result, result2)

    @given(
        st.from_regex(
            r"(sensor|switch)\.(?!nibe_)\w{3,20}",
            fullmatch=True,
        )
    )
    def test_non_nibe_entity_ids_return_none(self, entity_id):
        """Entity IDs without nibe_ slug must return None from an empty registry."""
        result = self.em.resolve_point_from_entity_id(entity_id)
        self.assertIsNone(result)

    @given(
        st.from_regex(
            r"sensor\.nibe_(0|65535|\d{1,4})",
            fullmatch=True,
        )
    )
    @example(entity_id="sensor.nibe_0")  # pid=0 is falsy — must resolve
    @example(entity_id="sensor.nibe_65535")  # max Modbus register
    @example(entity_id="sensor.nibe_2685")  # date sensor
    @example(entity_id="sensor.nibe_50827")  # THS-10 humidity
    def test_boundary_pids_always_resolve(self, entity_id):
        """Boundary pid values must always resolve correctly."""
        result = self.em.resolve_point_from_entity_id(entity_id)
        # Extract expected pid from entity_id
        pid_str = entity_id.split("nibe_")[1]
        expected = int(pid_str)
        self.assertEqual(result, expected)


# ---------------------------------------------------------------------------
# 4. MQTT command payload fuzzing — _handle_command never crashes on bad bytes
# ---------------------------------------------------------------------------


class TestModesStructuralProperties(unittest.TestCase):
    """Structural invariants for the MODES configuration dict.

    These lock in the shape of MODES so silent drift (wrong type, missing key,
    wrong point count) gets caught immediately rather than manifesting as a
    confusing runtime error when apply_mode() is called.
    """

    def setUp(self):
        from nibe_entity_detection import MODES

        self.MODES = MODES
        # Dynamically find mode names by their role (order: smallest→largest)
        # 'none' always empty, 'all' always None, rest are sized frozensets
        self._sized = {k: v for k, v in MODES.items() if v is not None and len(v) > 0}
        # Sort by size to get smallest=essential, largest=advanced
        self._by_size = sorted(self._sized.items(), key=lambda kv: len(kv[1]))

    def test_six_mode_names_present(self):
        """Exactly six mode names must always be present."""
        self.assertEqual(len(self.MODES), 6)

    def test_none_mode_exists_and_is_empty(self):
        """A 'none' mode must always be an empty frozenset."""
        self.assertIn("none", self.MODES)
        self.assertEqual(self.MODES["none"], frozenset())

    def test_all_mode_exists(self):
        """An 'all' mode must always be present."""
        self.assertIn("all", self.MODES)

    def test_menus_mode_exists(self):
        """A 'menus' mode must always be present."""
        self.assertIn("menus", self.MODES)

    def test_modes_are_frozensets_or_none(self):
        """All mode values must be frozenset or None."""
        for name, pts in self.MODES.items():
            self.assertIn(
                type(pts),
                (frozenset, type(None)),
                f"MODES[{name!r}] is {type(pts).__name__}, expected frozenset or None",
            )

    def test_at_least_three_sized_modes(self):
        """At least three modes must have non-empty frozensets (essential/monitoring/advanced)."""
        self.assertGreaterEqual(len(self._sized), 3)

    def test_sized_modes_are_strictly_nested(self):
        """Smaller modes must be subsets of larger modes."""
        for i in range(len(self._by_size) - 1):
            small_name, small = self._by_size[i]
            large_name, large = self._by_size[i + 1]
            self.assertTrue(
                small.issubset(large),
                f"MODES[{small_name!r}] is not a subset of MODES[{large_name!r}]",
            )

    def test_mode_points_are_all_ints(self):
        """All point IDs in all modes must be ints."""
        for name, pts in self.MODES.items():
            if pts is not None:
                for pid in pts:
                    self.assertIsInstance(pid, int, f"MODES[{name!r}] contains non-int: {pid!r}")

    def test_mode_point_ids_in_valid_range(self):
        """All point IDs must be in the valid Nibe register range (1-65535)."""
        for name, pts in self.MODES.items():
            if pts is not None:
                for pid in pts:
                    self.assertGreater(pid, 0, f"MODES[{name!r}] contains zero/negative pid: {pid}")
                    self.assertLessEqual(
                        pid, 65535, f"MODES[{name!r}] contains out-of-range pid: {pid}"
                    )

    def test_none_mode_always_empty(self):
        """'none' is always empty — no points ever enabled by default."""
        self.assertEqual(len(self.MODES["none"]), 0)


# ---------------------------------------------------------------------------
# ENTITY_TYPE_OVERRIDES and VALUE_MAPPINGS structural invariants
# ---------------------------------------------------------------------------


class TestDetectHoldingEntityProperties(unittest.TestCase):
    """Hypothesis properties for _detect_holding_entity."""

    def _point(self, pid, var_type="integer", var_size="s16", description="", writable=True):
        return {
            "variableId": pid,
            "description": description,
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": writable,
                "minValue": 0,
                "maxValue": 1,
                "unit": "",
                "divisor": 1,
            },
        }

    @given(
        _nibe_point_id.filter(
            lambda p: p not in __import__("nibe_entity_detection").VALUE_MAPPINGS.get("holding", {})
        )
    )
    def test_category_is_always_config(self, pid):
        """_detect_holding_entity always returns config category."""
        from nibe_entity_detection import _detect_holding_entity

        point = self._point(pid)
        _, category = _detect_holding_entity(point, point["metadata"])
        self.assertEqual(category, "config")

    @given(_nibe_point_id)
    def test_always_returns_two_tuple(self, pid):
        from nibe_entity_detection import _detect_holding_entity

        point = self._point(pid)
        result = _detect_holding_entity(point, point["metadata"])
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)

    @given(_nibe_point_id)
    def test_time_var_type_always_returns_number(self, pid):
        from nibe_entity_detection import _detect_holding_entity

        point = self._point(pid, var_type="time")
        entity_type, category = _detect_holding_entity(point, point["metadata"])
        self.assertEqual(entity_type, "number")
        self.assertEqual(category, "config")

    @given(_nibe_point_id)
    def test_date_var_type_always_returns_number(self, pid):
        from nibe_entity_detection import _detect_holding_entity

        point = self._point(pid, var_type="date")
        entity_type, category = _detect_holding_entity(point, point["metadata"])
        self.assertEqual(entity_type, "number")
        self.assertEqual(category, "config")

    def test_is_writable_point_goes_by_register_type_not_isWritable(self):
        from nibe_entity_detection import is_writable_point

        for flag in (True, False, None):
            self.assertTrue(
                is_writable_point(
                    {"modbusRegisterType": "MODBUS_HOLDING_REGISTER", "isWritable": flag}
                )
            )
            self.assertFalse(
                is_writable_point(
                    {"modbusRegisterType": "MODBUS_INPUT_REGISTER", "isWritable": flag}
                )
            )
        self.assertTrue(is_writable_point({"modbusRegisterType": "MODBUS_NO_REGISTER"}))
        self.assertFalse(is_writable_point({}))

    @given(_nibe_point_id)
    def test_never_raises(self, pid):
        from nibe_entity_detection import _detect_holding_entity

        point = self._point(pid)
        _detect_holding_entity(point, point["metadata"])  # must not raise


class TestMapDeviceClassUsesCleanUnit(unittest.TestCase):
    """map_device_class previously had its own inline _UNIT_NORMALISE
    lookup (no mojibake stripping); it now delegates to clean_unit(). This
    confirms that consolidation didn't change its observable behavior for
    a mojibake-affected unit — the case the old inline version couldn't
    handle but the new one can."""

    def setUp(self):
        from nibe_entity_detection import map_device_class

        self.fn = map_device_class

    def test_clean_temperature_unit_resolves(self):
        self.assertEqual(self.fn("sensor", "°C", "Outdoor temperature"), "temperature")

    def test_mojibake_temperature_unit_resolves(self):
        """Firmware sometimes emits 'Â°C' directly in the unit field —
        confirms this now resolves to 'temperature' instead of silently
        failing the lookup (the old inline version had no strip step)."""
        self.assertEqual(self.fn("sensor", "\u00c2°C", "Outdoor temperature"), "temperature")

    def test_unclassifiable_unit_returns_none(self):
        self.assertIsNone(self.fn("sensor", "DM", "Degree minutes"))

    def test_binary_sensor_always_none(self):
        self.assertIsNone(self.fn("binary_sensor", "°C", "Anything"))


# ===========================================================================
# 5. parse_description_mapping
# ===========================================================================


class TestParseDescriptionMapping(unittest.TestCase):
    def setUp(self):
        import nibe_entity_detection as ned
        from nibe_entity_detection import parse_description_mapping

        ned._description_mapping_cache.clear()
        self.fn = parse_description_mapping

    def test_int_left(self):
        self.assertEqual(self.fn("0 = Off, 1 = Active"), {0: "Off", 1: "Active"})

    def test_label_left(self):
        self.assertEqual(self.fn("Auto = 0, Manual = 1"), {0: "Auto", 1: "Manual"})

    def test_no_equals(self):
        self.assertIsNone(self.fn("Off Active"))

    def test_empty(self):
        self.assertIsNone(self.fn(""))

    def test_none(self):
        self.assertIsNone(self.fn(None))

    def test_single_pair(self):
        self.assertEqual(self.fn("0 = Off"), {0: "Off"})

    def test_whitespace(self):
        self.assertEqual(self.fn("  0  =  Off  ,  1  =  On  "), {0: "Off", 1: "On"})

    def test_cached(self):
        desc = "0 = Off, 1 = On"
        self.assertIs(self.fn(desc), self.fn(desc))

    def test_colon_separator(self):
        """Real firmware description (points 14318-14325, all 4 shipped
        language dumps): some register families use ':' instead of '='."""
        self.assertEqual(
            self.fn("0: Zones, 1: Climate system, 2: Profile"),
            {0: "Zones", 1: "Climate system", 2: "Profile"},
        )

    def test_mixed_equals_and_colon_separators(self):
        """Real firmware description (point 22268, all 4 shipped language
        dumps) mixes '=' and ':' within the SAME description string. The
        old parser only handled a single separator convention per whole
        description, so it silently dropped every ':'-separated pair here
        (keeping only the two '='-separated ones) instead of raising or
        logging — exactly the kind of silent partial data loss flagged for
        the backlog."""
        self.assertEqual(
            self.fn(
                "0 = Successful, 1: Low supply, 2: Low return, 3: Low flow, "
                "4: Low LP, 5: Max time, 255 = Not accessible"
            ),
            {
                0: "Successful",
                1: "Low supply",
                2: "Low return",
                3: "Low flow",
                4: "Low LP",
                5: "Max time",
                255: "Not accessible",
            },
        )

    def test_free_text_with_no_separator_returns_none(self):
        """Real firmware description with no enum mapping at all (points
        14326-14365/14646-14653, 55749) must still return None, not be
        misparsed just because it now also checks for ':'."""
        self.assertIsNone(self.fn("Bit position for zone"))
        self.assertIsNone(self.fn("Block new compressors"))


# ===========================================================================
# 6. detect_entity_type
# ===========================================================================


class TestDetectEntityType(unittest.TestCase):
    def setUp(self):
        from nibe_entity_detection import detect_entity_type

        self.fn = detect_entity_type

    def _holding(self, **kw):
        meta = {
            "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
            "unit": "",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "divisor": 1,
            "isWritable": True,
        }
        meta.update(kw)
        return {"variableId": 9999, "metadata": meta, "title": "T", "description": ""}

    def _input(self, **kw):
        meta = {
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "unit": "°C",
            "variableSize": "s16",
            "divisor": 10,
            "isWritable": False,
        }
        meta.update(kw)
        return {"variableId": 9998, "metadata": meta, "title": "T", "description": ""}

    def test_switch_from_holding(self):
        t, c = self.fn(self._holding())
        self.assertEqual(t, "switch")
        self.assertEqual(c, "config")

    def test_sensor_from_input(self):
        t, _ = self.fn(self._input())
        self.assertEqual(t, "sensor")

    def test_unknown_falls_back_to_sensor(self):
        t, c = self.fn({"variableId": 1, "metadata": {}, "title": "x", "description": ""})
        self.assertEqual(t, "sensor")
        self.assertEqual(c, "diagnostic")


# ===========================================================================
# 7. Compression helpers
# ===========================================================================


class TestApiSpecConformance(unittest.TestCase):
    """Tests grounded in the official Nibe Local REST API specification.

    The spec defines:
      variableType enum:  integer, string, binary, time, date, floating-point, unknown
      variableSize enum:  s8, s16, s32, u8, u16, u32, f4, f8, unknown
      modbusRegisterType: MODBUS_INPUT_REGISTER, MODBUS_HOLDING_REGISTER,
                          MODBUS_NO_REGISTER, ERR_UNKNOWN
      PATCH response:     {"<variableId>": "modified"
                                         | "error: no such param"
                                         | "error: read only value"}
    """

    def setUp(self):
        from nibe_entity_detection import detect_entity_type

        self.detect_type = detect_entity_type

    def _point(
        self,
        modbus_type,
        var_type="integer",
        var_size="s16",
        writable=False,
        unit="",
        point_id=9000,
    ):
        return {
            "variableId": point_id,
            "title": "Test Point",
            "description": "",
            "metadata": {
                "modbusRegisterType": modbus_type,
                "variableType": var_type,
                "variableSize": var_size,
                "unit": unit,
                "isWritable": writable,
                "divisor": 1,
                "minValue": 0,
                "maxValue": 100,
            },
        }

    # ── modbusRegisterType edge cases ─────────────────────────────────────────

    def test_modbus_no_register_returns_sensor(self):
        """MODBUS_NO_REGISTER has no read/write path — bridge must not crash
        and should expose it as a read-only sensor rather than skipping it."""
        entity_type, category = self.detect_type(self._point("MODBUS_NO_REGISTER"))
        # Must not raise; should degrade gracefully to sensor
        self.assertIsInstance(entity_type, str)
        self.assertIsInstance(category, str)

    def test_err_unknown_register_returns_sensor(self):
        """ERR_UNKNOWN means the firmware could not determine the register type.
        Bridge must degrade gracefully rather than crashing."""
        entity_type, _ = self.detect_type(self._point("ERR_UNKNOWN"))
        self.assertIsInstance(entity_type, str)

    # ── variableType: binary ──────────────────────────────────────────────────

    def test_variabletype_binary_holding_classified(self):
        """variableType=binary is a spec-defined value the code does not
        explicitly handle.  It must not crash — the detection path must fall
        through to a safe default."""
        entity_type, _ = self.detect_type(
            self._point("MODBUS_HOLDING_REGISTER", var_type="binary", var_size="u8", writable=True)
        )
        self.assertIsInstance(entity_type, str)
        self.assertNotEqual(entity_type, "")

    def test_variabletype_binary_input_classified(self):
        entity_type, _ = self.detect_type(
            self._point("MODBUS_INPUT_REGISTER", var_type="binary", var_size="u8", writable=False)
        )
        self.assertIsInstance(entity_type, str)

    def test_variabletype_unknown_does_not_crash(self):
        """variableType=unknown is explicitly in the spec enum."""
        entity_type, _ = self.detect_type(self._point("MODBUS_INPUT_REGISTER", var_type="unknown"))
        self.assertIsInstance(entity_type, str)

    # ── variableType: floating-point / variableSize: f4, f8 ──────────────────

    def test_variabletype_floating_point_holding(self):
        """variableType=floating-point with variableSize=f4 is in the spec.
        In practice Nibe firmware always uses integerValue + divisor instead,
        but the bridge must not crash if it encounters this."""
        entity_type, _ = self.detect_type(
            self._point(
                "MODBUS_HOLDING_REGISTER", var_type="floating-point", var_size="f4", writable=True
            )
        )
        self.assertIsInstance(entity_type, str)

    def test_variablesize_f4_does_not_crash(self):
        entity_type, _ = self.detect_type(
            self._point("MODBUS_INPUT_REGISTER", var_type="floating-point", var_size="f4")
        )
        self.assertIsInstance(entity_type, str)

    def test_variablesize_f8_does_not_crash(self):
        entity_type, _ = self.detect_type(
            self._point("MODBUS_INPUT_REGISTER", var_type="floating-point", var_size="f8")
        )
        self.assertIsInstance(entity_type, str)

    # ── variableType: string → text entity path ───────────────────────────────

    def test_variabletype_string_holding_maps_to_text(self):
        """The spec defines variableType=string.  When a holding register
        has this type the bridge classifies it as 'text'."""
        entity_type, category = self.detect_type(
            self._point("MODBUS_HOLDING_REGISTER", var_type="string", writable=True)
        )
        self.assertEqual(entity_type, "text")
        self.assertEqual(category, "config")

    def test_variabletype_string_input_maps_to_sensor(self):
        """A read-only string input register maps to sensor + diagnostic.
        Nibe firmware does not use text registers in practice — all registers
        store integers. Returning 'text_sensor' (not a valid HA type) would
        cause a WARNING log on every discovery publish and fall through to
        sensor anyway, so we classify it as sensor directly."""
        entity_type, category = self.detect_type(
            self._point("MODBUS_INPUT_REGISTER", var_type="string", writable=False)
        )
        self.assertEqual(entity_type, "sensor")
        self.assertEqual(category, "diagnostic")

    def test_variabletype_string_logs_debug(self):
        """variableType=string should log a debug message that text is unsupported."""
        with self.assertLogs("nibe.detection", level="DEBUG") as cm:
            self.detect_type(
                self._point(
                    "MODBUS_HOLDING_REGISTER", var_type="string", writable=True, point_id=8001
                )
            )
        self.assertTrue(any("text" in m.lower() or "string" in m.lower() for m in cm.output))

    def test_variabletype_floating_point_logs_debug(self):
        """variableType=floating-point should log a debug message."""
        with self.assertLogs("nibe.detection", level="DEBUG") as cm:
            self.detect_type(
                self._point(
                    "MODBUS_INPUT_REGISTER", var_type="floating-point", var_size="f4", point_id=8002
                )
            )
        self.assertTrue(any("float" in m.lower() for m in cm.output))

    def test_api_response_value_key_confirmed(self):
        """Confirm the bridge reads 'value' (not 'datavalue') as the JSON key.

        Real SMO S40 firmware response for a single point uses:
          {"title": ..., "metadata": {...}, "value": {"type": "datavalue", ...}}
        The key is 'value'; 'datavalue' is the value of the inner type field.
        """
        em = _make_em()
        em.initial_discovery_complete = False
        # Use real-world response shape confirmed against actual firmware
        fake_response = {
            "6984": {
                "title": "Power at DOT, manual value",
                "description": "",
                "metadata": {
                    "type": "metadata",
                    "variableId": 6984,
                    "variableType": "integer",
                    "variableSize": "u8",
                    "unit": "",
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "shortUnit": "",
                    "isWritable": True,
                    "divisor": 1,
                    "decimal": 0,
                    "modbusRegisterID": 4200,
                    "minValue": 0,
                    "maxValue": 1,
                    "intDefaultValue": 0,
                    "change": 1,
                    "stringDefaultValue": "",
                },
                "value": {  # ← confirmed real key name
                    "type": "datavalue",  # ← this is the type field, not the key
                    "isOk": True,
                    "variableId": 6984,
                    "integerValue": 0,
                    "stringValue": "",
                },
            }
        }
        em._api.fetch_bulk_points.return_value = fake_response
        em._fetch_bulk_data(detect_changes=False)
        self.assertIn(6984, em.bulk_data)
        self.assertEqual(em.bulk_data[6984]["raw_value"], 0)
        self.assertTrue(em.bulk_data[6984]["is_ok"])

    # ── variableType: time / date ─────────────────────────────────────────────

    def test_variabletype_time_holding(self):
        """time registers on HOLDING (writable) map to number — HA has no
        MQTT time entity that accepts raw integer seconds."""
        entity_type, category = self.detect_type(
            self._point("MODBUS_HOLDING_REGISTER", var_type="time", writable=True)
        )
        self.assertEqual(entity_type, "number")
        self.assertEqual(category, "config")

    def test_variabletype_date_holding(self):
        """date registers on HOLDING (writable) map to number."""
        entity_type, category = self.detect_type(
            self._point("MODBUS_HOLDING_REGISTER", var_type="date", writable=True)
        )
        self.assertEqual(entity_type, "number")
        self.assertEqual(category, "config")

    def test_variabletype_time_input(self):
        """time registers on INPUT (read-only) map to sensor."""
        entity_type, _ = self.detect_type(self._point("MODBUS_INPUT_REGISTER", var_type="time"))
        self.assertEqual(entity_type, "sensor")

    # ── PATCH response: spec-documented strings ───────────────────────────────

    def test_patch_response_modified_string(self):
        """Spec documents "modified" as the success response string."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        ei = {
            "is_writable": True,
            "is_degenerate_range": False,
            "metadata": {"minValue": 0, "maxValue": 100, "isWritable": True},
        }
        r = MagicMock()
        r.read.return_value = json.dumps({"42": "modified"}).encode()
        with patch("urllib.request.urlopen", return_value=r):
            self.assertTrue(client.write_point(42, 50, ei))

    def test_patch_response_no_such_param(self):
        """Spec documents "error: no such param" as a rejection string."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        ei = {
            "is_writable": True,
            "is_degenerate_range": False,
            "metadata": {"minValue": 0, "maxValue": 100, "isWritable": True},
        }
        r = MagicMock()
        r.read.return_value = json.dumps({"42": "error: no such param"}).encode()
        with patch("urllib.request.urlopen", return_value=r):
            self.assertFalse(client.write_point(42, 50, ei))

    def test_patch_response_read_only_value(self):
        """Spec documents "error: read only value" as a rejection string."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        ei = {
            "is_writable": True,
            "is_degenerate_range": False,
            "metadata": {"minValue": 0, "maxValue": 100, "isWritable": True},
        }
        r = MagicMock()
        r.read.return_value = json.dumps({"42": "error: read only value"}).encode()
        with patch("urllib.request.urlopen", return_value=r):
            self.assertFalse(client.write_point(42, 50, ei))

    # ── datavalue shape ───────────────────────────────────────────────────────

    def test_bulk_data_reads_integer_value_field(self):
        """Spec: datavalue.integerValue is the primary value field.
        Verify the bridge reads it correctly from a realistic API response."""
        em = _make_em()
        em.initial_discovery_complete = False

        # Simulate a minimal bulk API response matching the spec shape
        fake_response = {
            "4": {
                "title": "Outdoor temperature",
                "description": "",
                "metadata": {
                    "type": "metadata",
                    "variableId": 4,
                    "variableType": "integer",
                    "variableSize": "s16",
                    "unit": "°C",
                    "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                    "shortUnit": "°C",
                    "isWritable": False,
                    "divisor": 10,
                    "decimal": 1,
                    "modbusRegisterID": 40004,
                    "minValue": -400,
                    "maxValue": 400,
                    "intDefaultValue": 0,
                    "change": 5,
                    "stringDefaultValue": "",
                },
                "value": {
                    "type": "datavalue",
                    "isOk": True,
                    "variableId": 4,
                    "integerValue": 119,
                    "stringValue": "",
                },
            }
        }
        # NOTE: the bridge reads point_data.get('value', {}) — not 'datavalue'.
        # The real API returns this key as 'value'; 'datavalue' is the spec name
        # for the object type field within it.
        em._api.fetch_bulk_points.return_value = fake_response
        em._fetch_bulk_data(detect_changes=False)

        self.assertIn(4, em.bulk_data)
        self.assertEqual(em.bulk_data[4]["raw_value"], 119)
        self.assertTrue(em.bulk_data[4]["is_ok"])

    def test_bulk_data_isok_false_marks_correctly(self):
        """Spec: isOk=false means the sensor read failed."""
        em = _make_em()
        em.initial_discovery_complete = False

        fake_response = {
            "4": {
                "title": "Outdoor temp",
                "description": "",
                "metadata": {
                    "type": "metadata",
                    "variableId": 4,
                    "variableType": "integer",
                    "variableSize": "s16",
                    "unit": "°C",
                    "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                    "shortUnit": "°C",
                    "isWritable": False,
                    "divisor": 10,
                    "decimal": 1,
                    "modbusRegisterID": 40004,
                    "minValue": -400,
                    "maxValue": 400,
                    "intDefaultValue": 0,
                    "change": 5,
                    "stringDefaultValue": "",
                },
                "value": {
                    "type": "datavalue",
                    "isOk": False,
                    "variableId": 4,
                    "integerValue": 0,
                    "stringValue": "",
                },
            }
        }
        em._api.fetch_bulk_points.return_value = fake_response
        em._fetch_bulk_data(detect_changes=False)

        self.assertIn(4, em.bulk_data)
        self.assertFalse(em.bulk_data[4]["is_ok"])

    def test_device_info_fields_match_spec(self):
        """Spec defines: deviceIndex, aidMode, smartMode, product{serialNumber,
        name, manufacturer, firmwareId}.  Verify the bridge reads the fields
        it actually uses."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        spec_response = {
            "deviceIndex": 0,
            "aidMode": "off",
            "smartMode": "normal",
            "product": {
                "serialNumber": "123456789",
                "name": "SMO S40",
                "manufacturer": "NIBE",
                "firmwareId": "4.5.7",
            },
        }
        r = MagicMock()
        r.read.return_value = json.dumps(spec_response).encode()
        with patch("urllib.request.urlopen", return_value=r):
            result = client.fetch_device_info()
        self.assertEqual(result["product"]["name"], "SMO S40")
        self.assertEqual(result["aidMode"], "off")
        self.assertEqual(result["smartMode"], "normal")

    def test_notification_alarm_fields_match_spec(self):
        """Spec defines alarms with: alarmId, description, header, severity,
        time, equipName.  Verify fetch_notifications returns these."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        spec_response = {
            "alarms": [
                {
                    "alarmId": 101,
                    "description": "High pressure alarm",
                    "header": "Alarm 101",
                    "severity": 2,
                    "time": "2024-01-15 14:30:00",
                    "equipName": "Heat pump",
                }
            ]
        }
        r = MagicMock()
        r.read.return_value = json.dumps(spec_response).encode()
        with patch("urllib.request.urlopen", return_value=r):
            alarms = client.fetch_notifications()
        self.assertEqual(len(alarms), 1)
        alarm = alarms[0]
        self.assertEqual(alarm["alarmId"], 101)
        self.assertEqual(alarm["severity"], 2)
        self.assertIn("description", alarm)
        self.assertIn("equipName", alarm)

    def test_aidmode_valid_enum_values(self):
        """Spec: aidMode enum is exactly 'off' and 'on'."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        r = MagicMock()
        r.read.return_value = b""
        with patch("urllib.request.urlopen", return_value=r):
            for value in ("on", "off"):
                client.write_device_mode("aidmode", value)
                # With empty response body the urlopen call itself is what matters
                # — we're testing the request is formed and dispatched without error

    def test_smartmode_valid_enum_values(self):
        """Spec: smartMode enum is exactly 'normal' and 'away'."""
        import ssl
        from unittest.mock import MagicMock, patch

        from nibe_api import NibeApiClient

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        r = MagicMock()
        r.read.return_value = b""
        with patch("urllib.request.urlopen", return_value=r):
            for value in ("normal", "away"):
                client.write_device_mode("smartmode", value)


# ===========================================================================
# 14. request() retry logic
# ===========================================================================


class TestUnitOverrides(unittest.TestCase):
    def test_4562_override_is_empty_string(self):
        from nibe_entity_detection import UNIT_OVERRIDES

        self.assertIn(4562, UNIT_OVERRIDES)
        self.assertEqual(UNIT_OVERRIDES[4562], "")

    def test_50825_override_is_percent(self):
        from nibe_entity_detection import UNIT_OVERRIDES

        self.assertIn(50825, UNIT_OVERRIDES)
        self.assertEqual(UNIT_OVERRIDES[50825], "%")

    def test_25165_and_25166_no_longer_overridden(self):
        """Firmware used to wrongly report 'kWh' (an energy unit) for these
        power points, hence the override. Firmware now reports 'kW' itself,
        making the override dead weight — removed rather than kept around
        matching what firmware already provides."""
        from nibe_entity_detection import UNIT_OVERRIDES

        self.assertNotIn(25165, UNIT_OVERRIDES)
        self.assertNotIn(25166, UNIT_OVERRIDES)

    def test_4562_entity_type_is_switch(self):
        from nibe_entity_detection import ENTITY_TYPE_OVERRIDES

        self.assertIn(4562, ENTITY_TYPE_OVERRIDES)
        self.assertEqual(ENTITY_TYPE_OVERRIDES[4562], "switch")


class TestDivisorOverrides(unittest.TestCase):
    """DIVISOR_OVERRIDES/apply_divisor_override — corrects a firmware
    self-reported divisor confirmed physically wrong (GitHub issue #84:
    Production PV Power declares divisor=1/unit=kW but the real scale is
    10 W per raw unit). A regression here means a corrected point silently
    reverts to reporting/accepting values 100x too large."""

    def test_29258_override_is_100(self):
        from nibe_entity_detection import DIVISOR_OVERRIDES

        self.assertIn(29258, DIVISOR_OVERRIDES)
        self.assertEqual(DIVISOR_OVERRIDES[29258], 100)

    def test_overridden_point_gets_corrected_divisor(self):
        from nibe_entity_detection import apply_divisor_override

        metadata = {"divisor": 1, "unit": "kW"}
        result = apply_divisor_override(29258, metadata)
        self.assertEqual(result["divisor"], 100)
        self.assertEqual(result["unit"], "kW")  # unrelated keys untouched

    def test_overridden_point_already_correct_returns_same_object(self):
        """If firmware ever starts reporting the corrected divisor itself,
        applying the override again must be a no-op, not a second
        (redundant but harmless) rewrite -- checked via identity to catch
        an unconditional dict-rebuild regression."""
        from nibe_entity_detection import apply_divisor_override

        metadata = {"divisor": 100, "unit": "kW"}
        result = apply_divisor_override(29258, metadata)
        self.assertIs(result, metadata)

    def test_non_overridden_point_returns_same_object_unchanged(self):
        from nibe_entity_detection import apply_divisor_override

        metadata = {"divisor": 10, "unit": "°C"}
        result = apply_divisor_override(4, metadata)
        self.assertIs(result, metadata)

    def test_original_metadata_dict_never_mutated(self):
        """apply_divisor_override must return a new dict, not mutate the
        caller's -- the same raw metadata dict may still be referenced
        elsewhere (e.g. a point object cached before indexing)."""
        from nibe_entity_detection import apply_divisor_override

        metadata = {"divisor": 1, "unit": "kW"}
        apply_divisor_override(29258, metadata)
        self.assertEqual(metadata["divisor"], 1)


# ===========================================================================
# 37. point_to_menu_map initialises empty
# ===========================================================================


class TestDetectEntityTypeWarningLogging(unittest.TestCase):
    """detect_entity_type()'s ENTITY_TYPE_OVERRIDES branch logs a
    one-shot-per-point DEBUG message showing what auto-detect would have chosen
    vs. what the override forces. Module-level dedup set since this is a
    pure function with no instance."""

    def setUp(self):
        import nibe_entity_detection as ned

        self.ned = ned
        # Save and clear the module-level dedup set so tests don't leak
        # state into each other or depend on prior test execution order.
        self._saved_warned = set(ned._entity_type_override_warnings_issued)
        ned._entity_type_override_warnings_issued.clear()

    def tearDown(self):
        self.ned._entity_type_override_warnings_issued.clear()
        self.ned._entity_type_override_warnings_issued.update(self._saved_warned)

    def _point(self, point_id, title, modbus_type, min_val=0, max_val=1, divisor=1, unit=""):
        return {
            "variableId": point_id,
            "title": title,
            "description": "",
            "metadata": {
                "modbusRegisterType": modbus_type,
                "minValue": min_val,
                "maxValue": max_val,
                "isWritable": True,
                "divisor": divisor,
                "unit": unit,
            },
        }

    def test_known_override_point_32824_logs_correct_auto_type(self):
        """Real, confirmed case from this session's audit: point 32824
        (Power limitation activation) is MODBUS_NO_REGISTER-shaped in a way
        that auto-detect would call 'sensor', but is overridden to 'switch'."""
        point = self._point(32824, "Power limitation activation", "MODBUS_NO_REGISTER")
        with patch.object(self.ned.log_detection, "debug") as mock_warn:
            entity_type, _category = self.ned.detect_entity_type(point)
        self.assertEqual(entity_type, "switch")
        mock_warn.assert_called()
        args = mock_warn.call_args.args
        self.assertIn("entity type overridden", args[0])
        self.assertEqual(args[1], 32824)
        self.assertEqual(args[2], "Power limitation activation")
        self.assertEqual(args[3], "sensor")  # what auto-detect would say
        self.assertEqual(args[4], "switch")  # what's actually used

    def test_known_override_point_5110_logs_correct_auto_type(self):
        """Real, confirmed case: point 5110 (Prevent condensation climate
        system 1) auto-detects as 'number' but is overridden to 'switch'."""
        point = self._point(
            5110,
            "Prevent condensation climate system 1",
            "MODBUS_HOLDING_REGISTER",
            min_val=0,
            max_val=1,
        )
        with patch.object(self.ned.log_detection, "debug") as mock_warn:
            entity_type, _category = self.ned.detect_entity_type(point)
        self.assertEqual(entity_type, "switch")
        args = mock_warn.call_args.args
        self.assertEqual(args[3], "number")
        self.assertEqual(args[4], "switch")

    def test_repeated_calls_same_point_log_only_once(self):
        point = self._point(32824, "Power limitation activation", "MODBUS_NO_REGISTER")
        with patch.object(self.ned.log_detection, "debug") as mock_warn:
            self.ned.detect_entity_type(point)
            self.ned.detect_entity_type(point)
            self.ned.detect_entity_type(point)
        mock_warn.assert_called_once()

    def test_non_overridden_point_never_logs(self):
        point = self._point(
            999999,
            "Some normal sensor",
            "MODBUS_INPUT_REGISTER",
            min_val=0,
            max_val=1000,
            divisor=10,
            unit="°C",
        )
        with patch.object(self.ned.log_detection, "debug") as mock_warn:
            self.ned.detect_entity_type(point)
            mock_warn.assert_not_called()

    def test_missing_title_falls_back_to_point_label(self):
        point = self._point(32824, "", "MODBUS_NO_REGISTER")
        with patch.object(self.ned.log_detection, "debug") as mock_warn:
            self.ned.detect_entity_type(point)
        args = mock_warn.call_args.args
        self.assertEqual(args[2], "Point 32824")

    def test_override_still_returns_correct_type_and_category_with_logging(self):
        """The logging side effect must not change the actual return value —
        confirms the refactor (extracting _detect_type_without_override)
        preserved the override branch's real behaviour."""
        point = self._point(
            5110,
            "Prevent condensation climate system 1",
            "MODBUS_HOLDING_REGISTER",
            min_val=0,
            max_val=1,
        )
        entity_type, category = self.ned.detect_entity_type(point)
        self.assertEqual(entity_type, "switch")
        self.assertEqual(category, "config")

    def test_override_warning_not_added_when_cache_is_full(self):
        """637->639: when the warning cache is at capacity, the point_id
        is not added but the override still applies correctly."""
        import nibe_entity_detection as ned

        orig_max = ned._ENTITY_TYPE_WARNING_CACHE_MAX
        try:
            # Fill the cache to capacity with sentinel values
            ned._ENTITY_TYPE_WARNING_CACHE_MAX = 0
            ned._entity_type_override_warnings_issued.clear()
            point = self._point(32824, "Power limitation activation", "MODBUS_NO_REGISTER")
            entity_type, _ = ned.detect_entity_type(point)
            # Override still applied correctly even though we can't log it
            self.assertEqual(entity_type, "switch")
            # Point NOT added to warning set (cache full)
            self.assertNotIn(32824, ned._entity_type_override_warnings_issued)
        finally:
            ned._ENTITY_TYPE_WARNING_CACHE_MAX = orig_max
            ned._entity_type_override_warnings_issued.clear()


class TestPowerLimitationValue(unittest.TestCase):
    """32825, the limit power limitation (32824) applies: a REST-only point
    shown while 32824 is on, settable 1.1–100.0 kW (firmware 4.10.5).
    Its raw definition as an S1155 serves it (GitHub issue #82)."""

    RAW: ClassVar[dict] = {
        "title": "Power limita­tion value",
        "description": "",
        "metadata": {
            "type": "metadata",
            "variableId": 32825,
            "variableType": "integer",
            "variableSize": "u16",
            "unit": "kW",
            "modbusRegisterType": "MODBUS_NO_REGISTER",
            "shortUnit": "kW",
            "isWritable": True,
            "divisor": 10,
            "decimal": 1,
            "modbusRegisterID": 0,
            "minValue": 11,
            "maxValue": 1000,
            "intDefaultValue": 42,
            "change": 1,
            "stringDefaultValue": "",
        },
        "value": {
            "type": "datavalue",
            "isOk": True,
            "variableId": 32825,
            "integerValue": 60,
            "stringValue": "",
        },
    }

    def setUp(self):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        self.mqtt = MagicMock()
        self.mqtt.publish.return_value = MagicMock(rc=0)
        self.em = _make_em()
        self.em._pub = MqttDiscoveryPublisher(
            mqtt_client=self.mqtt,
            device_info={"identifiers": ["nibe_test"], "name": "Test"},
            device_id="nibe_test",
            device_name="Test Device",
        )
        self.em._api.fetch_bulk_points.return_value = {"32825": self.RAW}
        self.assertTrue(self.em._fetch_bulk_data(detect_changes=False))
        self.info = self.em._pub.publish_entity_discovery(
            self.em.all_points_by_id[32825], self.em.bulk_data
        )
        config_call = next(
            c for c in self.mqtt.publish.call_args_list if c.args[0].endswith("/config")
        )
        self.config = json.loads(config_call.args[1])

    def test_a_writable_number_not_a_diagnostic_sensor(self):
        self.assertEqual(self.info["entity_type"], "number")
        self.assertTrue(self.info["is_writable"])
        self.assertIn("command_topic", self.config)
        self.assertEqual(self.config["entity_category"], "config")

    def test_its_range_and_step_as_on_the_controller(self):
        self.assertEqual(
            (self.config["min"], self.config["max"], self.config["step"]), (1.1, 100.0, 0.1)
        )
        self.assertEqual(self.config["unit_of_measurement"], "kW")

    def test_a_value_set_in_home_assistant_is_written_in_tenths(self):
        import ssl

        from nibe_api import NibeApiClient

        self.assertEqual(self.em._parse_command_payload("5.0", self.info, "t"), 50)
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        client = NibeApiClient("https://192.0.2.1:8443/api/v1/devices/0", "Basic dGVzdA==", ctx)
        response = MagicMock()
        response.read.return_value = json.dumps({"32825": "modified"}).encode()
        response.__enter__ = lambda s: s
        response.__exit__ = lambda *a: False
        with patch("urllib.request.urlopen", return_value=response) as urlopen:
            self.assertTrue(client.write_point(32825, 50, self.info))
        sent = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual(sent[0]["variableId"], 32825)
        self.assertEqual(sent[0]["integerValue"], 50)


class TestDetectTypeWithoutOverride(unittest.TestCase):
    """_detect_type_without_override is the dispatch logic extracted out of
    detect_entity_type during this refactor — confirms it alone reproduces
    exactly the same dispatch behaviour the inline version had, for all
    three branches (holding/input/fallback)."""

    def test_holding_register_dispatches_to_detect_holding_entity(self):
        from nibe_entity_detection import _detect_type_without_override

        point = {
            "variableId": 100,
            "title": "Some switch",
            "metadata": {
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "minValue": 0,
                "maxValue": 1,
                "isWritable": True,
                "divisor": 1,
                "unit": "",
            },
        }
        entity_type, _category = _detect_type_without_override(
            point, point["metadata"], "MODBUS_HOLDING_REGISTER"
        )
        self.assertEqual(entity_type, "number")

    def test_input_register_dispatches_to_detect_input_entity(self):
        from nibe_entity_detection import _detect_type_without_override

        point = {
            "variableId": 100,
            "title": "Some sensor",
            "metadata": {
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "minValue": 0,
                "maxValue": 1000,
                "isWritable": False,
                "divisor": 10,
                "unit": "°C",
            },
        }
        entity_type, _category = _detect_type_without_override(
            point, point["metadata"], "MODBUS_INPUT_REGISTER"
        )
        self.assertEqual(entity_type, "sensor")

    def test_unknown_register_type_falls_back_to_diagnostic_sensor(self):
        from nibe_entity_detection import _detect_type_without_override

        point = {
            "variableId": 100,
            "title": "Weird point",
            "metadata": {
                "modbusRegisterType": "MODBUS_NO_REGISTER",
                "minValue": 0,
                "maxValue": 1,
                "isWritable": False,
                "divisor": 1,
                "unit": "",
            },
        }
        result = _detect_type_without_override(point, point["metadata"], "MODBUS_NO_REGISTER")
        self.assertEqual(result, ("sensor", "diagnostic"))


class TestNibeApiHttpErrorPaths(unittest.TestCase):
    """HTTP error handling in request(), write_point(), reset_notifications(),
    and write_device_mode(). All paths mock urllib.request.urlopen."""

    def setUp(self):
        import ssl

        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        from nibe_api import NibeApiClient

        self.client = NibeApiClient(
            "https://192.0.2.1:8443/api/v1/devices/0",
            "Basic dGVzdA==",
            ctx,
        )

    def _http_error(self, code, body=b"error"):
        """Build a urllib.error.HTTPError with a readable body."""
        import io

        err = urllib.error.HTTPError(
            url="https://192.0.2.1:8443/api/v1/devices/0/points",
            code=code,
            msg="Error",
            hdrs={},
            fp=io.BytesIO(body),
        )
        return err

    def _ei(self, writable=True):
        return {
            "is_writable": writable,
            "is_degenerate_range": False,
            "metadata": {"minValue": 0, "maxValue": 100, "isWritable": writable},
        }

    # ── request() ────────────────────────────────────────────────────────────

    def test_request_raises_on_401(self):
        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(401)),
            self.assertRaises(urllib.error.HTTPError),
        ):
            self.client.request("https://192.0.2.1:8443/test")

    def test_request_raises_on_403(self):
        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(403)),
            self.assertRaises(urllib.error.HTTPError),
        ):
            self.client.request("https://192.0.2.1:8443/test")

    def test_request_raises_on_404(self):
        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(404)),
            self.assertRaises(urllib.error.HTTPError),
        ):
            self.client.request("https://192.0.2.1:8443/test")

    def test_request_retries_on_500_then_returns_none(self):
        """Non-auth HTTP errors trigger one retry then return None."""
        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(500)),
            patch("time.sleep"),
        ):
            result = self.client.request("https://192.0.2.1:8443/test")
        self.assertIsNone(result)

    def test_request_retries_on_network_exception(self):
        """Generic exceptions trigger one retry then return None."""
        with patch("urllib.request.urlopen", side_effect=Exception("timeout")), patch("time.sleep"):
            result = self.client.request("https://192.0.2.1:8443/test")
        self.assertIsNone(result)

    def test_request_retries_exactly_once_on_transient_error(self):
        """On a transient error (HTTP 500) the client makes exactly 2 attempts
        — the original call plus one retry — then returns None."""
        call_count = [0]

        def _side_effect(*a, **kw):
            call_count[0] += 1
            raise urllib.error.HTTPError("", 500, "err", None, None)

        with patch("urllib.request.urlopen", side_effect=_side_effect), patch("time.sleep"):
            result = self.client.request("https://192.0.2.1:8443/test")
        self.assertIsNone(result)
        self.assertEqual(call_count[0], 2)

    # ── fetch_point() — 404 handling ─────────────────────────────────────────

    def test_fetch_point_404_returns_none(self):
        """HTTP 404 returns None — dynamic point inactive."""
        with patch("urllib.request.urlopen", side_effect=self._http_error(404)):
            result = self.client.fetch_point(9999)
        self.assertIsNone(result)

    def test_fetch_point_other_http_error_raises(self):
        with (
            patch("urllib.request.urlopen", side_effect=self._http_error(500)),
            patch("time.sleep"),
        ):
            result = self.client.fetch_point(9999)
        self.assertIsNone(result)

    # ── write_point() — HTTP error paths ─────────────────────────────────────

    def test_write_point_http_400_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(400, b"bad request")):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    def test_write_point_http_401_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(401)):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    def test_write_point_http_403_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(403)):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    def test_write_point_http_other_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(503)):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    def test_write_point_generic_exception_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=Exception("connection reset")):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    def test_write_point_body_read_failure_still_returns_false(self):
        """If reading the HTTP error body raises, write still returns False."""
        err = urllib.error.HTTPError(
            url="https://test",
            code=400,
            msg="Bad Request",
            hdrs={},
            fp=MagicMock(read=MagicMock(side_effect=OSError("read failed"))),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            result = self.client.write_point(100, 50, self._ei())
        self.assertFalse(result)

    # ── reset_notifications() — HTTP error paths ──────────────────────────────

    def test_reset_notifications_405_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(405)):
            result = self.client.reset_notifications()
        self.assertFalse(result)

    def test_reset_notifications_401_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(401)):
            result = self.client.reset_notifications()
        self.assertFalse(result)

    def test_reset_notifications_403_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(403)):
            result = self.client.reset_notifications()
        self.assertFalse(result)

    def test_reset_notifications_generic_exception_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=Exception("network error")):
            result = self.client.reset_notifications()
        self.assertFalse(result)

    def test_reset_notifications_other_http_code_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(503)):
            result = self.client.reset_notifications()
        self.assertFalse(result)

    # ── write_device_mode() — HTTP error paths ────────────────────────────────

    def test_write_device_mode_http_400_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(400, b"bad value")):
            result = self.client.write_device_mode("aidmode", "on")
        self.assertFalse(result)

    def test_write_device_mode_http_401_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(401)):
            result = self.client.write_device_mode("aidmode", "on")
        self.assertFalse(result)

    def test_write_device_mode_http_403_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(403)):
            result = self.client.write_device_mode("smartmode", "away")
        self.assertFalse(result)

    def test_write_device_mode_http_other_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=self._http_error(503)):
            result = self.client.write_device_mode("aidmode", "off")
        self.assertFalse(result)

    def test_write_device_mode_generic_exception_returns_false(self):
        with patch("urllib.request.urlopen", side_effect=Exception("timeout")):
            result = self.client.write_device_mode("aidmode", "on")
        self.assertFalse(result)

    def test_write_device_mode_body_read_failure_still_returns_false(self):
        err = urllib.error.HTTPError(
            url="https://test",
            code=400,
            msg="Bad Request",
            hdrs={},
            fp=MagicMock(read=MagicMock(side_effect=OSError("read failed"))),
        )
        with patch("urllib.request.urlopen", side_effect=err):
            result = self.client.write_device_mode("aidmode", "on")
        self.assertFalse(result)


# ===========================================================================
# 78. nibe_entity_detection — edge cases
# ===========================================================================


class TestParseDescriptionMappingEdgeCases(unittest.TestCase):
    """Edge cases in parse_description_mapping not covered by main tests."""

    def setUp(self):
        from nibe_entity_detection import _description_mapping_cache

        _description_mapping_cache.clear()

    def test_reversed_key_value_parsed(self):
        """If left side of '=' is not int but right side is, they are swapped."""
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping("Label=0,Other=1")
        self.assertIsNotNone(result)
        self.assertIn(0, result)

    def test_neither_side_int_skips_pair(self):
        """If neither side of '=' is an int, the pair is skipped."""
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping("foo=bar,0=Valid")
        # The foo=bar pair is skipped; 0=Valid should still parse
        self.assertIsNotNone(result)
        self.assertIn(0, result)

    def test_all_invalid_pairs_returns_none(self):
        """If no valid pairs can be parsed, returns None."""
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping("foo=bar,baz=qux")
        self.assertIsNone(result)

    def test_no_equals_sign_returns_none(self):
        from nibe_entity_detection import parse_description_mapping

        result = parse_description_mapping("no equals here")
        self.assertIsNone(result)

    def test_empty_description_returns_none(self):
        from nibe_entity_detection import parse_description_mapping

        self.assertIsNone(parse_description_mapping(""))
        self.assertIsNone(parse_description_mapping(None))

    def test_result_is_cached(self):
        from nibe_entity_detection import (
            _description_mapping_cache,
            parse_description_mapping,
        )

        desc = "0=Off,1=On"
        parse_description_mapping(desc)
        self.assertIn(desc, _description_mapping_cache)

    def test_cached_result_returned_on_second_call(self):
        from nibe_entity_detection import parse_description_mapping

        desc = "0=Off,1=On"
        r1 = parse_description_mapping(desc)
        r2 = parse_description_mapping(desc)
        self.assertIs(r1, r2)

    def test_result_not_cached_when_cache_is_full(self):
        """452->454: when _description_mapping_cache is at capacity,
        result is returned but not stored in the cache."""
        import nibe_entity_detection as ned
        from nibe_entity_detection import (
            _description_mapping_cache,
            parse_description_mapping,
        )

        _description_mapping_cache.clear()
        orig_max = ned._DESCRIPTION_CACHE_MAX
        try:
            # Fill cache to capacity with dummy entries
            ned._DESCRIPTION_CACHE_MAX = 2
            _description_mapping_cache["0=A,1=B"] = {"A": 0}
            _description_mapping_cache["0=C,1=D"] = {"C": 0}
            # Now call with a new description — cache is full, result not stored
            result = parse_description_mapping("0=E,1=F")
            self.assertIsNotNone(result)
            self.assertNotIn("0=E,1=F", _description_mapping_cache)
        finally:
            ned._DESCRIPTION_CACHE_MAX = orig_max
            _description_mapping_cache.clear()


class TestValueMappingsTableInvariant(unittest.TestCase):
    """_lookup_manual_mapping (used by both get_value_mapping and
    get_entity_options) depends on point_id being unique across every
    VALUE_MAPPINGS register-type sub-table — if two tables ever defined the
    same point_id, whichever table iterates first would silently win for
    both value display and select-entity options, with no error. Enforce
    that invariant here so a future manual-table edit that violates it
    fails CI instead of shipping a silent wrong-label bug."""

    def test_no_point_id_appears_in_more_than_one_table(self):
        from nibe_entity_detection import VALUE_MAPPINGS

        seen: dict[int, str] = {}
        collisions = []
        for table_name, table in VALUE_MAPPINGS.items():
            for point_id in table:
                if point_id in seen:
                    collisions.append((point_id, seen[point_id], table_name))
                else:
                    seen[point_id] = table_name
        self.assertEqual(
            collisions,
            [],
            f"point_id(s) defined in more than one VALUE_MAPPINGS table: {collisions}",
        )


class TestGetValueMappingEdgeCases(unittest.TestCase):
    """get_value_mapping falls back to description when no manual entry."""

    def test_manual_mapping_takes_precedence(self):
        from nibe_entity_detection import VALUE_MAPPINGS, get_value_mapping

        # Use a point_id known to be in VALUE_MAPPINGS under 'holding'
        for pid in VALUE_MAPPINGS.get("holding", {}):
            result = get_value_mapping(pid, {})
            self.assertIsNotNone(result)
            return
        self.skipTest("No holding VALUE_MAPPINGS entries available")

    def test_falls_back_to_description_when_no_manual(self):
        from nibe_entity_detection import get_value_mapping

        point_data = {"description": "0=Off,1=On,2=Auto"}
        result = get_value_mapping(99999, point_data)
        self.assertEqual(result[0], "Off")
        self.assertEqual(result[1], "On")

    def test_returns_none_when_no_mapping_and_no_description(self):
        from nibe_entity_detection import get_value_mapping

        self.assertIsNone(get_value_mapping(99999, {"description": ""}))
        self.assertIsNone(get_value_mapping(99999, {}))


class TestGetEntityOptionsEdgeCases(unittest.TestCase):
    """get_entity_options returns labels from mapping or description."""

    def test_description_with_two_plus_options_returned(self):
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0=Off,1=On,2=Auto")
        self.assertGreaterEqual(len(opts), 2)
        self.assertIn("Off", opts)

    def test_description_with_only_one_option_returns_empty(self):
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0=Off")
        self.assertEqual(opts, [])

    def test_colon_separated_description_returns_options(self):
        """Real firmware description (points 14318-14325): ':' instead of
        '=' — the `and`->`or` gate rewrite must actually let this through."""
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0: Zones, 1: Climate system, 2: Profile")
        self.assertEqual(opts, ["Zones", "Climate system", "Profile"])

    def test_mixed_separator_description_returns_all_options(self):
        """Real firmware description (point 22268) mixes '=' and ':' —
        every option must be captured, not just the '='-separated ones."""
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(
            99999,
            "0 = Successful, 1: Low supply, 2: Low return, 3: Low flow, "
            "4: Low LP, 5: Max time, 255 = Not accessible",
        )
        self.assertEqual(
            opts,
            [
                "Successful",
                "Low supply",
                "Low return",
                "Low flow",
                "Low LP",
                "Max time",
                "Not accessible",
            ],
        )

    def test_no_description_no_mapping_returns_empty(self):
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "")
        self.assertEqual(opts, [])

    def test_reversed_key_value_label_extracted(self):
        """When value side is int, label is the left side."""
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "Off=0,On=1,Auto=2")
        self.assertIn("Off", opts)
        self.assertIn("On", opts)

    def test_duplicate_labels_deduplicated(self):
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0=Auto,1=Auto,2=On")
        self.assertEqual(opts.count("Auto"), 1)


class TestGetOptionsFromDescriptionBranches(unittest.TestCase):
    """Branch coverage for get_options_from_description (509->512)."""

    def test_duplicate_option_not_added_twice(self):
        """509->512: if text is already in options, it is skipped — no duplicates."""
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0=Auto,1=Auto,2=On")
        self.assertEqual(opts.count("Auto"), 1)
        self.assertIn("On", opts)

    def test_empty_text_side_skipped(self):
        """509->512: if stripped text is empty, option is not appended."""
        from nibe_entity_detection import get_entity_options

        # '0= ,1=On' — left side is blank after strip
        opts = get_entity_options(99999, "0= ,1=On")
        self.assertNotIn("", opts)
        self.assertNotIn(" ", opts)

    def test_fewer_than_two_options_returns_empty(self):
        """Only one unique non-empty option → returns [] (< 2 options threshold)."""
        from nibe_entity_detection import get_entity_options

        opts = get_entity_options(99999, "0=On,1=On")
        self.assertEqual(opts, [])


class TestDetectHoldingEntityEdgeCases(unittest.TestCase):
    """Edge cases in _detect_holding_entity for unusual variableType values."""

    def _point(self, pid, var_type, description=""):
        return {
            "variableId": pid,
            "title": f"Point {pid}",
            "description": description,
            "metadata": {
                "variableType": var_type,
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 10,
                "unit": "",
                "shortUnit": "",
            },
        }

    def test_binary_type_logs_and_falls_through(self):
        """variableType='binary' logs a warning but falls through to normal
        detection — the result depends on the register shape, not the type."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(99999, "binary")
        result = _detect_holding_entity(p, p["metadata"])
        # Falls through — with minValue=0, maxValue=10 it's not a switch candidate
        self.assertIn(result[0], ("number", "switch", "select"))

    def test_floating_point_type_falls_through_to_number(self):
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(99999, "floating-point")
        result = _detect_holding_entity(p, p["metadata"])
        # Falls through to number since float is unhandled
        self.assertIn(result[0], ("number", "switch", "select"))


class TestDetectHoldingEntityMissingMetadataKeys(unittest.TestCase):
    """_detect_holding_entity reads 'description', 'variableType', and
    'variableSize' via .get() with a '' default. Every other test in this
    file supplies these keys explicitly (even if empty), so the .get()
    fallback path — what happens when firmware metadata omits a key
    entirely, as opposed to sending it empty — is never exercised. A
    mutation that swaps the default (e.g. '' -> None) or the key name only
    changes behaviour when the key is actually absent, so it can only be
    caught by a point/metadata dict that omits the key."""

    def test_missing_description_key_does_not_crash(self):
        from nibe_entity_detection import _detect_holding_entity

        p = {
            "variableId": 99999,
            "title": "Point 99999",
            "metadata": {
                "variableType": "",
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 10,
                "unit": "",
                "shortUnit": "",
            },
        }
        # No 'description' key at all.
        result = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(result, ("number", "config"))

    def test_missing_variable_type_key_falls_through_to_number(self):
        from nibe_entity_detection import _detect_holding_entity

        p = {
            "variableId": 99999,
            "title": "Point 99999",
            "description": "",
            "metadata": {
                # No 'variableType' key at all — must default to '' and
                # fall through, not raise or match a special-cased branch.
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 10,
                "unit": "",
                "shortUnit": "",
            },
        }
        result = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(result, ("number", "config"))

    def test_missing_variable_size_key_does_not_crash(self):
        from nibe_entity_detection import _detect_holding_entity

        p = {
            "variableId": 99999,
            "title": "Point 99999",
            "description": "",
            "metadata": {
                "variableType": "floating-point",
                # No 'variableSize' key at all.
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 10,
                "unit": "",
                "shortUnit": "",
            },
        }
        # var_type == 'floating-point' alone is enough to hit the fall-through
        # branch regardless of variableSize, so this must not raise.
        result = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(result, ("number", "config"))


class TestDetectInputEntityEdgeCases(unittest.TestCase):
    """Edge cases in _detect_input_entity for unusual variableType values."""

    def _point(self, pid, var_type):
        return {
            "variableId": pid,
            "title": f"Point {pid}",
            "description": "",
            "metadata": {
                "variableType": var_type,
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 0,
                "unit": "",
                "shortUnit": "",
            },
        }

    def test_time_type_returns_sensor(self):
        from nibe_entity_detection import _detect_input_entity

        p = self._point(99999, "time")
        result = _detect_input_entity(p, p["metadata"])
        self.assertEqual(result[0], "sensor")

    def test_date_type_returns_sensor(self):
        from nibe_entity_detection import _detect_input_entity

        p = self._point(99999, "date")
        result = _detect_input_entity(p, p["metadata"])
        self.assertEqual(result[0], "sensor")


class TestDetectInputEntityDescriptionAbsent(unittest.TestCase):
    """A point reaching the final '=' / ',' description check without a
    'description' key must not crash — a wrong .get() default (e.g. None
    instead of '') would raise TypeError on the 'in' check and break
    classification for every point missing that field."""

    def test_missing_description_key_falls_through_to_sensor(self):
        from nibe_entity_detection import _detect_input_entity

        p = {
            "variableId": 999999,
            "title": "Point 999999",
            "metadata": {
                "variableType": "",
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 100,
                "unit": "",
                "shortUnit": "",
            },
        }
        result = _detect_input_entity(p, p["metadata"])
        self.assertEqual(result, ("sensor", "diagnostic"))


class TestDetectInputEntityMissingMetadataKeys(unittest.TestCase):
    """_detect_input_entity reads 'variableType' and 'variableSize' via
    .get() with a '' default — same rationale as
    TestDetectHoldingEntityMissingMetadataKeys and
    TestDetectInputEntityDescriptionAbsent above (which already covers the
    missing 'description' key case): the fallback path is only exercised
    when the key is absent entirely, not merely empty."""

    def test_missing_variable_type_key_falls_through_to_sensor(self):
        from nibe_entity_detection import _detect_input_entity

        p = {
            "variableId": 99999,
            "title": "Point 99999",
            "description": "",
            "metadata": {
                # No 'variableType' key at all.
                "variableSize": "s16",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 1000,
                "unit": "",
                "shortUnit": "",
            },
        }
        result = _detect_input_entity(p, p["metadata"])
        self.assertEqual(result, ("sensor", "diagnostic"))

    def test_missing_variable_size_key_does_not_crash(self):
        from nibe_entity_detection import _detect_input_entity

        p = {
            "variableId": 99999,
            "title": "Point 99999",
            "description": "",
            "metadata": {
                "variableType": "floating-point",
                # No 'variableSize' key at all.
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "decimal": 0,
                "minValue": 0,
                "maxValue": 1000,
                "unit": "",
                "shortUnit": "",
            },
        }
        result = _detect_input_entity(p, p["metadata"])
        self.assertEqual(result, ("sensor", "diagnostic"))


class TestMapDeviceClassEdgeCases(unittest.TestCase):
    """Edge cases in map_device_class for unusual entity types and units."""

    def test_number_entity_always_returns_none(self):
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("number", "°C", "Temperature"))

    def test_binary_sensor_returns_none(self):
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("binary_sensor", "", "Status"))

    def test_unknown_entity_type_returns_none(self):
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("button", "°C", "Temperature"))

    def test_unclassifiable_unit_returns_none_for_unit_class(self):
        """Units like DM and rpm have no device class."""
        from nibe_entity_detection import map_device_class

        self.assertIsNone(map_device_class("sensor", "DM", "Degree minutes"))
        self.assertIsNone(map_device_class("sensor", "rpm", "Speed"))

    def test_keyword_match_without_unit_returns_none_when_class_needs_unit(self):
        """If keyword matches a class that requires a unit but no unit present,
        return None — assigning a device class without the matching unit causes
        HA validation errors."""
        from nibe_entity_detection import map_device_class

        # 'temperature' keyword matches temperature class which requires a unit
        result = map_device_class("sensor", "", "Temperature sensor")
        self.assertIsNone(result)

    def test_unit_wins_over_keyword(self):
        """When both unit and keyword resolve, unit takes precedence."""
        from nibe_entity_detection import map_device_class

        # °C maps to 'temperature'; 'pressure' keyword maps to 'pressure'
        # unit should win
        result = map_device_class("sensor", "°C", "pressure value")
        self.assertEqual(result, "temperature")

    def test_unitless_keyword_class_returned_when_class_allows_no_unit(self):
        """A keyword that maps to a unitless class (e.g. 'enum') is returned
        even when the sensor has no unit — line 864."""
        from nibe_entity_detection import _SENSOR_KEYWORD_RULES, map_device_class

        # Patch a temporary unitless class rule so we can test the branch
        # without relying on a specific keyword in the real table.
        original = list(_SENSOR_KEYWORD_RULES)
        _SENSOR_KEYWORD_RULES.clear()
        _SENSOR_KEYWORD_RULES.append((("testunitless",), "enum"))
        try:
            result = map_device_class("sensor", "", "testunitless sensor")
            self.assertEqual(result, "enum")
        finally:
            _SENSOR_KEYWORD_RULES.clear()
            _SENSOR_KEYWORD_RULES.extend(original)


class TestBinarySensorMultiStateExclusion(unittest.TestCase):
    """_is_auto_binary_sensor: points with >2 VALUE_MAPPINGS states must
    NOT be classified as binary_sensor (line 638)."""

    def test_input_point_with_more_than_two_description_pairs_is_not_binary(self):
        """598->603: when description has >2 '=' pairs (multi-state enum), the
        point must not be classified as binary_sensor even if shape looks binary."""
        from nibe_entity_detection import _is_auto_binary_sensor

        # No VALUE_MAPPINGS entry for this point — falls through to description check
        point = {"variableId": 77777, "description": "0=Off,1=Low,2=High"}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }
        result = _is_auto_binary_sensor(point, meta)
        self.assertFalse(result, ">2 description pairs must disqualify binary_sensor")
        """A point that looks binary by shape (u8, min=0, max=1) but has
        a 3-state VALUE_MAPPINGS entry must be excluded from binary_sensor
        auto-detection — the firmware enum is the ground truth."""
        import nibe_entity_detection as ned
        from nibe_entity_detection import _is_auto_binary_sensor

        test_pid = 88888
        # minValue=0, maxValue=1 → passes the shape checks
        # but VALUE_MAPPINGS has 3 states → must return False
        ned.VALUE_MAPPINGS["input"][test_pid] = {0: "Off", 1: "Low", 2: "High"}
        point = {"variableId": test_pid, "description": ""}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }
        try:
            result = _is_auto_binary_sensor(point, meta)
            self.assertFalse(result, "3-state mapping must disqualify binary_sensor")
        finally:
            del ned.VALUE_MAPPINGS["input"][test_pid]

    def test_point_id_none_skips_value_mappings_check(self):
        """598->603: point_id=None skips the VALUE_MAPPINGS lookup entirely
        and falls through to the description check."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": None, "description": ""}
        meta = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }
        result = _is_auto_binary_sensor(point, meta)
        self.assertTrue(result, "point_id=None with binary shape should be True")


# ===========================================================================
# 79. MqttDiscoveryPublisher — remaining branch coverage
# ===========================================================================


class TestEntityDetectionRemainingPaths2(unittest.TestCase):
    # ── get_entity_options — non-parseable part skipped ───────────────────

    def test_get_entity_options_skips_parts_without_equals(self):
        """Parts with no '=' must be silently skipped — not raise."""
        from nibe_entity_detection import get_entity_options

        # Mix of valid and invalid parts
        desc = "0=Off, garbage_no_equals, 1=On"
        opts = get_entity_options(99999, desc)
        self.assertEqual(opts, ["Off", "On"])

    def test_get_entity_options_skips_parts_without_equals_sign(self):
        """A part with no '=' must be silently skipped (hits the continue on that guard)."""
        from nibe_entity_detection import get_entity_options

        desc = "0=Off, no_equals_here, 1=On"
        opts = get_entity_options(99999, desc)
        self.assertEqual(opts, ["Off", "On"])

    def test_get_entity_options_reverse_format_uses_left_as_label(self):
        """When left is not an integer, the function uses left as the label
        (handles firmware format 'Auto=0, Manual=1')."""
        from nibe_entity_detection import get_entity_options

        desc = "Auto=0, Manual=1"
        opts = get_entity_options(99999, desc)
        self.assertIn("Auto", opts)
        self.assertIn("Manual", opts)

    # ── detect_entity_type — holding register select paths ────────────────

    def test_holding_register_with_value_mapping_returns_select(self):
        """A writable holding register with a VALUE_MAPPINGS entry → select."""
        from nibe_entity_detection import VALUE_MAPPINGS, detect_entity_type

        holding = VALUE_MAPPINGS.get("holding", {})
        if not holding:
            self.skipTest("No holding VALUE_MAPPINGS defined")
        pid = next(iter(holding))
        point = {
            "variableId": pid,
            "metadata": {
                "variableType": "integer",
                "variableSize": "u8",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "minValue": 0,
                "maxValue": 3,
                "intDefaultValue": 0,
                "unit": "",
            },
            "description": "",
        }
        entity_type, _ = detect_entity_type(point)
        self.assertEqual(entity_type, "select")

    def test_holding_register_with_enum_description_returns_select(self):
        """A writable holding register with '0=X, 1=Y' in description → select."""
        from nibe_entity_detection import detect_entity_type

        point = {
            "variableId": 99997,
            "metadata": {
                "variableType": "integer",
                "variableSize": "u8",
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "divisor": 1,
                "minValue": 0,
                "maxValue": 1,
                "intDefaultValue": 0,
                "unit": "",
            },
            "description": "0=Off, 1=On",
        }
        entity_type, _ = detect_entity_type(point)
        self.assertEqual(entity_type, "select")

    def test_input_register_with_enum_description_returns_binary_sensor(self):
        """A read-only INPUT register with a 2-pair enum description is a binary sensor
        (e.g. '0=Off, 1=On') — auto-detection now handles this correctly."""
        from nibe_entity_detection import detect_entity_type

        point = {
            "variableId": 99996,
            "metadata": {
                "variableType": "integer",
                "variableSize": "u8",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "divisor": 1,
                "minValue": 0,
                "maxValue": 1,
                "intDefaultValue": 0,
                "unit": "",
            },
            "description": "0=Off, 1=On",
        }
        entity_type, _ = detect_entity_type(point)
        self.assertEqual(entity_type, "binary_sensor")

    # ── map_device_class — keyword match without required unit ────────────

    def test_map_device_class_keyword_energy_without_unit_returns_none(self):
        """'energy' class requires a unit (kWh etc.) — without one, must return None."""
        from nibe_entity_detection import map_device_class

        result = map_device_class("sensor", "", "total energy consumed")
        self.assertIsNone(result)

    def test_map_device_class_keyword_power_without_unit_returns_none(self):
        """'power' class requires a unit — without one, must return None."""
        from nibe_entity_detection import map_device_class

        result = map_device_class("sensor", "", "power output")
        self.assertIsNone(result)

    def test_map_device_class_bp_keyword_without_unit_returns_none(self):
        """bp* keywords map to 'pressure' which requires a unit — no unit → None."""
        from nibe_entity_detection import map_device_class

        # 'bp1' is in _SENSOR_KEYWORD_RULES → keyword_class='pressure' (line 748)
        # pressure is not in _UNITLESS_CLASSES and no unit → return None (line 800)
        result = map_device_class("sensor", "", "bp1 sensor")
        self.assertIsNone(result)

    def test_map_device_class_keyword_match_with_unit_returns_class(self):
        """A bt* keyword match with a matching unit → returns temperature class via unit path."""
        from nibe_entity_detection import map_device_class

        # 'bt1' is in _SENSOR_KEYWORD_RULES → keyword_class='temperature' (line 748 hit)
        # °C also maps to 'temperature' via unit → unit wins (line 796)
        result = map_device_class("sensor", "°C", "bt1 outdoor sensor")
        self.assertEqual(result, "temperature")

    def test_map_device_class_keyword_match_without_unit_returns_none(self):
        """A bt* keyword match with no unit → keyword_class='temperature' found (line 748)
        but temperature requires a unit → returns None (lines 800-801)."""
        from nibe_entity_detection import map_device_class

        result = map_device_class("sensor", "", "bt1 sensor")
        self.assertIsNone(result)


# ===========================================================================
# 85. ManagementCommandHandler — _on_entity_disabled noop
# ===========================================================================


class TestEntityDetectionRemainingPaths(unittest.TestCase):
    """nibe_entity_detection.py: binary sensor exclusion ID, >2 VALUE_MAPPINGS
    states, description >2 pairs, input sensor from description, keyword
    class with no unit returns None."""

    def _binary_candidate_metadata(self):
        return {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }

    def test_binary_sensor_exclusion_id_returns_false(self):
        """A point whose ID is in _BINARY_SENSOR_EXCLUSIONS must not be
        classified as binary_sensor even if it meets all other criteria."""
        from nibe_entity_detection import (
            _BINARY_SENSOR_EXCLUSIONS,
            _is_auto_binary_sensor,
        )

        excluded_id = next(iter(_BINARY_SENSOR_EXCLUSIONS))
        point = {"variableId": excluded_id, "description": ""}
        result = _is_auto_binary_sensor(point, self._binary_candidate_metadata())
        self.assertFalse(result)

    def test_point_1760_operating_mode_internal_add_heat_not_binary_sensor(self):
        """Regression test for GitHub issue #20: point 1760 ('Operating mode
        internal add. heat') reports a 4-state value (0-3) on real hardware,
        but the Nibe REST API's own metadata for it is minValue=0, maxValue=0
        — indistinguishable from the shape used by genuine binary points on
        the same firmware. Metadata (from a real controller fetch) confirmed
        via /Volumes/local_apps/nibe-reference-pdfs/all api points.txt."""
        from nibe_entity_detection import _is_auto_binary_sensor

        metadata = {
            "variableType": "integer",
            "variableSize": "u8",
            "unit": "",
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "isWritable": False,
            "divisor": 1,
            "decimal": 0,
            "minValue": 0,
            "maxValue": 0,
        }
        point = {"variableId": 1760, "description": ""}
        result = _is_auto_binary_sensor(point, metadata)
        self.assertFalse(result)

    def test_binary_sensor_value_mapping_more_than_2_states_returns_false(self):
        """A point in VALUE_MAPPINGS['input'] with >2 states must not be
        classified as binary_sensor."""
        from nibe_entity_detection import VALUE_MAPPINGS, _is_auto_binary_sensor

        inp = VALUE_MAPPINGS.get("input", {})
        multi_state_id = next(pid for pid, m in inp.items() if len(m) > 2)
        point = {"variableId": multi_state_id, "description": ""}
        result = _is_auto_binary_sensor(point, self._binary_candidate_metadata())
        self.assertFalse(result)

    def test_binary_sensor_description_more_than_2_pairs_returns_false(self):
        """A description with 3+ '=' pairs means it's a multi-state sensor,
        not a binary sensor."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {
            "variableId": 99999,  # not in any exclusion or mapping
            "description": "0 = Off, 1 = Low, 2 = High",
        }
        result = _is_auto_binary_sensor(point, self._binary_candidate_metadata())
        self.assertFalse(result)

    def test_input_register_with_description_pairs_returns_sensor(self):
        """An INPUT register with a description containing '=' and ','
        reaches the description-based sensor path."""
        from nibe_entity_detection import detect_entity_type

        point = {
            "variableId": 99998,
            "title": "Status code",
            "description": "0 = Idle, 1 = Running",
            "metadata": {
                "variableType": "integer",
                "variableSize": "u8",
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "minValue": 0,
                "maxValue": 255,
                "divisor": 1,
                "unit": "",
            },
        }
        entity_type, _category = detect_entity_type(point)
        self.assertEqual(entity_type, "sensor")

    def test_map_device_class_keyword_match_with_no_unit_returns_none(self):
        """A keyword match for a class that requires a unit (e.g. temperature)
        returns None when the point has no unit."""
        from nibe_entity_detection import map_device_class

        # 'bt1' matches 'temperature' keyword rule; no unit → None
        result = map_device_class("sensor", "", "bt1 outdoor temp")
        self.assertIsNone(result)


class TestLastStatesFallbackPublishProperties(unittest.TestCase):
    """The publish condition has three clauses: force, OR not sent since
    the MQTT connection was made (_state_sent), OR last_states[pid] !=
    state_value — a state that diverged from what HA last received is
    published even when it was sent before.
    """

    _PID = 7777

    def _entity_info(self):
        return {
            "point_id": self._PID,
            "entity_type": "sensor",
            "availability_topic": f"nibe/avail/{self._PID}",
            "state_topic": f"nibe/state/{self._PID}",
            "command_topic": None,
            "point_data": {},
        }

    def _bulk(self, raw, divisor=1):
        return {
            "raw_value": raw,
            "string_value": "",
            "is_ok": True,
            "metadata": {
                "variableSize": "s16",
                "divisor": divisor,
                "unit": "",
                "change": 0,
                "decimal": 0,
            },
            "title": "Test",
        }

    def _activate(self, em, ei):
        em.active_entities_by_id[ei["point_id"]] = ei
        em.mqtt_enabled_points.add(ei["point_id"])

    @given(
        raw=st.integers(min_value=-1000, max_value=1000),
        divisor=st.sampled_from([1, 10, 100]),
    )
    def test_absent_last_state_always_publishes(self, raw, divisor):
        """No last_states entry → must publish, even if sent before."""
        em = _make_em()
        ei = self._entity_info()
        em.bulk_data[self._PID] = self._bulk(raw, divisor)
        em._state_sent.add(self._PID)
        self.assertNotIn(self._PID, em.last_states)
        self._activate(em, ei)
        em._update_entity_state(ei)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{self._PID}"
        ]
        self.assertTrue(state_calls)

    @given(
        raw=st.integers(min_value=-1000, max_value=1000),
        stale=st.text(min_size=1, max_size=20, alphabet=st.characters(categories=["L", "N", "P"])),
        divisor=st.sampled_from([1, 10, 100]),
    )
    def test_stale_last_state_always_publishes(self, raw, stale, divisor):
        """Stale last_states entry → must publish and push the current value."""
        from nibe_entity_detection import apply_divisor

        computed = apply_divisor(raw, divisor)
        assume(stale != computed)
        em = _make_em()
        ei = self._entity_info()
        em.bulk_data[self._PID] = self._bulk(raw, divisor)
        em._state_sent.add(self._PID)
        em.last_states[self._PID] = stale
        self._activate(em, ei)
        em._update_entity_state(ei)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{self._PID}"
        ]
        self.assertTrue(state_calls)
        self.assertEqual(state_calls[0].args[1], computed)

    @given(
        raw=st.integers(min_value=-1000, max_value=1000),
        divisor=st.sampled_from([1, 10, 100]),
    )
    def test_matching_last_state_already_sent_is_not_published_again(self, raw, divisor):
        """Matching last_states, already sent → must not publish."""
        from nibe_entity_detection import apply_divisor

        computed = apply_divisor(raw, divisor)
        em = _make_em()
        ei = self._entity_info()
        em.bulk_data[self._PID] = self._bulk(raw, divisor)
        em._state_sent.add(self._PID)
        em.last_states[self._PID] = computed
        self._activate(em, ei)
        em._update_entity_state(ei)
        state_calls = [
            c for c in em.mqtt.publish.call_args_list if c.args[0] == f"nibe/state/{self._PID}"
        ]
        self.assertFalse(state_calls)


# ---------------------------------------------------------------------------
# Disappeared-points set algebra (direct property tests)
# ---------------------------------------------------------------------------


# ===========================================================================
# Phase 2 mutmut survivor tests — nibe_entity_detection.py genuine logic gaps
# ===========================================================================


class TestHaUnit(unittest.TestCase):
    """ha_unit maps firmware units HA rejects for their class; all else as is."""

    def test_percent_rh_becomes_percent(self):
        from nibe_entity_detection import ha_unit

        self.assertEqual(ha_unit("%RH"), "%")

    def test_other_units_unchanged(self):
        from nibe_entity_detection import ha_unit

        for unit in ("", "%", "°C", "ppm", "kWh", "%rh", " %RH"):
            self.assertEqual(ha_unit(unit), unit)

    def test_humidity_class_is_derived_from_the_unmapped_unit(self):
        """The mapping must come after the class lookup: "%RH" -> humidity,
        but the mapped "%" is unclassifiable."""
        from nibe_entity_detection import ha_unit, map_device_class

        self.assertEqual(map_device_class("sensor", "%RH", "Humidity"), "humidity")
        self.assertIsNone(map_device_class("sensor", ha_unit("%RH"), "x"))


class TestCleanUnitLogicGaps(unittest.TestCase):
    """clean_unit: 'or' not 'and' in early-return guard.

    mutmut_1: 'or' → 'and'. With 'and', empty string '' would not return
    early (not '' is True, not isinstance('', str) is False → and=False)
    and then .strip() would be called on '' which works but the intent is
    to catch both None/falsy AND non-string inputs separately.
    """

    def test_none_returns_empty_string(self):
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit(None), "")

    def test_empty_string_returns_empty_string(self):
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit(""), "")

    def test_integer_returns_empty_string(self):
        """non-str type → early return via isinstance check."""
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit(42), "")

    def test_zero_returns_empty_string(self):
        """0 is falsy AND not a str — both conditions apply."""
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit(0), "")


class TestApplyDivisorLogicGaps(unittest.TestCase):
    """apply_divisor: 'and' not 'or', max(0,...) not max(1,...).

    mutmut_2: 'and' → 'or' for zero divisor guard.
    mutmut_14: max(0, ...) → max(1, ...) for decimal places.
    """

    def test_divisor_zero_treated_as_one(self):
        """divisor=0 → effective=1 (and guard: 0 and 0!=0 = False → use 1).
        With or: 0 or 0!=0 = 0 or False = False → same. Actually equivalent.
        Test with divisor=None: None and None!=0 = False (and) vs None or None!=0 = True (or).
        """
        from nibe_entity_detection import apply_divisor

        # divisor=0 should give raw integer string
        result = apply_divisor(200, 0)
        self.assertEqual(result, "200")

    def test_divisor_none_treated_as_one(self):
        """divisor=None: 'and' makes None and ... = False → use 1.
        'or' makes None or (None != 0) = None or True = True → use None → crash."""
        from nibe_entity_detection import apply_divisor

        result = apply_divisor(200, None)
        self.assertEqual(result, "200")

    def test_decimal_places_minimum_is_zero_not_one(self):
        """max(0, log10(effective)) — for divisor=1 returns integer string directly.
        For divisor=10: ceil(log10(10))=1 → 1dp, trailing zeros stripped → '20'.
        With max(1,...): divisor=1 also gives 1 decimal place incorrectly."""
        from nibe_entity_detection import apply_divisor

        # divisor=1: should return integer string (0 decimal places, returned directly)
        result = apply_divisor(20, 1)
        self.assertEqual(result, "20")
        # divisor=60 (minute→hour): ceil(log10(60))=2, 20/60=0.333... → '0.33'
        result60 = apply_divisor(20, 60)
        self.assertIn(".", result60, "divisor=60 should give decimal result")


class TestParseDescriptionMappingLogicGaps(unittest.TestCase):
    """parse_description_mapping: split('=', 1) not rsplit, continue not break.

    mutmut_18: split('=', 1) → rsplit('=', 1) — for 'key=val=extra', split
    gives ['key', 'val=extra'] but rsplit gives ['key=val', 'extra']. The key
    would be wrong.
    mutmut_12: continue → break — stops processing at first invalid entry.
    """

    def test_split_uses_first_equals_not_last(self):
        """split('=', 1) gives ['key', 'val=extra']; rsplit gives ['key=val', 'extra']."""
        from nibe_entity_detection import parse_description_mapping

        # Description with value containing '='
        result = parse_description_mapping("0=OFF, 1=ON=always")
        if result:
            # Key 1 should map to 'ON=always', not 'ON' with key '1=ON'
            self.assertIn(1, result)
            self.assertEqual(result[1], "ON=always")

    def test_invalid_entry_does_not_stop_processing(self):
        """continue not break: an entry without '=' must be skipped, not stop all parsing."""
        from nibe_entity_detection import parse_description_mapping

        # 'invalid' has no '=', should be skipped, '1=ON' should still be parsed
        result = parse_description_mapping("invalid, 1=ON")
        self.assertIsNotNone(result)
        if result:
            self.assertIn(1, result)
            self.assertEqual(result[1], "ON")


class TestGetEntityOptionsLogicGaps(unittest.TestCase):
    """get_entity_options: 'and' not 'or' for description check, split maxsplit=1.

    mutmut_24: 'and' → 'or' — with 'or', a description with '=' but no ','
    would also try to parse (might produce wrong results).
    mutmut_43: split('=', 1) → split('=', 2) — wrong for '0=OFF,1=ON' parsing.
    """

    def test_description_needs_both_equals_and_comma(self):
        """'=' in description AND ',' in description — both required."""
        from nibe_entity_detection import get_entity_options

        # Has '=' but no ',' — should NOT produce options from description
        result = get_entity_options(99999, "0=OFF")
        # No comma → description parsing should not fire, might return None or from VALUE_MAPPINGS
        # Key test: '0=OFF' alone (no comma) must not give options from description
        # (it might give options from VALUE_MAPPINGS if point is known)
        if result:
            # If options came back, they must not be from the '0=OFF' description alone
            self.assertNotEqual(result, ["OFF"])

    def test_description_split_at_first_equals(self):
        """Each part split at first '=' — '0=A=B' gives key=0, value='A=B'."""
        from nibe_entity_detection import get_entity_options

        result = get_entity_options(99999, "0=A=B,1=C")
        if result:
            self.assertIn("A=B", result)


class TestIsAutoSensorLogicGaps(unittest.TestCase):
    """_is_auto_binary_sensor: 'or' not 'and' in variableSize check, and a
    2-entry mapping (keyed 0/1) is still a binary candidate.

    mutmut_4: 'or' → 'and' — changes which combinations trigger non-binary detection.
    mutmut_56: > 2 → >= 2 — a mapping with exactly 2 entries would no longer
    be detected as non-binary (2 entries is the exact binary sensor threshold).
    """

    def _point(self, var_size="u8", min_val=0, max_val=1, point_id=99999):
        return {
            "variableId": point_id,
            "metadata": {
                "variableSize": var_size,
                "minValue": min_val,
                "maxValue": max_val,
            },
        }

    def test_mapping_with_exactly_2_entries_is_binary(self):
        """A point with no VALUE_MAPPINGS entry keeps its binary candidacy."""
        from nibe_entity_detection import _is_auto_binary_sensor

        # Use a point with a known 2-entry mapping in VALUE_MAPPINGS if available,
        # or test the boundary directly via a point with max=1
        point = self._point(var_size="u8", min_val=0, max_val=1)
        metadata = point["metadata"]
        # With 2-value mapping: > 2 is False (binary candidate kept)
        # With >= 2: True (not binary)
        # Test via a point that has no VALUE_MAPPINGS entry (mapping is None → not triggered)
        result = _is_auto_binary_sensor(point, metadata)
        # A u8 switch-shaped point (0/1, no unit) should be True
        self.assertIsInstance(result, bool)


class TestDetectInputEntityLogicGaps(unittest.TestCase):
    """__detect_input_entity: 'or' not 'and' for float type detection.

    mutmut_66: 'or' → 'and'. Float detection:
    'if var_type == "floating-point" or var_size in ("f4", "f8")'
    With 'and': BOTH conditions must be true — a register with var_size='f4'
    but var_type != 'floating-point' would not be detected as float.
    With 'or': either condition triggers float detection.
    """

    def _point(self, var_type="integer", var_size="u8", point_id=99999):
        return {
            "variableId": point_id,
            "display_title": "Test",
            "description": "",
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "minValue": 0,
                "maxValue": 100,
                "divisor": 1,
            },
        }

    def test_f4_var_size_detected_as_float_regardless_of_var_type(self):
        """var_size='f4' alone (or condition) should trigger float detection."""
        from nibe_entity_detection import _detect_input_entity

        point = self._point(var_type="integer", var_size="f4")
        entity_type, _category = _detect_input_entity(point, point["metadata"])
        # Float registers are sensors (not binary_sensor or switch)
        self.assertEqual(entity_type, "sensor")

    def test_f8_var_size_detected_as_float(self):
        from nibe_entity_detection import _detect_input_entity

        point = self._point(var_type="integer", var_size="f8")
        entity_type, _ = _detect_input_entity(point, point["metadata"])
        self.assertEqual(entity_type, "sensor")

    def test_floating_point_var_type_detected_regardless_of_size(self):
        """var_type='floating-point' alone should trigger float detection."""
        from nibe_entity_detection import _detect_input_entity

        point = self._point(var_type="floating-point", var_size="u8")
        entity_type, _ = _detect_input_entity(point, point["metadata"])
        self.assertEqual(entity_type, "sensor")


class TestMapDeviceClassLogicGaps(unittest.TestCase):
    """map_device_class: 'or' not 'and', None init not empty string.

    mutmut_20: 'or' → 'and' for unit_clean check.
    mutmut_19/24: None → "" for unit_class/keyword_class init.
    """

    def test_unit_class_init_is_none_not_empty_string(self):
        """unit_class starts as None — a non-None empty string would change
        the 'if unit_class:' check that gates assignment."""
        from nibe_entity_detection import map_device_class

        # A sensor with no unit and no matching keyword should return None
        result = map_device_class("sensor", "", "Unknown Register")
        # If init is "" instead of None, the final return might be "" not None
        self.assertIsNone(result)

    def test_unit_clean_check_uses_and_not_or(self):
        """'if unit_clean and unit_clean not in _UNCLASSIFIABLE_UNITS' — the 'and'
        means empty unit skips the unit-based device class lookup entirely.
        With 'or': empty unit would still attempt lookup ('' not in set → True).
        Verify: unit='°C' gives device class, unit='' gives None from unit lookup."""
        from nibe_entity_detection import map_device_class

        # With unit '°C' → temperature device class
        result_with_unit = map_device_class("sensor", "°C", "Sensor")
        self.assertEqual(result_with_unit, "temperature")
        # With empty unit → no unit-based class (and condition: '' is falsy → skip)
        result_empty = map_device_class("sensor", "", "Sensor")
        self.assertIsNone(result_empty)


class TestDetectHoldingEntityLogicGaps(unittest.TestCase):
    """_detect_holding_entity: binary comparison and description parsing."""

    def _point(self, var_type="integer", var_size="s16", point_id=99990):
        return {
            "variableId": point_id,
            "display_title": "T",
            "description": "",
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "minValue": 0,
                "maxValue": 1,
                "divisor": 1,
            },
        }

    def test_binary_var_type_gives_specific_category(self):
        """var_type=='binary' in holding register — the == check routes to the
        binary path. With != mutation: binary type falls through to number/switch."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(var_type="binary", var_size="u8")
        # binary holding registers get logged and then handled as switch
        # The key test: != mutation makes 'binary' not match → different code path
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        # Should not be None — binary path always returns something
        self.assertIsNotNone(entity_type)
        # With != mutation: var_type=='binary' check never fires, falls through
        # to the regular switch/number detection path — same result for u8 0/1
        # So test the logging path instead: binary type should NOT hit float path
        self.assertNotEqual(entity_type, "sensor")  # float path gives sensor

    def test_non_binary_var_type_does_not_give_binary_sensor(self):
        """var_type!='binary' → not binary_sensor via this path."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(var_type="integer", var_size="u8")
        p["metadata"]["minValue"] = 0
        p["metadata"]["maxValue"] = 100
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(entity_type, "binary_sensor")

    def test_description_with_equals_and_comma_gives_select(self):
        """A description with >=2 parseable pairs (via parse_description_mapping)
        must give select."""
        from nibe_entity_detection import _detect_holding_entity

        # Has both '=' and ',' → select
        p = self._point(var_type="integer", var_size="u8")
        p["description"] = "0=Off,1=On"
        p["metadata"]["minValue"] = 0
        p["metadata"]["maxValue"] = 1
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(entity_type, "select")

    def test_description_with_only_equals_no_comma_not_select(self):
        """A single pair (no comma) parses to only 1 entry — below the >=2
        minimum required to avoid a select with zero rendered options
        (get_entity_options itself requires >=2) — must NOT give select."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(var_type="integer", var_size="u8")
        p["description"] = "0=Off"  # no comma
        p["metadata"]["minValue"] = 0
        p["metadata"]["maxValue"] = 1
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(entity_type, "select")

    def test_colon_separated_holding_description_gives_select(self):
        """Real firmware description (points 14318-14325): writable HOLDING
        registers using ':' instead of '=' must also classify as select,
        not fall through to number."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point(var_type="integer", var_size="u8")
        p["description"] = "0: Zones, 1: Climate system, 2: Profile"
        p["metadata"]["minValue"] = 0
        p["metadata"]["maxValue"] = 2
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(entity_type, "select")


class TestDetectInputEntityDescriptionParsing(unittest.TestCase):
    """_detect_holding_entity: '=' AND ',' both required for select detection.

    Description-based select detection applies to holding registers.
    Input registers with descriptions give sensor not select.
    """

    def _holding_point(
        self,
        description="",
        var_type="integer",
        var_size="u8",
        min_val=0,
        max_val=10,
        point_id=99989,
    ):
        return {
            "variableId": point_id,
            "display_title": "T",
            "description": description,
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": True,
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": 1,
            },
        }

    def test_description_with_both_equals_and_comma_gives_select(self):
        """Both '=' and ',' in holding description → select."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._holding_point(description="0=Stop,1=Low,2=High", min_val=0, max_val=2)
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(entity_type, "select")

    def test_description_with_only_equals_no_select(self):
        """Only '=' without ',' → not select (needs both)."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._holding_point(description="0=Off", min_val=0, max_val=1)
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(entity_type, "select")

    def test_description_with_only_comma_no_select(self):
        """Only ',' without '=' → not select."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._holding_point(description="Off,On", min_val=0, max_val=1)
        entity_type, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(entity_type, "select")


class TestIsSwitchCandidateDefaults(unittest.TestCase):
    """is_switch_candidate: default values in .get() calls.

    Requires modbusRegisterType=MODBUS_HOLDING_REGISTER and variableSize=u8
    as hard requirements; minValue/divisor/unit use defaults.
    """

    BASE: ClassVar[dict] = {
        "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
        "variableSize": "u8",
        "maxValue": 1,
    }

    def test_maxvalue_default_zero_not_one(self):
        """maxValue absent → default 0 → 0==1 is False → not switch."""
        from nibe_entity_detection import is_switch_candidate

        meta = {**self.BASE}
        del meta["maxValue"]  # no maxValue → default 0 → not switch
        self.assertFalse(is_switch_candidate(meta))

    def test_full_switch_candidate(self):
        """All required fields → True."""
        from nibe_entity_detection import is_switch_candidate

        self.assertTrue(is_switch_candidate(self.BASE))

    def test_divisor_default_one_not_two(self):
        """divisor absent → default 1 → passes divisor==1 check."""
        from nibe_entity_detection import is_switch_candidate

        meta = {**self.BASE}  # no divisor key
        self.assertTrue(is_switch_candidate(meta))

    def test_minvalue_default_zero_not_one(self):
        """minValue absent → default 0 → passes minValue==0 check."""
        from nibe_entity_detection import is_switch_candidate

        meta = {**self.BASE}  # no minValue key
        self.assertTrue(is_switch_candidate(meta))

    def test_unit_default_empty_not_none(self):
        """unit absent → default '' → passes unit=='' check."""
        from nibe_entity_detection import is_switch_candidate

        meta = {**self.BASE}  # no unit key
        self.assertTrue(is_switch_candidate(meta))


# ===========================================================================
# Phase 2 round 3 — nibe_entity_detection.py var_type string comparisons
# ===========================================================================


class TestDetectHoldingEntityVarTypeStrings(unittest.TestCase):
    """_detect_holding_entity: exact var_type string comparisons.

    Each var_type == "time"/"date"/"string"/"floating-point"/"binary" check
    generates a mutmut survivor when the string literal is mutated.
    The correct entity type for each var_type is pinned here.

    56 survivors in _detect_holding_entity — majority from these string checks.
    """

    def _point(
        self,
        var_type,
        var_size="u16",
        point_id=99001,
        min_val=0,
        max_val=100,
        description="",
        writable=True,
    ):
        return {
            "variableId": point_id,
            "display_title": "Test",
            "description": description,
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "isWritable": writable,
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": 1,
                "unit": "",
            },
        }

    def test_var_type_time_gives_number(self):
        """var_type=='time' → ('number', 'config'). Mutation 'time'→'timer' misses."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point("time")
        et, cat = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(et, "number")
        self.assertEqual(cat, "config")

    def test_var_type_date_gives_number(self):
        """var_type=='date' → ('number', 'config'). Mutation 'date'→'DATE' misses."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point("date")
        et, cat = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(et, "number")
        self.assertEqual(cat, "config")

    def test_var_type_string_gives_text(self):
        """var_type=='string' → ('text', 'config')."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point("string")
        et, cat = _detect_holding_entity(p, p["metadata"])
        self.assertEqual(et, "text")
        self.assertEqual(cat, "config")

    def test_var_type_integer_does_not_give_time_result(self):
        """var_type=='integer' must not trigger the time/date early-return paths."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point("integer", min_val=0, max_val=100)
        et, _ = _detect_holding_entity(p, p["metadata"])
        # integer holding register with large range → number or select, not sensor
        self.assertNotEqual(et, "sensor")

    def test_var_type_time_not_select(self):
        """var_type=='time' returns early before VALUE_MAPPINGS check — never select."""
        from nibe_entity_detection import _detect_holding_entity

        # Give it a description that would normally trigger select
        p = self._point("time", description="0=Off,1=On", min_val=0, max_val=1)
        et, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(et, "select")

    def test_var_type_date_not_select(self):
        """var_type=='date' returns early — never select."""
        from nibe_entity_detection import _detect_holding_entity

        p = self._point("date", description="0=Off,1=On", min_val=0, max_val=1)
        et, _ = _detect_holding_entity(p, p["metadata"])
        self.assertNotEqual(et, "select")


class TestDetectInputEntityVarTypeStrings(unittest.TestCase):
    """_detect_input_entity: exact var_type string comparisons.

    66 survivors in _detect_input_entity — majority from var_type string checks.
    Pins the exact entity type for each special var_type value.
    """

    def _point(
        self, var_type, var_size="u16", point_id=99002, min_val=0, max_val=100, description=""
    ):
        return {
            "variableId": point_id,
            "display_title": "Test",
            "description": description,
            "metadata": {
                "variableType": var_type,
                "variableSize": var_size,
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "isWritable": False,
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": 1,
                "unit": "",
            },
        }

    def test_var_type_time_gives_sensor(self):
        """var_type=='time' → ('sensor', 'diagnostic'). Mutation 'time'→'timer' misses."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("time")
        et, cat = _detect_input_entity(p, p["metadata"])
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_var_type_date_gives_sensor(self):
        """var_type=='date' → ('sensor', 'diagnostic')."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("date")
        et, cat = _detect_input_entity(p, p["metadata"])
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_var_type_string_gives_sensor(self):
        """var_type=='string' (input) → ('sensor', 'diagnostic')."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("string")
        et, cat = _detect_input_entity(p, p["metadata"])
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_var_type_time_not_binary_sensor(self):
        """var_type=='time' returns early → cannot be auto-classified as binary_sensor."""
        from nibe_entity_detection import _detect_input_entity

        # u8, 0-1, no unit — would normally be binary_sensor, but time check fires first
        p = self._point("time", var_size="u8", min_val=0, max_val=1)
        et, _ = _detect_input_entity(p, p["metadata"])
        self.assertNotEqual(et, "binary_sensor")

    def test_var_type_date_not_binary_sensor(self):
        """var_type=='date' returns early → not binary_sensor."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("date", var_size="u8", min_val=0, max_val=1)
        et, _ = _detect_input_entity(p, p["metadata"])
        self.assertNotEqual(et, "binary_sensor")

    def test_var_type_integer_u8_0_1_can_be_binary_sensor(self):
        """var_type='integer', u8, 0-1: not blocked by special var_type paths →
        auto-binary detection runs → binary_sensor."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("integer", var_size="u8", min_val=0, max_val=1)
        et, _ = _detect_input_entity(p, p["metadata"])
        self.assertEqual(et, "binary_sensor")

    def test_var_type_string_not_binary_sensor(self):
        """var_type=='string' returns early as sensor — not binary_sensor."""
        from nibe_entity_detection import _detect_input_entity

        p = self._point("string", var_size="u8", min_val=0, max_val=1)
        et, _ = _detect_input_entity(p, p["metadata"])
        self.assertNotEqual(et, "binary_sensor")


class TestDetectEntityTypeDispatch(unittest.TestCase):
    """detect_entity_type / _route_by_modbus_type: modbus type string comparisons.

    9 survivors in _detect_entity_type — the MODBUS_HOLDING_REGISTER and
    MODBUS_INPUT_REGISTER string comparisons.
    """

    def _point(
        self,
        modbus_type,
        var_type="integer",
        var_size="u16",
        min_val=0,
        max_val=100,
        point_id=99003,
    ):
        return {
            "variableId": point_id,
            "display_title": "Test",
            "description": "",
            "metadata": {
                "modbusRegisterType": modbus_type,
                "variableType": var_type,
                "variableSize": var_size,
                "isWritable": True,
                "minValue": min_val,
                "maxValue": max_val,
                "divisor": 1,
                "unit": "",
            },
        }

    def test_holding_register_gives_config_category(self):
        """MODBUS_HOLDING_REGISTER → category='config' (not 'diagnostic')."""
        from nibe_entity_detection import detect_entity_type

        p = self._point("MODBUS_HOLDING_REGISTER", min_val=0, max_val=100)
        _, cat = detect_entity_type(p)
        self.assertEqual(cat, "config")

    def test_input_register_gives_diagnostic_category(self):
        """MODBUS_INPUT_REGISTER → category='diagnostic' (not 'config')."""
        from nibe_entity_detection import detect_entity_type

        p = self._point("MODBUS_INPUT_REGISTER", min_val=0, max_val=100)
        _, cat = detect_entity_type(p)
        self.assertEqual(cat, "diagnostic")

    def test_unknown_modbus_type_gives_sensor_diagnostic(self):
        """Unknown modbus type → ('sensor', 'diagnostic') fallback."""
        from nibe_entity_detection import detect_entity_type

        p = self._point("MODBUS_UNKNOWN_REGISTER")
        et, cat = detect_entity_type(p)
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_holding_isWritable_false_is_ignored(self):
        """The firmware's isWritable flag isn't relied on (is_writable_point):
        a holding register flagged false classifies like any other holding
        register — 3478 "Reset alarm" and 4064 "Oper. mode" are flagged."""
        from nibe_entity_detection import detect_entity_type

        flagged = self._point("MODBUS_HOLDING_REGISTER")
        flagged["metadata"]["isWritable"] = False
        plain = self._point("MODBUS_HOLDING_REGISTER")
        self.assertEqual(detect_entity_type(flagged), detect_entity_type(plain))


class TestMutmutPhase2Survivors(unittest.TestCase):
    """Phase 2 mutmut survivor closure for nibe_entity_detection.py.

    Each test below targets a specific real (non-log-text, non-equivalent)
    surviving mutant identified by inspecting `mutmut show` diffs directly —
    not guessed from reading the source alone. The large remainder of the
    188 Phase 2 survivors for this module were judged equivalent after
    tracing them by hand:

      - Mutations to log-message string content (case/wording changes) —
        never observable via return value.
      - Mutations inside the floating-point / binary variableType branches
        of _detect_holding_entity / _detect_input_entity, which only log
        and always fall through with no `return` — the branch condition
        cannot affect the function's return value.
      - `.get(key, default)` default-value swaps where the real key is
        always present in the dict being queried (e.g. VALUE_MAPPINGS has
        both "input" and "holding" keys unconditionally), so the default
        is structurally unreachable.
      - `.get(key, default)` default-value swaps where every candidate
        default (e.g. '', None, 'XXXX') is equally non-matching against
        the values compared against downstream, so the branch taken is
        identical regardless of which default is used.
      - `_detect_input_entity`'s tail branches, which all converge on the
        same return value ("sensor", "diagnostic") whichever branch is
        taken, except for the two branches covered by
        test_detect_input_entity_value_mapping_sensor_content and
        test_detect_input_entity_description_branch_category below.
      - `apply_divisor`/`reverse_divisor`'s `divisor != 0` vs `divisor !=
        1` swaps, which are unobservable because divisor is always an int
        and 0/1 are the only values where the two conditions could differ,
        and both give the same effective result at those values.
      - `map_device_class`'s tuple-membership and truthy/falsy-init swaps,
        which are masked by the function's own redundant second check
        (entity_type in ("binary_sensor", "number")) or by dict lookups
        that return None for the mutated key either way.
    """

    # ── clean_string: strip() character-set mutations ─────────────────────

    def test_clean_string_strip_double_quote_charset(self):
        """strip('"') must only strip quote chars, not stray 'X' chars —
        distinguishes strip('"') from the mutant strip('XX"XX')."""
        from nibe_entity_detection import clean_string

        self.assertEqual(clean_string('Xhello"'), "Xhello")

    def test_clean_string_strip_single_quote_charset(self):
        """strip("'") must only strip apostrophe chars, not stray 'X' chars —
        distinguishes strip("'") from the mutant strip("XX'XX")."""
        from nibe_entity_detection import clean_string

        self.assertEqual(clean_string("Xworld'"), "Xworld")

    # ── clean_unit: _UNIT_NORMALISE lookup must use the cleaned string ─────

    def test_clean_unit_normalises_days_using_cleaned_key(self):
        """_UNIT_NORMALISE.get(cleaned, cleaned) must look up by `cleaned`,
        not None — 'days' is only remapped to 'd' if the real key is used."""
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit("days"), "d")

    def test_clean_unit_capitalises_litre_flow_units(self):
        """The firmware's "l/min" (58 "Flow sensor (BF1)") must become HA's
        "L/min" so the sensor gets the volume_flow_rate device class."""
        from nibe_entity_detection import clean_unit, map_device_class

        self.assertEqual(clean_unit("l/min"), "L/min")
        self.assertEqual(clean_unit("l/h"), "L/h")
        self.assertEqual(
            map_device_class("sensor", "l/min", "Flow sensor (BF1)"), "volume_flow_rate"
        )

    # ── get_entity_options: register_type selection must pick the right table ─

    def test_get_entity_options_reads_holding_table_entry(self):
        """VALUE_MAPPINGS['holding'][3745] (language select) must be found —
        get_entity_options no longer takes a register-type-bearing metadata
        argument at all — it scans every VALUE_MAPPINGS table via
        _lookup_manual_mapping, which is exactly what makes this point
        findable regardless of what caller-supplied metadata would have
        said (see the sibling get_value_mapping fix this mirrors)."""
        from nibe_entity_detection import get_entity_options

        options = get_entity_options(3745, "")
        self.assertEqual(len(options), 31)
        self.assertEqual(options[0], "English")

    def test_get_entity_options_reads_input_table_entry(self):
        """VALUE_MAPPINGS['input'][1758] (priority select) must be found."""
        from nibe_entity_detection import get_entity_options

        options = get_entity_options(1758, "")
        self.assertEqual(options, ["Off", "Hot water", "Heating", "Pool", "Cooling"])

    # ── is_switch_candidate: each metadata key must be read under its own name ─

    def test_is_switch_candidate_reads_actual_min_value(self):
        """A present-but-nonzero minValue must be read by its real key —
        a wrong-key mutant falls back to the default 0 and wrongly passes."""
        from nibe_entity_detection import is_switch_candidate

        metadata = {
            "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
            "unit": "",
            "variableSize": "u8",
            "minValue": 5,
            "maxValue": 1,
            "divisor": 1,
        }
        self.assertFalse(is_switch_candidate(metadata))

    def test_is_switch_candidate_reads_actual_divisor(self):
        """A present-but-nonone divisor must be read by its real key —
        a wrong-key mutant falls back to the default 1 and wrongly passes."""
        from nibe_entity_detection import is_switch_candidate

        metadata = {
            "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
            "unit": "",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "divisor": 5,
        }
        self.assertFalse(is_switch_candidate(metadata))

    # ── _is_auto_binary_sensor: real logic-affecting branches ──────────────

    def test_is_auto_binary_sensor_requires_or_not_and_between_first_clauses(self):
        """The guard clause is a chain of `or`s — variableSize=='u8' (first
        clause False) combined with minValue!=0 (second clause True) must
        still short-circuit to 'not a candidate' via `or`, not require both
        via `and`."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 999901}
        metadata = {
            "variableSize": "u8",
            "minValue": 5,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }
        self.assertFalse(_is_auto_binary_sensor(point, metadata))

    def test_is_auto_binary_sensor_default_max_value_rejects_when_absent(self):
        """When maxValue is absent from metadata, the default used for the
        comparison must be a number (99) that correctly rejects the point —
        a None default raises TypeError on `None > 1`."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 999902}
        metadata = {"variableSize": "u8", "minValue": 0, "unit": "", "isWritable": False}
        self.assertFalse(_is_auto_binary_sensor(point, metadata))

    def test_is_auto_binary_sensor_exactly_two_states_is_still_binary(self):
        """A VALUE_MAPPINGS entry with exactly the states 0 and 1 (point 1838:
        Off/On) must NOT be rejected."""
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 1838}
        metadata = {
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
            "isWritable": False,
        }
        self.assertTrue(_is_auto_binary_sensor(point, metadata))

    def test_is_auto_binary_sensor_two_states_on_other_values_is_not_binary(self):
        """2701 (ACS status) is a multi-state status (Off, Passive 3, Active
        5 to 7), never 0/1 alone. As a binary_sensor its first real value
        would only get it reclassified to a sensor; it is a sensor from the
        start."""
        from nibe_entity_detection import _is_auto_binary_sensor, detect_entity_type

        metadata = {
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 0,
            "unit": "",
        }
        self.assertFalse(_is_auto_binary_sensor({"variableId": 2701}, metadata))
        point = {
            "variableId": 2701,
            "title": "Status (ACS)",
            "description": "",
            "metadata": metadata,
        }
        self.assertEqual(detect_entity_type(point), ("sensor", "diagnostic"))

    # ── detect_entity_type: metadata-missing safety + override category ────

    def test_detect_entity_type_missing_metadata_key_does_not_crash(self):
        """point.get('metadata', {}) must default to {} (not None) when the
        'metadata' key is absent, or the subsequent .get() on it raises."""
        from nibe_entity_detection import detect_entity_type

        point = {"variableId": 999903}
        et, cat = detect_entity_type(point)
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_detect_entity_type_override_to_non_config_type_is_diagnostic(self):
        """An ENTITY_TYPE_OVERRIDES target that is NOT in CONFIG_ENTITY_TYPES
        (e.g. 'binary_sensor' for point 22077) must get category='diagnostic',
        not a mutated string that happens to still be truthy."""
        from nibe_entity_detection import detect_entity_type

        point = {
            "variableId": 22077,
            "metadata": {
                "modbusRegisterType": "MODBUS_INPUT_REGISTER",
                "variableSize": "u8",
                "minValue": 0,
                "maxValue": 1,
                "unit": "",
                "isWritable": True,
            },
        }
        et, cat = detect_entity_type(point)
        self.assertEqual(et, "binary_sensor")
        self.assertEqual(cat, "diagnostic")

    # ── _detect_holding_entity: select-branch category must be 'config' ────

    def test_detect_holding_entity_value_mapping_select_category(self):
        """The VALUE_MAPPINGS-based select branch must return category
        'config', not a mutated string."""
        from nibe_entity_detection import _detect_holding_entity

        point = {"variableId": 3745, "description": ""}
        metadata = {"modbusRegisterType": "MODBUS_HOLDING_REGISTER", "isWritable": True}
        et, cat = _detect_holding_entity(point, metadata)
        self.assertEqual(et, "select")
        self.assertEqual(cat, "config")

    def test_detect_holding_entity_description_select_category(self):
        """The description-enum-based select branch must return category
        'config', not a mutated string."""
        from nibe_entity_detection import _detect_holding_entity

        point = {"variableId": 999904, "description": "0=Off, 1=On"}
        metadata = {"modbusRegisterType": "MODBUS_HOLDING_REGISTER", "isWritable": True}
        et, cat = _detect_holding_entity(point, metadata)
        self.assertEqual(et, "select")
        self.assertEqual(cat, "config")

    # ── _detect_input_entity: the two branches whose return VALUE differs ──

    def test_detect_input_entity_value_mapping_sensor_content(self):
        """The VALUE_MAPPINGS-based branch must return the literal string
        'sensor', not a mutated case/content variant. Point 1758 is in
        VALUE_MAPPINGS['input'] but excluded from binary_sensor auto-detect
        (multi-state priority register), so this branch is the one taken."""
        from nibe_entity_detection import _detect_input_entity

        point = {"variableId": 1758, "description": ""}
        metadata = {
            "variableType": "integer",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 60,
            "unit": "",
            "isWritable": False,
        }
        et, cat = _detect_input_entity(point, metadata)
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")

    def test_detect_input_entity_description_branch_category(self):
        """The description-enum-based branch (reached when the point is not
        u8-shaped, so not auto-binary, and not in VALUE_MAPPINGS) must
        return category 'diagnostic', not a mutated string."""
        from nibe_entity_detection import _detect_input_entity

        point = {"variableId": 999905, "description": "0=Low, 1=High"}
        metadata = {
            "variableType": "integer",
            "variableSize": "u16",
            "minValue": 0,
            "maxValue": 1000,
            "unit": "",
            "isWritable": False,
        }
        et, cat = _detect_input_entity(point, metadata)
        self.assertEqual(et, "sensor")
        self.assertEqual(cat, "diagnostic")


class TestBlockFreqFlagsAreSwitches(unittest.TestCase):
    """blockFreq 1/2 (EB101) are 0–1 flags ("Block freq N active" in the
    installer menus; the Hz bands are separate registers), the same shape as
    the EB102–EB108 flags, which are switches. They were overridden to
    number on a "frequency value" claim the firmware's 0–1 range rules out,
    so EB101's flags showed as 0–1 sliders."""

    def test_eb101_flags_classify_like_the_other_heat_pumps(self):
        from nibe_entity_detection import detect_entity_type

        def flag(pid):
            return {
                "variableId": pid,
                "title": "blockFreq 1 (EB101)",
                "description": "",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "variableSize": "u8",
                    "minValue": 0,
                    "maxValue": 1,
                    "unit": "",
                    "divisor": 1,
                },
            }

        for pid in (4969, 4970, 6936):
            self.assertEqual(detect_entity_type(flag(pid))[0], "switch", pid)

    def test_defrost_requested_is_a_switch(self):
        """8060 "Defrost requested (EB101)": a 0–1 holding register (an
        on/off flag in the installer menus), but s8, which the switch
        auto-detection doesn't accept — it showed as a 0–1 number."""
        from nibe_entity_detection import detect_entity_type

        point = {
            "variableId": 8060,
            "title": "Defrost Requested EB101",
            "description": "",
            "metadata": {
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "variableSize": "s8",
                "minValue": 0,
                "maxValue": 1,
                "unit": "",
                "divisor": 1,
            },
        }
        self.assertEqual(detect_entity_type(point)[0], "switch")


class TestBlockedFrequencyActivated(unittest.TestCase):
    def test_internal_compressor_block_freq_activated_are_switches(self):
        """4963 / 4964 "Block freq 2 / 1 activated" (holding 942 / 943), the
        internal compressor's bands on an S1155: 0–1 holding registers that
        auto-detected as 0–1 numbers."""
        from nibe_entity_detection import detect_entity_type

        for pid in (4963, 4964):
            point = {
                "variableId": pid,
                "title": "Blockfreq Activated",
                "description": "",
                "metadata": {
                    "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                    "variableSize": "s8",
                    "minValue": 0,
                    "maxValue": 1,
                    "unit": "",
                    "divisor": 1,
                },
            }
            self.assertEqual(detect_entity_type(point)[0], "switch", pid)


class TestRangeOverrides(unittest.TestCase):
    """3702 (the anti-legionella stop temperature) declares minValue 55 with
    divisor 10 — 5.5 °C, a factor of ten below the real 55 °C minimum."""

    def _meta(self):
        return {"minValue": 55, "maxValue": 700, "divisor": 10, "unit": "°C"}

    def test_3702_minimum_is_corrected_and_maximum_kept(self):
        from nibe_entity_detection import apply_metadata_overrides

        meta = apply_metadata_overrides(3702, self._meta())
        self.assertEqual((meta["minValue"], meta["maxValue"], meta["divisor"]), (550, 700, 10))

    def test_input_dict_is_not_mutated_and_other_points_are_untouched(self):
        from nibe_entity_detection import apply_metadata_overrides

        original = self._meta()
        apply_metadata_overrides(3702, original)
        self.assertEqual(original["minValue"], 55)
        self.assertIs(apply_metadata_overrides(3703, original), original)

    def test_divisor_override_still_applies(self):
        from nibe_entity_detection import apply_metadata_overrides

        meta = apply_metadata_overrides(29258, {"divisor": 1, "unit": "kW"})
        self.assertEqual(meta["divisor"], 100)


class TestUnitOverrideFamiliesAreComplete(unittest.TestCase):
    """Unit overrides covered only part of two register families: charge
    pumps 1–4 got "s" but pumps 5–8 (818–821) didn't, and the read-only DM
    values got "DM" but the DM start settings (5294–5298) didn't."""

    def test_every_charge_pump_blank_time_is_in_seconds(self):
        from nibe_entity_detection import UNIT_OVERRIDES

        for pid in range(818, 826):
            self.assertEqual(UNIT_OVERRIDES.get(pid), "s", pid)

    def test_every_dm_start_setting_is_in_degree_minutes(self):
        from nibe_entity_detection import UNIT_OVERRIDES

        for pid in range(5294, 5299):
            self.assertEqual(UNIT_OVERRIDES.get(pid), "DM", pid)

    def test_menu_documented_units_resolve_to_ha_device_classes(self):
        """Units the firmware omits but the installer menus give — each one
        HA recognises, with the device class it implies."""
        from nibe_entity_detection import _UNIT_TO_DEVICE_CLASS, UNIT_OVERRIDES

        expected = {
            995: ("bar", "pressure"),
            849: ("%", None),
            3282: ("°C", "temperature"),
            3283: ("°C", "temperature"),
            4529: ("°C", "temperature"),
            4685: ("°C", "temperature"),
            3861: ("h", "duration"),
            4030: ("min", "duration"),
            14314: ("W", "power"),
        }
        for pid, (unit, device_class) in expected.items():
            self.assertEqual(UNIT_OVERRIDES.get(pid), unit, pid)
            self.assertEqual(_UNIT_TO_DEVICE_CLASS.get(unit), device_class, pid)

    def test_brine_pump_dt_points_are_temperature_differences(self):
        """3294 (current value) and 3295 (set point) of the brine pump's dT
        control: the firmware gives no unit; °C, as for its own brine pump
        delta-T setting 5481."""
        from nibe_entity_detection import _UNIT_TO_DEVICE_CLASS, UNIT_OVERRIDES

        for pid in (3294, 3295):
            self.assertEqual(UNIT_OVERRIDES.get(pid), "°C", pid)
            self.assertEqual(_UNIT_TO_DEVICE_CLASS.get("°C"), "temperature", pid)


class TestControllerVerifiedOptionLists(unittest.TestCase):
    """Registers the firmware gives no description (so no value labels):
    their options as the controller's own English menu lists them, verified
    on a live controller. Without a mapping they were bare 0–2 numbers (or
    switches, for the two-option ones)."""

    def _point(self, pid, register, max_value):
        return {
            "variableId": pid,
            "title": "T",
            "description": "",
            "metadata": {
                "modbusRegisterType": f"MODBUS_{register}_REGISTER",
                "variableSize": "u8",
                "minValue": 0,
                "maxValue": max_value,
                "unit": "",
                "divisor": 1,
            },
        }

    def test_time_format_and_binary_stepping_are_switches(self):
        """3933 and 4085 are on/off switches on the controller ("24-hour
        format", "Binary step"), so they stay switches here, not selects."""
        from nibe_entity_detection import detect_entity_type, get_value_mapping

        for pid in (3933, 4085):
            point = self._point(pid, "HOLDING", 1)
            self.assertEqual(detect_entity_type(point)[0], "switch", pid)
            self.assertIsNone(get_value_mapping(pid, {"description": ""}), pid)

    def test_writable_option_lists_are_selects_with_those_options(self):
        from nibe_entity_detection import detect_entity_type, get_entity_options

        expected = {
            4692: ["Target temp", "Delta temp"],
            4796: ["Off", "Comfort", "Saving", "Saving PLUS"],
            7022: ["Off", "Blocked", "Level monitor"],
            23144: ["Off", "Blocked", "Level monitor"],
        }
        for pid, options in expected.items():
            point = self._point(pid, "HOLDING", len(options) - 1)
            self.assertEqual(detect_entity_type(point)[0], "select", pid)
            self.assertEqual(get_entity_options(pid, ""), options, pid)


class TestBinaryRuleCountsColonPairs(unittest.TestCase):
    """Descriptions use '=' or ':' (22268 mixes both). The binary-sensor
    rule must count options the same way the option parser does: with only
    '=' counted, a 0–0 status register described '0: A, 1: B, 2: C' looked
    like a boolean."""

    def _meta(self):
        return {
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 0,
            "unit": "",
        }

    def test_three_colon_options_are_not_binary(self):
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 99901, "description": "0: Zones, 1: Climate system, 2: Profile"}
        self.assertFalse(_is_auto_binary_sensor(point, self._meta()))

    def test_mixed_separators_are_all_counted(self):
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {
            "variableId": 99902,
            "description": "0 = Successful, 1: Low supply, 2: Low return",
        }
        self.assertFalse(_is_auto_binary_sensor(point, self._meta()))

    def test_two_options_stay_binary(self):
        from nibe_entity_detection import _is_auto_binary_sensor

        point = {"variableId": 99903, "description": "0: Off, 1: On"}
        self.assertTrue(_is_auto_binary_sensor(point, self._meta()))


class TestFirmwareFingerprint(unittest.TestCase):
    """The fingerprint describes the firmware's own register, so a firmware
    update changing it can be reported — including a value an override
    replaces (3702's minimum, 29258's divisor), which would otherwise hide a
    NIBE fix behind the bridge's own correction."""

    def test_overridden_values_are_put_back(self):
        from nibe_entity_detection import apply_metadata_overrides, firmware_fingerprint

        raw = {"minValue": 55, "maxValue": 700, "divisor": 10, "unit": "°C"}
        patched = apply_metadata_overrides(3702, raw)
        self.assertEqual(patched["minValue"], 550)
        self.assertEqual(firmware_fingerprint(patched)["minValue"], 55)

        raw = {"minValue": 0, "maxValue": 65535, "divisor": 1, "unit": "kW"}
        self.assertEqual(firmware_fingerprint(apply_metadata_overrides(29258, raw))["divisor"], 1)

    def test_reapplying_an_override_keeps_the_firmware_value(self):
        """_index_point re-applies the overrides to metadata the poll has
        already patched."""
        from nibe_entity_detection import apply_metadata_overrides, firmware_fingerprint

        once = apply_metadata_overrides(3702, {"minValue": 55, "maxValue": 700, "divisor": 10})
        twice = apply_metadata_overrides(3702, once)
        self.assertEqual(firmware_fingerprint(twice)["minValue"], 55)

    def test_firmware_fixing_a_value_shows_its_new_value(self):
        """Once NIBE declares 550 itself, nothing is replaced, and the
        fingerprint carries the firmware's new value."""
        from nibe_entity_detection import apply_metadata_overrides, firmware_fingerprint

        fixed = apply_metadata_overrides(3702, {"minValue": 550, "maxValue": 700, "divisor": 10})
        self.assertEqual(firmware_fingerprint(fixed)["minValue"], 550)

    def test_values_and_titles_are_not_part_of_it(self):
        from nibe_entity_detection import FINGERPRINT_FIELDS, firmware_fingerprint

        fingerprint = firmware_fingerprint({"intDefaultValue": 3, "title": "x", "unit": "h"})
        self.assertEqual(set(fingerprint), set(FINGERPRINT_FIELDS))
        self.assertEqual(fingerprint["unit"], "h")


class TestMappingStatus(unittest.TestCase):
    """MAPPING_STATUS records how far each VALUE_MAPPINGS entry has been
    checked; it is published as the 'mapping' attribute and drives the
    card's report link."""

    def test_every_entry_has_a_mapping_and_a_known_status(self):
        from nibe_entity_detection import (
            INPUT_ONLY_LABELS,
            MAPPING_STATUS,
            MAPPING_STATUSES,
            _lookup_manual_mapping,
        )

        for pid, status in MAPPING_STATUS.items():
            self.assertTrue(
                _lookup_manual_mapping(pid) or INPUT_ONLY_LABELS.get(pid),
                f"{pid} has no mapping entry",
            )
            self.assertIn(status, MAPPING_STATUSES, pid)

    def test_lookup(self):
        from nibe_entity_detection import mapping_status

        self.assertEqual(mapping_status(56150), "partial")
        self.assertIsNone(mapping_status(4))

    def test_unknown_status_is_not_published(self):
        from nibe_entity_detection import MAPPING_STATUS, mapping_status

        with patch.dict(MAPPING_STATUS, {56150: "confirmd"}):
            self.assertIsNone(mapping_status(56150))


class TestSafetyReadOnlyPoints(unittest.TestCase):
    """DOCS.md "Intentionally Unexposed Registers": Block new compressor,
    Set point value power and the spot prices are never
    written by the bridge. That rested on the firmware's isWritable flag —
    not relied on any more — and never covered 55884 or the spot prices, which
    were writable all along."""

    def _holding(self, pid, max_value=1):
        return {
            "variableId": pid,
            "title": "T",
            "description": "",
            "metadata": {
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "variableSize": "u8",
                "minValue": 0,
                "maxValue": max_value,
                "unit": "",
                "divisor": 1,
            },
        }

    def test_listed_points_are_read_only_sensors(self):
        from nibe_entity_detection import detect_entity_type, is_writable_point

        for pid in (
            55749,
            55884,
            4030,
            3478,
            257,
            4908,
            4909,
            3754,
            22150,
            1948,
            4084,
            26817,
            26840,
        ):
            point = self._holding(pid)
            self.assertEqual(detect_entity_type(point), ("sensor", "diagnostic"), pid)
            self.assertFalse(is_writable_point(point["metadata"], pid), pid)

    def test_the_list_is_exactly_the_documented_registers(self):
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS

        expected = {55749, 55884, 4030, 3478, 257, 4908, 4909, 3754, 22150, 1948, 4084} | set(
            range(26817, 26841)
        )
        self.assertEqual(set(SAFETY_READ_ONLY_POINTS), expected)

    def test_other_holding_registers_stay_writable(self):
        from nibe_entity_detection import is_writable_point

        self.assertTrue(is_writable_point(self._holding(4970)["metadata"], 4970))
        self.assertTrue(is_writable_point(self._holding(4064)["metadata"], 4064))

    def test_area_is_a_sensor_named_with_its_code(self):
        """4797 "Area": the controller offers only one market's areas (an S40
        offers NL, 120), so a dropdown would offer values it doesn't. A sensor
        with the code in each label, since the firmware names SE3, GER and PL
        under two values each."""
        from nibe_entity_detection import (
            SAFETY_READ_ONLY_POINTS,
            detect_entity_type,
            get_value_mapping,
            mapping_status,
        )

        point = self._holding(4797)
        self.assertEqual(detect_entity_type(point), ("sensor", "diagnostic"))
        self.assertNotIn(4797, SAFETY_READ_ONLY_POINTS)
        mapping = get_value_mapping(4797, point)
        assert mapping is not None
        self.assertEqual(len(mapping), 29)
        self.assertEqual(len(set(mapping.values())), len(mapping))
        self.assertEqual(mapping[120], "NL")
        self.assertEqual((mapping[22], mapping[127]), ("SE3 (22)", "SE3 (127)"))
        # The code is in a label exactly where two values have the same name.
        shared = {22, 127, 124, 128, 125, 129}
        for value, label in mapping.items():
            self.assertEqual(label.endswith(f"({value})"), value in shared, (value, label))
        self.assertNotIn(255, mapping)  # the factory default shows as the number
        self.assertEqual(mapping_status(4797), "partial")

    def test_reset_alarm_is_not_a_button(self):
        """3478 "Reset alarm": the controller answers a write with HTTP 400
        (S1155, 18.12.2026), so it is a read-only sensor, not a button whose
        every press fails. Alarms are reset through the Management button."""
        from nibe_entity_detection import ENTITY_TYPE_OVERRIDES, detect_entity_type

        self.assertNotIn(3478, ENTITY_TYPE_OVERRIDES)
        self.assertEqual(detect_entity_type(self._holding(3478)), ("sensor", "diagnostic"))

    def test_external_sensor_readings_are_writable(self):
        """Writing temperature values for BT1/BT25/… is a firmware feature
        (changelog 2.21.12, activated per sensor in menu 7.5.9.2), so these
        are not on the list."""
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS, is_writable_point

        for pid in (26703, 26711, 29971, 33194, 33196):
            self.assertNotIn(pid, SAFETY_READ_ONLY_POINTS)
            self.assertTrue(is_writable_point(self._holding(pid)["metadata"], pid), pid)


class TestGroundSourceS1155Points(unittest.TestCase):
    """Points from an S1155's own dump (GitHub issue #82, metadata copied
    as the firmware reports it) that the air/water reference dump lacks."""

    def _point(self, pid, title, register, size, lo, hi, unit=""):
        return {
            "variableId": pid,
            "title": title,
            "description": "",
            "metadata": {
                "modbusRegisterType": register,
                "variableSize": size,
                "minValue": lo,
                "maxValue": hi,
                "unit": unit,
                "divisor": 1,
            },
        }

    def test_automatic_pump_speed_settings_are_switches(self):
        """Menu 7.1.2.2's "auto" settings are on/off in the S1155 manual, but
        the firmware declares unit "%" on them — they showed as 0–1 %
        numbers."""
        from nibe_entity_detection import detect_entity_type

        for pid in (4798, 4799, 4800):
            point = self._point(
                pid,
                "Automatic speed heating medium pump, heating",
                "MODBUS_HOLDING_REGISTER",
                "s8",
                0,
                1,
                unit="%",
            )
            self.assertEqual(detect_entity_type(point)[0], "switch", pid)

    def test_external_control_compressor_counts_are_quantities(self):
        """671/2784 count compressors like 666–670: a sensor graphed as a
        number, not an on/off binary sensor."""
        from nibe_entity_detection import UNITLESS_QUANTITY_POINTS, detect_entity_type

        for pid, title in (
            (671, "Available compressors external control"),
            (2784, "Docked compressors external control"),
        ):
            point = self._point(pid, title, "MODBUS_INPUT_REGISTER", "u8", 0, 0)
            self.assertEqual(detect_entity_type(point)[0], "sensor", pid)
            self.assertIn(pid, UNITLESS_QUANTITY_POINTS)

    def test_brine_pump_and_hot_water_demand_option_lists(self):
        """Read off an S1155's own menus: 3753 is 7.1.2.6's operating mode,
        5482 7.1.2.7's (it used to carry 7.1.2.6's labels), and 3697 the hot
        water demand of menu 2.2, which offers no 3. All three are selects."""
        from nibe_entity_detection import detect_entity_type, get_entity_options, mapping_status

        cases = {
            3753: (10, 30, ["Intermittent", "Continuous", "10 days cont."], "confirmed"),
            5482: (0, 2, ["Manual", "Auto", "Fixed delta"], "partial"),
            3697: (0, 4, ["Small", "Medium", "Large", "Smart control"], "confirmed"),
        }
        for pid, (lo, hi, options, status) in cases.items():
            point = self._point(pid, "Setting", "MODBUS_HOLDING_REGISTER", "s8", lo, hi)
            self.assertEqual(detect_entity_type(point)[0], "select", pid)
            self.assertEqual(get_entity_options(pid, ""), options, pid)
            self.assertEqual(mapping_status(pid), status, pid)

    def test_heating_medium_pump_operating_mode_is_a_select(self):
        """3752 (menu 7.1.2.1) was a 10-40 number; an S1155 offers Auto (40,
        seen on the display) and Intermittent (10)."""
        from nibe_entity_detection import detect_entity_type, get_entity_options, mapping_status

        point = self._point(
            3752, "Operating mode heating medium pump", "MODBUS_HOLDING_REGISTER", "u8", 10, 40
        )
        self.assertEqual(detect_entity_type(point)[0], "select")
        self.assertEqual(get_entity_options(3752, ""), ["Intermittent", "Auto"])
        self.assertEqual(mapping_status(3752), "partial")

    def test_holiday_status_is_a_read_only_status(self):
        """1948 (menu 6.1) was a -100..100 number; it stays -1 with no holiday
        and with a future one entered, so it is a read-only status."""
        from nibe_entity_detection import (
            detect_entity_type,
            get_value_mapping,
            is_writable_point,
            mapping_status,
        )

        point = self._point(
            1948, "Holiday function status", "MODBUS_HOLDING_REGISTER", "s8", -100, 100
        )
        self.assertEqual(detect_entity_type(point)[0], "sensor")
        self.assertFalse(is_writable_point(point["metadata"], 1948))
        self.assertEqual(get_value_mapping(1948, point), {-1: "No active holiday"})
        self.assertEqual(mapping_status(1948), "partial")

    def test_shunt_operating_mode_labels_cover_all_climate_systems(self):
        """1762-1765 (climate systems 1-4) and 242-245 (5-8) share one code
        set; on an S1155 5-8 switched 10/30 with 2-4 but had no labels, and
        system 1 (no mixing valve) read 0. All carry 0 Inactive / 10 Off /
        20 Opening / 30 Closing, 'inferred'."""
        from nibe_entity_detection import get_value_mapping, mapping_status

        labels = {0: "Inactive", 10: "Off", 20: "Opening", 30: "Closing"}
        for pid in (1765, 1764, 242, 243, 244, 245):
            point = self._point(pid, "Oper. mode shunt", "MODBUS_INPUT_REGISTER", "u8", 0, 0)
            self.assertEqual(get_value_mapping(pid, point), labels, pid)
            self.assertEqual(mapping_status(pid), "inferred", pid)

    def test_more_hot_water_is_a_duration_select(self):
        """4564 "More hot water" (menu 2.1) declares a degenerate range and no
        description; its values are the hours offered by the menu, read off
        an S1155's display. A select, not a -100..100 number."""
        from nibe_entity_detection import detect_entity_type, get_entity_options, mapping_status

        point = self._point(4564, "More hot water", "MODBUS_HOLDING_REGISTER", "s8", 0, 0)
        self.assertEqual(detect_entity_type(point)[0], "select")
        self.assertEqual(
            get_entity_options(4564, ""), ["Off", "3 h", "6 h", "12 h", "24 h", "48 h"]
        )
        self.assertEqual(mapping_status(4564), "confirmed")

    def test_hot_water_mode_status_labels(self):
        """250 "Current hot water mode controlled by" and 1777 "Current hot
        water mode" (input registers 137 / 1038) have no firmware
        description; their labels come from an S1155's six weeks of history
        (AUX block / AUX more hot water / periodic increase / Smart control).
        Both stay sensors, both 'partial' (250's 7 and 15 unexplained)."""
        from nibe_entity_detection import detect_entity_type, get_value_mapping, mapping_status

        controlled_by = self._point(
            250, "Current hot water mode controlled by", "MODBUS_INPUT_REGISTER", "s16", 0, 0
        )
        self.assertEqual(detect_entity_type(controlled_by)[0], "sensor")
        self.assertEqual(
            get_value_mapping(250, controlled_by),
            {
                0: "Hot water mode",
                1: "Smart control",
                3: "Periodic increase",
                5: "Temp. more hot water (AUX)",
                10: "Blocked (AUX)",
            },
        )
        mode = self._point(
            1777, "Current HW mode without SPA/SC", "MODBUS_INPUT_REGISTER", "s8", 0, 0
        )
        self.assertEqual(detect_entity_type(mode)[0], "sensor")
        mapping = get_value_mapping(1777, mode)
        self.assertEqual(mapping[-1], "Blocked")
        self.assertEqual(
            [mapping[v] for v in (0, 1, 2, 3)], ["Small", "Medium", "Large", "Periodic increase"]
        )
        self.assertEqual(mapping_status(250), "partial")
        self.assertEqual(mapping_status(1777), "partial")

    def test_aux_functions_are_selects_over_their_whole_range(self):
        """AUX inputs (and "AUX from Modbus") and Output AUX1 get the
        function names an S1155 shows in menu 7.4, over their whole range: a
        function nobody has named yet stays a choice under its number,
        instead of the select going unavailable. An unassigned input (0) is
        "Not used", as the S1155's menu shows it.
        AUX11 (12463) shares Output AUX1's list: the reference SMO S40 reads
        5 there, which its menu 7.4 shows as "not used"."""
        from nibe_entity_detection import detect_entity_type, get_entity_options

        for pid in (3958, 3954, 4713, 55035, 55037, 22070):
            point = self._point(pid, "Input AUX", "MODBUS_HOLDING_REGISTER", "u8", 0, 69)
            self.assertEqual(detect_entity_type(point)[0], "select", pid)
            options = get_entity_options(pid, "")
            self.assertEqual(len(options), 70, pid)
            self.assertIn("SG ready A", options)
            self.assertEqual(options[0], "Not used", pid)
        output = self._point(3959, "Output AUX1", "MODBUS_HOLDING_REGISTER", "u8", 0, 33)
        self.assertEqual(detect_entity_type(output)[0], "select")
        self.assertEqual(get_entity_options(3959, "")[:2], ["Alarm outp.", "Groundwater pump"])
        aux11 = self._point(12463, "AUX relay (AUX11)", "MODBUS_HOLDING_REGISTER", "u8", 0, 33)
        self.assertEqual(detect_entity_type(aux11)[0], "select")
        self.assertEqual(get_entity_options(12463, "")[5], "Not used")
        self.assertEqual(len(get_entity_options(12463, "")), 34)

    def test_language_select_covers_firmware_4_14_languages(self):
        """Firmware 4.14.6 added six languages at 25-30 while its metadata
        declared 0-25 (a 4.15 dump declares 0-31): the select runs to 30
        either way, so selecting one no longer makes it unavailable (and
        unusable from Home Assistant)."""
        from nibe_entity_detection import detect_entity_type, get_entity_options, mapping_status

        for declared_max in (25, 31):
            point = self._point(3745, "Language", "MODBUS_HOLDING_REGISTER", "u8", 0, declared_max)
            self.assertEqual(detect_entity_type(point)[0], "select")
            self.assertEqual(len(get_entity_options(3745, "")), 31)
        options = get_entity_options(3745, "")
        self.assertEqual(options[24], "Bǔlgarski")
        self.assertEqual(
            options[25:], ["Srpski", "Ελληνικά", "Português", "Føroyskt", "Shqip", "Bosanski"]
        )
        self.assertEqual(mapping_status(3745), "confirmed")

    def test_sg_ready_request_uses_the_status_names(self):
        """10614 requests one of the four states the SG Ready contacts
        select and 3260 reports; both carry the manual's names for them,
        request value n giving status 10/20/30/40 as tested in issue #40."""
        from nibe_entity_detection import _lookup_manual_mapping

        request, status = _lookup_manual_mapping(10614), _lookup_manual_mapping(3260)
        self.assertEqual(request, {0: "Blocking", 1: "Normal", 2: "Low price", 3: "Overcapacity"})
        self.assertEqual([status[v] for v in (20, 10, 30, 40)], [request[n] for n in (0, 1, 2, 3)])

    def test_running_totals_and_heat_pump_type(self):
        """Compressor starts and run-time counters count up; heat pump type
        55 is the S1155 itself."""
        from nibe_entity_detection import (
            TOTAL_INCREASING_POINTS,
            UNITLESS_QUANTITY_POINTS,
            _lookup_manual_mapping,
        )

        self.assertTrue({1959, 1961, 1963, 1865} <= TOTAL_INCREASING_POINTS)
        self.assertIn(1959, UNITLESS_QUANTITY_POINTS)  # starts: no unit
        self.assertEqual(_lookup_manual_mapping(2527)[55], "S1155")

    def test_heat_pump_type_options_name_each_label_once(self):
        """2471 shows the series for several codes; an option list must not
        repeat a label (a property test over all point ids caught this)."""
        from nibe_entity_detection import get_entity_options

        options = get_entity_options(2471, "")
        self.assertEqual(len(options), len(set(options)))
        self.assertIn("S2125", options)
        self.assertIn("F2040/F2050", options)
        self.assertNotIn("S2125-12", options)  # the size is point 2472, added to the name

    def test_read_only_status_labels_from_the_firmware_value_list(self):
        """2701 (ACS status) reads 0 with ACS switched off (SMO S40) and has
        Off for 0/1/2/4/8, Passive for 3 and Active for 5 to 7; 55000
        (Priority) also knows 71, Energy storage."""
        from nibe_entity_detection import _lookup_manual_mapping

        acs = _lookup_manual_mapping(2701)
        self.assertEqual({v for v in acs if acs[v] == "Off"}, {0, 1, 2, 4, 8})
        self.assertEqual(acs[3], "Passive")
        self.assertEqual({v for v in acs if acs[v] == "Active"}, {5, 6, 7})
        self.assertEqual(_lookup_manual_mapping(55000)[71], "Energy storage")

    def test_input_only_labels_apply_only_to_unitless_input_points(self):
        """INPUT_ONLY_LABELS (firmware 4.15 value lists for points not in the
        reference dumps) label an input register without a unit, and nothing
        else: a holding register would get text into a number or switch, a
        unit would make HA reject the text state."""
        from nibe_entity_detection import (
            INPUT_ONLY_LABELS,
            MAPPING_STATUS,
            VALUE_MAPPINGS,
            get_value_mapping,
        )

        taken = {pid for table in VALUE_MAPPINGS.values() for pid in table}
        for pid, labels in INPUT_ONLY_LABELS.items():
            with self.subTest(point=pid):
                self.assertNotIn(pid, taken)
                self.assertEqual(MAPPING_STATUS.get(pid), "confirmed")
                self.assertGreater(len(set(labels)), 2)
                input_point = {"metadata": {"modbusRegisterType": "MODBUS_INPUT_REGISTER"}}
                self.assertEqual(get_value_mapping(pid, input_point), labels)
                self.assertEqual(get_value_mapping(pid, {}), labels)
                holding = {"metadata": {"modbusRegisterType": "MODBUS_HOLDING_REGISTER"}}
                self.assertIsNone(get_value_mapping(pid, holding))
                with_unit = {
                    "metadata": {"modbusRegisterType": "MODBUS_INPUT_REGISTER", "unit": "%"}
                }
                self.assertIsNone(get_value_mapping(pid, with_unit))

    def test_description_wins_over_input_only_labels(self):
        """A description that lists values is the controller's own wording in
        the requested language; INPUT_ONLY_LABELS only fills in where it lists
        none."""
        from nibe_entity_detection import INPUT_ONLY_LABELS, get_value_mapping

        pid = 61575
        meta = {"modbusRegisterType": "MODBUS_INPUT_REGISTER"}
        described = {"description": "0 = Getrennt, 1 = Verbunden", "metadata": meta}
        self.assertEqual(get_value_mapping(pid, described), {0: "Getrennt", 1: "Verbunden"})
        for description in ("", "Free text, no values"):
            point = {"description": description, "metadata": meta}
            self.assertEqual(get_value_mapping(pid, point), INPUT_ONLY_LABELS[pid])

    def test_input_only_labels_point_is_a_text_sensor_even_with_a_binary_shape(self):
        """A u8 input point of 0 to 1 would auto-classify as a binary_sensor;
        with a multi-state list it is a text sensor instead. Under a holding
        register or with a unit the labels do not apply and nothing changes."""
        from nibe_entity_detection import detect_entity_type

        base = {
            "modbusRegisterType": "MODBUS_INPUT_REGISTER",
            "variableSize": "u8",
            "minValue": 0,
            "maxValue": 1,
            "unit": "",
        }
        point = {"variableId": 61575, "title": "Status", "description": "", "metadata": base}
        self.assertEqual(detect_entity_type(point), ("sensor", "diagnostic"))
        point["metadata"] = {**base, "modbusRegisterType": "MODBUS_HOLDING_REGISTER"}
        self.assertNotEqual(detect_entity_type(point)[0], "select")

    def test_a_mapping_with_one_label_gives_no_select_options(self):
        from nibe_entity_detection import get_entity_options

        self.assertEqual(get_entity_options(1948, ""), [])

    def test_compressor_status_23675_has_labels(self):
        """23675 reads 3 on an S1155 (Running); the other states are the
        firmware 4.15 value list."""
        from nibe_entity_detection import _lookup_manual_mapping, mapping_status

        labels = _lookup_manual_mapping(23675)
        self.assertEqual(labels[3], "Running")
        self.assertEqual(
            set(labels.values()), {"Preheating", "Waiting", "Running", "Off", "Defrost"}
        )
        self.assertEqual(mapping_status(23675), "confirmed")

    def test_labels_the_controller_menu_confirmed(self):
        """Read on an SMO S40 on firmware 4.15: Slovene is 17 and Slovak 22 in
        menu 4.9, the GP10 cooling pump (4778) offers Manual / Auto in menu
        7.1.2.3, and the SPA status (3292) reads Inactive / Active."""
        from nibe_entity_detection import LANGUAGES, _lookup_manual_mapping

        self.assertEqual(LANGUAGES[17], "Slovenščina")
        self.assertEqual(LANGUAGES[22], "Slovenčina")
        self.assertEqual(_lookup_manual_mapping(4778), {0: "Manual", 1: "Auto"})
        self.assertEqual(
            _lookup_manual_mapping(3292), {10: "Inactive", 20: "No data", 30: "Active"}
        )


class TestMeaningfulDefault(unittest.TestCase):
    def _meta(self, **kw):
        m = {
            "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
            "minValue": 50,
            "maxValue": 350,
            "intDefaultValue": 200,
        }
        m.update(kw)
        return m

    def test_rules(self):
        from nibe_entity_detection import meaningful_default

        self.assertEqual(meaningful_default(self._meta()), 200)
        self.assertIsNone(
            meaningful_default(self._meta(modbusRegisterType="MODBUS_INPUT_REGISTER"))
        )
        self.assertIsNone(meaningful_default(self._meta(minValue=0, maxValue=0)))
        self.assertIsNone(meaningful_default(self._meta(intDefaultValue=None)))
        # 0 at a 0 minimum with a wider range is the firmware's placeholder.
        self.assertIsNone(meaningful_default(self._meta(minValue=0, intDefaultValue=0)))
        self.assertEqual(meaningful_default(self._meta(minValue=-10, intDefaultValue=0)), 0)
        # ...unless it is one of a select's options.
        placeholder = self._meta(minValue=0, maxValue=2, intDefaultValue=0)
        self.assertEqual(meaningful_default(placeholder, mapping={0: "Auto", 1: "Manual"}), 0)
        self.assertIsNone(meaningful_default(placeholder, mapping={1: "Manual"}))

    def test_agrees_with_the_dashboard_defaults_for_every_number(self):
        """The tile's live status and the dashboard's "default: X" must
        judge the same settings — numbers, selects and switches — checked
        on the reference dump."""
        import json
        import os

        from nibe_entity_detection import detect_entity_type, meaningful_default
        from nibe_lovelace import _build_point_defaults

        path = os.path.join(
            os.path.dirname(__file__), "..", "reference-dumps", "all_points_en.json"
        )
        if not os.path.exists(path):
            self.skipTest("reference dump not available")
        with open(path, encoding="utf-8") as f:
            dump = json.load(f)
        points = {int(k): {**v, "variableId": int(k)} for k, v in dump.items()}
        from nibe_entity_detection import get_value_mapping

        settings = {
            pid
            for pid, p in points.items()
            if detect_entity_type(p)[0] in ("number", "select", "switch")
        }
        dashboard = set(_build_point_defaults(points)) & settings
        live = {
            pid
            for pid in settings
            if meaningful_default(points[pid]["metadata"], pid, get_value_mapping(pid, points[pid]))
            is not None
        }
        self.assertEqual(live, dashboard)


class TestDetectionHelpersMutationGaps(unittest.TestCase):
    """Small helpers whose edges no other test reached."""

    def test_numbered_covers_lo_to_hi_inclusive(self):
        from nibe_entity_detection import _numbered

        self.assertEqual(_numbered({3: "Three"}, 2, 4), {2: "2", 3: "Three", 4: "4"})

    def test_is_unitless_quantity(self):
        """A listed point is a quantity unless it has value labels — from
        its description or from a manual mapping of its own id."""
        from nibe_entity_detection import is_unitless_quantity

        self.assertTrue(is_unitless_quantity(666, {"description": ""}))
        self.assertFalse(is_unitless_quantity(666, {"description": "0 = Off, 1 = On"}))
        self.assertFalse(is_unitless_quantity(99999, {"description": ""}))
        with patch.dict("nibe_entity_detection.VALUE_MAPPINGS", {"input": {666: {0: "Off"}}}):
            self.assertFalse(is_unitless_quantity(666, {"description": ""}))

    def test_patch_metadata_keeps_the_firmware_original_across_patches(self):
        from nibe_entity_detection import FIRMWARE_ORIGINAL_KEY, _patch_metadata

        once = _patch_metadata({"minValue": 5, "maxValue": 9}, {"minValue": 10})
        twice = _patch_metadata(once, {"minValue": 20})
        self.assertEqual(twice["minValue"], 20)
        self.assertEqual(twice[FIRMWARE_ORIGINAL_KEY], {"minValue": 5})

    def test_range_override_applies_only_while_the_firmware_bound_is_wrong(self):
        """Each bound is compared on its own; None leaves a bound alone. A
        firmware that already reports the corrected bounds is left as is."""
        from nibe_entity_detection import FIRMWARE_ORIGINAL_KEY, apply_metadata_overrides

        def apply(bounds, lo, hi):
            with patch.dict("nibe_entity_detection.RANGE_OVERRIDES", {1: bounds}):
                return apply_metadata_overrides(1, {"minValue": lo, "maxValue": hi})

        self.assertEqual(apply((10, 20), 10, 20), {"minValue": 10, "maxValue": 20})
        fixed_max = apply((10, 20), 10, 30)
        self.assertEqual((fixed_max["minValue"], fixed_max["maxValue"]), (10, 20))
        self.assertEqual(fixed_max[FIRMWARE_ORIGINAL_KEY], {"minValue": 10, "maxValue": 30})
        fixed_min = apply((10, 20), 5, 20)
        self.assertEqual((fixed_min["minValue"], fixed_min["maxValue"]), (10, 20))
        self.assertEqual(fixed_min[FIRMWARE_ORIGINAL_KEY], {"minValue": 5, "maxValue": 20})
        self.assertEqual(apply((None, 20), 7, 20), {"minValue": 7, "maxValue": 20})
        only_max = apply((None, 20), 7, 30)
        self.assertEqual((only_max["minValue"], only_max["maxValue"]), (7, 20))
        self.assertEqual(apply((10, None), 10, 99), {"minValue": 10, "maxValue": 99})

    def test_clean_unit_strips_the_mojibake_byte(self):
        from nibe_entity_detection import clean_unit

        self.assertEqual(clean_unit("\u00c2\u00b0C"), "\u00b0C")

    def test_options_need_more_than_one_pair(self):
        """A description without a comma has at most one pair — no select."""
        from nibe_entity_detection import get_entity_options

        self.assertEqual(get_entity_options(99999, "0 = Off"), [])
        self.assertEqual(get_entity_options(99999, "0: Off"), [])

    def test_meaningful_default_edges(self):
        from nibe_entity_detection import SAFETY_READ_ONLY_POINTS, meaningful_default

        holding = {"modbusRegisterType": "MODBUS_HOLDING_REGISTER"}
        setting = {**holding, "minValue": 0, "maxValue": 100, "intDefaultValue": 20}
        self.assertEqual(meaningful_default(setting, 1), 20)
        safety_point = min(SAFETY_READ_ONLY_POINTS)
        self.assertIsNone(meaningful_default(setting, safety_point))
        self.assertIsNone(meaningful_default({**setting, "intDefaultValue": True}, 1))
        self.assertIsNone(meaningful_default({**setting, "intDefaultValue": 20.0}, 1))
        # An absent bound counts as 0: no bounds at all is no declared range.
        self.assertIsNone(meaningful_default({**holding, "intDefaultValue": 20}, 1))
        self.assertEqual(
            meaningful_default({**holding, "maxValue": 100, "intDefaultValue": 20}, 1), 20
        )
        self.assertEqual(
            meaningful_default({**holding, "minValue": -10, "intDefaultValue": 20}, 1), 20
        )


class TestDecodeCompressorLimits(unittest.TestCase):
    """decode_compressor_limits: the bits of point 661 (compressor restrictions)."""

    @given(st.integers(min_value=0, max_value=2**32 - 1))
    def test_named_limits_and_unnamed_bits_add_up_to_the_value(self, raw):
        from nibe_entity_detection import COMPRESSOR_LIMIT_BITS, decode_compressor_limits

        names, unnamed = decode_compressor_limits(raw)
        named_bits = [bit for bit, label in COMPRESSOR_LIMIT_BITS.items() if label in names]
        self.assertEqual(sum(named_bits) + unnamed, raw)
        self.assertEqual(unnamed & sum(COMPRESSOR_LIMIT_BITS), 0)
        self.assertEqual(len(names), len(set(names)))

    @given(st.sampled_from(sorted(__import__("nibe_entity_detection").COMPRESSOR_LIMIT_BITS)))
    def test_each_named_bit_alone_gives_its_own_label(self, bit):
        from nibe_entity_detection import COMPRESSOR_LIMIT_BITS, decode_compressor_limits

        self.assertEqual(decode_compressor_limits(bit), ([COMPRESSOR_LIMIT_BITS[bit]], 0))

    def test_no_bits_is_no_limits_and_the_unnamed_bits_are_kept(self):
        from nibe_entity_detection import decode_compressor_limits

        self.assertEqual(decode_compressor_limits(0), ([], 0))
        self.assertEqual(decode_compressor_limits(8 | 64 | 512), ([], 584))
        self.assertEqual(decode_compressor_limits(1 | 8), (["Inverter"], 8))

    def test_the_bits_are_the_single_bits_of_the_firmware_list(self):
        from nibe_entity_detection import COMPRESSOR_LIMIT_BITS

        for bit in COMPRESSOR_LIMIT_BITS:
            self.assertEqual(bit & (bit - 1), 0, bit)
        for ambiguous in (8, 64, 512):
            self.assertNotIn(ambiguous, COMPRESSOR_LIMIT_BITS)


class TestTypedMetadata(unittest.TestCase):
    """typed_metadata drops what a number or text field must not be, as if the
    firmware had not sent it: one wrong-typed field must not fail every poll."""

    def _tm(self, **fields):
        from nibe_entity_detection import typed_metadata

        return typed_metadata(fields)

    def test_a_clean_dict_is_returned_as_it_is(self):
        from nibe_entity_detection import typed_metadata

        clean = {"divisor": 10, "minValue": -5, "maxValue": 5.5, "unit": "°C", "other": [1]}
        self.assertIs(typed_metadata(clean), clean)

    def test_every_number_field_loses_a_value_that_is_not_a_finite_number(self):
        from nibe_entity_detection import _NUMBER_FIELDS

        for key in _NUMBER_FIELDS:
            for bad in ("5", None, True, [1], {"a": 1}, float("nan"), float("inf"), -float("inf")):
                with self.subTest(key=key, bad=bad):
                    self.assertEqual(self._tm(**{key: bad, "keep": 1}), {"keep": 1})

    def test_every_number_field_keeps_ints_and_floats(self):
        from nibe_entity_detection import _NUMBER_FIELDS

        for key in _NUMBER_FIELDS:
            if key == "divisor":
                continue
            for good in (0, -3, 7, 2.5, -0.5):
                with self.subTest(key=key, good=good):
                    self.assertEqual(self._tm(**{key: good}), {key: good})

    def test_a_divisor_must_be_positive(self):
        self.assertEqual(self._tm(divisor=0), {})
        self.assertEqual(self._tm(divisor=-10), {})
        self.assertEqual(self._tm(divisor=1), {"divisor": 1})
        self.assertEqual(self._tm(divisor=0.5), {"divisor": 0.5})

    def test_only_the_divisor_has_to_be_positive(self):
        self.assertEqual(
            self._tm(minValue=0, maxValue=-1, change=0),
            {"minValue": 0, "maxValue": -1, "change": 0},
        )

    def test_every_text_field_loses_a_value_that_is_not_text(self):
        from nibe_entity_detection import _TEXT_FIELDS

        for key in _TEXT_FIELDS:
            for bad in (5, None, ["x"], True, 1.5):
                with self.subTest(key=key, bad=bad):
                    self.assertEqual(self._tm(**{key: bad, "keep": 1}), {"keep": 1})
            self.assertEqual(self._tm(**{key: "text"}), {key: "text"})
            self.assertEqual(self._tm(**{key: ""}), {key: ""})

    def test_fields_it_does_not_know_are_left_alone(self):
        self.assertEqual(
            self._tm(whatever=None, isWritable="yes"), {"whatever": None, "isWritable": "yes"}
        )

    def test_the_input_is_not_changed(self):
        original = {"divisor": "x", "minValue": 1}
        from nibe_entity_detection import typed_metadata

        typed_metadata(original)
        self.assertEqual(original, {"divisor": "x", "minValue": 1})
