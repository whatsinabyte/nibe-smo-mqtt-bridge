"""The translation files agree with each other where they have to.

A language file that fails to load, or whose add-on UI texts lack a key, does
not raise anywhere: Home Assistant shows the English text and the bridge falls
back to the English label, without a word. So nothing but a test notices.

The `value_mappings` of a language may be shorter than another's (an unmapped
label stays in English), so they are not compared for completeness; what each
one must be is a plain, non-empty text, and a key must be spelled the way at
least one other language spells it or the way the English label is, which
catches a mapping that can never match.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import pytest
import yaml

TRANSLATIONS = Path(__file__).resolve().parent.parent / "translations"
FILES = sorted(TRANSLATIONS.glob("*.yaml"))


def _load(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict), f"{path.name} is not a mapping"
    return data


def test_there_are_translation_files() -> None:
    assert len(FILES) >= 20
    assert (TRANSLATIONS / "en.yaml").exists()


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_add_on_texts_have_the_same_keys_as_english(path: Path) -> None:
    english = _load(TRANSLATIONS / "en.yaml")["configuration"]
    own = _load(path)["configuration"]
    assert set(own) == set(english), f"{path.name}: option keys differ from en.yaml"
    for option, texts in own.items():
        assert set(texts) == set(english[option]), f"{path.name}: {option} has other fields"
        for field, text in texts.items():
            assert isinstance(text, str) and text.strip(), f"{path.name}: {option}.{field} is empty"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_value_mappings_are_plain_texts(path: Path) -> None:
    mappings = _load(path).get("value_mappings") or {}
    for label, text in mappings.items():
        assert isinstance(label, str) and label.strip(), f"{path.name}: empty label key"
        assert isinstance(text, str) and text.strip(), f"{path.name}: {label!r} maps to nothing"
        assert "�" not in text, f"{path.name}: {label!r} holds a replacement character"


def test_no_value_mapping_key_stands_alone() -> None:
    """A label spelled in one language file only is most likely a typo: the
    mapping would never match the English label the bridge looks it up by."""
    keys: Counter[str] = Counter()
    owner: dict[str, str] = {}
    for path in FILES:
        for label in _load(path).get("value_mappings") or {}:
            keys[label] += 1
            owner[label] = path.name
    alone = {label: owner[label] for label, n in keys.items() if n == 1}
    assert not alone, f"labels found in one language file only: {alone}"
