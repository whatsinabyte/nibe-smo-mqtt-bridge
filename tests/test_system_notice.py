"""update_system_detection: the "Detected System" sensor and the notice sent
when a type code is not in the bridge's table."""

import unittest
from unittest.mock import MagicMock, patch

import nibe_ha_integration as hi
from nibe_system_detection import detect_system, firmware_label


def _em(model="Nibe S-series", bulk=None, notice=None):
    em = MagicMock()
    em.device_info = {"model": model}
    em.bulk_data = bulk if bulk is not None else {}
    em._system_notice_codes = notice
    em.firmware_versions.return_value = {}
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

    def test_the_management_device_is_sent_once_when_no_code_is_read(self):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(), device_info={}, device_id="test", device_name="Test"
        )
        em = _em(bulk={1: {"raw_value": 0}})  # polled, but no type code among it
        em._mgmt_discovery_args = ()
        with (
            patch.object(hi, "notify_ha"),
            patch.object(hi, "dismiss_ha"),
            patch.object(pub, "publish_management_discovery") as republish,
        ):
            hi.update_system_detection(em, pub)
            # The first poll gives the Model its fallback...
            republish.assert_called_once()
            hi.update_system_detection(em, pub)
        # ...and a second one with nothing new sends nothing more.
        republish.assert_called_once()


class TestBeforeTheControllerHasAnswered(unittest.TestCase):
    def test_nothing_is_sent_and_the_model_stays_out_while_no_poll_has_returned(self):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        pub = MqttDiscoveryPublisher(
            mqtt_client=MagicMock(), device_info={}, device_id="test", device_name="Test"
        )
        em = _em()  # nothing fetched: the controller is not answering
        em._mgmt_discovery_args = ()
        with (
            patch.object(hi, "notify_ha"),
            patch.object(hi, "dismiss_ha"),
            patch.object(pub, "publish_management_discovery") as republish,
        ):
            hi.update_system_detection(em, pub)
        republish.assert_not_called()
        self.assertFalse(pub.system_checked)
        self.assertEqual(pub._management_model(), "")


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
        self.assertEqual(pub._management_model(), "")  # before the first poll
        pub.system_checked = True
        self.assertEqual(pub._management_model(), "Nibe S-series")
        pub.detected_system = "SMO S40 · S2125-12"
        self.assertEqual(pub._management_model(), "SMO S40 · S2125-12")

    def test_the_apis_own_model_is_kept(self):
        pub = self._publisher("SMO S40")
        pub.detected_system = "SMO S40 · S2125-12"
        self.assertEqual(pub._management_model(), "SMO S40")


class TestFirmwareLabel(unittest.TestCase):
    def _detection(self, controller=40, heat_pump=17):
        return detect_system(controller, heat_pump, None, 12)

    def test_names_each_unit_with_its_version(self):
        label = firmware_label(self._detection(), {2509: "4.13", 2453: "3.3.1"})
        self.assertEqual(label, "SMO S40 4.13 · S2125-12 3.3.1")

    def test_a_unit_that_is_not_read_is_left_out(self):
        self.assertEqual(firmware_label(self._detection(), {2509: "4.13"}), "SMO S40 4.13")
        self.assertEqual(firmware_label(self._detection(), {2453: "3.3.1"}), "S2125-12 3.3.1")

    def test_nothing_read_gives_none(self):
        self.assertIsNone(firmware_label(self._detection(), {}))

    def test_a_unit_the_table_does_not_name_is_called_what_it_is(self):
        label = firmware_label(self._detection(99, 99), {2509: "4.13", 2453: "3.3.1"})
        self.assertEqual(label, "Controller 4.13 · Heat pump 3.3.1")


