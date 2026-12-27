#!/usr/bin/env python3
"""Run the test suite in the file layout of the add-on image.

The add-on's "Run Test Suite" button runs these tests inside the container,
where only what the Dockerfile copies exists: no dev/, no docs, no
run-mutmut.sh. A test that reads such a file passes in a checkout and fails
there (2026-12: the preflight, mutation-config and dump-diff tests, each found
by a real run on the add-on). This builds the layout from the Dockerfile's own
COPY lines, so it follows the image as it changes, and runs pytest in it.

    python dev/check_image_layout.py -n auto --dist=loadscope

Arguments go to pytest. Exit status is pytest's.
"""

import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_IGNORE = shutil.ignore_patterns("node_modules", "__pycache__", ".pytest_cache", ".mypy_cache")
_COPY = re.compile(r"^COPY\s+(?:--\S+\s+)*(\S+)\s+(\S+)\s*$")
_WORKDIR = re.compile(r"^WORKDIR\s+(\S+)\s*$")


def copy_instructions(dockerfile: Path) -> list[tuple[str, str]]:
    """(source, destination in the image) for each COPY, destinations made
    absolute against the WORKDIR in force at that line."""
    workdir = "/"
    found = []
    for line in dockerfile.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if m := _WORKDIR.match(line):
            workdir = m.group(1)
        elif m := _COPY.match(line):
            src, dst = m.groups()
            if not dst.startswith("/"):
                dst = posixpath.join(workdir, dst)
            # "./" under /app is "/app/": keep the trailing slash, it says "a directory".
            clean = posixpath.normpath(dst)
            found.append((src, clean if clean == "/" or not dst.endswith("/") else clean + "/"))
    return found


def build_layout(target: Path, root: Path = ROOT) -> list[str]:
    """Copy what the Dockerfile copies into target, as the image has it.
    Returns the image paths created."""
    created = []
    for src, dst in copy_instructions(root / "Dockerfile"):
        source = root / src
        dest = target / dst.lstrip("/")
        if source.is_dir():
            shutil.copytree(source, dest, ignore=_IGNORE, dirs_exist_ok=True)
        else:
            if dst.endswith("/"):
                dest = dest / source.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, dest)
        created.append(dst)
    return created


def main(argv: list[str]) -> int:
    with tempfile.TemporaryDirectory(prefix="nibe-image-layout-") as tmp:
        target = Path(tmp)
        created = build_layout(target)
        print(f"Image layout in {target}: {', '.join(sorted(set(created)))}", flush=True)
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *argv],
            cwd=target,
            check=False,
        ).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
