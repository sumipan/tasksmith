"""Classification contracts of ``tasksmith.reconcile.reconcile`` against a real ``LocalTaskStore``."""

from __future__ import annotations

from pathlib import Path

import pytest

from tasksmith import runtime
from tasksmith.body import build_controlled_notes, update_meta_field
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.reconcile import ReconcileNode, reconcile
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings

PROJECT = "p1"
PAST = "2000-01-01"

_SECTIONS = {
    "version": 1,
    "project_gid": PROJECT,
    "sections": [
        {"id": "inbox", "gid": "s-default", "name": "Inbox", "default": True},
        {"id": "docs", "gid": "s-docs", "name": "Docs", "keywords": ["docs"]},
    ],
}


@pytest.fixture
def store(tmp_path: Path):
    local = LocalTaskStore(tmp_path / "store")
    runtime.set_task_store(local)
    set_settings(
        Settings(state_dir=tmp_path / "state", project_id=PROJECT, executor_exists=lambda _name: True)
    )
    try:
        yield local
    finally:
        runtime.set_task_store(None)
        set_settings(None)


def _body(
    owner: OwnerType = OwnerType.AI,
    state: PipelineState = PipelineState.READY,
    *,
    depends_on: str | None = None,
    start_on: str | None = None,
    section: str | None = None,
) -> str:
    body = build_controlled_notes(objective="Do the work", owner=owner, state=state)
    for key, value in (("depends_on", depends_on), ("start_on", start_on), ("section", section)):
        if value is not None:
            body = update_meta_field(body, key, value, create=True)
    return body


def _create(store: LocalTaskStore, body: str, *, due_on: str | None = None, name: str = "task") -> str:
    return store.create_task(name, project_gid=PROJECT, body=body, due_on=due_on)


def _gids(nodes: list[ReconcileNode]) -> list[str]:
    return [n.task_gid for n in nodes]


def test_ready_without_dependency_and_blocked_by_open_dependency(store) -> None:
    free = _create(store, _body())
    dep = _create(store, _body())
    waiting = _create(store, _body(depends_on=dep))

    result = reconcile(PROJECT)

    assert free in _gids(result.ready)
    assert waiting in _gids(result.blocked)
    assert waiting not in _gids(result.ready)


def test_completed_dependency_releases_dependant(store) -> None:
    dep = _create(store, _body())
    waiting = _create(store, _body(depends_on=dep))
    store.update_task(dep, completed=True)

    result = reconcile(PROJECT)

    assert waiting in _gids(result.ready)
    assert waiting not in _gids(result.blocked)


def test_done_state_dependency_releases_dependant(store) -> None:
    dep = _create(store, _body(state=PipelineState.DONE))
    waiting = _create(store, _body(depends_on=dep))

    result = reconcile(PROJECT)

    assert waiting in _gids(result.ready)


def test_cancelled_dependency_keeps_dependant_blocked(store) -> None:
    dep = _create(store, _body(state=PipelineState.CANCELLED))
    store.update_task(dep, completed=True)
    waiting = _create(store, _body(depends_on=dep))

    result = reconcile(PROJECT)

    assert waiting in _gids(result.blocked)
    assert waiting not in _gids(result.ready)


def test_missing_dependency_blocks_dependant(store) -> None:
    waiting = _create(store, _body(depends_on="does-not-exist"))

    result = reconcile(PROJECT)

    assert waiting in _gids(result.blocked)
    assert waiting not in _gids(result.ready)


def test_dependency_cycle_blocks_both(store) -> None:
    a = _create(store, _body())
    b = _create(store, _body(depends_on=a))
    store.update_task(a, body=_body(depends_on=b))

    result = reconcile(PROJECT)

    assert {a, b} <= set(_gids(result.blocked))
    assert not {a, b} & set(_gids(result.ready))


def _parent_with_subtasks(store: LocalTaskStore, *, complete_second: bool) -> str:
    parent = _create(store, _body(state=PipelineState.RUNNING), name="parent")
    first = store.create_subtask(parent, "s1", project_gid=PROJECT, body=_body(state=PipelineState.DONE))
    second = store.create_subtask(parent, "s2", project_gid=PROJECT, body=_body(state=PipelineState.DONE))
    store.update_task(first, completed=True)
    if complete_second:
        store.update_task(second, completed=True)
    return parent


def test_parent_with_all_subtasks_done_and_completed_is_completable(store) -> None:
    parent = _parent_with_subtasks(store, complete_second=True)

    assert parent in _gids(reconcile(PROJECT).completable_parents)


def test_parent_with_an_uncompleted_subtask_is_not_completable(store) -> None:
    parent = _parent_with_subtasks(store, complete_second=False)

    assert parent not in _gids(reconcile(PROJECT).completable_parents)


def test_waiting_human_task_is_listed(store) -> None:
    gid = _create(store, _body(OwnerType.HUMAN, PipelineState.WAITING_HUMAN))

    assert gid in _gids(reconcile(PROJECT).waiting_human)


def test_review_task_is_listed(store) -> None:
    gid = _create(store, _body(OwnerType.AI, PipelineState.REVIEW))

    result = reconcile(PROJECT)

    assert gid in _gids(result.review)
    assert gid not in _gids(result.ready)


def test_ready_external_task_is_waiting_external(store) -> None:
    gid = _create(store, _body(OwnerType.EXTERNAL, PipelineState.READY))

    result = reconcile(PROJECT)

    assert gid in _gids(result.waiting_external)
    assert gid not in _gids(result.ready)


def test_running_task_past_due_is_overdue(store) -> None:
    gid = _create(store, _body(OwnerType.AI, PipelineState.RUNNING), due_on=PAST)

    assert gid in _gids(reconcile(PROJECT).overdue)


