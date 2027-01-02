from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import pytest

from tasksmith.external import ExternalValueError, parse_check_at
from tasksmith.frontend import CliError, filter_tag_groups
from tasksmith.human import _parse_iso_utc
from tasksmith.settings import Settings, set_settings
from tasksmith.tags import TagGroup
from tasksmith.tick import _parse_metrics_timestamp

UTC = timezone.utc
JST = timezone(timedelta(hours=9))


@pytest.fixture(autouse=True)
def _tokyo(tmp_path) -> Iterator[None]:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda _: True, timezone="Asia/Tokyo"))
    yield
    set_settings(None)


def test_parse_iso_utc() -> None:
    assert _parse_iso_utc("2026-01-02T09:00:00Z") == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)
    assert _parse_iso_utc("2026-01-02T09:00:00+09:00") == datetime(2026, 1, 2, 0, 0, tzinfo=UTC)
    assert _parse_iso_utc("2026-01-02T09:00:00") == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)
    assert _parse_iso_utc("broken") is None


def test_parse_metrics_timestamp() -> None:
    assert _parse_metrics_timestamp("2026-01-02T09:00:00Z") == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)
    assert _parse_metrics_timestamp("2026-01-02T09:00:00+09:00") == datetime(2026, 1, 2, 9, 0, tzinfo=JST)
    naive = _parse_metrics_timestamp("2026-01-02T09:00:00")
    assert naive == datetime(2026, 1, 2, 9, 0)
    assert naive is not None and naive.tzinfo is None
    assert _parse_metrics_timestamp("broken") is None


def test_parse_check_at() -> None:
    assert parse_check_at("2026-01-02T09:00Z") == datetime(2026, 1, 2, 9, 0, tzinfo=UTC)
    assert parse_check_at("2026-01-02T09:00+09:00") == datetime(2026, 1, 2, 9, 0, tzinfo=JST)
    local = parse_check_at("2026-01-02T09:00")
    assert local == datetime(2026, 1, 2, 9, 0, tzinfo=JST)
    with pytest.raises(ExternalValueError):
        parse_check_at("broken")


def test_parse_check_at_with_offset_needs_no_settings() -> None:
    set_settings(None)
    expected = {
        "2026-01-02T09:00+00:00": datetime(2026, 1, 2, 9, 0, tzinfo=UTC),
        "2026-01-02T09:00Z": datetime(2026, 1, 2, 9, 0, tzinfo=UTC),
        "2026-01-02T09:00+09:00": datetime(2026, 1, 2, 9, 0, tzinfo=JST),
    }
    for raw, want in expected.items():
        got = parse_check_at(raw)
        assert got == want
        assert got.utcoffset() is not None


def test_parse_check_at_without_offset_uses_settings_timezone() -> None:
    got = parse_check_at("2026-01-02T09:00")
    assert got == datetime(2026, 1, 2, 9, 0, tzinfo=JST)
    assert got.utcoffset() == timedelta(hours=9)


def _finished(at: str) -> list[TagGroup]:
    return [TagGroup(tag="t", open=[], done=[], finished=True, finished_at=at)]


def _kept(at: str, since: str) -> bool:
    return bool(filter_tag_groups(_finished(at), since, None))


def test_parse_instant_through_filter_tag_groups() -> None:
    # Z and +09:00 denote instants; a value without an offset is read as UTC.
    assert _kept("2026-01-02T09:00:00Z", "2026-01-02T08:59:00Z")
    assert not _kept("2026-01-02T09:00:00Z", "2026-01-02T09:01:00Z")
    assert _kept("2026-01-02T09:00:00+09:00", "2026-01-02T00:00:00Z")
    assert not _kept("2026-01-02T09:00:00+09:00", "2026-01-02T00:01:00Z")
    assert _kept("2026-01-02T09:00:00", "2026-01-02T09:00:00Z")
    assert not _kept("2026-01-02T09:00:00", "2026-01-02T09:01:00Z")
    with pytest.raises(CliError):
        filter_tag_groups(_finished("2026-01-02T09:00:00Z"), "broken", None)
