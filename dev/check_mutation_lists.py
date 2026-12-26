#!/usr/bin/env python3
"""Find lines that only unlisted test files execute.

run-mutmut.sh gives each module a list of test files. A mutant is judged by
those files alone, so a line that only another file reaches looks untested
however well it is covered (2026-12-25: nibe_ha_integration's list lacked two
test files and 134 mutants of its newest code showed as untested).

Needs a coverage run with per-test contexts:

    COVERAGE_FILE=/tmp/.coverage-ctx .venv-check/bin/python -m pytest tests -q \
        -n auto --dist=loadscope --cov=app --cov-context=test
    COVERAGE_FILE=/tmp/.coverage-ctx python3 dev/check_mutation_lists.py

Exit status 1 when a module has lines that only unlisted files cover.
"""

import os
import re
import sys
from collections import defaultdict
from pathlib import Path

from coverage import CoverageData

ROOT = Path(__file__).resolve().parent.parent


def listed_files() -> dict[str, set[str]]:
    text = (ROOT / "run-mutmut.sh").read_text(encoding="utf-8")
    block = text.split("MODULES=(", 1)[1].split("\n)", 1)[0]
    return {
        name: set(files.split(",")) for name, files in re.findall(r'"([a-z_]+)\|([^"]+)"', block)
    }


def main() -> int:
    data_file = os.environ.get("COVERAGE_FILE", str(ROOT / ".coverage"))
    data = CoverageData(basename=data_file)
    data.read()
    status = 0
    for module, listed in sorted(listed_files().items()):
        path = next((f for f in data.measured_files() if f.endswith(f"/app/{module}.py")), None)
        if path is None:
            print(f"{module}: not measured")
            status = 1
            continue
        only_unlisted: dict[str, set[int]] = defaultdict(set)
        for line, contexts in data.contexts_by_lineno(path).items():
            files = {c.split("::", 1)[0] for c in contexts if c}
            if files and not files & listed:
                for f in files:
                    only_unlisted[f].add(line)
        if only_unlisted:
            status = 1
            print(f"{module}: lines only unlisted test files cover")
            for f, lines in sorted(only_unlisted.items(), key=lambda kv: -len(kv[1])):
                print(f"    {len(lines):4d}  {f}")
    if status == 0:
        print("every covered line is reached by a listed test file")
    return status


if __name__ == "__main__":
    sys.exit(main())
