from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

import pytest

from tasksmith._dates import (
    DATE_PATTERN,
    DATE_RE,
    format_date,
    format_local_minute,
    format_offset_seconds,
    format_timestamp,
    format_utc_compact,
    format_utc_date,
    format_utc_z,
    parse_date,
    parse_timestamp,
)
from tasksmith.schemas import get_schema


def _patterns(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern":
                found.append(value)
            else:
                found.extend(_patterns(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_patterns(item))
    return found


def test_matches_iso_date() -> None:
    assert DATE_RE.match("2026-01-02")


@pytest.mark.parametrize("value", ["2026-1-2", "2026-01-02T00:00", ""])
def test_rejects_non_dates(value: str) -> None:
    assert not DATE_RE.match(value)


def test_schema_patterns_are_date_pattern() -> None:
    for name in ("intake-items", "human-reply"):
        patterns = _patterns(get_schema(name))
        assert patterns
        assert all(p == DATE_PATTERN == r"^\d{4}-\d{2}-\d{2}$" for p in patterns)



_JST = timezone(timedelta(hours=9))
_M = datetime(2026, 3, 4, 23, 45, 59, tzinfo=_JST)
_M_US = datetime(2026, 3, 4, 23, 45, 59, 123456, tzinfo=_JST)


def test_format_date_matches_isoformat() -> None:
    d = date(2026, 3, 4)
    assert format_date(d) == d.isoformat() == "2026-03-04"


def test_parse_date_matches_fromisoformat() -> None:
    assert parse_date("2026-03-04") == date.fromisoformat("2026-03-04")


def test_format_utc_date() -> None:
    assert format_utc_date(_M) == _M.astimezone(timezone.utc).strftime("%Y-%m-%d")
    assert format_utc_date(_M) == "2026-03-04"


def test_format_utc_z() -> None:
    assert format_utc_z(_M) == _M.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert format_utc_z(_M) == "2026-03-04T14:45:59Z"


def test_format_utc_compact() -> None:
    assert format_utc_compact(_M) == _M.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    assert format_utc_compact(_M) == "20260304T144559Z"


def test_format_local_minute() -> None:
    expected = _M_US.astimezone(_JST).replace(second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M")
    assert format_local_minute(_M_US, _JST) == expected == "2026-03-04T23:45"


def test_format_offset_seconds() -> None:
    assert format_offset_seconds(_M_US, _JST) == _M_US.astimezone(_JST).isoformat(timespec="seconds")
    assert format_offset_seconds(_M_US, _JST) == "2026-03-04T23:45:59+09:00"


def test_format_timestamp_keeps_microseconds() -> None:
    assert format_timestamp(_M_US) == _M_US.isoformat() == "2026-03-04T23:45:59.123456+09:00"


def test_round_trip_date() -> None:
    d = date(2026, 3, 4)
    assert parse_date(format_date(d)) == d


def test_round_trip_utc_z() -> None:
    assert parse_timestamp(format_utc_z(_M)) == _M


def test_round_trip_offset_seconds() -> None:
    assert parse_timestamp(format_offset_seconds(_M, _JST)) == _M


def test_round_trip_local_minute() -> None:
    parsed = parse_timestamp(format_local_minute(_M, _JST), naive_tz=_JST)
    assert parsed == _M.replace(second=0)


def test_parse_timestamp_naive_stays_naive_without_naive_tz() -> None:
    assert parse_timestamp("2026-03-04T10:00").tzinfo is None


def test_parse_timestamp_applies_naive_tz() -> None:
    assert parse_timestamp("2026-03-04T10:00", naive_tz=_JST) == datetime(2026, 3, 4, 10, tzinfo=_JST)


def test_parse_timestamp_leaves_aware_unchanged() -> None:
    got = parse_timestamp("2026-03-04T10:00:00+00:00", naive_tz=_JST)
    assert got == datetime(2026, 3, 4, 10, tzinfo=timezone.utc)
    assert got.utcoffset() == timedelta(0)


def test_parse_timestamp_error_passes_through() -> None:
    with pytest.raises(ValueError) as expected:
        datetime.fromisoformat("nope")
    with pytest.raises(ValueError) as got:
        parse_timestamp("nope")
    assert str(got.value) == str(expected.value)
