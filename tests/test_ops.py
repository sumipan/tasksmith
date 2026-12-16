"""Task ops lifecycle. Refs: issue #8650 AC3–AC4."""

from __future__ import annotations

import pytest

from tasksmith import LocalTaskStore, pending
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.fields import apply, validate
from tasksmith.model import OwnerType, PipelineState
from tasksmith.ops import approve, cancel, done, list_tasks, reopen, show, update
from tasksmith.runtime import set_task_store
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings
from tasksmith.transition import transition_task


def _install_settings(tmp_path, *, timezone: str = "UTC") -> None:
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda name: True,
            timezone=timezone,
        )
    )


def _gates_settings(tmp_path) -> Settings:
    cfg, violations = sections_config_from_mapping(
        {
            "version": 1,
            "sections": [
                {"id": "inbox", "name": "Inbox", "default": True},
                {"id": "docs", "name": "Docs", "keywords": ["manual"]},
            ],
        }
    )
    assert cfg is not None and not violations
    return Settings(
        state_dir=tmp_path / "state",
        project_id=None,
        executor_exists=lambda _n: True,
        sections=cfg,
    )


def _review_ai_body(**extra: object) -> str:
    base = dict(
        objective="AI work",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    base.update(extra)
    body = build_controlled_notes(**base)
    return update_meta_field(body, "_review_requested", "2026-12-16T12:00:00+09:00", create=True)


def _human_ready_task(store: LocalTaskStore) -> str:
    body = build_controlled_notes(
        objective="ops task",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    return store.create_task("ops", body=body)


def test_done_marks_completed_and_rejects_running(tmp_path) -> None:
    """Refs: #8650 AC3."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    gid = _human_ready_task(store)
    out = done(gid, note="ship")
    assert out["state"] == PipelineState.DONE.value
    assert out["completed"] is True
    stories = store.get_task_stories(gid)
    assert any("ship" in (s.get("text") or "") for s in stories)

    running = store.create_task(
        "run",
        body=update_meta_field(
            build_controlled_notes(
                objective="run",
                owner=OwnerType.AI,
                state=PipelineState.RUNNING,
                flow="dag",
            ),
            "state",
            PipelineState.RUNNING.value,
        ),
    )
    with pytest.raises(ValueError):
        done(running)
    assert show(running)["state"] == PipelineState.RUNNING.value


def test_cancel_then_reopen_returns_to_ready(tmp_path) -> None:
    """Refs: #8650 AC4."""
    try:
        _install_settings(tmp_path)
        store = LocalTaskStore(tmp_path)
        set_task_store(store)
        gid = _human_ready_task(store)
        blocked = cancel(gid)
        assert blocked["state"] == PipelineState.BLOCKED.value
        ready = reopen(gid)
        assert ready["state"] == PipelineState.READY.value

        done_gid = _human_ready_task(store)
        transition_task(
            done_gid,
            state=PipelineState.DONE,
            actor="test",
            execution_id="t-1",
        )
        reopened = reopen(done_gid)
        assert reopened["state"] == PipelineState.READY.value
        assert reopened["completed"] is False
    finally:
        set_settings(None)


def test_list_tasks_overdue_returns_only_open_past_due_with_days(
    tmp_path, monkeypatch
) -> None:
    """Refs: #8928 AC1."""
    from datetime import datetime, timezone

    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    _install_settings(tmp_path, timezone="Asia/Tokyo")

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
            if tz is None:
                return base
            return base.astimezone(tz)

    monkeypatch.setattr("tasksmith.settings.datetime", _FixedDatetime)

    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gids = {}
    for name, due in [
        ("dec01", "2026-12-01"),
        ("dec05", "2026-12-05"),
        ("dec06", "2026-12-06"),
        ("nodue", None),
    ]:
        gids[name] = store.create_task(name, body=body, due_on=due)
    done_gid = store.create_task("done-dec01", body=body, due_on="2026-12-01")
    store.update_task(done_gid, completed=True)

    rows = list_tasks(overdue=True)
    assert [r["gid"] for r in rows] == [gids["dec01"], gids["dec05"]]
    by_gid = {r["gid"]: r for r in rows}
    assert by_gid[gids["dec01"]]["days_overdue"] == 5
    assert by_gid[gids["dec05"]]["days_overdue"] == 1


def test_list_tasks_days_overdue_is_none_for_today_and_no_due(
    tmp_path, monkeypatch
) -> None:
    """Refs: #8928 AC2."""
    from datetime import datetime, timezone

    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    _install_settings(tmp_path, timezone="Asia/Tokyo")

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)
            if tz is None:
                return base
            return base.astimezone(tz)

    monkeypatch.setattr("tasksmith.settings.datetime", _FixedDatetime)

    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    today_gid = store.create_task("today", body=body, due_on="2026-12-06")
    nodue_gid = store.create_task("nodue", body=body, due_on=None)

    rows = list_tasks()
    by_gid = {r["gid"]: r for r in rows}
    assert by_gid[today_gid]["days_overdue"] is None
    assert by_gid[nodue_gid]["days_overdue"] is None


def test_list_tasks_overdue_rejects_non_open_status(tmp_path) -> None:
    """Refs: #8928 AC3."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    _install_settings(tmp_path)
    with pytest.raises(ValueError, match="overdue requires status='open'"):
        list_tasks(overdue=True, status="done")
    with pytest.raises(ValueError, match="overdue requires status='open'"):
        list_tasks(overdue=True, status="all")


def test_list_tasks_overdue_uses_settings_timezone_today(
    tmp_path, monkeypatch
) -> None:
    """Refs: #8928 AC4."""
    from datetime import datetime, timezone

    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    _install_settings(tmp_path, timezone="Asia/Tokyo")

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 5, 15, 30, tzinfo=timezone.utc)
            if tz is None:
                return base
            return base.astimezone(tz)

    monkeypatch.setattr("tasksmith.settings.datetime", _FixedDatetime)

    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gid = store.create_task("due", body=body, due_on="2026-12-05")
    rows = list_tasks(overdue=True)
    assert len(rows) == 1
    assert rows[0]["gid"] == gid
    assert rows[0]["days_overdue"] == 1


