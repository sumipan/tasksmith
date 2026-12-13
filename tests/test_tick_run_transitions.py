"""Tick paths that close RUNNING work via run-end transitions. Refs: #9813."""

from __future__ import annotations

import pytest
from ghdag.io.done import mark_done

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections
from tasksmith.execution import set_executor
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import _control_meta_digest, finish_node, tick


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


def _done_child_body() -> str:
    return build_controlled_notes(
        objective="Child done",
        owner=OwnerType.HUMAN,
        state=PipelineState.DONE,
        flow="dag",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )


def test_tick_completes_running_parent_when_children_are_done(orchestration_env) -> None:
    """Refs: #9813 AC5."""
    store = orchestration_env
    project_gid = "proj"
    parent_body = build_controlled_notes(
        objective="Parent run",
        owner=OwnerType.HUMAN,
        state=PipelineState.RUNNING,
        flow="dag",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    parent_gid = store.create_task("Parent", project_gid=project_gid, body=parent_body)
    child_gid = store.create_subtask(
        parent_gid, "Child", project_gid=project_gid, body=_done_child_body()
    )
    store.update_task(child_gid, completed=True)

    tick(project_gid)

    parent = store.get_task(parent_gid)
    secs = parse_sections(parent["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.DONE.value
    assert parent["completed"] is True


_JOB_UUID = "550e8400-e29b-41d4-a716-446655440099"


def test_finish_node_blocks_when_done_write_fails_midway(
    orchestration_env, tmp_path, monkeypatch
) -> None:
    """Refs: #9813 AC6."""
    store = orchestration_env
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    done_dir = jobs / "done"
    done_dir.mkdir()
    body = build_controlled_notes(
        objective="Run node",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("ai-node", body=body)
    sections = parse_sections(body)
    assert sections is not None
    digest = _control_meta_digest(sections)
    result_path = jobs / f"20260101000000-claude-result-{_JOB_UUID}.md"
    result_path.write_text("ok\nPIPELINE_STATUS: DONE\n", encoding="utf-8")
    mark_done(done_dir, _JOB_UUID, 0)

    original_add_comment = LocalTaskStore.add_comment
    boom_msg = "comment store unavailable"

    def _fail_done_comment(self, task_gid: str, text: str):  # type: ignore[no-untyped-def]
        if task_gid == gid and "PIPELINE_STATUS: DONE" in text:
            raise OSError(boom_msg)
        return original_add_comment(self, task_gid, text)

    monkeypatch.setattr(LocalTaskStore, "add_comment", _fail_done_comment)

    fr = finish_node(gid, result_path=result_path, meta_digest=digest)

    assert fr.status == "BLOCKED"
    assert boom_msg in fr.reason
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.BLOCKED.value
