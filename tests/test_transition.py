"""State transitions. See issue #7527 AC2–AC3."""

from __future__ import annotations

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    serialize_sections,
    update_meta_field,
)
from tasksmith.execution import set_executor
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_task_store
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings
from tasksmith.transition import (
    finish_running_task,
    parse_pipeline_status,
    pipeline_status_comment,
    transition_task,
)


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


def test_transition_running_and_done_round_trip(orchestration_env) -> None:
    """Refs: #7527 AC2."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
    )
    gid = store.create_task("Ship", body=body)
    assert (
        transition_task(gid, state=PipelineState.RUNNING, actor="test", execution_id="e1")
        == PipelineState.RUNNING
    )
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: RUNNING" in secs["control"]
    stories = store.get_task_stories(gid)
    assert any("PIPELINE_STATUS: RUNNING" in s.get("text", "") for s in stories)

    finish_running_task(gid, state=PipelineState.DONE, actor="test", execution_id="e2")
    assert store.get_task(gid)["completed"] is True


def test_transition_ready_stays_review_when_gate_fails(orchestration_env) -> None:
    """Refs: #7527 AC3."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=PipelineState.REVIEW,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
    )
    sections = parse_sections(body)
    assert sections is not None
    sections["acceptance"] = ""
    body = serialize_sections(sections)
    gid = store.create_task("Gate", body=body)

    got = transition_task(gid, state=PipelineState.READY, actor="test", execution_id="e1")
    assert got == PipelineState.REVIEW
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]


def test_pipeline_status_comment_round_trips_when_detail_has_marker_line() -> None:
    """Refs: #9810 AC2."""
    text = pipeline_status_comment(
        state=PipelineState.REVIEW,
        actor="test",
        execution_id="e1",
        detail="log\nPIPELINE_STATUS: DONE",
    )
    mark = parse_pipeline_status(text)
    assert mark is not None
    assert mark.state == PipelineState.REVIEW
    assert mark.detail == "log\nPIPELINE_STATUS: DONE"


def test_transition_task_rejects_running_to_done(orchestration_env) -> None:
    """Refs: #9813 AC1."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=PipelineState.RUNNING,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
    )
    gid = store.create_task("Running", body=body)
    stories_before = len(store.get_task_stories(gid))

    with pytest.raises(ValueError, match=r"RUNNING -> DONE"):
        transition_task(gid, state=PipelineState.DONE, actor="test", execution_id="e1")

    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: RUNNING" in secs["control"]
    assert task["completed"] is False
    assert len(store.get_task_stories(gid)) == stories_before


def test_transition_task_rejects_normalized(orchestration_env) -> None:
    """Refs: #9813 AC4."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
    )
    gid = store.create_task("Ready", body=body)

    with pytest.raises(ValueError, match=r"READY -> NORMALIZED"):
        transition_task(gid, state=PipelineState.NORMALIZED, actor="test", execution_id="e1")


@pytest.mark.parametrize(
    ("from_state", "to_state"),
    [
        (PipelineState.READY, PipelineState.RUNNING),
        (PipelineState.READY, PipelineState.WAITING_HUMAN),
        (PipelineState.READY, PipelineState.REVIEW),
        (PipelineState.READY, PipelineState.DONE),
        (PipelineState.READY, PipelineState.BLOCKED),
        (PipelineState.RUNNING, PipelineState.REVIEW),
        (PipelineState.RUNNING, PipelineState.BLOCKED),
        (PipelineState.WAITING_HUMAN, PipelineState.READY),
        (PipelineState.WAITING_HUMAN, PipelineState.REVIEW),
        (PipelineState.WAITING_HUMAN, PipelineState.DONE),
        (PipelineState.WAITING_HUMAN, PipelineState.BLOCKED),
        (PipelineState.REVIEW, PipelineState.READY),
        (PipelineState.REVIEW, PipelineState.REVIEW),
        (PipelineState.REVIEW, PipelineState.DONE),
        (PipelineState.REVIEW, PipelineState.BLOCKED),
        (PipelineState.BLOCKED, PipelineState.READY),
        (PipelineState.BLOCKED, PipelineState.DONE),
        (PipelineState.BLOCKED, PipelineState.BLOCKED),
        (PipelineState.DONE, PipelineState.READY),
        (PipelineState.DONE, PipelineState.REVIEW),
    ],
)
def test_transition_task_keeps_current_transitions(
    orchestration_env, from_state: PipelineState, to_state: PipelineState
) -> None:
    """Refs: #9813 AC2."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=from_state,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
        deliverables="- docs/report.md",
    )
    gid = store.create_task("Node", body=body)
    got = transition_task(gid, state=to_state, actor="test", execution_id="e1")
    assert got == to_state
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and f"state: {to_state.value}" in secs["control"]


def _section_settings(tmp_path) -> tuple:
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
        executor_exists=lambda name: name == "demo",
        sections=cfg,
    )


def test_transition_ready_stays_review_for_unknown_section(orchestration_env, tmp_path) -> None:
    """Refs: #9832 AC3."""
    store = orchestration_env
    set_settings(_section_settings(tmp_path))
    body = build_controlled_notes(
        objective="Ship it",
        owner=OwnerType.HUMAN,
        state=PipelineState.REVIEW,
        flow="dag",
        acceptance=["The report is saved at docs/report.md"],
    )
    body = update_meta_field(body, "section", "nowhere", create=True)
    gid = store.create_task("Gate", body=body)
    assert transition_task(gid, state=PipelineState.READY, actor="test", execution_id="e1") == (
        PipelineState.REVIEW
    )


def test_transition_ready_allows_human_subtask_without_section(orchestration_env, tmp_path) -> None:
    """Refs: #9832 AC4."""
    store = orchestration_env
    set_settings(_section_settings(tmp_path))
    parent_body = build_controlled_notes(
        objective="Parent",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Save output to docs/parent.md"],
    )
    parent_body = update_meta_field(parent_body, "section", "docs", create=True)
    parent_gid = store.create_task("Parent", body=parent_body)
    sub_body = build_controlled_notes(
        objective="Sub work",
        owner=OwnerType.HUMAN,
        state=PipelineState.REVIEW,
        flow="dag",
        acceptance=["Save output to docs/sub.md"],
    )
    sub_gid = store.create_subtask(parent_gid, "Sub", body=sub_body)
    assert transition_task(sub_gid, state=PipelineState.READY, actor="test", execution_id="e1") == (
        PipelineState.READY
    )
    secs = parse_sections(store.get_task(sub_gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "section") is None