def test_update_returns_changed_only(tmp_path) -> None:
    """Refs: #8911 AC5."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    gid = store.create_task("due", body=body, due_on="2026-12-04")
    out = update(gid, {"due_on": "2026-12-10"})
    assert out["changed"] == {
        "due_on": {"before": "2026-12-04", "after": "2026-12-10"}
    }


def test_list_tasks_executor_filter(tmp_path) -> None:
    """Refs: #8911 AC7."""
    from tasksmith.body import update_meta_field

    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    base = build_controlled_notes(
        objective="x",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
    )
    for name, executor in [
        ("a", "persona:alice"),
        ("b", "persona:bob"),
        ("c", "skill:demo"),
    ]:
        body = update_meta_field(base, "executor", executor)
        store.create_task(name, body=body)
    rows = list_tasks(executor="persona:alice", status="all")
    assert len(rows) == 1
    assert rows[0]["executor"] == "persona:alice"
    all_rows = list_tasks(status="all")
    assert len(all_rows) == 3
    assert all("executor" in r for r in all_rows)


def test_list_tasks_includes_not_before_from_meta(tmp_path) -> None:
    """Refs: #9772 AC9."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    nb = "2026-12-13T08:30:00+09:00"
    body = apply(
        build_controlled_notes(
            objective="x",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor="skill:demo",
        ),
        validate({"not_before": nb}, for_create=False, store=store),
    )[0]
    gid = store.create_task("with-nb", body=body)
    rows = list_tasks(status="all")
    row = next(r for r in rows if r["gid"] == gid)
    assert row["not_before"] == nb


def test_approve_review_task_moves_to_ready_and_clears_review_request(tmp_path) -> None:
    """Refs: #10143 AC1."""
    try:
        set_settings(_gates_settings(tmp_path))
        store = LocalTaskStore(tmp_path)
        set_task_store(store)
        gid = store.create_task("review", body=_review_ai_body())
        pending.register("ref-1", f"tasksmith:{gid}")
        out = approve(gid, note="ok")
        assert out["state"] == PipelineState.READY.value
        secs = parse_sections(store.get_task(gid)["body"])
        assert secs is not None
        assert parse_meta_field(secs, "_review_requested") is None
        assert pending.find_by_loop_id(f"tasksmith:{gid}") is None
    finally:
        set_settings(None)


def test_approve_rejects_design_violations_without_writing(tmp_path) -> None:
    """Refs: #10143 AC2."""
    try:
        set_settings(_gates_settings(tmp_path))
        store = LocalTaskStore(tmp_path)
        set_task_store(store)
        body = build_controlled_notes(
            objective="AI work",
            owner=OwnerType.AI,
            state=PipelineState.REVIEW,
            flow="dag",
        )
        gid = store.create_task("bad", body=body)
        stories_before = len(store.get_task_stories(gid))
        with pytest.raises(ValueError) as exc_info:
            approve(gid)
        msg = str(exc_info.value)
        assert "design_doc.executor_not_found" in msg
        assert "design_doc.deliverable_no_location" in msg
        assert show(gid)["state"] == PipelineState.REVIEW.value
        assert len(store.get_task_stories(gid)) == stories_before
    finally:
        set_settings(None)


def test_approve_rejects_non_review_states_and_keeps_ready(tmp_path) -> None:
    """Refs: #10143 AC3."""
    try:
        set_settings(_gates_settings(tmp_path))
        store = LocalTaskStore(tmp_path)
        set_task_store(store)
        for state in (
            PipelineState.DONE,
            PipelineState.BLOCKED,
            PipelineState.RUNNING,
            PipelineState.WAITING_HUMAN,
        ):
            body = build_controlled_notes(
                objective=f"task-{state.value}",
                owner=OwnerType.AI if state != PipelineState.WAITING_HUMAN else OwnerType.HUMAN,
                state=state,
                flow="dag",
            )
            if state == PipelineState.RUNNING:
                body = update_meta_field(body, "state", PipelineState.RUNNING.value)
            gid = store.create_task(state.value, body=body)
            stories_before = len(store.get_task_stories(gid))
            with pytest.raises(ValueError):
                approve(gid)
            assert show(gid)["state"] == state.value
            assert len(store.get_task_stories(gid)) == stories_before

        ready_gid = store.create_task("ready", body=_review_ai_body())
        transition_task(
            ready_gid,
            state=PipelineState.READY,
            actor="test",
            execution_id="t-ready",
        )
        stories_before = len(store.get_task_stories(ready_gid))
        out = approve(ready_gid)
        assert out["state"] == PipelineState.READY.value
        assert len(store.get_task_stories(ready_gid)) == stories_before
    finally:
        set_settings(None)
