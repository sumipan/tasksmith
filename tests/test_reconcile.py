"""Reconcile classification. See issue #7527 AC4–AC5."""

from __future__ import annotations

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes, update_meta_field
from tasksmith.execution import set_executor
from tasksmith.language import LanguagePack
from tasksmith.language_en import EN
from tasksmith.model import OwnerType, PipelineState
from tasksmith.reconcile import reconcile
from tasksmith.runtime import set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.transition import pipeline_status_comment, transition_task


def _ready_human_body(objective: str = "Work", *, depends: str | None = None) -> str:
    body = build_controlled_notes(
        objective=objective,
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Deliver docs/report.md"],
    )
    if depends:
        body = update_meta_field(body, "depends_on", depends, create=True)
    return body


@pytest.fixture
def orchestration_env(tmp_path, monkeypatch):
    """Install a local store and settings; clear overrides after the test."""
    store_root = tmp_path / "store"
    state_dir = tmp_path / "state"
    store = LocalTaskStore(store_root)
    set_task_store(store)
    set_settings(
        Settings(
            state_dir=state_dir,
            project_id=None,
            executor_exists=lambda name: name == "demo",
        )
    )
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    yield store
    set_task_store(None)
    set_settings(None)
    set_executor(None)


def test_reconcile_respects_depends_on_chain(orchestration_env) -> None:
    """Refs: #7527 AC4."""
    store = orchestration_env
    gid_a = store.create_task("A", body=_ready_human_body("A"))
    gid_b = store.create_task(
        "B",
        body=_ready_human_body("B", depends=gid_a),
    )

    r1 = reconcile()
    assert [n.task_gid for n in r1.ready] == [gid_a]
    assert any(n.task_gid == gid_b for n in r1.blocked)

    transition_task(gid_a, state=PipelineState.DONE, actor="test", execution_id="e1")
    r2 = reconcile()
    assert [n.task_gid for n in r2.ready] == [gid_b]


def test_reconcile_detects_dependency_cycle(orchestration_env) -> None:
    """Refs: #7527 AC5."""
    store = orchestration_env
    gid_a = store.create_task("A", body=_ready_human_body("A"))
    gid_b = store.create_task("B", body=_ready_human_body("B"))
    store.update_task(
        gid_a,
        body=update_meta_field(store.get_task(gid_a)["body"], "depends_on", gid_b, create=True),
    )
    store.update_task(
        gid_b,
        body=update_meta_field(store.get_task(gid_b)["body"], "depends_on", gid_a, create=True),
    )

    r = reconcile()
    assert r.ready == []
    blocked = {n.task_gid for n in r.blocked}
    assert gid_a in blocked and gid_b in blocked


def _language_without_waiting_external(monkeypatch) -> LanguagePack:
    messages = {k: v for k, v in EN.messages.items() if k != "reconcile.waiting_external"}
    pack = LanguagePack(
        headings=EN.headings,
        original_notes_heading=EN.original_notes_heading,
        meta_tip=EN.meta_tip,
        messages=messages,
        violations=EN.violations,
        word_lists=EN.word_lists,
        prompts=EN.prompts,
    )
    monkeypatch.setattr("tasksmith.reconcile.language", lambda: pack)
    return pack


def _external_ready_body() -> str:
    return build_controlled_notes(
        objective="wait on vendor",
        owner=OwnerType.EXTERNAL,
        state=PipelineState.READY,
        flow="dag",
    )


def test_reconcile_raises_on_missing_language_key(orchestration_env, monkeypatch) -> None:
    """Refs: #8656 AC1."""
    _language_without_waiting_external(monkeypatch)
    store = orchestration_env
    store.create_task("external gate", body=_external_ready_body())
    with pytest.raises(KeyError, match="reconcile.waiting_external"):
        reconcile()


def test_reconcile_resolves_dependency_outside_listing(orchestration_env) -> None:
    """Refs: #8656 AC10."""
    store = orchestration_env
    set_settings(
        Settings(
            state_dir=store._root.parent / "state",
            project_id="proj-b",
            executor_exists=lambda name: name == "demo",
        )
    )
    done_body = build_controlled_notes(
        objective="done dep",
        owner=OwnerType.HUMAN,
        state=PipelineState.DONE,
        flow="dag",
    )
    dep_gid = store.create_task("dep", body=done_body, project_gid="proj-a")
    store.update_task(dep_gid, completed=True)
    child_gid = store.create_task(
        "child",
        body=_ready_human_body("child", depends=dep_gid),
        project_gid="proj-b",
    )
    result = reconcile()
    assert child_gid in [n.task_gid for n in result.ready]

    missing = "999991"
    blocked_gid = store.create_task(
        "blocked child",
        body=_ready_human_body("blocked", depends=missing),
        project_gid="proj-b",
    )
    result2 = reconcile()
    blocked = [n for n in result2.blocked if n.task_gid == blocked_gid]
    assert blocked
    assert missing in blocked[0].reason
    assert blocked_gid not in [n.task_gid for n in result2.ready]
    set_settings(
        Settings(
            state_dir=store._root.parent / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
        )
    )


def test_overdue_uses_settings_timezone_today(
    orchestration_env, monkeypatch
) -> None:
    """Refs: #8658 AC8."""
    from datetime import datetime, timezone

    store = orchestration_env
    today = "2026-12-03"
    body = build_controlled_notes(
        objective="due",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
    )
    store.create_task("due task", body=body, due_on=today)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = datetime(2026, 12, 3, 15, 30, tzinfo=timezone.utc)
            if tz is None:
                return base
            return base.astimezone(tz)

    monkeypatch.setattr("tasksmith.settings.datetime", _FixedDatetime)
    set_settings(
        Settings(
            state_dir=store._root.parent / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            timezone="Asia/Tokyo",
        )
    )
    tokyo = reconcile()
    overdue_tokyo = {n.task_gid for n in tokyo.overdue}

    set_settings(
        Settings(
            state_dir=store._root.parent / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            timezone="UTC",
        )
    )
    utc = reconcile()
    overdue_utc = {n.task_gid for n in utc.overdue}
    assert overdue_tokyo
    assert not overdue_utc


def test_reconcile_ignores_marker_text_inside_a_sentence(orchestration_env) -> None:
    """Refs: #9810 AC1."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="wait",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
        acceptance=["Deliver docs/report.md"],
    )
    gid = store.create_task("wait", body=body)
    store.add_comment(gid, "write PIPELINE_STATUS: WAITING_HUMAN here")
    wh = [n for n in reconcile().waiting_human if n.task_gid == gid]
    assert len(wh) == 1
    assert "waiting since=" not in wh[0].reason


def test_reconcile_reads_waiting_since_past_reminder_comment(orchestration_env) -> None:
    """Refs: #9810 AC4."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="wait",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
        acceptance=["Deliver docs/report.md"],
    )
    gid = store.create_task("wait", body=body)
    store.add_comment(
        gid,
        pipeline_status_comment(
            state=PipelineState.WAITING_HUMAN,
            actor="tasksmith-request-human",
            execution_id="e-wait",
            detail="waiting on human",
        ),
    )
    waiting_story = store.get_task_stories(gid)[-1]
    store.add_comment(
        gid,
        "reminder\n\nPIPELINE_STATUS: REMINDED\n_reminded_count: 1\n"
        "ACTOR: tasksmith-tick\nEXECUTION_ID: e-remind",
    )
    wh = [n for n in reconcile().waiting_human if n.task_gid == gid]
    assert len(wh) == 1
    assert f"waiting since={waiting_story['created_at']}" in wh[0].reason
