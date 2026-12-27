"""The mutation runner's per-module test lists (run-mutmut.sh) name real test
files, and every module in app/ has a list or an exclusion on purpose.

Whether a list is *complete* needs coverage data, so it is checked by
dev/check_mutation_lists.py (see ARCHITECTURE.md section 6): on 2026-12-25
nibe_ha_integration's list lacked two test files and 134 mutants of its
newest code looked untested."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"

# Modules with no entry in run-mutmut.sh. A module is added here only on
# purpose; a new module in app/ that is in neither place fails the test below.
NOT_MUTATION_TESTED = {
    "nibe_accessory_menus",
    "nibe_system_detection",
}


def _modules() -> dict[str, set[str]]:
    text = (ROOT / "run-mutmut.sh").read_text(encoding="utf-8")
    block = text.split("MODULES=(", 1)[1].split("\n)", 1)[0]
    found: dict[str, set[str]] = {}
    for name, files in re.findall(r'"([a-z_]+)\|([^"]+)"', block):
        found[name] = set(files.split(","))
    return found


@unittest.skipUnless((ROOT / "run-mutmut.sh").is_file(), "run-mutmut.sh is not in the add-on image")
class TestMutationTestLists(unittest.TestCase):
    def test_every_listed_test_file_exists(self):
        for module, listed in _modules().items():
            for rel in listed:
                with self.subTest(module=module, file=rel):
                    self.assertTrue((ROOT / rel).is_file())

    def test_every_app_module_is_mutation_tested_or_excluded_on_purpose(self):
        in_app = {p.stem for p in (ROOT / "app").glob("*.py")}
        known = set(_modules()) | NOT_MUTATION_TESTED
        self.assertEqual(sorted(in_app - known), [], "add a MODULES entry or an exclusion")
        self.assertEqual(sorted(NOT_MUTATION_TESTED - in_app), [], "stale exclusion")
