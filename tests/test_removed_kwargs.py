"""Removed keyword arguments (cfg, assign_owner) raise TypeError."""

from __future__ import annotations

import inspect
import json
from datetime import date, timedelta
from typing import Any

import pytest

import tasksmith.human
from tasksmith.asana.store import AsanaTaskStore
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections
from tasksmith.execution import set_thinker
from tasksmith.human import post_review_digest, record_human_reply, request_review_batch
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.pending import register
from tasksmith.runtime import set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.store import TaskStore


def test_cfg_rejected_on_review_functions() -> None:
    with pytest.raises(TypeError, match=r"cfg.*Settings"):
        request_review_batch([], project_gid=None, max_review=0, dry_run=True, cfg={})
    with pytest.raises(TypeError, match=r"cfg.*Settings"):
        post_review_digest(review=[], overdue=[], dry_run=True, cfg={})


def test_unknown_kwarg_rejected_on_review_functions() -> None:
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        request_review_batch([], project_gid=None, max_review=0, dry_run=True, bogus=1)
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        post_review_digest(review=[], overdue=[], dry_run=True, bogus=1)


def _asana_store() -> AsanaTaskStore:
    def factory(*_a: Any, **_k: Any) -> Any:
        pytest.fail("client_factory must not be called")

    return AsanaTaskStore(writer_token="w", project_gid="p", client_factory=factory)


def test_assign_owner_rejected_by_local_store(tmp_path) -> None:
    store = LocalTaskStore(tmp_path)
    parent = store.create_task("parent")
    with pytest.raises(TypeError, match=r"assign_owner.*owner:"):
        store.create_task("n", assign_owner="HUMAN")
    with pytest.raises(TypeError, match=r"assign_owner.*owner:"):
        store.create_subtask(parent, "n", assign_owner="HUMAN")
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        store.create_task("n", bogus=1)
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        store.create_subtask(parent, "n", bogus=1)


def test_assign_owner_rejected_by_asana_store() -> None:
    store = _asana_store()
    with pytest.raises(TypeError, match=r"assign_owner.*owner:"):
        store.create_task("n", assign_owner="HUMAN")
    with pytest.raises(TypeError, match=r"assign_owner.*owner:"):
        store.create_subtask("parent", "n", assign_owner="HUMAN")
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        store.create_task("n", bogus=1)
    with pytest.raises(TypeError, match="unexpected keyword argument"):
        store.create_subtask("parent", "n", bogus=1)


@pytest.mark.parametrize("name", ["create_task", "create_subtask"])
def test_protocol_has_no_assign_owner(name: str) -> None:
    method = getattr(TaskStore, name)
    assert "assign_owner" not in inspect.signature(method).parameters
    assert "owner:" in (method.__doc__ or "")


class _FakeThinker:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def ask(self, *_a: Any, **_k: Any) -> str:
        return json.dumps(self._payload)


def test_replan_split_does_not_pass_assign_owner(tmp_path, monkeypatch) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    store = LocalTaskStore(tmp_path / "tasks")
    set_task_store(store)
    try:
        body = build_controlled_notes(
            objective="parent", owner=OwnerType.HUMAN, state=PipelineState.REVIEW
        )
        parent = store.create_task("parent", body=body)
        register("ref", f"tasksmith:{parent}")

        calls: list[dict[str, Any]] = []
        orig = store.create_subtask

        def wrapped(*args: Any, **kwargs: Any) -> str:
            calls.append(dict(kwargs))
            return orig(*args, **kwargs)

        monkeypatch.setattr(store, "create_subtask", wrapped)
        due = (date.today() + timedelta(days=30)).isoformat()
        monkeypatch.setattr(
            tasksmith.human,
            "thinker",
            lambda: _FakeThinker(
                {"decision": "replan", "due_on": due, "cascade": False, "split": ["child"]}
            ),
        )
        result = record_human_reply(parent, "split it", ref="ref", dry_run=False)

        assert result.decision == "replan"
        assert len(calls) == 1 and "assign_owner" not in calls[0]
        child_body = calls[0]["body"]
        sections = parse_sections(child_body)
        assert sections is not None
        assert parse_meta_field(sections, "owner") == "HUMAN"
    finally:
        set_task_store(None)
        set_thinker(None)
        set_settings(None)
