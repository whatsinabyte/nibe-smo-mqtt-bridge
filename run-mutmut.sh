#!/usr/bin/env bash
# run-mutmut.sh — mutation testing runner for the Nibe MQTT Bridge.
#
# Lives at the repo root alongside pyproject.toml and pytest.ini.
# Expects the standard repo layout:
#   app/        — all production Python modules + menu_structure.yaml
#   tests/      — conftest.py + all test_*.py files
#   pytest.ini  — testpaths=tests, pythonpath=app
#
# SOURCE ROOT WORKAROUND
# Mutmut 3.x only recognises '.', 'src/', 'source/' as source roots.
# Our source lives in app/ (on sys.path via pytest.ini pythonpath=app).
# This script copies the target module to the repo root before running
# mutmut, and removes the copy when it exits, so it can't shadow app/
# during a later plain `pytest` invocation (pytest.ini sets pythonpath =
# ". app", so a stale root-level copy silently wins over app/'s real file)
# or make ruff sort imports as if the module were local. Always edit
# app/<module>.py. `--show` stages it again for `mutmut show`.
# The sandbox overrides pythonpath to '. app' so both the mutated file
# (at mutants/) and peer modules (at mutants/app/) are importable.
#
# ONE MODULE AT A TIME, NOT PHASES
# This used to bundle several unrelated source modules into one shared
# mutants/ sandbox per "phase" (1-4). That was replaced (2026-08-22) after
# a phase-4 run crashed mid-way (see MUTMUT RELIABILITY CAVEAT below) and
# corrupted survivor verdicts for every module sharing that run, not just
# the one that mattered — there was no way to trust or re-inspect one
# module's results without the others' noise. Processing one module per
# mutmut invocation means a crash or bad result only ever affects that one
# module, each module gets its own saved results file to review
# independently, and worker concurrency does not need throttling per
# module (each run's own test suite is much smaller than the full 4000+
# test project suite, so there is no per-run OOM risk to guard against —
# see MEMORY-CONSTRAINED MACHINES below for when to still cap it anyway).
#
# USAGE
#   ./run-mutmut.sh              — run every module below, sequentially
#   ./run-mutmut.sh <module>     — run just one module (e.g. nibe_lovelace)
#   ./run-mutmut.sh --list       — print the module list and exit
#   ./run-mutmut.sh --verify <module>
#                                — re-check that module's survived and
#                                  no-tests mutants with plain pytest (see
#                                  VERIFYING SURVIVORS below)
#   ./run-mutmut.sh --show <module> <mutant>
#                                — print one mutant's diff from that module's
#                                  archived run (e.g. --show nibe_attribution
#                                  x_changed_candidates__mutmut_2)
#
# Each module's mutmut run produces:
#   mutmut-results/<module>.txt        — full `mutmut results` output
#   mutmut-results/SUMMARY.txt         — one line per module (survived/total),
#                                         appended to across the whole run
#   mutants-<module>/                  — that module's own full mutmut
#                                         sandbox, archived (not shared/
#                                         overwritten) so `mutmut show` stays
#                                         available for EVERY module later,
#                                         not just whichever ran last
# so a full ("all") run leaves one results file AND one archived sandbox per
# module to pick through, plus a scannable summary index, instead of one
# shared mutants/ that only ever reflects the most recent module.
#
# `--verify <module>` adds:
#   mutmut-results/<module>.verified.txt — plain-pytest verdict per mutant
#   mutmut-results/<module>-diffs/       — one .diff per re-checked mutant
# (both removed when the module is run again, as they then no longer apply).
# Hand-written triage notes go next to them as <module>.triage.md.
#
# Pragmas: use the `# pragma: no mutate start` / `end` pair around a
# multi-line statement — a trailing pragma on its closing `)` only covers
# the statement's first line, also after mutmut PR #614 (ARCHITECTURE.md §6).
#
# INSPECTING AN ARCHIVED MODULE'S MUTANTS LATER
#   mutmut hardcodes the literal directory name "mutants" relative to cwd
#   throughout its own source — there is no config option to rename or
#   relocate it — and `mutmut show` also needs the module staged at the
#   repo root and named in pyproject.toml. `--show <module> <mutant>` does
#   all three from the archive under mutants-<module>/ (copied, so the
#   archive survives) and cleans up afterwards.
#
# RESUMING AN INTERRUPTED RUN
# A module's mutants/ sandbox is only renamed to mutants-<module>/ after
# that module's run finishes — an interrupted run leaves a half-finished
# plain mutants/ behind, which the next invocation of this script discards
# as stale before starting fresh (mutmut's own `mutmut run` resume-from-
# interruption behavior only works within a single still-in-progress
# mutants/, which this script does not attempt to preserve across restarts).
# To resume just the interrupted module, run it by name again — it starts
# over from scratch, not from where it left off.
#
# INTERPRETING SURVIVORS
#   Add a test that pins the exact value/condition, or annotate the line
#   with a comment documenting genuinely equivalent mutations (e.g. log
#   strings whose case doesn't affect a re.IGNORECASE regex match).
#
# ⚠ MUTMUT RELIABILITY CAVEAT — READ BEFORE TRUSTING ANY OUTPUT HERE ⚠
#   mutmut 3.7.0 (the version this was observed with; requirements-dev.txt
#   now asks for >=3.8.0, not re-verified since) calls pytest.main() IN-PROCESS —
#   once for its own baseline "which tests cover which mutants" stats
#   collection, then again per mutant tested, all in the same worker
#   process. Calling pytest.main() more than once in the same interpreter
#   is explicitly unsupported by pytest and has been observed on this
#   project to corrupt pytest's own tmp_path_factory cleanup, crashing that
#   worker and producing false "no tests"/"survived" verdicts — including,
#   on one occasion, a module reporting fresh survivors in functions whose
#   every survivor had just been individually closed and empirically
#   verified moments earlier. Splitting phases into one-module-per-run (this
#   script) reduces the blast radius and eliminated the "no tests" symptom
#   in testing, but did NOT eliminate false "survived" verdicts even in a
#   single-module isolated run — a genuine missed gap and confirmed false
#   positives were found sitting side by side in the same run's survivor
#   list. There is no known settings fix for this (concurrency capping does
#   not help — it is not a concurrency race). CONCLUSION: treat every
#   "survived" verdict in mutmut-results/*.txt as an unverified hypothesis,
#   not a fact. Before writing a test for one, independently apply the exact
#   diff from `mutmut show <id>` by hand to app/<module>.py and confirm with
#   a PLAIN `pytest tests/test_<x>.py -q` run (not through mutmut) that the
#   real suite does not already catch it — and after fixing a batch, spot-
#   check a couple of "killed" mutants the same way too, since a corrupted
#   run's false negatives are just as unverified as its false positives.
#   `mutmut show <id>` itself remains reliable (it only applies a patch and
#   prints the diff — no test execution involved); it is specifically the
#   coverage-collection/survived-verdict machinery that is compromised.
#
# VERIFYING SURVIVORS
#   --verify <module> takes the module's survived, no-tests and suspicious
#   (a test run that took unusually long) mutants from
#   its last run, applies each to app/<module>.py (dev/mutmut_apply.py) and
#   runs the module's test files with plain pytest, as the caveat above
#   asks. One line per mutant, with an estimate of the time left. Verdicts
#   go to mutmut-results/<module>.verified.txt; an interrupted run carries
#   on where it stopped. app/<module>.py is put back after every mutant and
#   on exit; a copy is kept as mutmut-results/<module>.py.orig while it
#   runs, and a run refuses to start while one is left over (a run killed
#   with SIGKILL) — put it back by hand first. "not-applied" means the
#   diff couldn't be placed (several hunks, or old lines not found once):
#   look at those with --show.
#
# PROGRESS
#   mutmut redraws its status line in place; dev/mutmut_progress.py turns
#   that into one line every 30 seconds with the time elapsed, so a long
#   run in the background shows it is still moving.
#
# WORKERS AND MEMORY
#   One worker per CPU core (hw.ncpu on macOS, nproc elsewhere), passed to
#   mutmut explicitly as --max-children. nibe_entity_manager.py's test suite
#   (13 test files, thousands of tests) is large enough that this caused an
#   OOM-kill on a 6-core/8GB Mac in earlier testing. Stop memory-hungry
#   things first (Colima's VM takes 4 GB), or cap the workers:
#     MUTMUT_MAX_CHILDREN=3 ./run-mutmut.sh nibe_entity_manager
#
# PYPROJECT.TOML
#   mutmut reads its configuration only from pyproject.toml, so each module
#   run writes one there. The repo's own pyproject.toml is put back when the
#   script exits (also on Ctrl-C or an error), so a run leaves no change in
#   git.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
RESULTS_DIR="$SCRIPT_DIR/mutmut-results"
ARG="${1:-}"

