#!/bin/bash
# ==============================================================================
# dev/e2e/preflight.sh — is this machine fit to run the e2e harness?
# ==============================================================================
#
# run.sh runs this first. The harness starts Home Assistant, a broker, the
# bridge and a headless Chromium at once, and its timeouts (90 s per test,
# 30 s per expectation) were tuned on a 4-CPU / 4 GiB Docker VM. On less than
# that it does not run slowly, it fails in ways that look like application
# bugs (README: "Prerequisites"). A weak machine therefore gets a clear
# refusal here instead of a flaky run, and a host that runs the real Home
# Assistant Supervisor is refused outright: the harness would start a second
# Home Assistant beside the one the household uses.
#
#   E2E_FORCE=1 ./run.sh    report the problems as warnings and carry on
#
# Measured values come from the Docker daemon (the Colima VM on a Mac, not the
# Mac itself). The E2E_PREFLIGHT_* variables replace them, for the test of this
# script and for a machine whose numbers you know better.

set -uo pipefail

MIN_CPUS=${E2E_MIN_CPUS:-4}
MIN_MEM_BYTES=${E2E_MIN_MEM_BYTES:-3758096384} # 3.5 GiB: a "4 GiB" VM reports a little less
MIN_FREE_KB=${E2E_MIN_FREE_KB:-10485760}       # 10 GiB where the images and volumes land

problems=()

# A Docker daemon that answers is the first requirement; the numbers come from it.
if [ -z "${E2E_PREFLIGHT_NCPU:-}" ] || [ -z "${E2E_PREFLIGHT_MEM_BYTES:-}" ]; then
    if ! docker info >/dev/null 2>&1; then
        problems+=("The Docker daemon does not answer (on a Mac: colima start --cpu 4 --memory 4).")
    fi
fi

# A whole number or 0: a daemon that is down prints its own "0" and an error.
whole() {
    case "$1" in '' | *[!0-9]*) echo 0 ;; *) echo "$1" ;;
    esac
}
ncpu=$(whole "${E2E_PREFLIGHT_NCPU:-$(docker info --format '{{.NCPU}}' 2>/dev/null | head -n 1)}")
mem=$(whole "${E2E_PREFLIGHT_MEM_BYTES:-$(docker info --format '{{.MemTotal}}' 2>/dev/null | head -n 1)}")
if [ "${ncpu:-0}" -lt "$MIN_CPUS" ]; then
    problems+=("Docker has ${ncpu:-0} CPU(s); the harness needs at least ${MIN_CPUS}.")
fi
if [ "${mem:-0}" -lt "$MIN_MEM_BYTES" ]; then
    problems+=("Docker has $((${mem:-0} / 1048576)) MiB of memory; the harness needs at least $((MIN_MEM_BYTES / 1048576)) MiB.")
fi

if [ -z "${E2E_PREFLIGHT_DOCKER_COMPOSE_V2:-}" ]; then
    docker compose version >/dev/null 2>&1 && E2E_PREFLIGHT_DOCKER_COMPOSE_V2=1 || E2E_PREFLIGHT_DOCKER_COMPOSE_V2=0
fi
if [ "$E2E_PREFLIGHT_DOCKER_COMPOSE_V2" != 1 ]; then
    problems+=("'docker compose' (v2) is not available; see the README for the plugin.")
fi

if ! command -v node >/dev/null 2>&1 && [ ! -d "$(dirname "${BASH_SOURCE[0]}")/node_modules" ]; then
    problems+=("Node.js is not installed (Playwright needs it).")
fi

free_kb=${E2E_PREFLIGHT_FREE_KB:-$(df -Pk "$(dirname "${BASH_SOURCE[0]}")" | awk 'NR==2 {print $4}')}
if [ "${free_kb:-0}" -lt "$MIN_FREE_KB" ]; then
    problems+=("Only $((${free_kb:-0} / 1048576)) GiB free here; the images and volumes need about $((MIN_FREE_KB / 1048576)) GiB.")
fi

# A Home Assistant OS / Supervised host: the add-on's own supervisor token, or
# the Supervisor's data directories.
if [ -z "${E2E_PREFLIGHT_SUPERVISOR_HOST:-}" ]; then
    if [ -n "${SUPERVISOR_TOKEN:-}" ] || [ -d /mnt/data/supervisor ] || [ -f /etc/hassio.json ]; then
        E2E_PREFLIGHT_SUPERVISOR_HOST=1
    else
        E2E_PREFLIGHT_SUPERVISOR_HOST=0
    fi
fi
if [ "$E2E_PREFLIGHT_SUPERVISOR_HOST" = 1 ]; then
    problems+=("This looks like a Home Assistant host. The harness starts a second Home Assistant and a browser; run it on a development machine.")
fi

if [ "${#problems[@]}" -eq 0 ]; then
    echo "==> Preflight: ${ncpu} CPUs, $((mem / 1048576)) MiB, $((free_kb / 1048576)) GiB free: fit to run"
    exit 0
fi

for p in "${problems[@]}"; do
    echo "preflight: $p" >&2
done
if [ "${E2E_FORCE:-0}" = 1 ]; then
    echo "preflight: E2E_FORCE=1, carrying on anyway; failures may be the machine, not the code." >&2
    exit 0
fi
echo "preflight: refusing to run (E2E_FORCE=1 overrides)." >&2
exit 3
