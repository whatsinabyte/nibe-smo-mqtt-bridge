"""
test_architecture_rules.py
==========================
The structural rules of ARCHITECTURE.md, checked on the source itself.

The unit tests protect what each module decides and the e2e suite protects how
the whole behaves; neither notices a pure module gaining an I/O import, two
modules importing each other, or a topic string built outside the publisher.
These checks read the modules with ``ast`` and run in about a second.

A failure names the rule and the line. If a rule has to change, change it here
and in ARCHITECTURE.md in the same commit, so the two keep saying the same.
"""

import ast
import re
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock

import nibe_entity_manager
from nibe_mqtt_publisher import MqttDiscoveryPublisher

_APP_DIR = Path(nibe_entity_manager.__file__).resolve().parent
_TESTS_DIR = Path(__file__).resolve().parent


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


_TREES = {p.stem: _parse(p) for p in sorted(_APP_DIR.glob("*.py"))}
_MODULES = set(_TREES)


def _imports(tree: ast.Module) -> set[str]:
    """Top-level names of everything the module imports, anywhere in it."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.add(node.module.split(".")[0])
    return found


_APP_IMPORTS = {name: _imports(tree) & _MODULES for name, tree in _TREES.items()}
_OTHER_IMPORTS = {name: _imports(tree) - _MODULES for name, tree in _TREES.items()}

# Modules that must stay pure: what they may import from the bridge, and the
# standard-library or third-party modules that would make them do I/O.
_PURE = {
    "nibe_entity_detection": set(),
    "nibe_system_detection": {"nibe_entity_detection"},
    "nibe_attribution": set(),
    "nibe_caching": set(),  # an LRU cache with a lock
    "nibe_discovery_config": {"nibe_entity_detection"},
    "nibe_accessory_menus": set(),
}
_IO_MODULES = {
    "os",
    "sys",
    "socket",
    "ssl",
    "subprocess",
    "shutil",
    "tempfile",
    "urllib",
    "http",
    "signal",
    "concurrent",
    "paho",
    "websocket",
    "yaml",
    "time",
}


class TestPureModulesStayPure(unittest.TestCase):
    def test_the_list_names_real_modules(self):
        """Vacuous otherwise: a renamed module would drop out of the check."""
        self.assertLessEqual(set(_PURE), _MODULES)

    def test_pure_modules_import_only_what_they_are_allowed_to(self):
        for name, allowed in _PURE.items():
            with self.subTest(module=name):
                self.assertLessEqual(
                    _APP_IMPORTS[name],
                    allowed,
                    f"{name} must not import {sorted(_APP_IMPORTS[name] - allowed)}",
                )

    def test_pure_modules_do_no_io(self):
        for name in _PURE:
            with self.subTest(module=name):
                self.assertEqual(
                    _OTHER_IMPORTS[name] & _IO_MODULES,
                    set(),
                    f"{name} must stay free of I/O, but imports it",
                )

    def test_the_io_check_can_fail(self):
        """The same check, on modules that really do I/O, finds it."""
        self.assertTrue(_OTHER_IMPORTS["nibe_api"] & _IO_MODULES)
        self.assertTrue(_OTHER_IMPORTS["nibe_utils"] & _IO_MODULES)


class TestLayering(unittest.TestCase):
    def test_no_module_imports_a_module_that_imports_it(self):
        def reaches(start: str, target: str, seen: set[str]) -> bool:
            for dep in _APP_IMPORTS[start]:
                if dep == target:
                    return True
                if dep not in seen:
                    seen.add(dep)
                    if reaches(dep, target, seen):
                        return True
            return False

        cycles = sorted(name for name in _MODULES if reaches(name, name, set()))
        self.assertEqual(cycles, [], f"import cycles through {cycles}")

    def test_nothing_imports_the_entry_point(self):
        importers = sorted(n for n, deps in _APP_IMPORTS.items() if "generate_nibe_mqtt" in deps)
        self.assertEqual(importers, [])

    def test_lower_layers_do_not_import_upwards(self):
        """The publisher and the entity manager sit below the dashboard and
        Home Assistant integration code."""
        above = {"nibe_lovelace", "nibe_ha_integration", "nibe_test_runner", "generate_nibe_mqtt"}
        for name in ("nibe_mqtt_publisher", "nibe_entity_manager", "nibe_discovery_config"):
            with self.subTest(module=name):
                self.assertEqual(_APP_IMPORTS[name] & above, set(), f"{name} imports upwards")
        self.assertNotIn("nibe_entity_manager", _APP_IMPORTS["nibe_mqtt_publisher"])


class TestTopicStringsAreBuiltInThePublisher(unittest.TestCase):
    _TOPIC = re.compile(r"^(homeassistant|nibe)/")

    def _literals_outside_the_publisher(self) -> list[str]:
        found = []
        for name, tree in _TREES.items():
            if name == "nibe_mqtt_publisher":
                continue
            docstrings = {
                id(node.body[0].value)
                for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
            }
            for node in ast.walk(tree):
                if isinstance(node, ast.JoinedStr) and node.values:
                    node = node.values[0]
                if (
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and id(node) not in docstrings
                    and self._TOPIC.match(node.value)
                ):
                    found.append(f"{name}:{node.lineno}: {node.value!r}")
        return found

    def test_no_module_but_the_publisher_writes_a_topic_literal(self):
        self.assertEqual(self._literals_outside_the_publisher(), [])

    def test_the_publisher_does_define_them(self):
        """Vacuous otherwise: the scan would pass if topics lived nowhere."""
        publisher = (_APP_DIR / "nibe_mqtt_publisher.py").read_text()
        self.assertIn('_HA_BASE = "homeassistant"', publisher)
        self.assertIn("class MgmtTopic", publisher)


class TestDynamicMapTouchesFilesOnlyInItsFileMethods(unittest.TestCase):
    def test_file_calls_are_in_to_file_and_from_file(self):
        tree = _TREES["nibe_dynamic_map"]
        outside = []
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for fn in (n for n in cls.body if isinstance(n, ast.FunctionDef)):
                for node in ast.walk(fn):
                    if (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id in {"open", "atomic_write_text"}
                        and fn.name not in {"to_file", "from_file"}
                    ):
                        outside.append(f"{cls.name}.{fn.name}:{node.lineno}")
        self.assertEqual(outside, [])

    def test_the_file_methods_do_use_files(self):
        """Vacuous otherwise: the allowed places must be where the I/O is."""
        source = (_APP_DIR / "nibe_dynamic_map.py").read_text()
        self.assertIn("atomic_write_text(", source)
        self.assertIn("open(path", source)


class TestNoSleepInTheEntityManager(unittest.TestCase):
    def test_the_manager_never_sleeps(self):
        """It runs on the poll and MQTT threads; a sleep would stall both."""
        sleeps = [
            node.lineno
            for node in ast.walk(_TREES["nibe_entity_manager"])
            if isinstance(node, ast.Attribute) and node.attr == "sleep"
        ]
        self.assertEqual(sleeps, [])


class TestFilesAreWrittenAtomically(unittest.TestCase):
    """The /data fallback files are read back with a parse failure taken as
    "no data", so a half-written file silently loses what it held. They go
    through nibe_utils.atomic_write_text (a sibling temp file and os.replace),
    never a truncating open(path, "w") that a kill can interrupt."""

    # Written in place on purpose: the Lovelace flag files hold a constant
    # word and the card is copied again on every start.
    _MAY_TRUNCATE: ClassVar[set[str]] = {"nibe_lovelace"}

    @staticmethod
    def _opens_for_writing(tree: ast.Module) -> list[int]:
        lines = []
        for node in ast.walk(tree):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "open"
            ):
                continue
            mode = node.args[1] if len(node.args) > 1 else None
            for kw in node.keywords:
                if kw.arg == "mode":
                    mode = kw.value
            if (
                isinstance(mode, ast.Constant)
                and isinstance(mode.value, str)
                and set(mode.value) & set("wax+")
            ):
                lines.append(node.lineno)
        return lines

    def test_only_the_lovelace_module_opens_a_file_for_writing(self):
        offenders = {
            name: self._opens_for_writing(tree)
            for name, tree in _TREES.items()
            if name not in self._MAY_TRUNCATE and self._opens_for_writing(tree)
        }
        self.assertEqual(offenders, {})

    def test_no_module_writes_through_path_helpers(self):
        for name, tree in _TREES.items():
            for node in ast.walk(tree):
                if isinstance(node, ast.Attribute) and node.attr in {"write_text", "write_bytes"}:
                    self.fail(
                        f"{name}:{node.lineno} writes with {node.attr}, not atomic_write_text"
                    )

    def test_the_check_can_fail_and_the_allowed_writes_exist(self):
        """Vacuous otherwise: the scan must see the writes it lets through."""
        self.assertTrue(self._opens_for_writing(_TREES["nibe_lovelace"]))
        self.assertTrue(self._opens_for_writing(ast.parse('open(p, "w")')))
        self.assertTrue(self._opens_for_writing(ast.parse('open(p, mode="ab")')))
        self.assertFalse(self._opens_for_writing(ast.parse('open(p, "rb")')))
        for name in ("nibe_entity_manager", "nibe_dynamic_map"):
            self.assertIn("atomic_write_text(", (_APP_DIR / f"{name}.py").read_text())


class TestWritabilityIsNeverTheFirmwareFlag(unittest.TestCase):
    """The firmware's isWritable flag disagrees with what the registers
    allow; a point is writable by its register type (is_writable_point)."""

    def test_no_code_reads_the_flag(self):
        found = []
        for name, tree in _TREES.items():
            docstrings = {
                id(node.body[0].value)
                for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.FunctionDef, ast.ClassDef))
                and node.body
                and isinstance(node.body[0], ast.Expr)
            }
            for node in ast.walk(tree):
                read_as_attribute = isinstance(node, ast.Attribute) and node.attr == "isWritable"
                read_as_key = (
                    isinstance(node, ast.Constant)
                    and node.value == "isWritable"
                    and id(node) not in docstrings
                )
                if read_as_attribute or read_as_key:
                    found.append(f"{name}:{node.lineno}")
        self.assertEqual(found, [])

    def test_the_scan_sees_the_flag_when_it_is_read(self):
        """The flag is named in one docstring, so the docstring skip is real."""
        text = (_APP_DIR / "nibe_entity_detection.py").read_text()
        self.assertIn("isWritable", text)


class TestMqttCallbacksDoNotBlock(unittest.TestCase):
    """paho runs every callback on its one network thread. A callback that
    waits stops all MQTT traffic (commands, keepalives, reconnects), so heavy
    work is handed to an executor. This catches the plain cases: a callback
    that sleeps, joins, waits or takes a future's result."""

    _BLOCKING: ClassVar[set[str]] = {"result", "sleep", "join", "wait", "wait_for_publish"}

    @staticmethod
    def _name(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        return None

    def _registered(self, tree: ast.Module) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "message_callback_add"
                and len(node.args) > 1
            ):
                if (name := self._name(node.args[1])) is not None:
                    names.add(name)
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    is_hook = isinstance(target, ast.Attribute) and target.attr in {
                        "on_connect",
                        "on_disconnect",
                        "on_message",
                    }
                    if is_hook and (name := self._name(node.value)) is not None:
                        names.add(name)
        return names

    def _blocking_calls(self, fn: ast.FunctionDef) -> list[int]:
        return [
            node.lineno
            for node in ast.walk(fn)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in self._BLOCKING
        ]

    def test_registered_callbacks_never_block(self):
        checked = 0
        for name, tree in _TREES.items():
            registered = self._registered(tree)
            for fn in ast.walk(tree):
                if isinstance(fn, ast.FunctionDef) and fn.name in registered:
                    checked += 1
                    with self.subTest(module=name, callback=fn.name):
                        self.assertEqual(self._blocking_calls(fn), [], "blocks the MQTT thread")
        self.assertGreaterEqual(checked, 12, "too few callbacks found: the scan is not looking")

    def test_the_check_can_fail(self):
        fn = ast.parse("def cb(c, u, m):\n    time.sleep(1)\n    f.result()").body[0]
        self.assertEqual(self._blocking_calls(fn), [2, 3])
        tree = ast.parse("client.message_callback_add(t, cb)\nclient.on_connect = on_c")
        self.assertEqual(self._registered(tree), {"cb", "on_c"})