# MODULE LIST
# module_name|test_file1,test_file2,...
# Test-file sets are carried forward unchanged from the former phase
# configs (never narrowed to a single guessed-relevant file) so no module
# silently loses coverage from tests in another file that happen to
# exercise it — e.g. nibe_discovery_config.py's original phase 1 config
# included test_lovelace.py alongside its own test file, so that stays.
MODULES=(
    "nibe_mqtt_publisher|tests/test_mqtt_publisher.py,tests/test_system_notice.py,tests/test_lovelace.py,tests/test_discovery_config.py,tests/test_menu_links.py,tests/test_entity_manager_discovery.py,tests/test_ha_integration.py"
    "nibe_discovery_config|tests/test_mqtt_publisher.py,tests/test_lovelace.py,tests/test_discovery_config.py"
    "nibe_entity_detection|tests/test_entity_detection.py,tests/test_dynamic_map.py,tests/test_api.py"
    "nibe_dynamic_map|tests/test_entity_detection.py,tests/test_dynamic_map.py,tests/test_api.py"
    "nibe_api|tests/test_entity_detection.py,tests/test_dynamic_map.py,tests/test_api.py"
    "nibe_attribution|tests/test_attribution.py,tests/test_entity_manager_dynamic.py,tests/test_entity_manager_commands.py"
    "nibe_entity_manager|tests/test_entity_manager.py,tests/test_entity_manager_changelog.py,tests/test_entity_manager_commands.py,tests/test_entity_manager_controller_side.py,tests/test_entity_manager_discovery.py,tests/test_entity_manager_dynamic.py,tests/test_entity_manager_dynamic_parts.py,tests/test_entity_manager_lifecycle.py,tests/test_entity_manager_polling.py,tests/test_entity_manager_running_totals.py,tests/test_entity_manager_snapshots.py,tests/test_entity_manager_state.py,tests/test_ha_integration.py,tests/test_generate.py,tests/test_lovelace.py"
    "nibe_ha_integration|tests/test_ha_integration.py,tests/test_system_notice.py,tests/test_accessory_menus.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
    "nibe_lovelace|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py,tests/test_menu_links.py"
    "nibe_caching|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
    "nibe_test_runner|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
    "nibe_utils|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
    "generate_nibe_mqtt|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
    "nibe_connectivity_check|tests/test_ha_integration.py,tests/test_lovelace.py,tests/test_caching.py,tests/test_utils.py,tests/test_generate.py,tests/test_connectivity_check.py"
)

