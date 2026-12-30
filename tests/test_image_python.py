"""dev/check_image_python.py compares the image's Python minor with CI's."""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "dev" / "check_image_python.py"


@unittest.skipUnless(_SCRIPT.is_file(), "dev/ is not in the add-on image")
class TestImagePython(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("check_image_python", _SCRIPT)
        assert spec and spec.loader
        cls.mod = importlib.util.module_from_spec(spec)
        sys.modules["check_image_python"] = cls.mod
        spec.loader.exec_module(cls.mod)

    def test_the_base_image_comes_from_the_dockerfile_with_its_architecture(self):
        text = "ARG BUILD_ARCH=amd64\nFROM ghcr.io/home-assistant/${BUILD_ARCH}-base:3.24\n"
        self.assertEqual(self.mod.base_image(text), "ghcr.io/home-assistant/amd64-base:3.24")

    def test_a_dockerfile_without_a_base_line_is_refused(self):
        with self.assertRaises(ValueError):
            self.mod.base_image("RUN true\n")

    def test_the_minor_is_the_first_two_parts(self):
        self.assertEqual(self.mod.minor("3.14.11\n"), "3.14")
        self.assertEqual(self.mod.minor("3.9.0"), "3.9")

    def test_something_that_is_not_a_version_is_refused(self):
        for bad in ("", "3", "x.y.z"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.mod.minor(bad)

    def test_the_real_dockerfile_names_a_base_image(self):
        text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertRegex(self.mod.base_image(text), r"-base:\d")
