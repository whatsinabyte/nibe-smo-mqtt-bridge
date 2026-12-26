"""Menu links: where each point is shown on the Nibe Menus dashboard.

The Entity Manager card's Menu button jumps to a point's menu. The links
come from the menus the dashboard really shows (family and accessory
filters applied) and the views it really has.
"""

import json
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import nibe_lovelace as nl
from nibe_mqtt_publisher import BrowserTopic, MqttDiscoveryPublisher


def _menus():
    return [
        {
            "id": "1",
            "title": "Indoor climate",
            "settings": [{"point_id": 10}],
            "submenus": [
                {
                    "id": "1.1",
                    "title": "Temperature",
                    "settings": [{"point_id": 11}, {"point_id": 12}],
                },
                {"id": "1.2", "title": "Fan", "settings": [{"point_id": 12}]},
            ],
        },
        {"id": "2", "title": "Hot water", "settings": [{"point_id": 20}]},
    ]


class TestBuildPointMenuLinks(unittest.TestCase):
    def test_a_point_links_to_its_menu_and_that_menus_view(self):
        links = nl._build_point_menu_links(_menus(), {"menu-1", "menu-2"})
        self.assertEqual(links[10], [{"menu": "1", "title": "Indoor climate", "path": "menu-1"}])
        self.assertEqual(links[20], [{"menu": "2", "title": "Hot water", "path": "menu-2"}])

    def test_a_submenu_without_a_view_of_its_own_links_to_the_view_that_holds_it(self):
        links = nl._build_point_menu_links(_menus(), {"menu-1", "menu-2"})
        self.assertEqual(links[11], [{"menu": "1.1", "title": "Temperature", "path": "menu-1"}])

    def test_a_submenu_with_a_view_of_its_own_links_to_it(self):
        links = nl._build_point_menu_links(_menus(), {"menu-1", "menu-1-2", "menu-2"})
        self.assertEqual(links[12][1]["path"], "menu-1-2")

    def test_a_point_in_several_menus_lists_each_menu_once_in_menu_order(self):
        links = nl._build_point_menu_links(_menus(), {"menu-1", "menu-2"})
        self.assertEqual([entry["menu"] for entry in links[12]], ["1.1", "1.2"])

    def test_a_menu_listing_a_point_twice_links_it_once(self):
        menus = [{"id": "1", "title": "A", "settings": [{"point_id": 5}, {"point_id": 5}]}]
        self.assertEqual(len(nl._build_point_menu_links(menus, {"menu-1"})[5]), 1)

    def test_a_menu_with_no_built_view_gives_no_link(self):
        links = nl._build_point_menu_links(_menus(), {"menu-1"})
        self.assertNotIn(20, links)

    def test_a_setting_without_a_point_is_skipped(self):
        menus = [{"id": "1", "title": "A", "settings": [{"title": "note"}, {"point_id": 0}]}]
        self.assertEqual(list(nl._build_point_menu_links(menus, {"menu-1"})), [0])

    def test_numeric_menu_ids_work(self):
        menus = [{"id": 3, "title": "A", "settings": [{"point_id": 5}]}]
        self.assertEqual(nl._build_point_menu_links(menus, {"menu-3"})[5][0]["menu"], "3")


class TestShownMenuStructure(unittest.TestCase):
    def test_debug_mode_shows_everything(self):
        menus = [{"id": "1", "title": "A", "family": "water_water"}]
        self.assertIs(nl._shown_menu_structure(menus, "air_water", {}, True), menus)

    def test_other_family_menus_are_left_out(self):
        menus = [{"id": "1", "title": "A", "family": "water_water"}, {"id": "2", "title": "B"}]
        shown = nl._shown_menu_structure(menus, "air_water", {}, False)
        self.assertEqual([m["id"] for m in shown], ["2"])

    def test_no_family_keeps_every_menu(self):
        menus = [{"id": "1", "title": "A", "family": "water_water"}]
        self.assertEqual(len(nl._shown_menu_structure(menus, None, {}, False)), 1)


class TestRealStructureLinks(unittest.TestCase):
    """Against menu_structure.yaml: every point has a link, and every link
    leads to a view the dashboard builds."""

    def setUp(self):
        path = os.path.join(os.path.dirname(__file__), "..", "app", "menu_structure.yaml")
        self.menus = nl._load_menu_structure_yaml(path)
        specs = nl._build_view_specs(self.menus)
        self.paths = {f"menu-{str(s['menu']['id']).replace('.', '-')}" for s in specs}
        self.links = nl._build_point_menu_links(self.menus, self.paths)

    def test_every_menu_point_has_a_link(self):
        self.assertEqual(set(self.links), nl._collect_menu_points(self.menus))

    def test_every_link_leads_to_a_built_view(self):
        for point_id, entries in self.links.items():
            for entry in entries:
                self.assertIn(entry["path"], self.paths, point_id)

    def test_a_link_names_a_menu_inside_the_view_it_leads_to(self):
        for entries in self.links.values():
            for entry in entries:
                view_id = entry["path"].removeprefix("menu-").replace("-", ".")
                self.assertTrue(entry["menu"] == view_id or entry["menu"].startswith(view_id + "."))