# The MODULES entry for a module name, or nothing.
module_entry() {
    local entry
    for entry in "${MODULES[@]}"; do
        if [ "${entry%%|*}" = "$1" ]; then
            echo "$entry"
            return
        fi
    done
}

if [ "$ARG" = "--list" ]; then
    for entry in "${MODULES[@]}"; do
        echo "${entry%%|*}"
    done
    exit 0
fi

# VENV DISCOVERY
for _venv_dir in ".venv-check" ".venv" "venv"; do
    if [ -x "$SCRIPT_DIR/$_venv_dir/bin/mutmut" ]; then
        PATH="$SCRIPT_DIR/$_venv_dir/bin:$PATH"
        echo "[mutmut] Using venv: $_venv_dir/"
        break
    fi
done
unset _venv_dir

if ! command -v mutmut >/dev/null 2>&1; then
    echo "[mutmut] ERROR: 'mutmut' not found on PATH and no venv with it was" >&2
    echo "  found at $SCRIPT_DIR/{.venv-check,.venv,venv}/bin/mutmut." >&2
    echo "  Activate the project venv first, or install mutmut into one of" >&2
    echo "  those locations." >&2
    exit 1
fi

mkdir -p "$RESULTS_DIR"

if [ -n "${MUTMUT_MAX_CHILDREN:-}" ]; then
    WORKERS="$MUTMUT_MAX_CHILDREN"
else
    WORKERS="$(sysctl -n hw.ncpu 2>/dev/null || nproc 2>/dev/null || echo 2)"
