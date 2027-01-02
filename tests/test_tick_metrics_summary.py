"""Behavior of ``aggregate_metrics`` and ``format_metrics_text`` over a JSONL file under ``tmp_path``."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

import tasksmith.human
from tasksmith import pending, runtime
from tasksmith.body import build_controlled_notes, update_meta_field
from tasksmith.human import record_human_reply
from tasksmith.local import LocalTaskStore
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import aggregate_metrics, format_metrics_text, tick

NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def _settings(tmp_path: Path):
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id="p1",
            executor_exists=lambda _n: True,
            timezone="UTC",
        )
    )
    try:
        yield
    finally:
        runtime.set_task_store(None)
        set_settings(None)


def _write(path: Path, lines: list[object]) -> Path:
    with path.open("w", encoding="utf-8") as fh:
        for line in lines:
            fh.write(line if isinstance(line, str) else json.dumps(line))
            fh.write("\n")
    return path


def _tick(ts: str, status: str = "ENQUEUED", **extra: object) -> dict[str, object]:
    return {"kind": "tasksmith_tick", "timestamp": ts, "status": status, **extra}


def test_only_records_within_days_are_counted(tmp_path) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [
            _tick("2026-01-09T12:00:00Z"),
            _tick("2026-01-04T12:00:00+00:00"),
            _tick("2026-01-02T12:00:00Z"),  # older than 7 days
            {"kind": "tasksmith_human_reply", "timestamp": "2026-01-09T00:00:00Z", "decision": "unclear"},
            {"kind": "tasksmith_human_reply", "timestamp": "2025-12-01T00:00:00Z", "decision": "ok"},
            {
                "kind": "tasksmith_template_tick",
                "timestamp": "2026-01-08T00:00:00Z",
                "created_count": 2,
                "error_count": 1,
            },
        ],
    )

    summary = aggregate_metrics(path, days=7, now=NOW)

    assert summary["period_days"] == 7
    assert summary["tick_count"] == 2
    assert summary["human_reply_count"] == 1
    assert summary["human_reply_decisions"] == {"unclear": 1}
    assert summary["unclear_rate"] == 1.0
    assert summary["template_tick"] == {"count": 1, "created_total": 2, "error_total": 1}


def test_narrower_window_drops_older_records(tmp_path) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [_tick("2026-01-09T12:00:00Z"), _tick("2026-01-04T12:00:00Z")],
    )

    assert aggregate_metrics(path, days=30, now=NOW)["tick_count"] == 2
    assert aggregate_metrics(path, days=2, now=NOW)["tick_count"] == 1


def test_malformed_lines_are_skipped_without_raising(tmp_path) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [
            "{not json",
            "[1, 2, 3]",
            "42",
            {"kind": "tasksmith_tick", "status": "ENQUEUED"},
            {"kind": "tasksmith_tick", "timestamp": "garbage"},
            "",
            _tick("2026-01-09T12:00:00Z"),
        ],
    )

    summary = aggregate_metrics(path, days=7, now=NOW)

    assert summary["tick_count"] == 1
    assert summary["tick_status"] == {"ENQUEUED": 1}


def test_tick_gaps_status_and_percentiles(tmp_path) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [
            _tick("2026-01-09T10:00:00Z", "ENQUEUED", elapsed_seconds=1.0, counts={"review": 2}),
            _tick("2026-01-09T10:05:00Z", "NOOP", elapsed_seconds=3.0, counts={"review": 5}),
            _tick("2026-01-09T11:05:00Z", "NOOP", elapsed_seconds=2.0, counts={"review": 1}),
        ],
    )

    summary = aggregate_metrics(path, days=7, now=NOW)

    assert summary["tick_status"] == {"ENQUEUED": 1, "NOOP": 2}
    assert summary["tick_gaps"] == [
        {"start": "2026-01-09T10:05:00Z", "end": "2026-01-09T11:05:00Z", "gap_minutes": 60}
    ]
    assert summary["tick_elapsed_p50"] == 2.0
    assert summary["tick_elapsed_p95"] == 3.0
    assert summary["review_daily_max"] == {"2026-01-09": 5}


def test_missing_file_gives_empty_summary(tmp_path) -> None:
    summary = aggregate_metrics(tmp_path / "absent.jsonl", days=7, now=NOW)

    assert summary["tick_count"] == 0
    assert summary["tick_gaps"] == []
    assert summary["tick_status"] == {}
    assert summary["tick_elapsed_p50"] is None


def test_format_populated_summary(tmp_path) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [
            _tick("2026-01-09T10:00:00Z", "ENQUEUED", elapsed_seconds=1.0, counts={"review": 2}),
            _tick("2026-01-09T11:00:00Z", "NOOP", elapsed_seconds=3.0, counts={"review": 1}),
            {"kind": "tasksmith_human_reply", "timestamp": "2026-01-09T00:00:00Z", "decision": "ok"},
            {
                "kind": "tasksmith_template_tick",
                "timestamp": "2026-01-08T00:00:00Z",
                "created_count": 4,
                "error_count": 1,
            },
        ],
    )

    lines = format_metrics_text(aggregate_metrics(path, days=7, now=NOW)).splitlines()

    assert "period_days: 7" in lines
    assert "tick_count: 2" in lines
    assert "  ENQUEUED: 1" in lines
    assert "  NOOP: 1" in lines
    assert "  2026-01-09T10:00:00Z → 2026-01-09T11:00:00Z (60 min)" in lines
    assert "human_reply_count: 1" in lines
    assert "  ok: 1" in lines
    assert "  2026-01-09: 2" in lines
    assert "template_tick: count=1 created_total=4 error_total=1" in lines
    assert "  (none)" not in lines


def test_format_empty_summary_uses_none_placeholders(tmp_path) -> None:
    text = format_metrics_text(aggregate_metrics(tmp_path / "absent.jsonl", days=3, now=NOW))
    lines = text.splitlines()

    assert "period_days: 3" in lines
    assert "tick_count: 0" in lines
    assert lines[lines.index("tick_gaps:") + 1] == "  (none)"
    assert lines[lines.index("review_daily_max:") + 1] == "  (none)"
    assert "template_tick: count=0 created_total=0 error_total=0" in lines


def test_non_numeric_values_log_one_warning_and_count_as_zero(tmp_path, caplog) -> None:
    path = _write(
        tmp_path / "metrics.jsonl",
        [
            _tick("2026-01-09T12:00:00Z", counts={"review": "x"}),
            {
                "kind": "tasksmith_template_tick",
                "timestamp": "2026-01-09T12:00:00Z",
                "created_count": "y",
            },
            {
                "kind": "tasksmith_template_tick",
                "timestamp": "2026-01-09T13:00:00Z",
                "created_count": 2,
                "error_count": None,
            },
        ],
    )

    with caplog.at_level("WARNING", logger="tasksmith"):
        summary = aggregate_metrics(path, days=7, now=NOW)

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    text = warnings[0].getMessage()
    assert str(path) in text
    assert "counts.review=1" in text
    assert "created_count=1" in text
    assert "error_count" not in text
    assert summary["review_daily_max"] == {"2026-01-09": 0}
    assert summary["template_tick"] == {"count": 2, "created_total": 2, "error_total": 0}


class _FakeThinker:
    def ask(self, *_a: object, **_k: object) -> str:
        return json.dumps({"decision": "approve"})


def test_round_trip_metrics_records(tmp_path, monkeypatch) -> None:
    store = LocalTaskStore(tmp_path / "tasks")
    runtime.set_task_store(store)
    body = build_controlled_notes(objective="x", acceptance=["a"], owner="HUMAN", state="REVIEW")
    store.create_task("review", project_gid="p1", body=body)
    waiting = build_controlled_notes(objective="x", acceptance=["a"], owner="HUMAN", state="WAITING_HUMAN")
    waiting = update_meta_field(waiting, "_request_id", "r1", create=True)
    gid = store.create_task("waiting", project_gid="p1", body=waiting)
    pending.register("ref", f"tasksmith:{gid}")

    m = tmp_path / "metrics.jsonl"
    result = tick("p1", metrics_path=m)
    monkeypatch.setattr(tasksmith.human, "thinker", lambda: _FakeThinker())
    record_human_reply(gid, "ok", ref="ref", metrics_path=m)

    summary = aggregate_metrics(m)
    assert summary["tick_count"] == 1
    assert summary["tick_status"] == {result.status.value: 1}
    assert summary["tick_elapsed_p50"] is not None
    assert list(summary["review_daily_max"].values()) == [1]
    assert summary["human_reply_count"] == 1
    assert summary["human_reply_decisions"] == {"approve": 1}