class TestMenuStructureFollowsItsSchema(unittest.TestCase):
    """docs/menu-structure-schema.md says which fields a menu and a setting
    have; the dashboard builder reads them without checking."""

    _MENU_REQUIRED: ClassVar[set[str]] = {"id", "title", "description"}
    _MENU_OPTIONAL: ClassVar[set[str]] = {
        "settings",
        "submenus",
        "tip",
        "note",
        "warning",
        "local_api",
        "family",
        "accessory_flags",
        "split_submenus",
    }
    _SETTING_REQUIRED: ClassVar[set[str]] = {"label", "point_id", "range"}
    _SETTING_OPTIONAL: ClassVar[set[str]] = {"tip", "note", "warning", "accessory_flags"}
    _TEXT_FIELDS: ClassVar[tuple[str, ...]] = ("tip", "note", "warning")

    @classmethod
    def _menus(cls):
        import yaml

        data = yaml.safe_load((_APP_DIR / "menu_structure.yaml").read_text(encoding="utf-8"))

        def walk(menus):
            for menu in menus:
                yield menu
                yield from walk(menu.get("submenus") or [])

        return list(walk(data["menus"]))

    def test_the_file_has_menus_and_settings_to_check(self):
        """Vacuous otherwise: an empty or renamed key would pass silently."""
        menus = self._menus()
        self.assertGreater(len(menus), 100)
        self.assertGreater(sum(len(m.get("settings") or []) for m in menus), 500)

    def test_every_menu_has_its_required_fields_and_no_unknown_ones(self):
        for menu in self._menus():
            with self.subTest(menu=menu.get("id")):
                self.assertLessEqual(self._MENU_REQUIRED, set(menu))
                self.assertLessEqual(set(menu), self._MENU_REQUIRED | self._MENU_OPTIONAL)
                self.assertIsInstance(menu["id"], str, "quote menu ids: YAML reads 1.10 as 1.1")
                for field in ("title", "description", *self._TEXT_FIELDS):
                    if field in menu:
                        self.assertIsInstance(menu[field], str)
                if "family" in menu:
                    self.assertIn(menu["family"], {"air_water", "water_water"})
                for flag in menu.get("accessory_flags") or []:
                    self.assertIsInstance(flag, int)

    def test_menu_ids_are_unique(self):
        ids = [m["id"] for m in self._menus()]
        self.assertEqual(sorted({i for i in ids if ids.count(i) > 1}), [])

    def test_every_setting_has_its_required_fields_and_no_unknown_ones(self):
        for menu in self._menus():
            for setting in menu.get("settings") or []:
                with self.subTest(menu=menu["id"], setting=setting.get("label")):
                    self.assertLessEqual(self._SETTING_REQUIRED, set(setting))
                    self.assertLessEqual(
                        set(setting), self._SETTING_REQUIRED | self._SETTING_OPTIONAL
                    )
                    self.assertIsInstance(setting["label"], str)
                    self.assertIsInstance(setting["range"], str)
                    point_id = setting["point_id"]
                    self.assertTrue(point_id is None or type(point_id) is int)
                    for field in self._TEXT_FIELDS:
                        if field in setting:
                            self.assertIsInstance(setting[field], str)


