"""update_system_detection: the "Detected System" sensor and the notice sent
when a type code is not in the bridge's table."""

import unittest
from unittest.mock import MagicMock, patch

import nibe_ha_integration as hi


def _em(model="Nibe S-series", bulk=None, notice=None):
    em = MagicMock()
    em.device_info = {"model": model}
    em.bulk_data = bulk if bulk is not None else {}
    em._system_notice_codes = notice
    return em


def _bulk(controller=None, heat_pump=None, size=None):
    bulk = {}
    if controller is not None:
        bulk[2527] = {"raw_value": controller}
    if heat_pump is not None:
        bulk[2471] = {"raw_value": heat_pump}
    if size is not None:
        bulk[2472] = {"raw_value": size}
    return bulk


class TestSystemSensor(unittest.TestCase):
    def test_publishes_the_named_system(self):
        pub = MagicMock()
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(_em(bulk=_bulk(40, 17, size=12)), pub)
        pub.publish_detected_system.assert_called_once_with(
            "SMO S40 · S2125-12",
            {
                "controller_type_code": 40,
                "heat_pump_type_code": 17,
                "heat_pump_size": 12,
                "menu_family": "air_water",
                "recognised": True,
            },
        )

    def test_before_the_first_poll_it_says_so(self):
        pub = MagicMock()
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha") as dismiss:
            hi.update_system_detection(_em(), pub)
        self.assertEqual(pub.publish_detected_system.call_args.args[0], "Not read yet")
        self.assertEqual(
            pub.publish_detected_system.call_args.args[1]["menu_family"], "not filtered"
        )
        notify.assert_not_called()
        dismiss.assert_not_called()


class TestSystemSensorInputs(unittest.TestCase):
    def test_the_model_name_decides_the_family_when_no_code_is_read(self):
        pub = MagicMock()
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(_em(model="SMO S40"), pub)
        self.assertEqual(pub.publish_detected_system.call_args.args[1]["menu_family"], "air_water")

    def test_the_management_device_is_republished_with_the_new_label(self):
        pub = MagicMock()
        pub.detected_system = None
        seen = []
        pub.publish_management_discovery.side_effect = lambda *a: seen.append(pub.detected_system)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(_em(bulk=_bulk(40, 17, size=12)), pub)
        self.assertEqual(seen, ["SMO S40 · S2125-12"])
        self.assertEqual(pub.detected_system, "SMO S40 · S2125-12")

    def test_the_management_device_is_left_alone_while_no_code_is_read(self):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(), device_info={}, device_id="test", device_name="Test"
        )
        em = _em()
        em._mgmt_discovery_args = ()
        with (
            patch.object(hi, "notify_ha"),
            patch.object(hi, "dismiss_ha"),
            patch.object(pub, "publish_management_discovery") as republish,
        ):
            hi.update_system_detection(em, pub)
        republish.assert_not_called()


class TestUnrecognisedNotice(unittest.TestCase):
    def test_the_notice_reads_exactly_and_links_the_codes(self):
        em = _em(bulk=_bulk(41, 99))
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
        kwargs = notify.call_args.kwargs
        codes = "controller type 41, heat pump type 99"
        self.assertEqual(notify.call_args.args, (em.mqtt,))
        self.assertEqual(kwargs["title"], f"System type not recognised ({codes})")
        link = (
            "https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/new"
            "?title=System%20type%20codes%3A%20controller%20type%2041%2C%20heat%20pump%20type%2099"
            "&body=Type%20codes%20read%20from%20the%20controller%3A%20controller%20type%2041"
            "%2C%20heat%20pump%20type%2099."
        )
        self.assertEqual(
            kwargs["message"],
            f"The bridge does not know this system's type code(s): {codes}.\n\n"
            "Until they are added, the Menus dashboard shows the menus of every system "
            "type instead of only yours; nothing else is affected.\n\n"
            f"To have the code added, [open an issue]({link}) with the numbers above "
            "and, if you know it, the model of your system.",
        )

    def test_unknown_code_sends_one_notice_with_an_issue_link(self):
        em = _em(bulk=_bulk(40, 99))
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha") as dismiss:
            hi.update_system_detection(em, MagicMock())
            hi.update_system_detection(em, MagicMock())  # next poll: same codes
        notify.assert_called_once()
        kwargs = notify.call_args.kwargs
        self.assertEqual(kwargs["notification_id"], "nibe_unrecognised_system")
        self.assertIn("heat pump type 99", kwargs["title"])
        self.assertIn("issues/new?title=", kwargs["message"])
        self.assertNotIn("serial", kwargs["message"].lower())
        dismiss.assert_not_called()

    def test_a_different_unknown_code_sends_a_new_notice(self):
        em = _em(bulk=_bulk(40, 99))
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
            em.bulk_data = _bulk(40, 98)
            hi.update_system_detection(em, MagicMock())
        self.assertEqual(notify.call_count, 2)

    def test_recognition_dismisses_the_notice(self):
        em = _em(bulk=_bulk(40, 99))
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha") as dismiss:
            hi.update_system_detection(em, MagicMock())
            em.bulk_data = _bulk(40, 17)
            hi.update_system_detection(em, MagicMock())
        dismiss.assert_called_once_with(em.mqtt, "nibe_unrecognised_system")

    def test_first_read_of_a_recognised_system_dismisses_a_stale_notice(self):
        """A notice from before a restart is unknown to this process."""
        em = _em(bulk=_bulk(40, 17))
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha") as dismiss:
            hi.update_system_detection(em, MagicMock())
            hi.update_system_detection(em, MagicMock())
        notify.assert_not_called()
        dismiss.assert_called_once()

    def test_controller_code_is_named_as_controller(self):
        em = _em(bulk=_bulk(77, 17))
        with patch.object(hi, "notify_ha") as notify, patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
        self.assertIn("controller type 77", notify.call_args.kwargs["title"])


