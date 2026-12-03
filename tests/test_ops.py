"""Task ops lifecycle. Refs: issue #8650 AC3–AC4."""

from __future__ import annotations

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes, update_meta_field
from tasksmith.model import OwnerType, PipelineState
from tasksmith.ops import cancel, done, reopen, show
from tasksmith.runtime import set_task_store
from tasksmith.transition import transition_task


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
