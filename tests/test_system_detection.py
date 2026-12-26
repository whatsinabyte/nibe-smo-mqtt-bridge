"""nibe_system_detection: the controller and heat pump named by the type codes
(points 2527 and 2471), and the hardware family they imply."""

import unittest

import nibe_system_detection as sd
from hypothesis import example, given
from hypothesis import strategies as st
from nibe_entity_detection import get_value_mapping


class TestTables(unittest.TestCase):
    def test_every_family_code_has_a_label(self):
        """A code that decides the family must also be named, or the system
        would be "unknown" while its family is known."""
        for code in sd.HEAT_PUMP_TYPE_FAMILY:
            self.assertIn(code, get_value_mapping(sd.HEAT_PUMP_TYPE_POINT, {}))
        for code in sd.CONTROLLER_TYPE_FAMILY:
            self.assertIn(code, get_value_mapping(sd.CONTROLLER_TYPE_POINT, {}))

    def test_an_smo_s40_alone_does_not_decide_the_family(self):
        """It can run air/water or ground-source units (firmware changelog)."""
        self.assertNotIn(40, sd.CONTROLLER_TYPE_FAMILY)


class TestDetectSystem(unittest.TestCase):
    def test_the_users_system_is_recognised(self):
        det = sd.detect_system(40, 17, heat_pump_size=12)
        self.assertEqual(det.controller_label, "SMO S40")
        self.assertEqual(det.heat_pump_label, "S2125-12")
        self.assertEqual(det.heat_pump_size, 12)
        self.assertEqual(det.family, "air_water")
        self.assertTrue(det.recognised)
        self.assertEqual(det.unknown_codes, ())

    def test_heat_pump_code_beats_the_model_name(self):
        self.assertEqual(sd.detect_system(40, 17, "water_water").family, "air_water")

    def test_built_in_controller_gives_ground_source(self):
        det = sd.detect_system(55, 0)
        self.assertEqual(det.family, "water_water")
        self.assertIsNone(det.heat_pump_code)
        self.assertTrue(det.recognised)

    def test_codes_reported_by_users_are_recognised(self):
        """Reported through the unknown-code notification (issues #186,
        #189, #190, #191, #195, #224)."""
        det = sd.detect_system(40, 21, heat_pump_size=6)
        self.assertEqual(det.heat_pump_label, "F2040/F2050-6")
        self.assertEqual(det.family, "air_water")
        self.assertTrue(det.recognised)
        det = sd.detect_system(32, 28, heat_pump_size=12)
        self.assertEqual(det.heat_pump_label, "F2120-12")
        self.assertEqual(sd.describe(det), "VVM S320 · F2120-12")
        self.assertEqual(det.family, "air_water")
        self.assertTrue(det.recognised)
        for code, label in ((60, "S1156"), (61, "S1256"), (76, "S735")):
            det = sd.detect_system(code, 0)
            self.assertEqual(det.controller_label, label)
            self.assertEqual(det.family, "water_water")
            self.assertTrue(det.recognised)

    def test_controller_codes_are_not_heat_pump_models(self):
        """#195: a VVM S320 reads 32 on the controller point, which is
        an F2040 on the heat pump point; the controller shows its own name and
        the heat pump keeps its own."""
        det = sd.detect_system(32, 21, heat_pump_size=6)
        self.assertEqual(det.controller_label, "VVM S320")
        self.assertEqual(det.heat_pump_label, "F2040/F2050-6")
        self.assertEqual(sd.describe(det), "VVM S320 · F2040/F2050-6")
        self.assertEqual(det.family, "air_water")
        self.assertTrue(det.recognised)

    def test_the_size_is_added_to_the_series_when_one_is_read(self):
        """The label is the series; point 2472 gives the size."""
        self.assertEqual(sd.with_size("S2125", 12), "S2125-12")
        self.assertEqual(sd.with_size("F2040/F2050", 6), "F2040/F2050-6")
        for no_size in (None, 0, True, "12", 1.5, -1, -32768):
            self.assertEqual(sd.with_size("S2125", no_size), "S2125", no_size)

    def test_a_not_available_reading_is_not_shown_as_a_size(self):
        det = sd.detect_system(40, 21, heat_pump_size=-32768)
        self.assertIsNone(det.heat_pump_size)
        self.assertEqual(det.heat_pump_label, "F2040/F2050")

    def test_a_size_does_not_name_an_unknown_code(self):
        det = sd.detect_system(40, 99, heat_pump_size=12)
        self.assertIsNone(det.heat_pump_label)
        self.assertEqual(sd.describe(det), "SMO S40 · unknown type 99")

    def test_the_size_is_read_from_the_bulk_data(self):
        self.assertEqual(sd.heat_pump_size_from_bulk_data({2472: {"raw_value": 6}}), 6)
        self.assertIsNone(sd.heat_pump_size_from_bulk_data({}))
        self.assertIsNone(sd.heat_pump_size_from_bulk_data({2472: "x"}))
        self.assertIsNone(sd.heat_pump_size_from_bulk_data(None))
        det = sd.current_system_detection(
            "Nibe S-series", {2471: {"raw_value": 21}, 2472: {"raw_value": 6}}
        )
        self.assertEqual(det.heat_pump_label, "F2040/F2050-6")

    def test_heat_pump_codes_matched_to_a_model_show_the_series(self):
        for code, label in ((81, "S2060"), (82, "S2061")):
            det = sd.detect_system(40, code)
            self.assertEqual(det.heat_pump_label, label)
            self.assertEqual(det.family, "air_water")
            self.assertTrue(det.recognised)

    def test_guessed_heat_pump_codes_are_unknown(self):
        """16, 18 and 30 to 33 were guesses that no system ever showed; they
        report as unknown so that a real reading can name them."""
        for code in (16, 18, 30, 31, 32, 33):
            det = sd.detect_system(40, code)
            self.assertIsNone(det.heat_pump_label)
            self.assertEqual(det.unknown_codes, ((sd.HEAT_PUMP_TYPE_POINT, code),))
            self.assertFalse(det.recognised)

    def test_controllers_matched_to_a_model_show_the_series(self):
        for code, label in (
            (33, "VVM S325"),
            (79, "VVM S330"),
            (80, "SVM S332"),
            (83, "VVM S500"),
            (89, "SMO S50"),
            (95, "VVM S200"),
        ):
            det = sd.detect_system(code, 0)
            self.assertEqual(det.controller_label, label)
            self.assertTrue(det.recognised)
            # The controller alone does not say which family it serves.
            self.assertIsNone(det.family)

    def test_ground_source_controllers_with_the_heat_pump_built_in(self):
        for code, label in ((56, "S1255"), (62, "S1157"), (63, "S1257")):
            det = sd.detect_system(code, 0)
            self.assertEqual(det.controller_label, label)
            self.assertEqual(det.family, "water_water")
            self.assertTrue(det.recognised)
        for code, label in ((85, "S1457"), (94, "S1357")):
            det = sd.detect_system(code, 0)
            self.assertEqual(det.controller_label, label)
            self.assertTrue(det.recognised)

    def test_names_that_are_not_products_stay_unknown(self):
        """Placeholder and test entries are not models and get no label."""
        for code in (14, 24, 27, 29, 30, 86, 87, 88, 91, 92, 93, 96):
            self.assertEqual(
                sd.detect_system(code, 0).unknown_codes, ((sd.CONTROLLER_TYPE_POINT, code),)
            )
            self.assertEqual(
                sd.detect_system(40, code).unknown_codes, ((sd.HEAT_PUMP_TYPE_POINT, code),)
            )

    def test_a_heat_pump_code_is_not_a_controller_code(self):
        det = sd.detect_system(17, 0)
        self.assertEqual(det.unknown_codes, ((sd.CONTROLLER_TYPE_POINT, 17),))

    def test_name_family_stands_when_the_codes_say_nothing(self):
        self.assertEqual(sd.detect_system(40, None, "air_water").family, "air_water")
        self.assertIsNone(sd.detect_system(40, None, None).family)

    def test_unknown_codes_are_reported_and_not_recognised(self):
        det = sd.detect_system(40, 99)
        self.assertEqual(det.unknown_codes, ((sd.HEAT_PUMP_TYPE_POINT, 99),))
        self.assertFalse(det.recognised)
        self.assertTrue(det.codes_read)
        self.assertIsNone(det.family)

    def test_nothing_read_yet(self):
        det = sd.detect_system(None, None)
        self.assertFalse(det.codes_read)
        self.assertFalse(det.recognised)

    def test_zero_and_non_int_mean_absent(self):
        for bad in (0, None, True, "17", 17.0):
            self.assertIsNone(sd.detect_system(bad, bad).controller_code)

    def test_a_negative_reading_is_not_an_unknown_type(self):
        """-32768 is a register's "not available"; it was reported as an
        unknown type code, with a notification asking for an issue."""
        det = sd.detect_system(-32768, -1)
        self.assertFalse(det.codes_read)
        self.assertEqual(det.unknown_codes, ())
        self.assertEqual(sd.describe(det), "Not read yet")

    @given(
        st.one_of(st.none(), st.integers(-5, 200)),
        st.one_of(st.none(), st.integers(-5, 200)),
        st.sampled_from([None, "air_water", "water_water"]),
    )
    @example(40, 17, None)
    def test_family_is_always_known_or_none(self, ctrl, hp, name_family):
        det = sd.detect_system(ctrl, hp, name_family)
        self.assertIn(det.family, (None, "air_water", "water_water"))
        # A code the tables do not name is always reported, never dropped.
        for point_id, code in det.unknown_codes:
            self.assertIsNone(get_value_mapping(point_id, {}).get(code))
        self.assertEqual(det.recognised, det.codes_read and not det.unknown_codes)


