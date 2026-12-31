from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from tasksmith.settings import InvalidSettingsError, Settings, local_tz, parse_hhmm, set_settings


def _build(**kwargs: object) -> Settings:
    return Settings(state_dir=Path("."), project_id=None, executor_exists=lambda _: True, **kwargs)


@pytest.mark.parametrize(("field", "value"), [
    ("executor_kinds", {"skill": "x"}), ("timezone", "Mars/Base"), ("remind_after_hours", 0),
    ("remind_max_count", -1), ("review_daily_cap", -3), ("quiet_hours", ("25:00", "08:00")),
    ("digest_at", "9am"), ("probes", {"time": object()}),
])
def test_invalid_value_raises(field: str, value: object) -> None:
    with pytest.raises(InvalidSettingsError) as exc_info:
        _build(**{field: value})
    assert exc_info.value.details["field"] == field and field in str(exc_info.value)


def test_valid_non_default_values_kept() -> None:
    values = {"timezone": "Asia/Tokyo", "quiet_hours": ("22:00", "08:00"), "digest_at": "09:00",
              "remind_after_hours": 1, "remind_max_count": 0, "review_daily_cap": 0}
    s = _build(**values)
    assert {k: getattr(s, k) for k in values} == values


@pytest.mark.parametrize(("value", "expected"), [("00:00", (0, 0)), (" 23:59 ", (23, 59)), ("07:05", (7, 5))])
def test_parse_hhmm_valid(value: str, expected: tuple[int, int]) -> None:
    assert parse_hhmm(value) == expected


@pytest.mark.parametrize("value", ["7:05", "7:5x", "25:99", "24:00", "07:60", "0700", ""])
def test_parse_hhmm_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        parse_hhmm(value)


@pytest.mark.parametrize("zone", ["Asia/Tokyo", "UTC"])
def test_local_tz_follows_settings(zone: str) -> None:
    set_settings(_build(timezone=zone))
    try:
        assert local_tz() == ZoneInfo(zone)
    finally:
        set_settings(None)


def test_executor_exists_must_be_callable() -> None:
    with pytest.raises(InvalidSettingsError) as ei:
        Settings(state_dir=Path("."), project_id=None, executor_exists="no")  # type: ignore[arg-type]
    assert ei.value.details["field"] == "executor_exists" and ei.value.hint


@pytest.mark.parametrize("field", ["executor_kinds", "probes"])
def test_mapping_fields_must_be_mappings(field: str) -> None:
    with pytest.raises(InvalidSettingsError) as ei:
        _build(**{field: [1]})
    assert ei.value.details["field"] == field and ei.value.hint


def test_executor_kinds_values_must_be_executor_kind() -> None:
    with pytest.raises(InvalidSettingsError) as ei:
        _build(executor_kinds={"k": object()})
    assert ei.value.details["field"] == "executor_kinds" and ei.value.details["key"] == "k"


def test_probe_values_must_be_callable() -> None:
    with pytest.raises(InvalidSettingsError) as ei:
        _build(probes={"mine": 3})
    assert ei.value.details["field"] == "probes" and ei.value.details["key"] == "mine"