fi
echo "[mutmut] Workers: ${WORKERS} (override with MUTMUT_MAX_CHILDREN)"

PYPROJECT="$SCRIPT_DIR/pyproject.toml"
PYPROJECT_BACKUP=""
if [ -f "$PYPROJECT" ]; then
    PYPROJECT_BACKUP="$(mktemp)"
    cp "$PYPROJECT" "$PYPROJECT_BACKUP"
fi
STAGED=()
cleanup() {
    if [ -n "$PYPROJECT_BACKUP" ]; then
        cp "$PYPROJECT_BACKUP" "$PYPROJECT"
        rm -f "$PYPROJECT_BACKUP"
    else
        rm -f "$PYPROJECT"
    fi
    if [ "${#STAGED[@]}" -gt 0 ]; then
        for staged in "${STAGED[@]}"; do
            rm -rf "$staged"
        done
    fi
}
trap cleanup EXIT

# Stage app/<module>.py (and menu_structure.yaml for nibe_lovelace, which
# finds it __file__-relative) at the repo root, removed again on exit.
stage_module() {
    local module="$1"
    cp "$SCRIPT_DIR/app/${module}.py" "$SCRIPT_DIR/${module}.py"
    STAGED+=("$SCRIPT_DIR/${module}.py")
    if [ "$module" = "nibe_lovelace" ]; then
        cp "$SCRIPT_DIR/app/menu_structure.yaml" "$SCRIPT_DIR/menu_structure.yaml"
        STAGED+=("$SCRIPT_DIR/menu_structure.yaml")
    fi
}

if [ "$ARG" = "--show" ]; then
    show_module="${2:-}"
    show_mutant="${3:-}"
    if [ -z "$show_module" ] || [ -z "$show_mutant" ]; then
        echo "[mutmut] usage: ./run-mutmut.sh --show <module> <mutant>" >&2
        exit 1
    fi
    if [ ! -d "$SCRIPT_DIR/mutants-${show_module}" ]; then
        echo "[mutmut] ERROR: no archived run for ${show_module} (mutants-${show_module}/)." >&2
        exit 1
    fi
    stage_module "$show_module"
    printf '[tool.mutmut]\nsource_paths = ["%s.py"]\n' "$show_module" > "$PYPROJECT"
    rm -rf "$SCRIPT_DIR/mutants"
    cp -r "$SCRIPT_DIR/mutants-${show_module}" "$SCRIPT_DIR/mutants"
    STAGED+=("$SCRIPT_DIR/mutants")
    cd "$SCRIPT_DIR"
    case "$show_mutant" in
        "${show_module}."*) ;;
        *) show_mutant="${show_module}.${show_mutant}" ;;
    esac
    mutmut show "$show_mutant"
    exit 0
fi

