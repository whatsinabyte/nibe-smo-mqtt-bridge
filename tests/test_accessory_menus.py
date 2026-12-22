"""Accessory menus: reduced while the accessory is not added, whole otherwise."""

import copy
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import nibe_ha_integration as hi
import yaml
from nibe_accessory_menus import accessory_menus_not_installed, filter_menu_structure_by_accessories


def _menu(flags=(5184,)):
    return {
        "id": "7.2.13",
        "accessory_flags": list(flags),
        "settings": [
            {"point_id": 5184, "label": "activated"},
            {"point_id": 799, "label": "status"},
            {"label": "info row"},
        ],
        "submenus": [{"id": "7.2.13.1", "settings": [{"point_id": 1}]}],
    }


def _bulk(**values):
    return {int(k[1:]): {"raw_value": v} for k, v in values.items()}


class TestFilter(unittest.TestCase):
    def test_not_added_keeps_only_the_switch(self):
        (menu,) = filter_menu_structure_by_accessories([_menu()], _bulk(p5184=0))
        self.assertEqual([s["point_id"] for s in menu["settings"]], [5184])
        self.assertEqual(menu["submenus"], [])

    def test_added_keeps_everything(self):
        menus = [_menu()]
        self.assertEqual(filter_menu_structure_by_accessories(menus, _bulk(p5184=1)), menus)

    def test_one_added_unit_is_enough(self):
        menus = [_menu(flags=(5184, 6000))]
        self.assertEqual(
            filter_menu_structure_by_accessories(menus, _bulk(p5184=0, p6000=1)), menus
        )

    def test_unreadable_flag_keeps_everything(self):
        menus = [_menu()]
        self.assertEqual(filter_menu_structure_by_accessories(menus, {}), menus)
        self.assertEqual(filter_menu_structure_by_accessories(menus, None), menus)
        self.assertEqual(filter_menu_structure_by_accessories(menus, _bulk(p5184=None)), menus)

    def test_a_menu_without_a_switch_of_its_own_is_dropped(self):
        menu = _menu()
        menu["settings"] = [{"point_id": 799}]
        self.assertEqual(filter_menu_structure_by_accessories([menu], _bulk(p5184=0)), [])

    def test_menu_without_the_field_is_untouched(self):
        menus = [{"id": "1", "settings": [{"point_id": 5184}]}]
        self.assertEqual(filter_menu_structure_by_accessories(menus, _bulk(p5184=0)), menus)

    def test_nested_menu_is_reduced_and_input_not_mutated(self):
        menus = [{"id": "7", "submenus": [_menu()]}]
        before = copy.deepcopy(menus)
        out = filter_menu_structure_by_accessories(menus, _bulk(p5184=0))
        self.assertEqual(menus, before)
        self.assertEqual(len(out[0]["submenus"][0]["settings"]), 1)

    def test_signature_names_the_reduced_menus(self):
        menus = [{"id": "7", "submenus": [_menu()]}]
        self.assertEqual(accessory_menus_not_installed(menus, _bulk(p5184=0)), ("7.2.13",))
        self.assertEqual(accessory_menus_not_installed(menus, _bulk(p5184=1)), ())
        self.assertEqual(accessory_menus_not_installed(menus, {}), ())


class TestRealMenuStructure(unittest.TestCase):
    """The shipped menu_structure.yaml, with the flags all 0 as on the real
    S40 and S1155 dumps, then with each accessory added."""

    @classmethod
    def setUpClass(cls):
        path = Path(__file__).resolve().parent.parent / "app" / "menu_structure.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        cls.menus = data["menus"] if isinstance(data, dict) else data

    @staticmethod
    def _find(menus, menu_id):
        for m in menus:
            if m["id"] == menu_id:
                return m
            found = TestRealMenuStructure._find(m.get("submenus") or [], menu_id)
            if found:
                return found
        return None

    def _flags(self, menu_id):
        return self._find(self.menus, menu_id)["accessory_flags"]

    def test_nothing_added(self):
        bulk = {p: {"raw_value": 0} for m in ("7.2.13", "7.2.15") for p in self._flags(m)}
        out = filter_menu_structure_by_accessories(self.menus, bulk)
        self.assertEqual(self._find(out, "7.2.11"), self._find(self.menus, "7.2.11"))
        self.assertEqual([s["point_id"] for s in self._find(out, "7.2.13")["settings"]], [5184])
        self.assertEqual(
            len(self._find(out, "7.2.15")["settings"]),
            len(self._find(self.menus, "7.2.15")["settings"]),
        )

    def test_each_accessory_added_shows_its_menu_whole(self):
        for menu_id in ("7.2.13", "7.2.15"):
            flags = self._flags(menu_id)
            bulk = {p: {"raw_value": 0} for p in flags}
            bulk[flags[0]] = {"raw_value": 1}
            out = filter_menu_structure_by_accessories(self.menus, bulk)
            self.assertEqual(self._find(out, menu_id), self._find(self.menus, menu_id), menu_id)

    def test_shared_ventilation_menus_are_never_gated(self):
        """Also the ERS menu: an ERS S40 has add switches of its own that the
        REST API may not expose, so its menu is not gated on the S10/20/30 ones."""
        for menu_id in ("1.2", "1.2.1", "1.2.3", "1.2.5", "1.2.6", "7.1.4", "7.2.11"):
            self.assertNotIn("accessory_flags", self._find(self.menus, menu_id), menu_id)


class TestRegenerateOnAccessoryChange(unittest.TestCase):
    def _em(self, built, bulk, callback):
        em = MagicMock()
        em.bulk_data = bulk
        em.menu_dashboard_structure = [_menu()]
        em.menu_dashboard_accessories = built
        em._on_enabled_state_change = callback
        return em

    def test_adding_the_accessory_regenerates_once(self):
        regenerate = MagicMock()
        em = self._em(("7.2.13",), _bulk(p5184=1), regenerate)
        hi._regenerate_menus_if_accessories_changed(em)
        hi._regenerate_menus_if_accessories_changed(em)
        regenerate.assert_called_once_with()
        self.assertEqual(em.menu_dashboard_accessories, ())

    def test_no_change_does_not_regenerate(self):
        regenerate = MagicMock()
        em = self._em(("7.2.13",), _bulk(p5184=0), regenerate)
        hi._regenerate_menus_if_accessories_changed(em)
        regenerate.assert_not_called()

    def test_not_built_or_not_menus_mode(self):
        regenerate = MagicMock()
        for em in (self._em(None, _bulk(p5184=1), regenerate), self._em((), _bulk(p5184=0), None)):
            em.menu_dashboard_structure = [_menu()]
            hi._regenerate_menus_if_accessories_changed(em)
        regenerate.assert_not_called()

    def test_update_system_detection_checks_accessories(self):
        with patch.object(hi, "_regenerate_menus_if_accessories_changed") as check:
            em = MagicMock()
            em.device_info = {"model": "SMO S40"}
            em.bulk_data = {}
            with patch.object(hi, "notify_ha"), patch.object(hi, "dismiss_ha"):
                hi.update_system_detection(em, MagicMock())
        check.assert_called_once_with(em)


if __name__ == "__main__":
    unittest.main()