class TestPublishMenuLinks(unittest.TestCase):
    def _published(self, slug, links):
        mqtt = MagicMock()
        pub = MqttDiscoveryPublisher(
            mqtt_client=mqtt, device_info={}, device_id="test", device_name="Test"
        )
        pub.publish_menu_links(slug, links)
        call = mqtt.publish.call_args
        return call.args[0], json.loads(call.args[1]), call.kwargs

    def test_publishes_retained_to_the_menu_links_topic(self):
        topic, _, kwargs = self._published("nibe-menus", {})
        self.assertEqual(topic, BrowserTopic.MENU_LINKS)
        self.assertEqual(topic, "nibe/browser/menu_links")
        self.assertTrue(kwargs["retain"])

    def test_payload_keys_the_links_by_point_id_text(self):
        entry = {"menu": "3.1.12", "title": "Statistics", "path": "menu-3-1-12"}
        _, payload, _ = self._published("nibe-menus", {606: [entry]})
        self.assertEqual(payload, {"slug": "nibe-menus", "links": {"606": [entry]}})

    def test_no_links_publishes_an_empty_set(self):
        _, payload, _ = self._published("", {})
        self.assertEqual(payload, {"slug": "", "links": {}})


class TestRepublishMenuLinks(unittest.TestCase):
    def _pub(self):
        mqtt = MagicMock()
        pub = MqttDiscoveryPublisher(
            mqtt_client=mqtt, device_info={}, device_id="test", device_name="Test"
        )
        return pub, mqtt

    def test_republishes_what_was_published_last(self):
        pub, mqtt = self._pub()
        entry = {"menu": "1", "title": "A", "path": "menu-1"}
        pub.publish_menu_links("nibe-menus", {7: [entry]})
        first = mqtt.publish.call_args
        mqtt.publish.reset_mock()
        pub.republish_menu_links()
        self.assertEqual(mqtt.publish.call_args, first)

    def test_republishes_the_cleared_set_after_a_clear(self):
        pub, mqtt = self._pub()
        pub.publish_menu_links("nibe-menus", {7: [{"menu": "1", "title": "A", "path": "menu-1"}]})
        pub.publish_menu_links("", {})
        mqtt.publish.reset_mock()
        pub.republish_menu_links()
        self.assertEqual(json.loads(mqtt.publish.call_args.args[1]), {"slug": "", "links": {}})

    def test_publishes_nothing_before_anything_was_published(self):
        pub, mqtt = self._pub()
        pub.republish_menu_links()
        mqtt.publish.assert_not_called()


class TestRemoveMenuDashboardClearsLinks(unittest.TestCase):
    def test_with_a_publisher_the_links_are_cleared(self):
        publisher = MagicMock()
        with patch.object(nl, "_remove_menu_dashboard") as remove:
            nl.remove_menu_dashboard(publisher)
        remove.assert_called_once_with()
        publisher.publish_menu_links.assert_called_once_with("", {})

    def test_without_a_publisher_only_the_dashboard_is_removed(self):
        with patch.object(nl, "_remove_menu_dashboard") as remove:
            nl.remove_menu_dashboard()
        remove.assert_called_once_with()


class TestBuildPublishesMenuLinks(unittest.TestCase):
    def test_the_build_publishes_links_of_the_views_it_made(self):
        em = MagicMock()
        em.device_info = {"model": "SMO S40"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {}
        em.all_points_by_id = {}
        watcher = MagicMock()
        watcher._em = em
        menus = [
            {"id": "1", "title": "A", "settings": [{"point_id": 7}]},
            {"id": "2", "title": "B", "settings": [{"point_id": 8}]},
        ]
        config = {"views": [{"path": "overview"}, {"path": "menu-1"}]}
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=menus),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=config),
            patch.object(nl, "_setup_menu_dashboard_lovelace", return_value=False),
        ):
            nl._setup_menu_dashboard_build(lambda: (MagicMock(), MagicMock()), watcher, False)
        slug, links = em._pub.publish_menu_links.call_args.args
        self.assertEqual(slug, "nibe-menus")
        self.assertEqual(links, {7: [{"menu": "1", "title": "A", "path": "menu-1"}]})

    def test_a_failed_links_publish_does_not_stop_the_dashboard_being_saved(self):
        em = MagicMock()
        em.device_info = {"model": "SMO S40"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {}
        em.all_points_by_id = {}
        em._pub.publish_menu_links.side_effect = RuntimeError("broker gone")
        watcher = MagicMock()
        watcher._em = em
        menus = [{"id": "1", "title": "A", "settings": [{"point_id": 7}]}]
        config = {"views": [{"path": "menu-1"}]}
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=menus),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=config),
            patch.object(nl, "_setup_menu_dashboard_lovelace", return_value=False) as save,
        ):
            nl._setup_menu_dashboard_build(lambda: (MagicMock(), MagicMock()), watcher, False)
        save.assert_called_once()

    def test_a_view_without_a_path_is_ignored(self):
        em = MagicMock()
        em.device_info = {"model": "SMO S40"}
        em.mqtt_enabled_points = set()
        em.active_dynamic_points = set()
        em.bulk_data = {}
        em.all_points_by_id = {}
        watcher = MagicMock()
        watcher._em = em
        menus = [{"id": "1", "title": "A", "settings": [{"point_id": 7}]}]
        config = {"views": [{"title": "no path"}]}
        with (
            patch.object(nl, "_load_menu_structure_yaml", return_value=menus),
            patch.object(nl, "_wait_for_registry_stable"),
            patch.object(nl, "_build_menu_dashboard_config", return_value=config),
            patch.object(nl, "_setup_menu_dashboard_lovelace", return_value=False),
        ):
            nl._setup_menu_dashboard_build(lambda: (MagicMock(), MagicMock()), watcher, False)
        self.assertEqual(em._pub.publish_menu_links.call_args.args[1], {})


if __name__ == "__main__":
    unittest.main()