class TestHypothesisProfilesDoNotKeepADatabase(unittest.TestCase):
    """A shared example database made the non-deterministic hashing of
    Unicode surrogates on Python 3.12 raise FlakyStrategyDefinition."""

    def test_every_profile_conftest_registers_has_no_database(self):
        from hypothesis import settings

        for name in ("ci", "thorough", "nightly"):
            with self.subTest(profile=name):
                self.assertIsNone(settings.get_profile(name).database)


class TestMqttCallbacksNeverRaise(unittest.TestCase):
    """No exception may leave an MQTT callback: it would end paho's network
    thread, which is also its reconnect loop (ARCHITECTURE.md, threading)."""

    @staticmethod
    def _is_guarded(fn: ast.FunctionDef) -> bool:
        def name(node: ast.AST) -> str | None:
            if isinstance(node, ast.Call):
                node = node.func
            if isinstance(node, ast.Name):
                return node.id
            return node.attr if isinstance(node, ast.Attribute) else None

        if any(name(d) == "never_raises" for d in fn.decorator_list):
            return True
        body = [
            s
            for s in fn.body
            if not (isinstance(s, ast.Expr) and isinstance(s.value, ast.Constant))
        ]
        return (
            len(body) == 1
            and isinstance(body[0], ast.Try)
            and any(h.type is None or name(h.type) == "Exception" for h in body[0].handlers)
        )

    def test_every_registered_callback_is_guarded(self):
        finder = TestMqttCallbacksDoNotBlock()
        checked = guarded_by_decorator = 0
        for module, tree in _TREES.items():
            registered = finder._registered(tree)
            for fn in ast.walk(tree):
                if isinstance(fn, ast.FunctionDef) and fn.name in registered:
                    checked += 1
                    guarded_by_decorator += bool(fn.decorator_list)
                    with self.subTest(module=module, callback=fn.name, line=fn.lineno):
                        self.assertTrue(
                            self._is_guarded(fn),
                            "needs @never_raises or a single try/except Exception",
                        )
        self.assertGreaterEqual(checked, 12)
        self.assertGreaterEqual(guarded_by_decorator, 10, "the decorator is not being found")

    def test_the_check_can_fail(self):
        bare = ast.parse("def cb(c, u, m):\n    x = m.topic\n").body[0]
        wrapped = ast.parse(
            "def cb(c, u, m):\n    try:\n        x = 1\n    except Exception:\n        pass"
        ).body[0]
        narrow = ast.parse(
            "def cb(c, u, m):\n    try:\n        x = 1\n    except ValueError:\n        pass"
        ).body[0]
        decorated = ast.parse("@never_raises(log, 'x')\ndef cb(c, u, m):\n    x = m.topic\n").body[
            0
        ]
        self.assertFalse(self._is_guarded(bare))
        self.assertFalse(self._is_guarded(narrow))
        self.assertTrue(self._is_guarded(wrapped))
        self.assertTrue(self._is_guarded(decorated))


