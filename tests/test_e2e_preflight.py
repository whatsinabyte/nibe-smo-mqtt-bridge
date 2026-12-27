"""dev/e2e/preflight.sh refuses a machine the e2e harness cannot run on
reliably, and E2E_FORCE=1 overrides. The machine's numbers are replaced by
the script's E2E_PREFLIGHT_* variables, so no Docker is needed."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "dev" / "e2e" / "preflight.sh"
GOOD = {
    "E2E_PREFLIGHT_NCPU": "4",
    "E2E_PREFLIGHT_MEM_BYTES": "4000000000",
    "E2E_PREFLIGHT_DOCKER_COMPOSE_V2": "1",
    "E2E_PREFLIGHT_FREE_KB": "52428800",
    "E2E_PREFLIGHT_SUPERVISOR_HOST": "0",
}


def _run(drop=(), **changes):
    env = {k: v for k, v in os.environ.items() if not k.startswith("E2E_")}
    env.update(GOOD)
    env.update(changes)
    for key in drop:
        env.pop(key, None)
    return subprocess.run(
        ["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60, check=False
    )


@unittest.skipUnless(SCRIPT.is_file(), "dev/e2e is not in the add-on image")
class TestPreflight(unittest.TestCase):
    def test_a_machine_with_enough_room_passes(self):
        result = _run()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fit to run", result.stdout)

    def test_too_few_cpus_is_refused(self):
        result = _run(E2E_PREFLIGHT_NCPU="2")
        self.assertEqual(result.returncode, 3)
        self.assertIn("2 CPU(s)", result.stderr)

    def test_too_little_memory_is_refused(self):
        result = _run(E2E_PREFLIGHT_MEM_BYTES="2147483648")
        self.assertEqual(result.returncode, 3)
        self.assertIn("2048 MiB", result.stderr)

    def test_a_four_gib_vm_that_reports_a_little_less_still_passes(self):
        self.assertEqual(_run(E2E_PREFLIGHT_MEM_BYTES="4000000000").returncode, 0)
        self.assertEqual(_run(E2E_PREFLIGHT_MEM_BYTES="3999000000").returncode, 0)

    def test_too_little_disk_is_refused(self):
        result = _run(E2E_PREFLIGHT_FREE_KB="1048576")
        self.assertEqual(result.returncode, 3)
        self.assertIn("GiB free", result.stderr)

    def test_a_home_assistant_host_is_refused(self):
        result = _run(E2E_PREFLIGHT_SUPERVISOR_HOST="1")
        self.assertEqual(result.returncode, 3)
        self.assertIn("Home Assistant host", result.stderr)

    def test_missing_compose_is_refused(self):
        result = _run(E2E_PREFLIGHT_DOCKER_COMPOSE_V2="0")
        self.assertEqual(result.returncode, 3)
        self.assertIn("docker compose", result.stderr)

    def test_every_problem_is_listed_not_just_the_first(self):
        result = _run(E2E_PREFLIGHT_NCPU="1", E2E_PREFLIGHT_SUPERVISOR_HOST="1")
        self.assertIn("1 CPU(s)", result.stderr)
        self.assertIn("Home Assistant host", result.stderr)

    def test_force_carries_on_but_still_says_what_is_wrong(self):
        result = _run(E2E_PREFLIGHT_NCPU="2", E2E_FORCE="1")
        self.assertEqual(result.returncode, 0)
        self.assertIn("2 CPU(s)", result.stderr)
        self.assertIn("E2E_FORCE=1", result.stderr)

    def test_a_docker_daemon_that_is_down_is_one_clean_refusal(self):
        """A docker that does not answer: one message, no shell errors. A stub
        goes first on the PATH, so a machine with a working docker (a CI
        runner) is held to the same."""
        with tempfile.TemporaryDirectory() as stubs:
            stub = Path(stubs) / "docker"
            stub.write_text("#!/bin/sh\nexit 1\n")
            stub.chmod(0o755)
            result = _run(
                drop=(
                    "E2E_PREFLIGHT_NCPU",
                    "E2E_PREFLIGHT_MEM_BYTES",
                    "E2E_PREFLIGHT_DOCKER_COMPOSE_V2",
                ),
                PATH=f"{stubs}:/usr/bin:/bin",
            )
        self.assertEqual(result.returncode, 3)
        self.assertIn("Docker daemon does not answer", result.stderr)
        self.assertNotIn("integer expression", result.stderr)
        self.assertIn("0 CPU(s)", result.stderr)
