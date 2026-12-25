"""The due-date check of a human reply judges "today" in Settings.timezone."""

from datetime import date, datetime, timezone

import pytest

import tasksmith.settings as settings_mod
from tasksmith.human import collect_human_reply_violations
from tasksmith.language import language
from tasksmith.settings import Settings, set_settings

_FIXED_UTC = datetime(2030, 1, 1, 20, 0, tzinfo=timezone.utc)


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _FIXED_UTC.astimezone(tz) if tz is not None else _FIXED_UTC


@pytest.fixture(autouse=True)
def _tokyo_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_mod, "datetime", _FixedDatetime)
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda *_: True,
            timezone="Asia/Tokyo",
        )
    )
    yield
    set_settings(None)


def _check(due_on, **kwargs):
    return collect_human_reply_violations(
        {"decision": "defer", "due_on": due_on}, choices=[], **kwargs
    )


def test_omitted_today_uses_configured_timezone():
    msg = language().violations["human_reply.due_on_future"]
    assert msg in _check("2030-01-02")
    assert msg not in _check("2030-01-03")
    assert _check("2030-01-03") == []


def test_explicit_today_is_unchanged():
    msg = language().violations["human_reply.due_on_future"]
    assert _check("2030-01-02", today=date(2030, 1, 1)) == []
    assert msg in _check("2030-01-01", today=date(2030, 1, 1))
