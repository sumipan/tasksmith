"""Old body shapes (``_andon_id``, decisions inside the objective) are reported, not read."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime, timezone
from typing import Any

import pytest

from tasksmith import pending
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.execution import set_executor, set_thinker
from tasksmith.gates import check_design_doc
from tasksmith.human import parse_judgment_choices, record_human_reply
from tasksmith.language import language, validate_pack
from tasksmith.language_en import EN
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import tick

import tasksmith.human

RULE = "design_doc.judgment_in_objective"
BLOCK = "Do it\n\n### Open decisions\nA: keep\nB: drop"
PROJECT = "p1"


def _body(objective: str, state: PipelineState, **kw: Any) -> str:
    return build_controlled_notes(
        objective=objective,
        acceptance=["it is done"],
        deliverables="- `docs/out.md`",
        owner=OwnerType.HUMAN,
        state=state,
        flow="dag",
        executor="skill:writer",
        **kw,
    )


def _rules(body: str) -> list[str]:
    sections = parse_sections(body)
    assert sections is not None
    return [v.rule_id for v in check_design_doc(sections, body=body)]


def test_gate_flags_decisions_block_in_objective(tmp_path) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    try:
        assert RULE in _rules(_body(BLOCK, PipelineState.READY))
        assert RULE not in _rules(_body("Do it", PipelineState.READY))
    finally:
        set_settings(None)


def test_parse_judgment_choices_takes_text_as_is() -> None:
    assert parse_judgment_choices("A: keep\nB: drop") == ["A", "B"]


def test_validate_pack_requires_new_keys() -> None:
    violations = {
        k: v for k, v in EN.violations.items() if k not in (RULE, RULE + ".detail")
    }
    assert validate_pack(dataclasses.replace(EN, violations=violations)) == [
        f"missing violations.{RULE}",
        f"missing violations.{RULE}.detail",
    ]


def test_tick_sends_task_with_block_to_review(tmp_path) -> None:
    set_settings(
        Settings(state_dir=tmp_path / "state", project_id=PROJECT, executor_exists=lambda _n: True)
    )
    store = LocalTaskStore(tmp_path / "tasks")
    set_task_store(store)

    class _Exec:
        def used(self, key: str) -> bool:
            return False

        def submit(self, *a: Any, **k: Any) -> str | None:
            return None

        def failure(self, key: str) -> str | None:
            return None

    set_executor(_Exec())
    try:
        gid = store.create_task("t", project_gid=PROJECT, body=_body(BLOCK, PipelineState.READY))
        tick(PROJECT, now=datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
        sections = parse_sections(store.get_task(gid)["body"])
        assert sections is not None
        assert parse_meta_field(sections, "state") == PipelineState.REVIEW.value
        stories = store.get_task_stories(gid)
        assert any(RULE in str(s.get("text", "")) for s in stories)
    finally:
        set_task_store(None)
        set_executor(None)
        set_settings(None)


class _FakeThinker:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def ask(self, *_a: Any, **_k: Any) -> str:
        return json.dumps(self._payload)


@pytest.fixture
def store(tmp_path):
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    local = LocalTaskStore(tmp_path / "tasks")
    set_task_store(local)
    try:
        yield local
    finally:
        set_task_store(None)
        set_thinker(None)
        set_settings(None)


def _waiting(store: LocalTaskStore, objective: str, meta: dict[str, str]) -> tuple[str, str]:
    body = _body(objective, PipelineState.WAITING_HUMAN)
    for key, value in meta.items():
        body = update_meta_field(body, key, value, create=True)
    gid = store.create_task("t", body=body)
    pending.register("ref", f"tasksmith:{gid}")
    return gid, store.get_task(gid)["body"]


@pytest.mark.parametrize("dry_run", [False, True])
def test_reply_rejects_andon_id_without_request_id(store, dry_run) -> None:
    gid, before = _waiting(store, "Do it", {"_andon_id": "x"})
    with pytest.raises(ValueError) as exc:
        record_human_reply(gid, "ok", ref="ref", dry_run=dry_run)
    msg = str(exc.value)
    assert gid in msg and "_andon_id" in msg and "_request_id" in msg
    assert store.get_task(gid)["body"] == before
    assert pending.lookup("ref") is not None


@pytest.mark.parametrize("dry_run", [False, True])
def test_reply_rejects_decisions_block_in_objective(store, dry_run) -> None:
    gid, before = _waiting(store, BLOCK, {"_request_id": "r1"})
    with pytest.raises(ValueError) as exc:
        record_human_reply(gid, "ok", ref="ref", dry_run=dry_run)
    msg = str(exc.value)
    assert gid in msg
    assert language().violations[RULE + ".detail"] in msg
    assert store.get_task(gid)["body"] == before
    assert pending.lookup("ref") is not None


def test_reply_approve_still_works(store, monkeypatch) -> None:
    gid, _ = _waiting(store, "Do it", {"_request_id": "r1"})
    monkeypatch.setattr(tasksmith.human, "thinker", lambda: _FakeThinker({"decision": "approve"}))
    record_human_reply(gid, "ok", ref="ref")
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    assert parse_meta_field(sections, "state") == PipelineState.DONE.value
    assert any("request r1 answered: resume" in str(s.get("text", "")) for s in store.get_task_stories(gid))