def test_start_after_due_is_inverted_period(store) -> None:
    gid = _create(store, _body(start_on="2099-01-02"), due_on="2099-01-01")

    assert gid in _gids(reconcile(PROJECT).inverted_periods)


def test_plain_text_body_is_unmanaged(store) -> None:
    gid = _create(store, "just some notes")

    result = reconcile(PROJECT)

    assert gid in _gids(result.unmanaged)
    for lane in (result.ready, result.review, result.waiting_human, result.overdue):
        assert gid not in _gids(lane)


def test_unmanaged_task_past_due_is_also_overdue(store) -> None:
    gid = _create(store, "just some notes", due_on=PAST)

    result = reconcile(PROJECT)

    assert gid in _gids(result.unmanaged)
    assert gid in _gids(result.overdue)


def test_completed_ready_task_is_adoptable_completion(store) -> None:
    gid = _create(store, _body())
    store.update_task(gid, completed=True)

    assert gid in _gids(reconcile(PROJECT).adoptable_completions)


def test_done_state_not_completed_is_adoptable_reopen(store) -> None:
    gid = _create(store, _body(state=PipelineState.DONE))

    assert gid in _gids(reconcile(PROJECT).adoptable_reopens)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_reconcile_writes_nothing(store, tmp_path: Path) -> None:
    dep = _create(store, _body())
    _create(store, _body(depends_on=dep), due_on=PAST)
    _create(store, "plain text")
    _create(store, _body(OwnerType.HUMAN, PipelineState.WAITING_HUMAN))
    done = _create(store, _body())
    store.update_task(done, completed=True)
    _parent_with_subtasks(store, complete_second=True)
    root = tmp_path / "store"
    before = _snapshot(root)
    assert before

    reconcile(PROJECT)

    assert _snapshot(root) == before


def test_human_task_without_section_is_unsectioned(store, tmp_path: Path) -> None:
    config, violations = sections_config_from_mapping(_SECTIONS)
    assert violations == []
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=PROJECT,
            executor_exists=lambda _name: True,
            sections=config,
        )
    )
    bare = _create(store, _body(OwnerType.HUMAN, PipelineState.READY))
    placed = _create(store, _body(OwnerType.HUMAN, PipelineState.READY, section="docs"))

    result = reconcile(PROJECT)

    assert bare in _gids(result.unsectioned)
    assert placed not in _gids(result.unsectioned)


# --- parents with a job of their own are not completed by their children -----------------


class _JobExecutor:
    def __init__(self, used: set[str] | None = None, failures: dict[str, str] | None = None) -> None:
        self.used_keys = used or set()
        self.failures = failures or {}
        self.unreadable = False

    def used(self, idempotency_key: str) -> bool:
        if self.unreadable:
            raise RuntimeError("queue unreadable")
        return idempotency_key in self.used_keys

    def submit(self, *args: object, **kwargs: object) -> None:
        return None

    def failure(self, idempotency_key: str) -> str | None:
        return self.failures.get(idempotency_key)


def _tick(tmp_path: Path):
    from datetime import datetime, timezone

    from tasksmith.tick import tick

    return tick(
        PROJECT,
        now=datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc),
        metrics_path=tmp_path / "metrics.jsonl",
        digest_state_path=tmp_path / "digest.json",
    )


@pytest.fixture
def job_executor():
    from tasksmith.execution import set_executor

    ex = _JobExecutor()
    set_executor(ex)
    try:
        yield ex
    finally:
        set_executor(None)


def _running_parent_with_executor(store: LocalTaskStore) -> str:
    parent = _parent_with_subtasks(store, complete_second=True)
    body = store.get_task(parent)["body"]
    body = update_meta_field(body, "executor", "skill:writer", create=True)
    store.update_task(parent, body=update_meta_field(body, "flow", "dag", create=True))
    return parent


def _state_of(store: LocalTaskStore, gid: str) -> str | None:
    from tasksmith.body import parse_meta_field, parse_sections

    return parse_meta_field(parse_sections(store.get_task(gid)["body"]), "state")


def test_parent_with_running_own_job_stays_running_and_accepts_its_result(store, tmp_path, job_executor) -> None:
    from tasksmith.tick import FinishNodeStatus, finish_node

    parent = _running_parent_with_executor(store)
    job_executor.used_keys.add(f"tasksmith:run:{parent}:0")

    _tick(tmp_path)

    assert _state_of(store, parent) == "RUNNING"
    result_file = tmp_path / "out.txt"
    result_file.write_text("done\nPIPELINE_STATUS: DONE\n", encoding="utf-8")
    from tasksmith.body import parse_sections
    from tasksmith.tick import _control_meta_digest

    digest = _control_meta_digest(parse_sections(store.get_task(parent)["body"]))
    assert finish_node(parent, result_path=result_file, meta_digest=digest).status == FinishNodeStatus.DONE


def test_parent_with_failed_own_job_is_blocked_not_done(store, tmp_path, job_executor) -> None:
    parent = _running_parent_with_executor(store)
    key = f"tasksmith:run:{parent}:0"
    job_executor.used_keys.add(key)
    job_executor.failures[key] = "llm: 1"

    _tick(tmp_path)

    assert _state_of(store, parent) == "BLOCKED"


def test_parent_without_job_is_completed_by_its_children(store, tmp_path, job_executor) -> None:
    parent = _running_parent_with_executor(store)

    _tick(tmp_path)

    assert _state_of(store, parent) == "DONE"


def test_parent_with_unreadable_job_status_stays_running_and_is_reported(store, tmp_path, job_executor) -> None:
    parent = _running_parent_with_executor(store)
    job_executor.unreadable = True

    result = _tick(tmp_path)

    assert _state_of(store, parent) == "RUNNING"
    assert f"completable_parent gid={parent}: could not read job status" in result.message