class TestDeviceCardFollowsTheSystem(unittest.TestCase):
    def _pub(self):
        pub = MagicMock()
        pub.detected_system = None
        pub.firmware_label = None
        return pub

    def _run(self, em, pub):
        with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
            hi.update_system_detection(em, pub)

    def test_a_new_system_and_firmware_republish_both_devices_once(self):
        pub = self._pub()
        em = _em(bulk=_bulk(40, 17, size=12))
        em._mgmt_discovery_args = ("essential", False)
        em.firmware_versions.return_value = {2509: "4.13", 2453: "3.3.1"}
        self._run(em, pub)
        self._run(em, pub)
        pub.publish_management_discovery.assert_called_once_with("essential", False)
        em.republish_entity_devices.assert_called_once_with()
        self.assertEqual(pub.firmware_label, "SMO S40 4.13 · S2125-12 3.3.1")

    def test_a_firmware_update_alone_republishes_the_entities_only(self):
        pub = self._pub()
        em = _em(bulk=_bulk(40, 17, size=12))
        em._mgmt_discovery_args = ("essential", False)
        em.firmware_versions.return_value = {2509: "4.13"}
        self._run(em, pub)
        pub.publish_management_discovery.reset_mock()
        em.republish_entity_devices.reset_mock()
        em.firmware_versions.return_value = {2509: "4.14"}
        self._run(em, pub)
        pub.publish_management_discovery.assert_not_called()
        em.republish_entity_devices.assert_called_once_with()
        self.assertEqual(pub.firmware_label, "SMO S40 4.14")

    def test_nothing_is_republished_before_the_management_device_exists(self):
        pub = self._pub()
        em = _em(bulk=_bulk(40, 17, size=12))
        em._mgmt_discovery_args = None
        em.firmware_versions.return_value = {2509: "4.13"}
        self._run(em, pub)
        em.republish_entity_devices.assert_not_called()
        self.assertEqual(pub.firmware_label, "SMO S40 4.13")

    def test_no_firmware_before_the_codes_are_read(self):
        pub = self._pub()
        em = _em()
        em._mgmt_discovery_args = ("essential", False)
        em.firmware_versions.return_value = {2509: "4.13"}
        self._run(em, pub)
        em.republish_entity_devices.assert_not_called()
        self.assertIsNone(pub.firmware_label)


class TestDeviceBlocks(unittest.TestCase):
    def _publisher(self, model="Nibe S-series", bridge_version="1.7.1"):
        from nibe_mqtt_publisher import MqttDiscoveryPublisher

        return MqttDiscoveryPublisher(
            MagicMock(),
            {
                "identifiers": ["dev"],
                "model": model,
                "model_id": "nibe-n",
                "manufacturer": "NIBE",
                "serial_number": "SN-TEST",
            },
            "dev",
            "Test Device",
            bridge_version=bridge_version,
        )

    def test_the_data_entities_device_names_the_system_and_its_firmware(self):
        pub = self._publisher()
        pub.detected_system = "SMO S40 · S2125-12"
        pub.firmware_label = "SMO S40 4.13 · S2125-12 3.3.1"
        device = pub._entity_device()
        self.assertEqual(device["model"], "SMO S40 · S2125-12")
        self.assertEqual(device["sw_version"], "SMO S40 4.13 · S2125-12 3.3.1")
        self.assertEqual(device["model_id"], "nibe-n")
        self.assertEqual(device["serial_number"], "SN-TEST")
        self.assertEqual(pub.device_info["model"], "Nibe S-series", "the API's block is not edited")
        self.assertNotIn("sw_version", pub.device_info)

    def test_before_the_first_poll_the_device_has_no_model_of_its_own(self):
        # Left out, Home Assistant keeps the Model it already has.
        expected = {k: v for k, v in self._publisher().device_info.items() if k != "model"}
        self.assertEqual(self._publisher()._entity_device(), expected)

    def test_once_polled_without_codes_the_device_is_as_the_api_gave_it(self):
        pub = self._publisher()
        pub.system_checked = True
        self.assertEqual(pub._entity_device(), pub.device_info)

    def test_the_apis_own_model_is_kept_on_the_data_entities_device(self):
        pub = self._publisher(model="SMO S40")
        pub.detected_system = "SMO S40 · S2125-12"
        self.assertEqual(pub._entity_device()["model"], "SMO S40")

    def _management_device(self, pub):
        import json

        pub.publish_management_discovery("essential", False)
        for call in pub.mqtt.publish.call_args_list:
            topic, payload = call.args[0], call.args[1]
            if str(topic).endswith("nibe_active_mode/config"):
                return json.loads(payload)["device"]
        raise AssertionError("no mode config published")

    def test_the_management_device_shows_the_bridge_version_and_hangs_under_the_main_device(self):
        device = self._management_device(self._publisher())
        self.assertEqual(device["sw_version"], "1.7.1")
        self.assertEqual(device["via_device"], "dev")

    def test_a_publisher_without_a_bridge_version_leaves_the_firmware_line_out(self):
        device = self._management_device(self._publisher(bridge_version=""))
        self.assertNotIn("sw_version", device)