class TestBulkData(unittest.TestCase):
    def test_reads_the_two_points(self):
        bulk = {2527: {"raw_value": 40}, 2471: {"raw_value": 17}, 1: {"raw_value": 5}}
        self.assertEqual(sd.codes_from_bulk_data(bulk), (40, 17))

    def test_missing_points_and_odd_input_read_as_none(self):
        self.assertEqual(sd.codes_from_bulk_data({}), (None, None))
        self.assertEqual(sd.codes_from_bulk_data(None), (None, None))
        self.assertEqual(sd.codes_from_bulk_data({2527: "x", 2471: {}}), (None, None))

    def test_current_system_detection_combines_name_and_codes(self):
        det = sd.current_system_detection("Nibe S-series", {2471: {"raw_value": 17}})
        self.assertEqual(det.family, "air_water")
        det = sd.current_system_detection("S1155-16", {})
        self.assertEqual(det.family, "water_water")


class TestDescribe(unittest.TestCase):
    def test_names_both(self):
        self.assertEqual(
            sd.describe(sd.detect_system(40, 17, heat_pump_size=12)), "SMO S40 · S2125-12"
        )

    def test_unknown_code_is_shown_as_a_number(self):
        self.assertEqual(sd.describe(sd.detect_system(40, 99)), "SMO S40 · unknown type 99")

    def test_not_read_yet(self):
        self.assertEqual(sd.describe(sd.detect_system(None, None)), "Not read yet")

    def test_built_in_controller_only(self):
        self.assertEqual(sd.describe(sd.detect_system(55, None)), "S1155")


class TestFamilyFromModelName(unittest.TestCase):
    def test_known_names(self):
        self.assertEqual(sd.family_from_model_name("SMO S40"), "air_water")
        self.assertEqual(sd.family_from_model_name("S1155-16"), "water_water")
        self.assertIsNone(sd.family_from_model_name("Nibe S-series"))
        self.assertIsNone(sd.family_from_model_name(None))


if __name__ == "__main__":
    unittest.main()