if __name__ == "__main__":
    unittest.main()


class TestRegenerateOnFamilyChange(unittest.TestCase):
    def _em_built_for(self, built, bulk, callback):
        em = _em(bulk=bulk)
        em.menu_dashboard_family = built
        em._on_enabled_state_change = callback
        return em

    def test_a_dashboard_built_before_the_codes_is_regenerated_once(self):
        regenerate = MagicMock()
        em = self._em_built_for((None,), _bulk(40, 17), regenerate)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
            hi.update_system_detection(em, MagicMock())  # next poll: same family
        regenerate.assert_called_once_with()
        self.assertEqual(em.menu_dashboard_family, ("air_water",))

    def test_same_family_does_not_regenerate(self):
        regenerate = MagicMock()
        em = self._em_built_for(("air_water",), _bulk(40, 17), regenerate)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
        regenerate.assert_not_called()

    def test_not_built_yet_does_not_regenerate(self):
        regenerate = MagicMock()
        em = self._em_built_for(None, _bulk(40, 17), regenerate)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
        regenerate.assert_not_called()

    def test_outside_menus_mode_there_is_nothing_to_regenerate(self):
        em = self._em_built_for((None,), _bulk(40, 17), None)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, MagicMock())
        self.assertEqual(em.menu_dashboard_family, (None,))


class TestManagementModel(unittest.TestCase):
    def _pub(self):
        pub = MagicMock()
        pub.detected_system = None
        return pub

    def test_a_new_label_republishes_the_management_configs_once(self):
        pub = self._pub()
        em = _em(bulk=_bulk(40, 17, size=12))
        em._mgmt_discovery_args = ("essential", False)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, pub)
            hi.update_system_detection(em, pub)
        pub.publish_management_discovery.assert_called_once_with("essential", False)
        self.assertEqual(pub.detected_system, "SMO S40 · S2125-12")

    def test_nothing_is_republished_before_the_codes_are_read(self):
        pub = self._pub()
        em = _em()
        em._mgmt_discovery_args = ("essential", False)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, pub)
        pub.publish_management_discovery.assert_not_called()
        self.assertIsNone(pub.detected_system)

    def test_an_unknown_code_is_shown_raw(self):
        pub = self._pub()
        em = _em(bulk=_bulk(40, 99))
        em._mgmt_discovery_args = ("essential", False)
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, pub)
        self.assertEqual(pub.detected_system, "SMO S40 · unknown type 99")


class TestManagementDeviceModel(unittest.TestCase):
    def _publisher(self, model):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        return MqttDiscoveryPublisher(
            MagicMock(), {"model": model, "manufacturer": "NIBE"}, "dev", "Test Device"
        )

    def test_fallback_model_gives_way_to_the_detected_system(self):
        pub = self._publisher("Nibe S-series")
        self.assertEqual(pub._management_model(), "Nibe S-series")
        pub.detected_system = "SMO S40 · S2125-12"
        self.assertEqual(pub._management_model(), "SMO S40 · S2125-12")

    def test_the_apis_own_model_is_kept(self):
        pub = self._publisher("SMO S40")
        pub.detected_system = "SMO S40 · S2125-12"
        self.assertEqual(pub._management_model(), "SMO S40")