run_one_module() {
    local module="$1"
    local test_files_csv="$2"
    IFS=',' read -ra test_files <<< "$test_files_csv"

    echo ""
    echo "=================================================================="
    echo "[mutmut] Module: ${module}.py"
    echo "=================================================================="

    stage_module "$module"
    echo "[mutmut] Staged: ${module}.py (copy of app/${module}.py, removed on exit)"

    {
        echo "[tool.mutmut]"
        echo "source_paths = [\"${module}.py\"]"
        echo "also_copy = ["
        echo "    \"tests\","
        echo "    \"pytest.ini\","
        echo "    \"app\","
        echo "    \"config.yaml\","
        echo "    \"menu_structure.yaml\","
        echo "    \"translations\","
        echo "]"
        echo "pytest_add_cli_args = ["
        echo "    \"--timeout=600\","
        echo "    \"--override-ini=pythonpath=. app\","
        echo "    \"-p\", \"no:randomly\","
        echo "]"
        echo "pytest_add_cli_args_test_selection = ["
        for tf in "${test_files[@]}"; do
            echo "    \"${tf}\","
        done
        echo "]"
        echo "mutate_only_covered_lines = false"
        echo "timeout_multiplier = 5.0"
        echo "timeout_constant = 30.0"
    } > "$PYPROJECT"

    # Any plain mutants/ left over here can only be a half-finished sandbox
    # from an interrupted earlier run (a completed run always renames it
    # away to mutants-<module>/ below before this point is reached again) —
    # safe to discard.
    echo "[mutmut] Removing any stale mutants/ sandbox (interrupted-run leftover)..."
    rm -rf "$SCRIPT_DIR/mutants"
    # A new run reuses mutant names for other changes: an earlier run's
    # verdicts and diffs no longer apply.
    rm -rf "$RESULTS_DIR/${module}-diffs" "$RESULTS_DIR/${module}.verified.txt"

    cd "$SCRIPT_DIR"
    mutmut run --max-children "$WORKERS" 2>&1 | python3 "$SCRIPT_DIR/dev/mutmut_progress.py" || true

    local results_file="$RESULTS_DIR/${module}.txt"
    mutmut results > "$results_file" 2>&1 || true
    local survived
    survived="$(grep -c ': survived' "$results_file" || true)"
    local no_tests
    no_tests="$(grep -c ': no tests' "$results_file" || true)"
    local total
    total="$(wc -l < "$results_file" | tr -d ' ')"
    echo "[mutmut] ${module}.py: ${survived} survived, ${no_tests} no-tests, ${total} lines total -> ${results_file}"
    echo "$(date '+%Y-%m-%d %H:%M:%S')  ${module}  survived=${survived}  no_tests=${no_tests}  results_lines=${total}" >> "$RESULTS_DIR/SUMMARY.txt"

    # Archive this module's own mutants/ sandbox under a per-module name
    # BEFORE the next module's run wipes plain mutants/ — otherwise `mutmut
    # show` only ever works for whichever module ran last, since mutmut
    # hardcodes the literal directory name "mutants" relative to cwd (no
    # config option to rename/relocate it — see project memory). Each
    # module keeps its own full sandbox this way, inspectable later via:
    #   rm -rf mutants && cp -r mutants-<module> mutants && mutmut show <id>
    if [ -d "$SCRIPT_DIR/mutants" ]; then
        rm -rf "$SCRIPT_DIR/mutants-${module}"
        mv "$SCRIPT_DIR/mutants" "$SCRIPT_DIR/mutants-${module}"
        echo "[mutmut] Archived sandbox: mutants-${module}/ (for later 'mutmut show' access)"
    fi
}

