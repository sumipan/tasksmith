"""Behavior of ``tasksmith.tick.tick`` against a real ``LocalTaskStore``.

An AI DAG task approved by auto approval starts in the same tick.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from tasksmith import runtime
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.execution import set_executor
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import TickStatus, tick

PROJECT = "p1"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


class RecordingExecutor:
    def __init__(self) -> None:
        self.submits: list[tuple[str, str]] = []
        self._keys: set[str] = set()

    def used(self, idempotency_key: str) -> bool:
        return idempotency_key in self._keys

    def submit(self, task_id: str, prompt: str, *, idempotency_key: str, meta_digest: str) -> str | None:
        if idempotency_key in self._keys:
            return None
        self._keys.add(idempotency_key)
        self.submits.append((task_id, idempotency_key))
        return f"job-{len(self.submits)}"

    def failure(self, idempotency_key: str) -> str | None:
        return None


@pytest.fixture
def store(tmp_path: Path):
    local = LocalTaskStore(tmp_path)
    runtime.set_task_store(local)
    set_settings(
        Settings(state_dir=tmp_path / "state", project_id=PROJECT, executor_exists=lambda _name: True)
    )
    try:
        yield local
    finally:
        runtime.set_task_store(None)
        set_settings(None)
        set_executor(None)


@pytest.fixture
def executor(store: LocalTaskStore) -> RecordingExecutor:
    impl = RecordingExecutor()
    set_executor(impl)
    return impl


def _body(
    *,
    owner: OwnerType = OwnerType.AI,
    state: PipelineState = PipelineState.REVIEW,
    deliverables: str = "- `docs/report.md`",
) -> str:
    return build_controlled_notes(
        objective="Write the weekly report",
        acceptance=["report.md lists every merged change"],
        deliverables=deliverables,
        owner=owner,
        state=state,
        flow="dag",
        executor="skill:writer",
    )


def _create(store: LocalTaskStore, body: str, name: str = "task") -> str:
    return store.create_task(name, project_gid=PROJECT, body=body)


def _state(store: LocalTaskStore, gid: str) -> str | None:
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    return parse_meta_field(sections, "state")


def test_auto_approved_ai_task_starts_in_same_tick(store, executor) -> None:
    gid = _create(store, _body())

    result = tick(PROJECT, now=NOW)

    assert result.status == TickStatus.ENQUEUED
    assert result.task_gid == gid
    assert [task_id for task_id, _key in executor.submits] == [gid]
    assert _state(store, gid) == PipelineState.RUNNING.value


def test_auto_approved_task_before_start_on_stays_ready(store, executor) -> None:
    body = update_meta_field(_body(), "start_on", "2026-01-11", create=True)
    gid = _create(store, body)

    tick(PROJECT, now=NOW)

    assert _state(store, gid) == PipelineState.READY.value
    assert executor.submits == []


def test_task_failing_design_doc_stays_in_review(store, executor) -> None:
    gid = _create(store, _body(deliverables=""))

    tick(PROJECT, now=NOW)

    assert _state(store, gid) == PipelineState.REVIEW.value
    assert executor.submits == []


def test_auto_approved_task_waits_when_running_cap_is_reached(store, executor) -> None:
    _create(store, _body(state=PipelineState.RUNNING), name="running")
    gid = _create(store, _body(), name="new")

    tick(PROJECT, now=NOW, max_running=1)

    assert _state(store, gid) == PipelineState.READY.value
    assert executor.submits == []


def test_human_task_in_review_is_not_auto_approved(store, executor) -> None:
    gid = _create(store, _body(owner=OwnerType.HUMAN))

    tick(PROJECT, now=NOW)

    assert _state(store, gid) == PipelineState.REVIEW.value
    assert executor.submits == []


def test_dry_run_reports_same_tick_start_without_changes(store, executor) -> None:
    body = _body()
    gid = _create(store, body)

    result = tick(PROJECT, now=NOW, dry_run=True)

    assert result.status == TickStatus.DRY_RUN
    assert result.task_gid == gid
    assert executor.submits == []
    assert store.get_task(gid)["body"] == body
