"""dev/check_image_layout.py builds the add-on image's file layout from the
Dockerfile, so that the suite can be run where it runs in the add-on."""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "dev" / "check_image_layout.py"


@unittest.skipUnless(
    _SCRIPT.is_file() and (ROOT / "Dockerfile").is_file(), "dev/ is not in the add-on image"
)
class TestImageLayout(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("check_image_layout", _SCRIPT)
        assert spec and spec.loader
        cls.cil = importlib.util.module_from_spec(spec)
        sys.modules["check_image_layout"] = cls.cil
        spec.loader.exec_module(cls.cil)

    def test_copy_lines_are_made_absolute_against_the_workdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            dockerfile = Path(tmp) / "Dockerfile"
            dockerfile.write_text(
                "FROM x\nWORKDIR /app\nCOPY app/ ./\nCOPY tests/ /tests/\n"
                "COPY --chown=1:1 pytest.ini /\nRUN true\n"
            )
            self.assertEqual(
                self.cil.copy_instructions(dockerfile),
                [("app/", "/app/"), ("tests/", "/tests/"), ("pytest.ini", "/")],
            )

    def test_the_layout_has_what_the_suite_needs_and_not_the_dev_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.cil.build_layout(Path(tmp))
            root = Path(tmp)
            self.assertTrue((root / "app" / "generate_nibe_mqtt.py").is_file())
            self.assertTrue((root / "tests" / "test_image_layout.py").is_file())
            self.assertTrue((root / "pytest.ini").is_file())
            self.assertTrue((root / "config.yaml").is_file())
            self.assertTrue((root / "translations").is_dir())
            for absent in ("dev", "docs", "run-mutmut.sh", "ARCHITECTURE.md", "reference-dumps"):
                self.assertFalse((root / absent).exists(), f"{absent} is not in the image")
            self.assertFalse(list(root.rglob("node_modules")))


if __name__ == "__main__":
    unittest.main()
