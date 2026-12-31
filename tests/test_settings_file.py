from __future__ import annotations

import json
from pathlib import Path

import pytest

from tasksmith.schemas import get_schema
from tasksmith.settings import (
    InvalidSettingsError,
    Settings,
    load_settings_file,
    settings_from_mapping,
    settings_installed,
)


def _ok(_: str) -> bool:
    return True


def _write(path: Path, data) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_valid_file(tmp_path):
    f = _write(
        tmp_path / "s.json",
        {"state_dir": "/abs/state", "timezone": "Asia/Tokyo", "quiet_hours": ["22:00", "08:00"]},
    )
    s = load_settings_file(f, executor_exists=_ok)
    assert s.state_dir == Path("/abs/state")
    assert s.timezone == "Asia/Tokyo"
    assert s.quiet_hours == ("22:00", "08:00")
    assert s.project_id is None
    default = Settings(state_dir=s.state_dir, project_id=None, executor_exists=_ok)
    assert s.remind_after_hours == default.remind_after_hours
    assert s.request_channel_id == default.request_channel_id
    assert s.digest_at is None


def test_relative_state_dir(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    f = _write(sub / "s.json", {"state_dir": "st"})
    assert load_settings_file(f, executor_exists=_ok).state_dir == sub / "st"


def test_state_dir_keyword(tmp_path):
    f = _write(tmp_path / "s.json", {})
    s = load_settings_file(f, executor_exists=_ok, state_dir="rel/dir")
    assert s.state_dir == Path("rel/dir")


@pytest.mark.parametrize(
    ("data", "field"),
    [
        ({"state_dir": "s", "remind_after_hours": "24"}, "remind_after_hours"),
        ({"state_dir": "s", "timezon": "UTC"}, "timezon"),
        ({"state_dir": "s", "project_id": 1}, "project_id"),
        ({"state_dir": "s", "quiet_hours": ["25:00", "08:00"]}, "quiet_hours"),
        ({"state_dir": "s", "timezone": "Mars/Base"}, "timezone"),
        ({"state_dir": 3}, "state_dir"),
        ({}, "state_dir"),
    ],
)
def test_value_rejections(tmp_path, data, field):
    f = _write(tmp_path / "s.json", data)
    with pytest.raises(InvalidSettingsError) as info:
        load_settings_file(f, executor_exists=_ok)
    err = info.value
    assert err.code == "INVALID_SETTINGS"
    assert err.details["field"] == field
    assert err.details["path"] == str(f)
    assert err.hint


def test_unknown_key_hint(tmp_path):
    f = _write(tmp_path / "s.json", {"state_dir": "s", "timezon": "UTC"})
    with pytest.raises(InvalidSettingsError) as info:
        load_settings_file(f, executor_exists=_ok)
    assert info.value.hint.startswith("Allowed:")
    assert "timezone" in info.value.hint


def test_state_dir_both(tmp_path):
    f = _write(tmp_path / "s.json", {"state_dir": "s"})
    with pytest.raises(InvalidSettingsError) as info:
        load_settings_file(f, executor_exists=_ok, state_dir="t")
    assert info.value.details["field"] == "state_dir"
    assert info.value.hint


def _expect_file_error(path):
    with pytest.raises(InvalidSettingsError) as info:
        load_settings_file(path, executor_exists=_ok)
    assert info.value.code == "INVALID_SETTINGS"
    assert info.value.details["path"] == str(path)
    assert info.value.hint


def test_missing_file(tmp_path):
    _expect_file_error(tmp_path / "nope.json")


def test_not_utf8(tmp_path):
    f = tmp_path / "s.json"
    f.write_bytes(b"\xff\xfe\x00{")
    _expect_file_error(f)


def test_invalid_json(tmp_path):
    f = tmp_path / "s.json"
    f.write_text("{\n  oops", encoding="utf-8")
    _expect_file_error(f)
    with pytest.raises(InvalidSettingsError) as info:
        load_settings_file(f, executor_exists=_ok)
    assert info.value.details["line"] == 2


def test_root_list(tmp_path):
    _expect_file_error(_write(tmp_path / "s.json", []))


def test_mapping_does_not_install():
    s = settings_from_mapping({"state_dir": "s"}, executor_exists=_ok)
    assert isinstance(s, Settings)
    assert not settings_installed()


def test_round_trip(tmp_path):
    example = get_schema("settings")["examples"][0]
    f = _write(tmp_path / "s.json", example)
    s = load_settings_file(f, executor_exists=_ok)
    assert s.state_dir == tmp_path / example["state_dir"]
    assert s.project_id == example["project_id"]
    assert s.timezone == example["timezone"]
    assert s.quiet_hours == tuple(example["quiet_hours"])
    assert s.digest_at == example["digest_at"]
    assert s.review_daily_cap == example["review_daily_cap"]
