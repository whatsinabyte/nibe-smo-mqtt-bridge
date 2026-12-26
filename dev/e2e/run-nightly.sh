#!/bin/bash
# ==============================================================================
# dev/e2e/run-nightly.sh — an unattended e2e run, for a Mac that sleeps.
# ==============================================================================
#
# Starts Colima if it is not running, runs the whole suite under `caffeinate`
# (the Mac cannot go to sleep while it runs and may again after), saves the
# log and stops Colima again if this script was the one that started it. A
# Colima that was already running is never stopped.
#
# This does not wake the Mac. A sleeping Mac runs no job; the wake is a
# one-time `sudo pmset repeat wakeorpoweron MTWRFSU 02:55:00` and the job a
# launchd agent: see README.md, "Nightly run on a Mac that sleeps". Nothing
# here installs either.
#
# Usage:  dev/e2e/run-nightly.sh [-- ARGS for playwright]
#   E2E_NIGHTLY_MAX_S    stop the run (all passes together) after this many seconds (default 14400)
#   E2E_NIGHTLY_KEEP     logs to keep (default 14)
#   E2E_NIGHTLY_LOG_DIR  where the logs go (default dev/e2e/nightly-logs)
#
# Exit status: the suite's (0 = passed), 2 = Colima would not start,
# 3 = preflight refused, 124 = stopped by the time limit.

set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")" || exit 2

MAX_S=${E2E_NIGHTLY_MAX_S:-14400}
KEEP=${E2E_NIGHTLY_KEEP:-14}
LOG_DIR=${E2E_NIGHTLY_LOG_DIR:-$PWD/nightly-logs}
mkdir -p "$LOG_DIR"
STAMP=$(date +%Y-%m-%d_%H%M%S)
LOG="$LOG_DIR/$STAMP.log"

# launchd starts jobs with a bare PATH.
export PATH="$PATH:/opt/local/bin:/opt/homebrew/bin:/usr/local/bin"

started_colima=0
# shellcheck disable=SC2329 # runs from the EXIT trap
cleanup() {
    if [ "$started_colima" = 1 ]; then
        echo "==> Stopping Colima (this script started it)"
        colima stop || true
    fi
}
trap cleanup EXIT

# One run of the suite against one controller's data. The caller sets the mock's
# environment (MOCK_DUMP, MOCK_PRODUCT_NAME, ...); $1 names the pass, the rest
# are the specs ("" = all). The time limit is what is left of MAX_S for the
# whole script, so two passes together cannot keep the Mac awake past it.
run_pass() {
    local name=$1 left
    shift
    left=$((MAX_S - SECONDS))
    if [ "$left" -lt 300 ]; then
        echo "==> Pass '$name' skipped: the time limit is used up"
        return 124
    fi
    echo "==> Pass: $name"

    # The time limit: a hung run must not keep the Mac awake until morning.
    caffeinate -i -s ./run.sh -- "$@" &
    run_pid=$!
    (
        sleep "$left"
        echo "==> Time limit reached, stopping the run"
        pkill -TERM -P "$run_pid" 2>/dev/null
        kill -TERM "$run_pid" 2>/dev/null
    ) &
    watchdog_pid=$!
    wait "$run_pid"
    pass_status=$?
    kill "$watchdog_pid" 2>/dev/null
    wait "$watchdog_pid" 2>/dev/null
    [ "$pass_status" -eq 143 ] && pass_status=124

    # run.sh tears its stack down on a normal end; after a kill it may not have.
    ./run.sh --down >/dev/null 2>&1 || true
    echo "==> Pass '$name' finished with status $pass_status"
    return "$pass_status"
}

run_all() {
    echo "==> e2e nightly $STAMP on $(hostname)"
    if ! colima status >/dev/null 2>&1; then
        echo "==> Starting Colima (4 CPUs, 4 GiB)"
        if ! colima start --cpu 4 --memory 4; then
            echo "Colima would not start"
            echo "FAILED (colima)" >"$LOG_DIR/latest-status"
            return 2
        fi
        started_colima=1
    fi

    run_pass "air/water, the reference dump (SMO S40)" "$@"
    status=$?

    # The ground-source pass: the S1155 data from GitHub issue #82. A full
    # nightly only; a run with named specs is a run of those specs.
    if [ "$#" -eq 0 ]; then
        MOCK_DUMP=../../reference-dumps/all_points_en_s1155_issue82.json \
            MOCK_PRODUCT_NAME=S1155 E2E_MIN_ESSENTIAL_POINTS=5 \
            run_pass "ground source, the S1155 dump" \
            tests/ground-source-s1155.spec.ts tests/cold-start.spec.ts \
            tests/all-points.spec.ts tests/ha-restart.spec.ts
        second=$?
        [ "$status" -eq 0 ] && status=$second
    fi

    if [ "$status" -eq 0 ]; then
        echo "PASSED $STAMP" >"$LOG_DIR/latest-status"
    else
        echo "FAILED ($status) $STAMP" >"$LOG_DIR/latest-status"
        osascript -e 'display notification "The nightly e2e run failed — see dev/e2e/nightly-logs" with title "Nibe bridge"' 2>/dev/null || true
    fi
    echo "==> finished with status $status"
    return "$status"
}

run_all "$@" >>"$LOG" 2>&1
status=$?

ln -sf "$LOG" "$LOG_DIR/latest.log"
# Keep the newest $KEEP logs.
# shellcheck disable=SC2012
ls -1t "$LOG_DIR"/*.log 2>/dev/null | tail -n +$((KEEP + 1)) | while read -r old; do rm -f "$old"; done
exit "$status"