class TestWritesAreSerialisedOnOneWorker(unittest.TestCase):
    def test_executors_have_the_documented_worker_counts(self):
        found = {}
        for module, tree in _TREES.items():
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "attr", getattr(node.func, "id", None))
                    == "ThreadPoolExecutor"
                ):
                    kw = {k.arg: getattr(k.value, "value", None) for k in node.keywords}
                    found[(module, kw.get("thread_name_prefix"))] = kw.get("max_workers")
        self.assertEqual(
            found,
            {
                ("nibe_entity_manager", "nibe_write"): 1,
                ("generate_nibe_mqtt", "nibe_mgmt"): 2,
                ("generate_nibe_mqtt", "nibe_test_runner"): 1,
                ("nibe_ha_integration", "nibe_test_runner"): 1,
            },
        )

    def test_the_controller_is_written_only_by_the_write_worker(self):
        calls = []
        references = []
        for module, tree in _TREES.items():
            for fn in ast.walk(tree):
                if not isinstance(fn, ast.FunctionDef):
                    continue
                for node in ast.walk(fn):
                    if isinstance(node, ast.Call):
                        called = getattr(node.func, "attr", getattr(node.func, "id", None))
                        if called == "write_point":
                            calls.append(f"{module}.{fn.name}")
                        if called == "_handle_command_worker":
                            references.append(f"{module}.{fn.name} calls it directly")
        self.assertEqual(calls, ["nibe_entity_manager._handle_command_worker"])
        self.assertEqual(references, [])

    def test_the_write_worker_is_only_ever_handed_to_the_executor(self):
        """_handle_command_worker is passed to _submit_write and nowhere else."""
        tree = _TREES["nibe_entity_manager"]
        handed = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for arg in node.args:
                    if isinstance(arg, ast.Attribute) and arg.attr == "_handle_command_worker":
                        self.assertEqual(getattr(node.func, "attr", None), "_submit_write")
                        handed += 1
        self.assertGreaterEqual(handed, 1)


