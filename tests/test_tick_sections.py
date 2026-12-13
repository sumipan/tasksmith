"""Tick section gates and assign_sections ordering. Refs: #9832."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.execution import set_executor
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_human_channel, set_task_store
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import tick


@dataclass
class RecordingExecutor:
    submits: list[tuple[str, str, str, str]] = field(default_factory=list)

    def used(self, idempotency_key: str) -> bool:
        del idempotency_key
        return False

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        self.submits.append((task_id, prompt, idempotency_key, meta_digest))
        return "job-uuid"

    def failure(self, idempotency_key: str) -> str | None:
        del idempotency_key
        return None


class TickHumanChannel:
    def ask(self, text: str) -> str:
        del text
        return "1"

    def follow_up(self, ref: str, text: str) -> None:
        del ref, text

    def announce(self, text: str) -> None:
        del text

    def link(self, ref: str) -> str | None:
        del ref
        return None


def _sections_settings(state_dir) -> Settings:
    cfg, violations = sections_config_from_mapping(
        {
            "version": 1,
            "project_gid": "local",
            "sections": [
                {"id": "inbox", "gid": "g-inbox", "name": "Inbox", "default": True},
                {"id": "docs", "gid": "g-docs", "name": "Docs", "keywords": ["manual"]},
            ],
        }
    )
    assert cfg is not None and not violations
    return Settings(
        state_dir=state_dir,
        project_id=None,
        executor_exists=lambda name: name == "demo",
        request_channel_id="local-file",
        sections=cfg,
    )


def _ai_ready_body() -> str:
    return build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )


@pytest.fixture
def sections_tick_env(tmp_path, monkeypatch):
    store_root = tmp_path / "store"
    state_dir = tmp_path / "state"
    store = LocalTaskStore(store_root)
    set_task_store(store)
    set_human_channel(TickHumanChannel())
    set_settings(_sections_settings(state_dir))
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    yield store
    set_task_store(None)
    set_human_channel(None)
    set_settings(None)
    set_executor(None)


def test_tick_moves_unknown_section_ai_node_to_review(sections_tick_env) -> None:
    """Refs: #9832 AC2."""
    store = sections_tick_env
    body = update_meta_field(_ai_ready_body(), "section", "nowhere", create=True)
    gid = store.create_task("AI bad lane", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick()
    assert result.status != "enqueued"
    assert not recorder.submits
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.REVIEW.value


def test_tick_noops_when_ai_body_becomes_unreadable_before_enqueue(sections_tick_env, monkeypatch) -> None:
    """Refs: #9832 AC6."""
    store = sections_tick_env
    gid = store.create_task("AI node", body=_ai_ready_body())
    recorder = RecordingExecutor()
    set_executor(recorder)
    real_get = store.get_task

    def broken_get(task_gid: str):
        task = real_get(task_gid)
        if task_gid == gid:
            return {**task, "body": "plain text without control plane sections"}
        return task

    monkeypatch.setattr(store, "get_task", broken_get)
    result = tick()
    assert result.status == "noop"
    assert "design_doc.format_invalid" in result.message
    assert not recorder.submits


def test_tick_classifies_manual_human_dag_and_requests_human(sections_tick_env) -> None:
    """Refs: #9832 AC7."""
    store = sections_tick_env
    body = build_controlled_notes(
        objective="Do the manual step",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Save output to docs/step.md"],
    )
    gid = store.create_task("HUMAN manual task", body=body)
    result = tick()
    assert result.status == "requested_human"
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs is not None
    assert parse_meta_field(secs, "section") == "docs"
    assert parse_meta_field(secs, "state") == PipelineState.WAITING_HUMAN.value


def test_tick_enqueues_ai_without_writing_section(sections_tick_env) -> None:
    """Refs: #9832 AC7b."""
    store = sections_tick_env
    body = build_controlled_notes(
        objective="manual AI work",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI manual name", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick()
    assert result.status == "enqueued"
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "section") is None
    assert parse_meta_field(secs, "_section_unresolved") is None


def test_tick_respects_max_section_for_two_human_dag_nodes(sections_tick_env) -> None:
    """Refs: #9832 AC8."""
    store = sections_tick_env
    for name in ("manual one", "manual two"):
        body = build_controlled_notes(
            objective=f"Work on {name}",
            owner=OwnerType.HUMAN,
            state=PipelineState.READY,
            flow="dag",
            acceptance=["Save output to docs/out.md"],
        )
        store.create_task(name, body=body)
    rows = store.list_tasks(None)
    gids = [str(r["gid"]) for r in rows if isinstance(r, dict) and r.get("gid")]
    tick(max_section=1, max_human=5)
    ready = [
        gid
        for gid in gids
        if parse_meta_field(parse_sections(store.get_task(gid)["body"]) or {}, "state")
        == PipelineState.READY.value
    ]
    waiting = [
        gid
        for gid in gids
        if parse_meta_field(parse_sections(store.get_task(gid)["body"]) or {}, "state")
        == PipelineState.WAITING_HUMAN.value
    ]
    assert len(ready) == 1
    assert len(waiting) == 1


def test_tick_reopens_personal_tasks_under_max_section_cap(sections_tick_env) -> None:
    """Refs: #9832 AC8b."""
    store = sections_tick_env
    gids = []
    for label in ("manual personal a", "manual personal b"):
        body = build_controlled_notes(
            objective=label,
            owner=OwnerType.HUMAN,
            state=PipelineState.DONE,
            flow="personal",
        )
        gid = store.create_task(label, body=body)
        store.update_task(gid, completed=False)
        gids.append(gid)
    tick(max_section=1, max_human=5)
    states_first = {
        gid: parse_meta_field(parse_sections(store.get_task(gid)["body"]) or {}, "state")
        for gid in gids
    }
    assert list(states_first.values()).count(PipelineState.READY.value) == 1
    assert list(states_first.values()).count(PipelineState.DONE.value) == 1
    tick(max_section=1, max_human=5)
    states_second = {
        gid: parse_meta_field(parse_sections(store.get_task(gid)["body"]) or {}, "state")
        for gid in gids
    }
    assert all(s == PipelineState.READY.value for s in states_second.values())


def test_tick_requests_human_for_subtask_with_section_unresolved(sections_tick_env) -> None:
    """Refs: #9832 AC9."""
    store = sections_tick_env
    parent_body = build_controlled_notes(
        objective="Parent",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Save output to docs/p.md"],
    )
    parent_body = update_meta_field(parent_body, "section", "docs", create=True)
    parent_body = update_meta_field(parent_body, "state", PipelineState.RUNNING.value)
    parent_gid = store.create_task("Parent", body=parent_body)
    sub_body = build_controlled_notes(
        objective="Sub",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Save output to docs/s.md"],
    )
    sub_body = update_meta_field(sub_body, "_section_unresolved", "2026-12-13T09:00:00+00:00", create=True)
    sub_gid = store.create_subtask(parent_gid, "Sub manual", body=sub_body)
    result = tick(max_human=5)
    assert result.status == "requested_human"
    secs = parse_sections(store.get_task(sub_gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.WAITING_HUMAN.value


def test_tick_requests_human_for_subtask_without_inheriting_ai_parent_inbox(sections_tick_env) -> None:
    """Refs: #9832 AC10."""
    store = sections_tick_env
    parent_body = update_meta_field(_ai_ready_body(), "section", "inbox", create=True)
    parent_body = update_meta_field(parent_body, "state", PipelineState.RUNNING.value)
    parent_gid = store.create_task("AI parent", body=parent_body)
    sub_body = build_controlled_notes(
        objective="Human sub",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        acceptance=["Save output to docs/sub.md"],
    )
    sub_gid = store.create_subtask(parent_gid, "Sub", body=sub_body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick(max_human=5)
    assert result.status == "requested_human"
    assert not recorder.submits
    secs = parse_sections(store.get_task(sub_gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "section") is None
