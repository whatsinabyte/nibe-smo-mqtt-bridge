"""
test_architecture_diagrams.py
=============================
The Mermaid diagrams in ARCHITECTURE.md and docs/card-api.md name real
functions, constants and topics.
A rename in app/ would leave a diagram describing code that no longer exists,
and nothing else would notice. This checks the names only, not the logic: a
changed flow still needs its diagram reviewed by hand.

The documents are not part of the container image, so the check is skipped
there.
"""

import re
import unittest
from pathlib import Path

import nibe_entity_manager

_APP_DIR = Path(nibe_entity_manager.__file__).resolve().parent
_ROOT = Path(__file__).resolve().parent.parent
_DOCUMENTS = [_ROOT / "ARCHITECTURE.md", _ROOT / "docs" / "card-api.md"]

# A name with an underscore: pending_writes, _handle_command, _STALE_WRITE_AGE_S.
_NAME = re.compile(r"\b[A-Za-z_][A-Za-z0-9]*_[A-Za-z0-9_]*\b")
_BLOCK = re.compile(r"```mermaid\n(.*?)```", re.DOTALL)


@unittest.skipUnless(all(p.is_file() for p in _DOCUMENTS), "the documents are not in this image")
class TestDiagramNames(unittest.TestCase):
    def setUp(self):
        self.source = "\n".join(p.read_text() for p in sorted(_APP_DIR.glob("*.py")))

    def test_each_document_has_diagrams_with_names_to_check(self):
        """Vacuous otherwise: a changed fence or heading would pass silently."""
        for document in _DOCUMENTS:
            diagrams = _BLOCK.findall(document.read_text())
            self.assertGreaterEqual(len(diagrams), 2, document.name)
            for diagram in diagrams:
                self.assertGreaterEqual(len(set(_NAME.findall(diagram))), 3, document.name)

    def test_every_name_in_a_diagram_exists_in_app(self):
        for document in _DOCUMENTS:
            missing = sorted(
                {
                    name
                    for diagram in _BLOCK.findall(document.read_text())
                    for name in _NAME.findall(diagram)
                    if not re.search(rf"\b{re.escape(name)}\b", self.source)
                }
            )
            self.assertEqual(
                missing, [], f"names in {document.name} diagrams not found in app/: {missing}"
            )