class TestStartupHandlersStopWritingOnceStartupIsDone(unittest.TestCase):
    """The retained-state handlers write the startup sets without _em_lock
    (ARCHITECTURE.md, locks). That holds only while each of them returns at
    once when initial_discovery_complete is set."""

    HANDLERS: ClassVar[tuple[str, ...]] = (
        "on_dynamic_map_message",
        "on_active_dynamic_message",
        "on_wanted_points_message",
        "on_reclassified_points_message",
    )

    def test_each_returns_first_thing_when_discovery_is_complete(self):
        found = {}
        for node in ast.walk(_TREES["nibe_entity_manager"]):
            if isinstance(node, ast.FunctionDef) and node.name in self.HANDLERS:
                first = node.body[0]
                found[node.name] = (
                    isinstance(first, ast.If)
                    and ast.unparse(first.test) == "self.initial_discovery_complete"
                    and len(first.body) == 1
                    and isinstance(first.body[0], ast.Return)
                )
        self.assertEqual(found, dict.fromkeys(self.HANDLERS, True))


class TestSharedContainersAreLoopedOverACopy(unittest.TestCase):
    """A dict or set another thread may add to or remove from raises when a
    loop sees it change size. These are changed from more than one thread
    (ARCHITECTURE.md, locks), so a loop over one runs over a copy."""

    SHARED: ClassVar[frozenset[str]] = frozenset(
        {
            "all_points_by_id",
            "_table",
            "dynamic_points_by_value",
            "mqtt_enabled_points",
            "active_dynamic_points",
            "_wanted_points",
        }
    )

    @classmethod
    def _bare(cls, node: ast.AST) -> str | None:
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in ("items", "values", "keys")
        ):
            node = node.func.value
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "self"
            and node.attr in cls.SHARED
        ):
            return node.attr
        return None

    def test_no_loop_runs_directly_over_one(self):
        found = []
        for module, tree in _TREES.items():
            for node in ast.walk(tree):
                iters = []
                if isinstance(node, ast.For):
                    iters = [node.iter]
                elif isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
                    iters = [g.iter for g in node.generators]
                for it in iters:
                    name = self._bare(it)
                    if name:
                        found.append(f"{module}:{it.lineno} loops over self.{name}")
        self.assertEqual(found, [])


class TestLocksAreTakenInOneOrder(unittest.TestCase):
    """Two locks taken in opposite orders can deadlock, and a plain Lock taken
    twice by one thread always does. For each class, collect "holding A, takes
    B" from nested `with self.<lock>` blocks and from calls to the class's
    own methods made under one, then require no cycle and no plain Lock
    taken while it is held. Calls through other objects and callbacks are not
    followed; every lock outside EntityManager is a leaf (it calls nothing
    that takes another)."""

    @staticmethod
    def _graph(klass: ast.ClassDef):
        locks: dict[str, str] = {}
        for n in ast.walk(klass):
            if (
                isinstance(n, ast.Assign)
                and isinstance(n.value, ast.Call)
                and getattr(n.value.func, "attr", getattr(n.value.func, "id", ""))
                in ("Lock", "RLock")
            ):
                for tg in n.targets:
                    if isinstance(tg, ast.Attribute) and isinstance(tg.value, ast.Name):
                        locks[tg.attr] = getattr(
                            n.value.func, "attr", getattr(n.value.func, "id", "")
                        )
        methods = {m.name: m for m in klass.body if isinstance(m, ast.FunctionDef)}

        def taken(w: ast.With) -> list[str]:
            return [
                it.context_expr.attr
                for it in w.items
                if isinstance(it.context_expr, ast.Attribute)
                and isinstance(it.context_expr.value, ast.Name)
                and it.context_expr.value.id == "self"
                and it.context_expr.attr in locks
            ]

        def own_call(n: ast.AST) -> str | None:
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == "self"
                and n.func.attr in methods
            ):
                return n.func.attr
            return None

        may = {name: set() for name in methods}
        calls: dict[str, set[str]] = {name: set() for name in methods}
        for name, m in methods.items():
            for n in ast.walk(m):
                if isinstance(n, ast.With):
                    may[name].update(taken(n))
                called = own_call(n)
                if called:
                    calls[name].add(called)
        changed = True
        while changed:
            changed = False
            for name in methods:
                for called in calls[name]:
                    if not may[called] <= may[name]:
                        may[name] |= may[called]
                        changed = True

        edges: set[tuple[str, str]] = set()

        def walk(node: ast.AST, held: list[str]) -> None:
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.With):
                    got = taken(child)
                    edges.update((h, g) for h in held for g in got)
                    walk(child, held + got)
                else:
                    called = own_call(child)
                    if called:
                        edges.update((h, g) for h in held for g in may[called])
                    walk(child, held)

        for m in methods.values():
            walk(m, [])
        return locks, edges

    def test_no_cycle_and_no_plain_lock_taken_twice(self):
        problems = []
        for module, tree in _TREES.items():
            for cls in [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]:
                locks, edges = self._graph(cls)
                problems += [
                    f"{module}.{cls.name}: plain {a} is taken while held"
                    for a, b in edges
                    if a == b and locks[a] == "Lock"
                ]
                problems += [
                    f"{module}.{cls.name}: {a} and {b} are taken in both orders"
                    for a, b in edges
                    if a < b and (b, a) in edges
                ]
        self.assertEqual(problems, [])

    def test_the_entity_manager_lock_is_the_outermost(self):
        for node in ast.walk(_TREES["nibe_entity_manager"]):
            if isinstance(node, ast.ClassDef) and node.name == "EntityManager":
                _locks, edges = self._graph(node)
                self.assertEqual(
                    [e for e in edges if e[1] == "_em_lock" and e[0] != "_em_lock"], []
                )
                return
        self.fail("EntityManager not found")


