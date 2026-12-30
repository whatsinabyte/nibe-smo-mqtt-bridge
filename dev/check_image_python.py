#!/usr/bin/env python3
"""Fail when the add-on image runs a different Python than the one CI tests.

The image gets its interpreter from `apk add python3` on the Home Assistant
base image named in the Dockerfile, and Alpine keeps one Python minor version
within a release. So the minor changes only when the Dockerfile's base tag
does. Without this check that change would go unnoticed: the suite, mypy and
the audit run on the interpreter CI sets up, not on the one the add-on ships.

    python dev/check_image_python.py

Needs Docker. Compares the image's Python minor with the one running this
script (CI's), exit status 1 when they differ.
"""

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_BASE = re.compile(r"^FROM\s+(\S*?-base):(\S+)\s*$", re.MULTILINE)
_ARCH = re.compile(r"^ARG\s+BUILD_ARCH=(\S+)\s*$", re.MULTILINE)


def base_image(dockerfile_text: str) -> str:
    """The base image the Dockerfile builds on, with its architecture filled in."""
    m = _BASE.search(dockerfile_text)
    if not m:
        raise ValueError("no 'FROM ...-base:<tag>' line in the Dockerfile")
    arch = _ARCH.search(dockerfile_text)
    return f"{m.group(1).replace('${BUILD_ARCH}', arch.group(1) if arch else 'amd64')}:{m.group(2)}"


def minor(version: str) -> str:
    """'3.14.11' -> '3.14'."""
    parts = version.strip().split(".")
    if len(parts) < 2 or not all(p.isdigit() for p in parts[:2]):
        raise ValueError(f"not a Python version: {version!r}")
    return ".".join(parts[:2])


def image_python_version(image: str) -> str:
    """The Python the Dockerfile's own install step gives on this base image."""
    script = "apk add --no-cache python3 >/dev/null && python3 -c 'import platform; print(platform.python_version())'"
    result = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "sh", image, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip().splitlines()[-1]


def main() -> int:
    image = base_image((ROOT / "Dockerfile").read_text(encoding="utf-8"))
    shipped = minor(image_python_version(image))
    tested = f"{sys.version_info[0]}.{sys.version_info[1]}"
    if shipped != tested:
        print(
            f"The add-on image ({image}) runs Python {shipped}, but this run is on {tested}.\n"
            "Move python-version in .github/workflows (tests.yml, audit.yml), mypy.ini and "
            "dev/setup.sh to the image's version, then re-run the suite on it.",
            file=sys.stderr,
        )
        return 1
    print(f"The add-on image ({image}) and this run are both on Python {tested}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
