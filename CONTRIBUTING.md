# Contributing to Nibe S-Series MQTT Bridge

Thank you for your interest in contributing. This document covers everything you need to get a working development environment, run the test suite, and submit changes.

Before contributing code, read [ARCHITECTURE.md](ARCHITECTURE.md) to understand the module boundaries, threading model, and the two functions that must not be speculatively refactored.

---

## Table of contents

- [Prerequisites](#prerequisites)
- [Repository layout](#repository-layout)
- [Development environment](#development-environment)
- [Reference dumps (optional, requires a real controller)](#reference-dumps-optional-requires-a-real-controller)
- [Running the test suite](#running-the-test-suite)
- [JavaScript test suite (Entity Manager card)](#javascript-test-suite-entity-manager-card)
- [Static analysis](#static-analysis)
- [Coding conventions](#coding-conventions)
- [Submitting changes](#submitting-changes)
- [Mutation testing](#mutation-testing)

---

## Prerequisites

- Python 3.14 (the version the add-on image runs; `dev/check_image_python.py` checks they match)
- A working Home Assistant installation with the Mosquitto broker add-on (for live testing)
- A Nibe S-series controller on your local network with the local REST API enabled (Menu 7.5.15)

For running tests only — no Nibe controller or HA installation required.

---

## Repository layout

```
app/                    ← all Python source modules + menu_structure.yaml
  menu_structure.yaml   ← Nibe Menus dashboard structure (schema: [docs/menu-structure-schema.md](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/menu-structure-schema.md))
tests/                  ← test suite (46 test files + conftest.py + js_card_harness.py)
translations/           ← bg, cs, da, de, en, es, et, fi, fr, hu, it, lt, lv, nl, no, pl, ro, ru, sk, sl, sv, uk.yaml
config.yaml             ← add-on manifest
Dockerfile
run.sh
apparmor.txt
README.md
DOCS.md
SECURITY.md
CHANGELOG.md
LICENSE.md
icon.png / logo.png
docs/                   ← SVG diagrams, screenshots, and protocol/schema reference docs
repository.json         ← HA add-on store manifest
ARCHITECTURE.md         ← developer reference
CONTRIBUTING.md         ← this file
.gitignore
```

All production Python source lives in `app/`. The test suite lives in `tests/`. `pytest.ini` sets `pythonpath = app` so tests import modules directly by name without an `app.` prefix.

---

## Development environment

**Shortcut:** steps 2-4 below (venv, dependencies, verification), plus the
JS test tooling in `app/` and `dev/e2e/`, the pre-commit hook, and a check
for Docker/Colima/`gh` CLI, are all handled by:

```bash
./dev/setup.sh          # set up / update everything
./dev/setup.sh --check  # report what's missing without installing anything
./dev/setup.sh --doctor # run lint + type-check + both test suites for real
```

Safe to re-run any time — see its own header comment for details. The
manual walkthrough below is what it automates, useful if you want to
understand or do these steps individually.

**1. Clone the repository**

```bash
git clone https://github.com/whatsinabyte/nibe-smo-mqtt-bridge.git
cd nibe-smo-mqtt-bridge
```

**2. Create a virtual environment**

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
```

**3. Install dependencies**

```bash
pip install -r app/requirements.txt -r requirements-test.txt -r requirements-dev.txt
```

`app/requirements.txt` installs runtime dependencies, `requirements-test.txt` the full test stack (including `pytest-xdist`, `pytest-randomly`, and `freezegun`), and `requirements-dev.txt` the static analysis tools. `requirements-dev.txt` alone is **not** a superset of the other two — installing it by itself leaves `pytest-xdist` and friends missing, which breaks the parallel-run and seed-replay commands later in this document. `dev/setup.sh` installs all three together; do the same manually.

**4. Verify the setup**

```bash
pytest tests/ --cov=app --cov-report=term-missing -q
```

All tests should pass. The suite runs in approximately 5 minutes on a modern machine.

---

## Reference dumps (optional, requires a real controller)

`reference-dumps/all_points_<lang>.json` holds a real controller's complete
point list, one file per language. They are **gitignored developer-local
data** — they contain a real installation's serial number and live values —
and are never committed.

Nothing in the normal workflow needs them, but two things do: the `dev/e2e/`
harness replays `all_points_en.json` as its mock controller, and any question
of the form "is this point actually classified/mapped correctly?" gets
answered by reading the real firmware metadata out of these files rather than
guessing.

**Why these four languages.** The dumps exist at all because someone went
looking for whether the REST API's `Accept-Language` header translates
anything, and for which languages — NIBE has never published a capability
list, so the only way to find out is to ask the controller and see what comes
back. It does translate, including for languages NIBE does not document. The
files captured during that investigation became the reference dumps.

The set is deliberately a sample, not the limit of what the controller
supports: many more languages work. Storing all of them would be bulk for a
very small delta, since the only thing that differs between dumps is the text
in the `title` and `description` fields — every register, type, unit and
value is identical. Four files at roughly 550 KB each is enough to show that
translation works and how complete NIBE's catalogue is per language. Pass
`--langs` if you need a language that is not kept here.

If you have a controller on your network:

```bash
NIBE_PASSWORD=... ./dev/capture-reference-dump.sh --host 192.168.1.50 --user admin
```

The password may also be supplied interactively (omit `NIBE_PASSWORD` and you
will be prompted). It is deliberately not a command-line flag, which would put
it in your shell history and in `ps`.

The script reports how many points each dump contains and, when a previous
dump exists, exactly which point IDs were **added or removed** since — which
is the quickest way to see what a firmware update changed. It validates every
response before replacing anything, so a failed request or an error page
leaves the existing dump untouched rather than silently destroying it.

### Weekly comparison with the reference dump

The e2e harness replays one fixed dump on purpose: a failing run then means the
code changed, never the data. `dev/dump-diff.py` is the other half. It asks the
controller for its points once (a single read-only GET), compares them with
`reference-dumps/all_points_en.json` and writes `reference-dumps/weekly/report_<date>.md`
with:

- points that appeared or disappeared (what a firmware update does);
- a changed title, description, unit, size, divisor, range or register type;
- a point the bridge would show as a binary sensor that reads something other
  than 0 or 1;
- a point with value labels that reads a value without a label.

Readings the reference dump already has are not repeated. On macOS a
difference also shows as a notification. The last eight fresh dumps are kept
next to the reports (gitignored, like the dumps they come from).

The password is never a flag. Store it once in the Keychain (the command asks
for it):

```bash
security add-generic-password -a "$NIBE_USERNAME" -s nibe-bridge-dump -w
NIBE_HOST=192.168.1.50 NIBE_USERNAME=admin dev/dump-diff.py
```

**Other systems.** `dev/dump-diff.py` uses only the standard library and its
two macOS-only steps (the Keychain lookup and the notification) are skipped on
other systems, so give it the password in `$NIBE_PASSWORD`. It has so far been
run on macOS only.
`dev/capture-reference-dump.sh` needs bash and curl. The e2e run
(`dev/e2e/run.sh`) needs Docker; on a Mac that means Colima.

**Supported development systems.** macOS and Linux (CI runs the tests on
Ubuntu). On Windows use WSL2: the shell scripts, the `Makefile` and the
`.venv-check/bin/python` paths in the commands above assume a POSIX shell, and
some tests use fixed `/tmp/...` paths. Native Windows has not been tried.

Schedule it however you like (cron, a systemd timer, launchd, Task Scheduler).
Under macOS launchd the venv's Python is refused local-network access ("No
route to host"), so a launchd job there should download the points with the
system `curl` and pass the file in with `dev/dump-diff.py --fresh <file>`,
which compares a file without touching the network.

Where the manuals and firmware release notes live, and how to get the current
edition of each, is recorded in
[docs/reference-documents.md](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/reference-documents.md).

**Recapture after every controller firmware update.** A dump that predates the
running firmware is worse than no dump: it looks authoritative while quietly
describing a different machine. Firmware 4.13.12 added thirteen points, and
the dumps were not refreshed for it.

---

## Running the test suite

**Standard run** (uses Hypothesis `ci` profile — 20 examples per property test):

```bash
pytest tests/ --cov=app --cov-report=term-missing
```

**Thorough run** (500 examples per property test):

```bash
HYPOTHESIS_PROFILE=thorough pytest tests/ --cov=app --cov-report=term-missing
```

**Parallel run** (requires pytest-xdist):

```bash
pytest tests/ -n auto --dist=loadscope --cov=app --cov-report=term-missing
```

`--dist=loadscope` is required, not optional: several test classes in
`test_entity_manager_snapshots.py` share one hardcoded `/tmp/...` path
across all their own test methods, and xdist's default distribution can
send two tests from the same class to different worker processes, which
then race on that shared file. `--dist=loadscope` keeps same-class tests
on one worker, avoiding the race. Confirmed flake-free across repeated
runs with the flag; without it, the default distribution reproducibly
failed different tests in that file on 3 of 4 runs.

**Replay a specific Hypothesis failure** — when a test fails, Hypothesis prints a `--randomly-seed` value. Replay with:

```bash
pytest tests/test_entity_manager.py --randomly-seed=<seed>
```

**Single test file:**

```bash
pytest tests/test_entity_detection.py -v
```

### Test file ownership

Each source module has a corresponding test file:

| Source | Test file |
|---|---|
| `nibe_api.py` | `test_api.py` |
| `nibe_caching.py` | `test_caching.py` |
| `nibe_connectivity_check.py` | `test_connectivity_check.py` |
| `nibe_discovery_config.py` | `test_discovery_config.py`, `test_mqtt_publisher.py` |
| `nibe_dynamic_map.py` | `test_dynamic_map.py` |
| `nibe_entity_detection.py` | `test_entity_detection.py` |
| `nibe_entity_manager.py` | `test_entity_manager.py`, `test_entity_manager_snapshots.py`, `test_entity_manager_changelog.py`, `test_entity_manager_dynamic.py`, `test_entity_manager_polling.py`, `test_entity_manager_commands.py`, `test_entity_manager_lifecycle.py`, `test_entity_manager_state.py`, `test_entity_manager_discovery.py`, `test_entity_manager_dynamic_parts.py`, `test_entity_manager_controller_side.py`, `test_entity_manager_running_totals.py` |
| `nibe_mqtt_publisher.py` | `test_mqtt_publisher.py` |
| `nibe_ha_integration.py` | `test_ha_integration.py` |
| `nibe_lovelace.py` | `test_lovelace.py` |
| `nibe_test_runner.py` | `test_ha_integration.py` |
| `generate_nibe_mqtt.py` | `test_generate.py` |
| `nibe_utils.py` | `test_utils.py` |
| Card JS logic | `test_card.py` |

Real-infrastructure integration suites (not tied to a single source
module — see their own sections below): `test_api_integration.py`,
`test_mqtt_broker_integration.py`, `test_ha_supervisor_integration.py`,
`test_filesystem_integration.py`, `test_end_to_end_startup.py`.

`test_entity_manager.py` was split into 9 files as it grew unwieldy (~9,800 lines). The remaining `test_entity_manager.py` holds shared test utilities and base classes used by the other 8; the rest are grouped by subsystem (snapshots, changelog, dynamic points, polling, commands, lifecycle, state, discovery). New `EntityManager` tests go in whichever of the 9 files matches their subsystem — create a new file only if a subsystem genuinely doesn't fit any existing one, not as a default.

### Critical constraints

- **`@freeze_time` is forbidden in `test_entity_manager.py`** — it causes xdist worker contamination of iterator-based `time.time` mocks. Use `patch('nibe_entity_manager.time.time', return_value=...)` instead.
- **All test paths must patch `notify_ha` and `dismiss_ha`** — live calls during test runs create persistent HA notifications. The `_trigger_and_wait` helper patches these by default.
- **Create fresh `EntityManager` instances inside `@given` tests** — `setUp` runs once per method, not once per Hypothesis example.
- **A new `/data/…` path must be added to the autouse fixtures in `tests/conftest.py`** — the "Run Test Suite" button runs this suite inside the add-on, where `/data` is the installation's real state. `tests/test_data_isolation.py` fails for any `/data/` path constant the fixtures don't redirect.
- **A test may only need what the add-on image holds** — `app/`, `tests/`, `translations/`, `config.yaml`, `run.sh` and `pytest.ini`, as the Dockerfile copies them. The "Run Test Suite" button runs the suite there, so a test that reads `dev/`, `docs/` or `run-mutmut.sh` has to skip when the file is missing (`@unittest.skipUnless(path.is_file(), "... not in this image")`, or `pytest.skip(..., allow_module_level=True)` for a module that loads one). `python dev/check_image_layout.py -n auto --dist=loadscope` builds that layout from the Dockerfile and runs the suite in it; CI runs it too.
- **`database=None` is required in all Hypothesis profiles** — prevents `FlakyStrategyDefinition` errors from non-deterministic Unicode surrogate hashing on Python 3.12+.

### Test what a reader finds, not which calls made it

A test that patches `builtins.open` and asserts the path or mode it was called with pins how the code is written. It breaks on a harmless refactor and can pass while the file a user gets is wrong; changing where the HA test report is written broke five such tests. For code that writes or reads files, point the module's path constant at a temporary directory (`nibe_test_runner._REPORT_PATH` is the model) and assert the files that are there afterwards, as `TestReportPostProcessing` in `tests/test_ha_integration.py` does. Mock the process or network boundary, not the filesystem.

Two more suites sit beside the unit tests and need `reference-dumps/` (they skip in CI): `tests/test_dump_invariants.py` checks every point of the real dumps against the rules Home Assistant enforces, and `tests/test_scale_soak.py` enables all points and polls 120 times, asserting flat memory and poll time.

### MQTT broker integration tests

`tests/test_mqtt_broker_integration.py` runs the discovery/cleanup logic
against a real MQTT broker instead of a mocked client. It exists because a
mock's message delivery order is whatever the test script says it is — a
real broker's is not, and that gap is exactly what let
[GitHub issue #23](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/issues/23)
through undetected by the rest of the (mocked) suite. See the module's own
docstring for the full reasoning.

Skipped by default — every other test file still runs with a plain `pytest`
invocation. To run it:

```bash
./dev/mosquitto.sh start   # disposable, isolated eclipse-mosquitto container
NIBE_MQTT_TEST_HOST=127.0.0.1 NIBE_MQTT_TEST_PORT=1894 \
  pytest tests/test_mqtt_broker_integration.py
./dev/mosquitto.sh stop
```

Never point `NIBE_MQTT_TEST_HOST` at a broker serving a real Home Assistant
instance — this suite publishes real (retained) discovery configs on it.

`TestBrokerRestartAgainstARealBroker` (opt-in via
`NIBE_MQTT_TEST_ALLOW_BROKER_RESTART=1`) actually restarts the shared dev
broker container. If running this file together with other suites under
`-n auto`, use `--dist=loadfile` (not `--dist=loadscope`) — loadscope only
keeps one *class's* tests on the same worker, but the broker is shared at
the *file* level, so a different class's tests can still land on another
worker and race the restart. Confirmed empirically: this combination
flaked under `--dist=loadscope` (2-3 of 4 full-suite runs) and was
completely stable across repeated runs once switched to `--dist=loadfile`.

### Nibe REST API integration tests

`tests/test_api_integration.py` runs `NibeApiClient` against a real
`http.server` instance on an ephemeral localhost port — proving the retry
logic, error handling, and body reading behave correctly over a real
socket, not just that the right mocked `urlopen` calls happen. Unlike the
MQTT broker suite above, this needs no external service or setup: it's
part of the normal, always-run suite. Response codes and payload shapes
are checked against the vendor's own Local REST API documentation, not
just against what `nibe_api.py`'s own code assumes — this is what caught
`reset_notifications()`/`write_device_mode()` using their own separate
`urlopen` calls (204/405/500 and 400/401/403 respectively) with no
coverage at all until this suite added it.

`TestRealMisbehaviourAgainstARealServer` goes further than vanilla/
documented-happy-path behaviour: it proves `self._lock` actually
serializes concurrent requests on a real socket (the real controller has
been observed, per community reports, to stop responding under
overlapping request load — this is the whole reason that lock exists),
that a malformed/truncated JSON body is handled gracefully rather than
crashing, and that a real connection refusal (device rebooting, API not
yet up) is retried and reported like any other transient failure. It also
proves `ssl_context` is genuinely wired into `urlopen()`'s TLS handshake
against a real self-signed certificate (both rejecting an untrusted one
and accepting one signed by a trusted CA), that a server which actually
inspects the `Authorization` header value — not a scripted 401 — is
handled correctly, and that a large, genuinely `Transfer-Encoding:
chunked` `/points` response decodes correctly end to end. None of these
are exercisable through a mocked `urlopen`.

### HA Supervisor integration tests

`tests/test_ha_supervisor_integration.py` runs `notify_ha`/`dismiss_ha`
and `HAEntityRegistryWatcher` against a real `http.server` (for the REST
calls) plus a hand-built WebSocket server implementing the RFC 6455
handshake and frame (un)masking by hand — no WebSocket *server* library
was available in the venv, only the client-side `websocket-client` this
project already depends on. Message shapes are checked against the
official [HA WebSocket API docs](https://developers.home-assistant.io/docs/api/websocket/),
not just against what `nibe_ha_integration.py`'s own code assumes.

No external service or opt-in env var needed — part of the normal,
always-run suite. Covers real misbehaviour on both sides: auth rejection,
a connection dropped mid-handshake, a malformed greeting, a missing
app-level pong triggering reconnect, a real RFC 6455 protocol-level ping
frame (opcode 0x9) from the server getting a real pong back without
disrupting the event stream, `notify_ha` genuinely timing out (not
hanging forever) against a server that accepts the connection and then
goes silent, and a debounced `refresh_registry()` call racing a real
reconnect on two concurrent connections to the same stub server.

### Filesystem integration tests

`tests/test_filesystem_integration.py` proves the recovery logic around
`wanted_points.json`, `dynamic_point_map.json`, and `menu_structure.yaml`
against real filesystem failures — a truncated file (crash mid-write), a
permission-denied directory, and (via `RLIMIT_FSIZE` + ignoring
`SIGXFSZ`) a real `OSError` from the OS reproducing what a genuinely full
disk does — not a mocked `open()` that only ever fails in the shape a
test tells it to. No external service or opt-in env var needed.

### End-to-end startup test

`tests/test_end_to_end_startup.py` drives `_build_infrastructure()` +
`_run_startup_sequence()` + `_shutdown()` directly against real stub
servers for all three external interfaces at once (Nibe API, MQTT broker,
HA Supervisor REST + WebSocket) plus a real filesystem, then confirms a
real point from the real Nibe stub was discovered, classified, and its
discovery config is readable as a real retained message by an independent
subscriber on the real broker. Every other integration suite above proves
one interface's failure handling in isolation; this is the only one that
proves the three actually interact correctly during a real startup.
Deliberately does not test the Lovelace card's own JavaScript — that has
its own, separate test suite under `app/tests-js/` (see
[JavaScript test suite (Entity Manager card)](#javascript-test-suite-entity-manager-card)
below); this suite only proves the bridge's side of the
`docs/card-api.md` MQTT contract the card depends on.

Skipped unless `NIBE_MQTT_TEST_HOST` is set, same as the MQTT broker
suite. **Must not** be run concurrently with `test_mqtt_broker_integration.py`
(or another instance of itself) against the same broker — it calls the
real, unscoped `scan_mqtt_discovery()`, which subscribes to the wildcard
`homeassistant/+/+/config` across the *entire* broker, so it can pick up
another suite's own in-flight retained topics and flake. See the module's
own docstring for the full reasoning.

---

## JavaScript test suite (Entity Manager card)

`app/nibe-entity-manager-card.js` — the Lovelace custom card — has its own
test tooling, entirely separate from the Python `pytest` suite above: a
`package.json` scoped to `app/`, so it never touches the repo-root
`requirements*.txt`/`pytest.ini` and can't accidentally get pulled into a
Python dependency install.

**Prerequisites:** Node.js 18+ (for the built-in `node:stream/web`
`DecompressionStream`/`CompressionStream` used by the gzip test coverage)
and `npm`.

**1. Install dependencies** (once, from `app/`):

```bash
cd app
npm install
```

**2. Run the primary suite** — Vitest + jsdom, instantiating the real
`<nibe-entity-manager-card>` custom element against a fake `hass` object
that records MQTT subscribe/publish calls (`app/tests-js/support/fake-hass.js`)
and drives it through fixtures built from `docs/card-api.md`
(`app/tests-js/support/fixtures.js`):

```bash
npm test
```

Watch mode while iterating: `npm run test:watch`. Coverage report:
`npm run test:coverage` — scoped to `nibe-entity-manager-card.js` itself
(test support files excluded) and enforced via thresholds in
`app/vitest.config.js` (98% lines, 96% statements/functions, 83% branches);
the command exits non-zero if coverage drops below them.

**3. Run the Playwright smoke suite** — a handful of tests for what jsdom
can't verify: real CSS media-query-driven responsive layout (the 600px
desktop/mobile breakpoint), real pointer/click behaviour, and modal
visibility as actually laid out by a browser. Loads the card through the
static fixture page `app/tests-js/e2e/fixture.html` (a stub `hass` injected
via `<script type="module">`, no real Home Assistant needed):

```bash
npm run test:e2e:install   # once, downloads the Chromium browser
npm run test:e2e
```

**What's covered where:** every inbound MQTT topic's happy path plus
malformed/missing/empty/null payload handling, gzip decompression
round-tripping, the Fuse.js CDN-load fallback to substring search, every
outbound publish (enable/disable, snapshot save/restore/delete, mark-read)
asserted against the exact topic and payload shape in `docs/card-api.md`,
and all filter/sort/pagination/selection logic live in Vitest. Responsive
layout switching and real click/modal behaviour live in the Playwright
smoke suite. Neither suite modifies `nibe-entity-manager-card.js` itself —
see the suite's own test files for any testability findings.

**Linting:** ESLint (flat config, `app/eslint.config.js`), the JS-side
equivalent of ruff — run it before submitting a PR:

```bash
npm run lint
```

Three scopes, each with the global set that actually applies to it: the
card file itself (browser globals only — no Node.js globals may appear
there, since it runs inside Home Assistant's frontend), the Vitest suite
(Node + browser, since Vitest drives jsdom), and the Playwright suite
(Node, plus browser globals in the top-level spec file since
`page.evaluate()` callbacks are serialised into the browser page inline).

**CI:** lint and both test suites run on every push/PR to `main` in the
`js-tests` job of `.github/workflows/tests.yml`, independent of the Python
`pytest` job.

**Real end-to-end harness:** `dev/e2e/` is a separate, heavier-weight,
manual-only harness — a real Home Assistant instance, a real Mosquitto
broker, and the actual bridge container (built from this repo's own
`Dockerfile`) via Docker Compose, with one Playwright test driving a real
browser through the real card. It proves the one thing the suites above
structurally can't: that the real HA frontend's `hass.connection`/
`hass.callService` actually agrees with `app/tests-js/support/fake-hass.js`'s
approximation of it. Not wired into CI — see `dev/e2e/README.md` for how
to run it.

---

## Static analysis

All five tools must pass clean before submitting a PR.

**Ruff** (linting and formatting):

```bash
ruff check app/ tests/
ruff format --check app/ tests/
```

**Mypy** (type checking):

```bash
mypy app/
```

**Vulture** (dead code):

```bash
vulture --exclude node_modules app/ vulture_whitelist.py
```

`vulture_whitelist.py` documents the small number of known false positives —
symbols only ever exercised from `tests/`, which a plain `vulture app/` scan
can't see. Regenerate it with `vulture app/ --make-whitelist` after
confirming a new finding is a genuine false positive, not real dead code.

**Bandit** (security):

```bash
bandit -r app/
```

Fix all findings before submitting. If a finding is a false positive, add a `# noqa` or `# nosec` comment with a brief explanation of why.

**ShellCheck** (shell scripts):

```bash
shellcheck run.sh run-mutmut.sh dev/setup.sh dev/mosquitto.sh dev/e2e/run.sh dev/e2e/preflight.sh
```

Not installed via pip/npm — MacPorts: `sudo port install shellcheck` (or your platform's equivalent). This repo's shell scripts target bash 3.2 (macOS's shipped version, not a newer one from a package manager), and this catches the class of bug that assumption creates — e.g. a negative array index (`${arr[-1]}`, needs bash 4.3+) that would otherwise fail silently and fast on a contributor's Mac with no error message pointing at why.

---

## Coding conventions

**Module boundaries** — each module has a documented public surface and a documented "what this module does NOT do" section. Respect these boundaries. If a change requires crossing a boundary, reconsider the design first.

**Compatibility** — remove dead code. Internal names can change freely; a change to an entity id, attribute or MQTT topic that users may rely on goes in the CHANGELOG with what they need to update.

**Pure functions in `nibe_entity_detection.py`** — this module must remain stateless, I/O-free, and import-free from the rest of the bridge. Any new classification logic goes here as pure functions.

**MQTT topic strings** — all topic strings are defined in `MgmtTopic` and `BrowserTopic` enums in `nibe_mqtt_publisher.py`. Never construct a topic string outside this module.

**Dynamic detection: decisions in `nibe_attribution.py`, parts tested on their own** — `_fetch_bulk_data` and `_publish_dynamic_changes` are built from small parts (`ARCHITECTURE.md` §4.4). A new decision about what a poll shows goes into `nibe_attribution.py` as a pure function. A new step goes into a part of its own, with a direct test in `tests/test_entity_manager_dynamic_parts.py`. The tests that drive the two functions as a whole stay unchanged as proof of unchanged behaviour.

**Hypothesis `@example` pins** — property-based tests should include `@example` decorators grounding the test in real firmware observations where applicable. This documents why the test exists and ensures the specific case is always exercised regardless of the random seed.

**`optimistic: false`** — all writable MQTT discovery configs (switch, select, number) must include `"optimistic": False`. Missing this causes the HA UI to flip back to the old value during the write confirmation window.

**A new device class or unit needs a new entity** — Home Assistant keeps settings such as the display unit per `unique_id`, and can refuse the new state while they're there (a number of seconds that became a timestamp stayed stuck at its old value). When an existing entity changes what it measures, give it a new `unique_id` and new topics, and remove the old one with an empty retained payload on its old topics (`_LEGACY_PRESET_TOPICS` for the management entities). Test it as an upgrade from the last release, with a display unit set on the old entity; a fresh install won't show the problem.

**Log levels mean something** — WARNING and ERROR are for conditions someone should look at or act on. Expected or documented behaviour logs at DEBUG, or INFO for a useful milestone. That covers an override from the tables in `nibe_entity_detection.py` being applied, a firmware convention such as `min == max` meaning "no bounds", or a conditional point that's absent on this installation. Before adding a warning, ask whether the user would act on it.

---

## Submitting changes

1. Fork the repository and create a branch from `main`
2. Make your changes
3. Run the full test suite and confirm all tests pass
4. Run all four static analysis tools and confirm clean output
5. Add or update tests for any changed behaviour — aim to maintain existing coverage
6. Update `CHANGELOG.md` under `[Unreleased]` with a brief description of the change
7. Open a pull request against `main` with a clear description of what changed and why

For significant changes — new features, architectural changes, new entity type support — open a GitHub Discussion first to align on approach before writing code.

For changes to `nibe-entity-manager-card.js`, consult [`docs/card-api.md`](https://github.com/whatsinabyte/nibe-smo-mqtt-bridge/blob/main/docs/card-api.md) for the full MQTT protocol the card depends on.

---

## Mutation testing

Mutation testing is used periodically to identify gaps in the test suite, not as a continuous process. The infrastructure is in place if you want to run it.

**One module at a time, not phases.** Earlier versions of this workflow bundled several unrelated source modules into one shared `mutants/` sandbox per numbered "phase" (1-4). That was replaced (2026-08-22) after a bad run crashed mid-way and corrupted survivor verdicts for every module sharing that run, not just the one that mattered. Each module now gets its own invocation and its own saved results file, reviewed independently. All modules below have been run at least once and their survivors worked down to the structural ceiling (log format strings, genuine semantic equivalents); nothing is currently parked.

```bash
./run-mutmut.sh --list          # print the module list and exit
./run-mutmut.sh <module>        # run just one module, e.g. nibe_entity_manager
./run-mutmut.sh                 # run every module below, sequentially
./run-mutmut.sh --verify <module>  # recheck that module's survivors with plain pytest
```

**Check the test lists first.** A mutant is judged by its module's test files in `run-mutmut.sh` alone, so a line that only another file covers looks untested. After adding a test file, run the suite once with per-test coverage contexts and then the check (it exits 1 and names the files to add when a list is incomplete):

```bash
COVERAGE_FILE=/tmp/.coverage-ctx .venv-check/bin/python -m pytest tests -q -n auto --dist=loadscope --cov=app --cov-context=test
COVERAGE_FILE=/tmp/.coverage-ctx .venv-check/bin/python dev/check_mutation_lists.py
```

**A "survived" verdict is only a hypothesis until `--verify` has rechecked it.** mutmut's own verdicts can be wrong in both directions (ARCHITECTURE.md §6). `--verify` applies each survivor to `app/<module>.py` in turn and runs the module's tests with plain pytest, so don't edit that file while it runs. Its verdicts land in `mutmut-results/<module>.verified.txt`, with the diffs in `mutmut-results/<module>-diffs/`.

Current module list (`./run-mutmut.sh --list`): `nibe_mqtt_publisher`, `nibe_discovery_config`, `nibe_entity_detection`, `nibe_dynamic_map`, `nibe_api`, `nibe_entity_manager`, `nibe_ha_integration`, `nibe_lovelace`, `nibe_caching`, `nibe_test_runner`, `nibe_utils`, `generate_nibe_mqtt`, `nibe_connectivity_check`, `nibe_attribution`.

`nibe_entity_manager` in particular is a multi-hour run given the module's size — mutmut's own default worker count (one per CPU core) can exhaust memory on machines with limited RAM when each worker runs the full `test_entity_manager*` suite in parallel. Set `MUTMUT_MAX_CHILDREN` to cap concurrency if you hit this, e.g. `MUTMUT_MAX_CHILDREN=2 ./run-mutmut.sh nibe_entity_manager`.

**mutmut 3.x limitations to be aware of:**
- `only_mutate` uses `fnmatch` against file paths only — function-level scoping (`::function_name*`) generates 0 mutants silently
- A trailing `# pragma: no mutate` only covers the first line of its statement, so on the closing `)` of a multi-line call it leaves the inner lines exposed. Wrap a multi-line statement in `# pragma: no mutate start` / `# pragma: no mutate end` instead (ARCHITECTURE.md §6)

Survivors in log calls need no test: put the call in a pragma block. Any other survivor needs a look. Code that a mutant shows to have no effect is either superfluous or something whose follow-through was forgotten, so check which, then remove or complete it. A mutant that is genuinely equivalent, such as a codec name's case, gets no change.