class TestEveryAlertTypeIsAnEventType(unittest.TestCase):
    """The Bridge Alerts event entity lists the alert types as its event_types,
    and Home Assistant does not say what it does with one outside the list."""

    def test_each_alert_the_app_sends_is_in_the_list(self):
        from nibe_mqtt_publisher import ALERT_TYPES

        sent = set()
        for tree in _TREES.values():
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "attr", None) == "publish_bridge_alert"
                ):
                    continue
                values = [kw.value for kw in node.keywords if kw.arg == "alert_type"]
                values += node.args[:1]
                for value in values:
                    self.assertIsInstance(
                        value, ast.Constant, "alert_type must be a literal, so this can check it"
                    )
                    sent.add(value.value)
        self.assertTrue(sent, "found no alert being sent")
        self.assertEqual(sorted(sent - set(ALERT_TYPES)), [])
        self.assertEqual(sorted(set(ALERT_TYPES) - sent), [], "an alert type nothing sends")


class TestFileIsWrittenBeforeTheRetainedTopic(unittest.TestCase):
    """A crash between the two may leave the file one version behind the
    broker's copy, never the other way round (ARCHITECTURE.md, durability)."""

    _FILE: ClassVar[set[str]] = {"atomic_write_text", "to_file"}

    def test_persist_functions_write_the_file_first(self):
        both = []
        for fn in ast.walk(_TREES["nibe_entity_manager"]):
            if not (isinstance(fn, ast.FunctionDef) and fn.name.startswith("_persist")):
                continue
            files, publishes = [], []
            for node in ast.walk(fn):
                if isinstance(node, ast.Call):
                    called = getattr(node.func, "attr", getattr(node.func, "id", None))
                    if called in self._FILE:
                        files.append(node.lineno)
                    elif called == "publish":
                        publishes.append(node.lineno)
            if files and publishes:
                both.append(fn.name)
                with self.subTest(function=fn.name):
                    self.assertLess(
                        max(files), min(publishes), "publishes before it writes the file"
                    )
        self.assertGreaterEqual(len(both), 3, "the persist functions were not found")


class TestArchitectureDocumentNamesExist(unittest.TestCase):
    """ARCHITECTURE.md names functions and constants in backticks; a rename
    leaves prose describing code that no longer exists. Names of things that
    live outside the repository are listed here with the reason."""

    _OUTSIDE: ClassVar[dict[str, str]] = {
        "tmp_path_factory": "pytest's own fixture, named in the mutmut caveat",
    }
    _DOCUMENT = _TESTS_DIR.parent / "ARCHITECTURE.md"
    _NAME = re.compile(r"`([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)(?:\(\))?`")

    @classmethod
    def _repository_text(cls) -> str:
        parts = []
        for folder, patterns in (
            ("app", ("*.py", "*.js")),
            ("tests", ("*.py",)),
            ("dev", ("*.py", "*.sh", "*.ts", "*.yml", "*.yaml")),
        ):
            for pattern in patterns:
                for path in (cls._DOCUMENT.parent / folder).rglob(pattern):
                    if "node_modules" not in path.parts and path.name != Path(__file__).name:
                        parts.append(path.read_text(encoding="utf-8", errors="ignore"))
        parts.append((cls._DOCUMENT.parent / "run.sh").read_text(encoding="utf-8"))
        return "\n".join(parts)

    @classmethod
    def _identifiers(cls) -> set[str]:
        """Whole identifiers, so that a renamed _persist_x does not still
        match inside _persist_x_2."""
        return set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", cls._repository_text()))

    @unittest.skipUnless(
        (_TESTS_DIR.parent / "ARCHITECTURE.md").is_file(), "the document is not in this image"
    )
    def test_every_named_function_and_constant_exists(self):
        known = self._identifiers()
        names = {
            n for n in self._NAME.findall(self._DOCUMENT.read_text(encoding="utf-8")) if "_" in n
        }
        self.assertGreater(len(names), 200, "the scan found too few names")
        missing = sorted(
            n for n in names if n.split(".")[-1] not in known and n not in self._OUTSIDE
        )
        self.assertEqual(missing, [], "named in ARCHITECTURE.md but not found in the code")

    @unittest.skipUnless(
        (_TESTS_DIR.parent / "ARCHITECTURE.md").is_file(), "the document is not in this image"
    )
    def test_the_exceptions_are_still_needed(self):
        """An entry that now exists in the code, or is no longer in the
        document, is dropped from the list."""
        known = self._identifiers()
        document = self._DOCUMENT.read_text(encoding="utf-8")
        for name in self._OUTSIDE:
            with self.subTest(name=name):
                self.assertTrue(f"`{name}" in document, f"{name} is no longer in the document")
                self.assertFalse(name in known, f"{name} now exists in the code")


