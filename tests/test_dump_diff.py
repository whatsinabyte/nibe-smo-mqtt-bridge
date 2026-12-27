"""dev/dump-diff.py: what the weekly comparison of a fresh controller dump with
the reference reports."""

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
_SCRIPT = ROOT / "dev" / "dump-diff.py"
if not _SCRIPT.is_file():
    pytest.skip("dev/dump-diff.py is not in the add-on image", allow_module_level=True)
_spec = importlib.util.spec_from_file_location("dump_diff", _SCRIPT)
assert _spec and _spec.loader
dd = importlib.util.module_from_spec(_spec)
sys.modules["dump_diff"] = dd
_spec.loader.exec_module(dd)


def _point(point_id, title="Thing", raw=0, size="u8", description="", **meta):
    metadata = {
        "variableId": point_id,
        "variableType": "integer",
        "variableSize": size,
        "unit": "",
        "modbusRegisterType": "MODBUS_INPUT_REGISTER",
        "isWritable": False,
        "divisor": 1,
        "decimal": 0,
        "minValue": 0,
        "maxValue": 1,
        "modbusRegisterID": point_id,
    }
    metadata.update(meta)
    return {
        "title": title,
        "description": description,
        "metadata": metadata,
        "value": {"integerValue": raw},
    }


def _dump(*points):
    return {str(p["metadata"]["variableId"]): p for p in points}


class TestStructure:
    def test_an_unchanged_dump_reports_nothing(self):
        dump = _dump(_point(90001), _point(90002))
        text, count = dd.build_report(dump, dump, "2026-01-01")
        assert count == 0
        assert text.count("None.") == 4

    def test_added_and_removed_points_are_named(self):
        old = _dump(_point(90001, "Old one"), _point(90002))
        new = _dump(_point(90002), _point(90003, "New one"))
        text, count = dd.build_report(old, new, "2026-01-01")
        assert count == 2
        assert "90003 'New one'" in text
        assert "90001 'Old one'" in text

    def test_a_changed_range_unit_or_title_is_listed_with_both_values(self):
        old = _dump(_point(90001, "Flow", maxValue=1))
        new = _dump(_point(90001, "Flow temp", maxValue=100, unit="°C"))
        changed = dd.structural_changes(old, new)["changed"]["90001"]
        assert "title: 'Flow' -> 'Flow temp'" in changed
        assert "maxValue: 1 -> 100" in changed
        assert "unit: '' -> '°C'" in changed

    def test_a_changed_value_alone_is_not_a_change(self):
        old = _dump(_point(90001, raw=0))
        new = _dump(_point(90001, raw=1))
        assert dd.structural_changes(old, new)["changed"] == {}


class TestValues:
    def test_a_binary_looking_point_reading_30_is_reported(self):
        findings = dd.value_findings(_dump(_point(90001, raw=30)))
        assert "binary sensor" in findings["90001"]

    def test_a_binary_looking_point_reading_0_or_1_is_fine(self):
        assert dd.value_findings(_dump(_point(90001, raw=0), _point(90002, raw=1))) == {}

    def test_the_controllers_not_available_reading_is_not_a_finding(self):
        assert dd.value_findings(_dump(_point(90001, raw=255))) == {}

    def test_a_labelled_point_reading_an_unlabelled_value_is_reported(self):
        point = _point(90001, raw=7, description="0 = Off, 1 = On, 2 = Auto", maxValue=2)
        assert "no label" in dd.value_findings(_dump(point))["90001"]

    def test_a_finding_the_reference_already_has_is_not_new(self):
        old = _dump(_point(90001, raw=30))
        text, count = dd.build_report(old, old, "2026-01-01")
        assert count == 0
        assert "binary sensor" not in text

    def test_a_new_finding_counts(self):
        old = _dump(_point(90001, raw=0))
        new = _dump(_point(90001, raw=30))
        text, count = dd.build_report(old, new, "2026-01-01")
        assert count == 1
        assert "90001" in text


class TestRun:
    def _files(self, tmp_path, reference, fresh):
        ref = tmp_path / "ref.json"
        ref.write_text(json.dumps(reference))
        new = tmp_path / "new.json"
        new.write_text(json.dumps(fresh))
        return ref, new

    def test_a_report_is_written_and_a_difference_notifies(self, tmp_path):
        ref, new = self._files(tmp_path, _dump(_point(90001)), _dump(_point(90001), _point(90002)))
        out = tmp_path / "out"
        with patch.object(dd, "notify") as notify:
            status = dd.main(["--reference", str(ref), "--fresh", str(new), "--out", str(out)])
        assert status == 0
        assert len(list(out.glob("report_*.md"))) == 1
        notify.assert_called_once()

    def test_no_difference_is_quiet(self, tmp_path):
        dump = _dump(_point(90001))
        ref, new = self._files(tmp_path, dump, dump)
        with patch.object(dd, "notify") as notify:
            assert (
                dd.main(["--reference", str(ref), "--fresh", str(new), "--out", str(tmp_path)]) == 0
            )
        notify.assert_not_called()

    def test_an_unreadable_file_ends_with_status_2(self, tmp_path):
        with patch.object(dd, "notify") as notify:
            status = dd.main(
                ["--reference", str(tmp_path / "none.json"), "--fresh", "x", "--out", str(tmp_path)]
            )
        assert status == 2
        notify.assert_called_once()

    def test_without_a_host_it_says_what_to_set(self, tmp_path, capsys):
        ref = tmp_path / "ref.json"
        ref.write_text("{}")
        with patch.object(dd, "notify"), patch.dict("os.environ", {}, clear=True):
            status = dd.main(["--reference", str(ref), "--out", str(tmp_path)])
        assert status == 2
        assert "NIBE_HOST" in capsys.readouterr().err


class TestOtherPlatforms:
    """The tool is developer tooling, but contributors are not all on a Mac."""

    def test_no_notification_is_attempted_off_macos(self):
        with patch.object(dd.sys, "platform", "linux"), patch.object(dd.subprocess, "run") as run:
            dd.notify("something")
        run.assert_not_called()

    def test_the_notification_is_sent_on_macos(self):
        with patch.object(dd.sys, "platform", "darwin"), patch.object(dd.subprocess, "run") as run:
            dd.notify("something")
        run.assert_called_once()

    def test_off_macos_the_password_comes_from_the_environment_only(self):
        with (
            patch.object(dd.sys, "platform", "win32"),
            patch.object(dd.subprocess, "run") as run,
            patch.dict("os.environ", {}, clear=True),
        ):
            try:
                dd.password("admin")
            except RuntimeError as exc:
                assert "NIBE_PASSWORD" in str(exc)
            else:
                raise AssertionError("expected a RuntimeError")
        run.assert_not_called()

    def test_the_environment_password_wins_everywhere(self):
        with (
            patch.object(dd.sys, "platform", "win32"),
            patch.dict("os.environ", {"NIBE_PASSWORD": "secret"}, clear=True),
        ):
            assert dd.password("admin") == "secret"