verify_module() {
    local module="$1"
    local entry
    entry="$(module_entry "$module")"
    if [ -z "$entry" ]; then
        echo "[verify] ERROR: unknown module '$module'." >&2
        exit 1
    fi
    IFS=',' read -ra test_files <<< "${entry#*|}"
    local results="$RESULTS_DIR/${module}.txt"
    local sandbox="$SCRIPT_DIR/mutants-${module}"
    if [ ! -f "$results" ] || [ ! -d "$sandbox" ]; then
        echo "[verify] ERROR: no archived run for ${module} — run ./run-mutmut.sh ${module} first." >&2
        exit 1
    fi
    local source="$SCRIPT_DIR/app/${module}.py"
    local orig="$RESULTS_DIR/${module}.py.orig"
    if [ -f "$orig" ]; then
        echo "[verify] ERROR: $orig is left over from a run that didn't finish." >&2
        echo "  Compare it with app/${module}.py, copy it back if needed, then remove it." >&2
        exit 1
    fi
    local diffs="$RESULTS_DIR/${module}-diffs"
    local verified="$RESULTS_DIR/${module}.verified.txt"
    mkdir -p "$diffs"
    touch "$verified"

    local names=()
    while IFS= read -r name; do
        names+=("$name")
    done < <(sed -nE 's/^ *([^ :]+): (survived|no tests|suspicious)$/\1/p' "$results")
    local total="${#names[@]}"
    echo "[verify] ${module}: ${total} survived/no-tests/suspicious mutants to re-check"

    # The diffs, from the archived sandbox. The staged copy and the sandbox
    # are removed before any test runs: a root-level copy would shadow app/.
    local missing=0 name
    for name in "${names[@]}"; do
        [ -s "$diffs/${name}.diff" ] || missing=$((missing + 1))
    done
    if [ "$missing" -gt 0 ]; then
        stage_module "$module"
        printf '[tool.mutmut]\nsource_paths = ["%s.py"]\n' "$module" > "$PYPROJECT"
        rm -rf "$SCRIPT_DIR/mutants"
        cp -r "$sandbox" "$SCRIPT_DIR/mutants"
        STAGED+=("$SCRIPT_DIR/mutants")
        local n=0
        for name in "${names[@]}"; do
            [ -s "$diffs/${name}.diff" ] && continue
            n=$((n + 1))
            (cd "$SCRIPT_DIR" && mutmut show "$name") > "$diffs/${name}.diff" 2>/dev/null || true
            if [ $((n % 25)) -eq 0 ] || [ "$n" -eq "$missing" ]; then
                echo "[verify] diffs: ${n}/${missing}"
            fi
        done
        cleanup
        STAGED=()
        PYPROJECT_BACKUP="$(mktemp)"
        cp "$PYPROJECT" "$PYPROJECT_BACKUP"
    fi

    cp "$source" "$orig"
    trap 'cp "$orig" "$source" && rm -f "$orig"; cleanup' EXIT
    local started done_before i=0 killed=0 survived=0 not_applied=0
    started="$(date +%s)"
    done_before="$(wc -l < "$verified" | tr -d ' ')"
    local checked=0
    for name in "${names[@]}"; do
        i=$((i + 1))
        local previous
        previous="$(awk -v n="$name" '$1 == n {print $2}' "$verified")"
        if [ -n "$previous" ]; then
            case "$previous" in
                killed) killed=$((killed + 1)) ;;
                survived) survived=$((survived + 1)) ;;
                *) not_applied=$((not_applied + 1)) ;;
            esac
            continue
        fi
        cp "$orig" "$source"
        local verdict t0
        t0="$(date +%s)"
        if ! python3 "$SCRIPT_DIR/dev/mutmut_apply.py" "$diffs/${name}.diff" "$source"; then
            verdict="not-applied"
            not_applied=$((not_applied + 1))
        elif (cd "$SCRIPT_DIR" && python3 -m pytest "${test_files[@]}" -q -x -n "$WORKERS" \
                --dist=loadscope -p no:randomly >/dev/null 2>&1); then
            verdict="survived"
            survived=$((survived + 1))
        else
            verdict="killed"
            killed=$((killed + 1))
        fi
        echo "$name $verdict" >> "$verified"
        checked=$((checked + 1))
        local now elapsed left
        now="$(date +%s)"
        elapsed=$((now - started))
        left=$(( elapsed * (total - i) / checked ))
        printf '[verify] [%d/%d] %s elapsed, ~%s left  %s: %s (%ds)\n' \
            "$i" "$total" "$(printf '%02d:%02d:%02d' $((elapsed / 3600)) $((elapsed % 3600 / 60)) $((elapsed % 60)))" \
            "$(printf '%02d:%02d' $((left / 3600)) $((left % 3600 / 60)))" \
            "${name#"${module}".}" "$verdict" $((now - t0))
    done
    cp "$orig" "$source" && rm -f "$orig"
    trap cleanup EXIT
    if [ "$done_before" -gt 0 ]; then
        echo "[verify] (${done_before} carried over from an earlier, interrupted run)"
    fi
    echo "[verify] ${module}: ${killed} killed, ${survived} survived, ${not_applied} not applied -> ${verified}"
    echo "$(date '+%Y-%m-%d %H:%M:%S')  ${module}  verified: killed=${killed} survived=${survived} not_applied=${not_applied}" >> "$RESULTS_DIR/SUMMARY.txt"
}

if [ "$ARG" = "--verify" ]; then
    verify_module "${2:-}"
    exit 0
fi

if [ -n "$ARG" ]; then
    found="$(module_entry "$ARG")"
    if [ -z "$found" ]; then
        echo "[mutmut] ERROR: unknown module '$ARG'. Run './run-mutmut.sh --list' to see valid names." >&2
        exit 1
    fi
    run_one_module "${found%%|*}" "${found#*|}"
else
    echo "[mutmut] No module given — running all ${#MODULES[@]} modules sequentially."
    for entry in "${MODULES[@]}"; do
        run_one_module "${entry%%|*}" "${entry#*|}"
    done
fi

echo ""
echo "[mutmut] Done. Results saved under: ${RESULTS_DIR}/"
echo "  cat ${RESULTS_DIR}/SUMMARY.txt                       — one line per module run this session"
echo "  cat ${RESULTS_DIR}/<module>.txt                      — full mutmut results for one module"
echo "  ./run-mutmut.sh --show <module> <mutant>              — diff for a specific mutant"
echo ""
echo "Remember the reliability caveat at the top of this script: verify"
echo "every 'survived' result by hand before trusting it."