class TestGuardedStateIsWrittenUnderItsLock(unittest.TestCase):
    """The lock table in ARCHITECTURE.md says what each lock guards. Every
    change to that state (an assignment, an item store, a mutating call) must
    be made under the lock: in a ``with self.<lock>`` block, or in a method
    that is only ever called from there. Reads are not checked: one read of a
    reference or a dict is atomic under CPython.

    Only the pairs listed here are checked. Other state is owned by one thread
    or protected another way, which a scan of locks cannot tell from a gap, so
    a pair is added when someone has established that it is guarded."""

    _GUARDED: ClassVar[list[tuple[str, str, str, str]]] = [
        ("nibe_entity_manager", "EntityManager", "pending_writes", "_pending_writes_lock"),
        ("nibe_entity_manager", "EntityManager", "_write_queue_depth", "_write_queue_lock"),
        ("nibe_entity_manager", "EntityManager", "active_entities_by_id", "_active_entities_lock"),
        (
            "nibe_entity_manager",
            "EntityManager",
            "_suppress_enabled_state_depth",
            "_suppress_lock",
        ),
        ("nibe_entity_manager", "EntityManager", "_mgmt_subscriptions", "_mgmt_subscriptions_lock"),
        ("nibe_entity_manager", "EntityManager", "_window", "_post_write_lock"),
        ("nibe_entity_manager", "EntityManager", "_late_tail", "_post_write_lock"),
        ("nibe_entity_manager", "EntityManager", "_availability_sent", "_availability_lock"),
        ("nibe_entity_manager", "EntityManager", "last_states", "_em_lock"),
        ("nibe_ha_integration", "HAEntityRegistryWatcher", "_unique_id_map", "_registry_map_lock"),
    ]
    _MUTATORS: ClassVar[set[str]] = {
        "append",
        "add",
        "pop",
        "clear",
        "update",
        "remove",
        "discard",
        "setdefault",
        "extend",
        "insert",
        "popitem",
        "move_to_end",
    }

    @classmethod
    def _writes(cls, class_node: ast.ClassDef, attr: str, lock: str):
        """(method, line, held) for each change to self.<attr> outside __init__,
        and the call sites of the class's own methods, with the locks held."""
        mutated: set[int] = set()
        for node in ast.walk(class_node):
            if isinstance(node, ast.Subscript) and isinstance(node.ctx, (ast.Store, ast.Del)):
                mutated.add(id(node.value))
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in cls._MUTATORS
            ):
                mutated.add(id(node.func.value))
            elif isinstance(node, ast.AugAssign):
                mutated.add(id(node.target))
        writes: list[tuple[str, int, bool]] = []
        calls: dict[str, list[tuple[str, bool]]] = {}

        def visit(node: ast.AST, method: str, held: bool, top: ast.FunctionDef) -> None:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) and (
                node is not top
            ):
                held = False  # a closure runs later, not under the lock around its definition
            if isinstance(node, ast.With):
                inner = held or any(
                    isinstance(i.context_expr, ast.Attribute) and i.context_expr.attr == lock
                    for i in node.items
                )
                for item in node.items:
                    visit(item.context_expr, method, held, top)
                for child in node.body:
                    visit(child, method, inner, top)
                return
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "self"
            ):
                calls.setdefault(node.func.attr, []).append((method, held))
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id == "self"
                and node.attr == attr
                and (isinstance(node.ctx, (ast.Store, ast.Del)) or id(node) in mutated)
            ):
                writes.append((method, node.lineno, held))
            for child in ast.iter_child_nodes(node):
                visit(child, method, held, top)

        for fn in class_node.body:
            if isinstance(fn, ast.FunctionDef) and fn.name != "__init__":
                for child in fn.body:
                    visit(child, fn.name, False, fn)
        return writes, calls

    @staticmethod
    def _held_by_callers(calls: dict[str, list[tuple[str, bool]]], methods: set[str]) -> set[str]:
        """Methods every call to which is made under the lock (or from such a
        method): found by starting from "all of them" and dropping any with a
        call site that holds nothing, until nothing changes."""
        held = {m for m in methods if calls.get(m)}
        changed = True
        while changed:
            changed = False
            for method in sorted(held):
                if not all(under or caller in held for caller, under in calls[method]):
                    held.discard(method)
                    changed = True
        return held

    def _unguarded(self, class_node: ast.ClassDef, attr: str, lock: str):
        writes, calls = self._writes(class_node, attr, lock)
        methods = {fn.name for fn in class_node.body if isinstance(fn, ast.FunctionDef)}
        by_callers = self._held_by_callers(calls, methods)
        found = [
            f"{class_node.name}.{method}:{line}"
            for method, line, held in writes
            if not held and method not in by_callers
        ]
        return found, writes

    def test_each_listed_attribute_is_changed_only_under_its_lock(self):
        for module, cls, attr, lock in self._GUARDED:
            node = next(
                n for n in ast.walk(_TREES[module]) if isinstance(n, ast.ClassDef) and n.name == cls
            )
            with self.subTest(attribute=f"{cls}.{attr}", lock=lock):
                found, writes = self._unguarded(node, attr, lock)
                self.assertTrue(writes, "no change to it was found: the check is not looking")
                self.assertEqual(found, [], f"changed without {lock}")

    def test_the_check_can_fail(self):
        source = (
            "class C:\n"
            "    def locked(self):\n"
            "        with self._lock:\n"
            "            self.x = 1\n"
            "    def bare(self):\n"
            "        self.x = 2\n"
            "    def item(self):\n"
            "        self.x[1] = 2\n"
            "    def call(self):\n"
            "        self.x.clear()\n"
            "    def closure(self):\n"
            "        with self._lock:\n"
            "            def later():\n"
            "                self.x = 3\n"
            "    def helper(self):\n"
            "        self.x = 4\n"
            "    def caller(self):\n"
            "        with self._lock:\n"
            "            self.helper()\n"
        )
        node = ast.parse(source).body[0]
        found, _ = self._unguarded(node, "x", "_lock")
        self.assertEqual(sorted(found), ["C.bare:6", "C.call:10", "C.closure:14", "C.item:8"])

    def test_a_helper_called_both_ways_is_not_credited(self):
        source = (
            "class C:\n"
            "    def helper(self):\n"
            "        self.x = 1\n"
            "    def inside(self):\n"
            "        with self._lock:\n"
            "            self.helper()\n"
            "    def outside(self):\n"
            "        self.helper()\n"
        )
        found, _ = self._unguarded(ast.parse(source).body[0], "x", "_lock")
        self.assertEqual(found, ["C.helper:3"])


