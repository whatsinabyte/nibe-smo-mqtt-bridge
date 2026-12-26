"""Every relative link in the project's Markdown points at a file that exists.

A renamed or moved file leaves links that nobody notices until a reader
clicks one. Only links to files in the repository are checked (no network),
and only Markdown files git tracks, so local notes are not scanned. A link
that climbs out of the repository is a GitHub route, not a file.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parent.parent
# [text](target) and ![alt](target); the target ends at whitespace or ")".
LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)")
FENCE = re.compile(r"^\s*(```|~~~)")


def _tracked_markdown() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [ROOT / p for p in out if (ROOT / p).exists()]


def _links(path: Path) -> list[str]:
    found: list[str] = []
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            line = re.sub(r"`[^`]*`", "", line)  # inline code is not a link
            found.extend(LINK.findall(line))
    return found


def test_relative_links_in_markdown_resolve() -> None:
    broken: list[str] = []
    for md in _tracked_markdown():
        for target in _links(md):
            if re.match(r"^([a-z][a-z0-9+.-]*:|#|//)", target, re.IGNORECASE):
                continue  # a URL, a mailto:, or an anchor in the same file
            file_part = unquote(target.split("#", 1)[0].split("?", 1)[0])
            if not file_part:
                continue
            base = ROOT if file_part.startswith("/") else md.parent
            resolved = (base / file_part.lstrip("/")).resolve()
            if not resolved.is_relative_to(ROOT):
                continue  # a GitHub route such as ../../security/advisories/new
            if not resolved.exists():
                broken.append(f"{md.relative_to(ROOT)}: {target}")
    assert not broken, "broken relative links:\n  " + "\n  ".join(broken)