class TestTestSuiteRules(unittest.TestCase):
    def test_entity_manager_tests_do_not_freeze_time(self):
        """freeze_time contaminates xdist workers; patch time.time instead."""
        files = sorted(_TESTS_DIR.glob("test_entity_manager*.py"))
        self.assertTrue(files, "no entity manager tests found")
        for path in files:
            with self.subTest(file=path.name):
                self.assertNotIn("freeze_time", path.read_text())


class TestWritableEntitiesAreNotOptimistic(unittest.TestCase):
    """Home Assistant must wait for the bridge's confirmation instead of
    flipping the control and flipping it back when a write fails."""

    _WRITABLE = ("switch", "number", "select", "time", "text")

    def _config(self, entity_type: str) -> dict:
        import json

        mqtt = MagicMock()
        mqtt.publish.return_value = MagicMock(rc=0)
        publisher = MqttDiscoveryPublisher(
            mqtt_client=mqtt,
            device_info={"identifiers": ["nibe_test"], "name": "Test"},
            device_id="nibe_test",
            device_name="Test",
        )
        point = {
            "variableId": 4242,
            "display_title": "Point",
            "entity_type": entity_type,
            "entity_category": "config",
            "is_writable": True,
            "is_dynamic": False,
            "description": "0=Off;1=On",
            "metadata": {
                "unit": "",
                "shortUnit": "",
                "minValue": 0,
                "maxValue": 1,
                "modbusRegisterID": 4242,
                "modbusRegisterType": "MODBUS_HOLDING_REGISTER",
                "variableType": "integer",
                "variableSize": "u8",
                "isWritable": True,
                "divisor": 1,
                "decimal": 0,
                "intDefaultValue": 0,
                "stringDefaultValue": "",
                "change": 1,
            },
        }
        publisher.publish_entity_discovery(point, {})
        for call in mqtt.publish.call_args_list:
            if call.args[0].endswith("/config"):
                return json.loads(call.args[1])
        self.fail(f"no discovery config was published for {entity_type}")

    def test_every_writable_entity_type_sets_optimistic_false(self):
        for entity_type in self._WRITABLE:
            with self.subTest(entity_type=entity_type):
                config = self._config(entity_type)
                self.assertIn("command_topic", config)
                self.assertIs(config.get("optimistic"), False)


if __name__ == "__main__":
    unittest.main()
