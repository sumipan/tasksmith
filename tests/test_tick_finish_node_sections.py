"""Behavior of ``finish_node`` and ``assign_sections`` against a real ``LocalTaskStore``."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from tasksmith import runtime
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    section_items,
    update_meta_field,
)
from tasksmith.transition import InvalidTaskStateError
from tasksmith.execution import set_executor
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.reconcile import SECTION_UNRESOLVED_KEY, reconcile
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import (
    FinishNodeStatus,
    SectionOutcome,
    assign_sections,
    finish_node,
    tick,
)

PROJECT = "p1"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
WRONG_DIGEST = "not-the-real-digest"
DEFAULT_GID = "sec-default"
LANE_GID = "sec-ops"

SECTIONS_MAPPING = {
    "version": 1,
    "sections": [
        {"id": "inbox", "gid": DEFAULT_GID, "name": "Inbox", "default": True},
        {"id": "ops", "gid": LANE_GID, "name": "Ops", "keywords": ["deploy"]},
    ],
}


class RecordingExecutor:
    def __init__(self) -> None:
        self.digests: dict[str, str] = {}
        self._keys: set[str] = set()

    def used(self, idempotency_key: str) -> bool:
        return idempotency_key in self._keys

    def submit(self, task_id: str, prompt: str, *, idempotency_key: str, meta_digest: str) -> str | None:
        if idempotency_key in self._keys:
            return None
        self._keys.add(idempotency_key)
        self.digests[task_id] = meta_digest
        return f"job-{len(self._keys)}"

    def failure(self, idempotency_key: str) -> str | None:
        return None


@pytest.fixture
def store(tmp_path: Path):
    local = LocalTaskStore(tmp_path / "store")
    runtime.set_task_store(local)
    config, violations = sections_config_from_mapping(SECTIONS_MAPPING)
    assert violations == []
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=PROJECT,
            executor_exists=lambda _n: True,
            timezone="UTC",
            sections=config,
        )
    )
    try:
        yield local
    finally:
        runtime.set_task_store(None)
        set_settings(None)
        set_executor(None)


def _body(
    *,
    owner: OwnerType = OwnerType.AI,
    state: PipelineState = PipelineState.REVIEW,
    name_hint: str = "Write the weekly report",
    acceptance: tuple[str, ...] = ("first criterion", "second criterion", "third criterion"),
) -> str:
    return build_controlled_notes(
        objective=name_hint,
        draft="initial draft",
        acceptance=list(acceptance),
        deliverables="- `docs/report.md`",
        owner=owner,
        state=state,
        flow="dag",
        executor="skill:writer",
    )


def _sections(store: LocalTaskStore, gid: str) -> dict[str, str]:
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    return sections


def _state(store: LocalTaskStore, gid: str) -> str | None:
    return parse_meta_field(_sections(store, gid), "state")


def _running_task(store: LocalTaskStore) -> tuple[str, str]:
    """Create an AI task in REVIEW, dispatch it through ``tick`` and return (gid, real digest)."""
    executor = RecordingExecutor()
    set_executor(executor)
    gid = store.create_task("task", project_gid=PROJECT, body=_body())
    tick(PROJECT, now=NOW)
    assert _state(store, gid) == PipelineState.RUNNING.value
    return gid, executor.digests[gid]


def _result(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "llm-output.txt"
    path.write_text(text, encoding="utf-8")
    return path


def _marker(state: PipelineState) -> str:
    return f"PIPELINE_STATUS: {state.value}"


# --- finish_node ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", [PipelineState.DONE, PipelineState.BLOCKED])
def test_finish_node_applies_marker_state(store, tmp_path, state) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, f"work finished\n{_marker(state)}\n")

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus(state.value)
    assert result.task_gid == gid
    assert result.failed is False
    assert _state(store, gid) == state.value


def test_finish_node_without_marker_blocks_as_failed(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, "no marker anywhere\n")

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.BLOCKED
    assert result.failed is True
    assert _state(store, gid) == PipelineState.BLOCKED.value


def test_finish_node_rejects_body_not_in_fixed_format(store, tmp_path) -> None:
    gid = store.create_task("plain", project_gid=PROJECT, body="just some free text")
    path = _result(tmp_path, _marker(PipelineState.DONE))

    with pytest.raises(ValueError, match="fixed format"):
        finish_node(gid, result_path=path, meta_digest=WRONG_DIGEST)

    assert store.get_task(gid)["body"] == "just some free text"


def test_finish_node_rejects_task_that_is_not_running(store, tmp_path) -> None:
    body = _body(state=PipelineState.REVIEW)
    gid = store.create_task("idle", project_gid=PROJECT, body=body)
    path = _result(tmp_path, _marker(PipelineState.DONE))

    with pytest.raises(InvalidTaskStateError):
        finish_node(gid, result_path=path, meta_digest=WRONG_DIGEST)

    assert store.get_task(gid)["body"] == body


def test_finish_node_digest_mismatch_goes_to_review_without_applying_result(store, tmp_path) -> None:
    gid, _digest = _running_task(store)
    before = _sections(store, gid)
    path = _result(
        tmp_path,
        f"NOTE: should not be kept\nAC_DONE: 1\n{_marker(PipelineState.DONE)}\n",
    )

    result = finish_node(gid, result_path=path, meta_digest=WRONG_DIGEST)

    assert result.status == FinishNodeStatus.REVIEW
    assert result.failed is False
    assert _state(store, gid) == PipelineState.REVIEW.value
    after = _sections(store, gid)
    assert after["draft"] == before["draft"]
    assert section_items(after["acceptance"]) == section_items(before["acceptance"])
    assert "should not be kept" not in store.get_task(gid)["body"]


def test_finish_node_marks_reported_acceptance_items_done(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    before = section_items(_sections(store, gid)["acceptance"])
    assert len(before) == 3
    path = _result(
        tmp_path,
        f"NOTE: wrote the report\nAC_DONE: 1, 3\n{_marker(PipelineState.DONE)}\n",
    )

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.DONE
    sections = _sections(store, gid)
    items = section_items(sections["acceptance"])
    assert items[0].lower().startswith("[x]")
    assert not items[1].lower().startswith("[x]")
    assert items[2].lower().startswith("[x]")
    assert items[1] == before[1]
    assert "wrote the report" in sections["draft"]


# --- assign_sections -----------------------------------------------------------------------


def _human_body(objective: str) -> str:
    return _body(owner=OwnerType.HUMAN, state=PipelineState.REVIEW, name_hint=objective)


def _assign(store: LocalTaskStore, **kwargs):
    result = reconcile(PROJECT)
    config = runtime_config()
    return result, assign_sections(result, config=config, max_section=10, dry_run=False, now=NOW, **kwargs)


def runtime_config():
    from tasksmith.settings import settings

    config = settings().sections
    assert config is not None
    return config


def test_parent_matching_lane_keyword_is_classified_and_moved(store) -> None:
    gid = store.create_task(
        "deploy the service",
        project_gid=PROJECT,
        section_gid=DEFAULT_GID,
        body=_human_body("roll out"),
    )

    _result_obj, assignments = _assign(store)

    assert [(a.task_gid, a.outcome, a.section_id) for a in assignments] == [
        (gid, SectionOutcome.CLASSIFIED, "ops")
    ]
    assert parse_meta_field(_sections(store, gid), "section") == "ops"
    assert store.get_task(gid)["section_gid"] == LANE_GID


def test_parent_without_keyword_match_is_unresolved(store) -> None:
    gid = store.create_task(
        "write the report",
        project_gid=PROJECT,
        section_gid=DEFAULT_GID,
        body=_human_body("summarise the week"),
    )

    _result_obj, assignments = _assign(store)

    assert [(a.task_gid, a.outcome, a.section_id) for a in assignments] == [
        (gid, SectionOutcome.UNRESOLVED, None)
    ]
    sections = _sections(store, gid)
    assert parse_meta_field(sections, "section") in (None, "")
    assert parse_meta_field(sections, SECTION_UNRESOLVED_KEY)
    assert store.get_task(gid)["section_gid"] == DEFAULT_GID


def test_subtask_inherits_section_in_body_only(store) -> None:
    parent = store.create_task(
        "deploy the service",
        project_gid=PROJECT,
        section_gid=DEFAULT_GID,
        body=_human_body("roll out"),
    )
    sub = store.create_subtask(
        parent, "check logs", project_gid=PROJECT, body=_human_body("look at logs")
    )

    result, assignments = _assign(store)

    by_gid = {a.task_gid: a for a in assignments}
    assert by_gid[parent].outcome == SectionOutcome.CLASSIFIED
    assert by_gid[sub].outcome == SectionOutcome.INHERITED
    assert by_gid[sub].section_id == "ops"
    assert store.get_task(parent)["section_gid"] == LANE_GID
    assert parse_meta_field(_sections(store, sub), "section") == "ops"
    assert store.get_task(sub)["section_gid"] != LANE_GID
    assert {n.task_gid for n in result.unsectioned} >= {parent, sub}


# --- finish_node: last marker and store failures ---------------------------------------------


class _FailingOnce:
    """Forwards to the real store; the chosen method raises ``OSError`` on its first call."""

    def __init__(self, inner: LocalTaskStore, method: str) -> None:
        self._inner = inner
        self._method = method
        self.raised = False

    def __getattr__(self, name: str):
        attr = getattr(self._inner, name)
        if name != self._method or self.raised:
            return attr

        def fail(*args, **kwargs):
            self.raised = True
            raise OSError("disk hiccup")

        return fail


def test_finish_node_last_blocked_marker_wins_over_quoted_done(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(
        tmp_path,
        "the contract says\nPIPELINE_STATUS: DONE\nbut then\nPIPELINE_STATUS: BLOCKED (missing input)\n",
    )

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.BLOCKED
    assert result.failed is True
    assert _state(store, gid) == PipelineState.BLOCKED.value
    assert store.get_task(gid)["completed"] is False


def test_finish_node_unreadable_last_marker_does_not_fall_back(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, "PIPELINE_STATUS: DONE\nPIPELINE_STATUS: MAYBE\n")

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.BLOCKED
    assert result.failed is True
    assert store.get_task(gid)["completed"] is False


def test_finish_node_store_failure_leaves_running_and_retry_applies_notes_once(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, f"NOTE: first\nNOTE: second\nAC_DONE: 1\n{_marker(PipelineState.DONE)}\n")
    flaky = _FailingOnce(store, "update_task")
    runtime.set_task_store(flaky)  # type: ignore[arg-type]

    first = finish_node(gid, result_path=path, meta_digest=digest)

    assert first.status == FinishNodeStatus.RUNNING
    assert first.failed is True
    assert _state(store, gid) == PipelineState.RUNNING.value

    second = finish_node(gid, result_path=path, meta_digest=digest)

    assert second.status == FinishNodeStatus.DONE
    assert second.failed is False
    assert _state(store, gid) == PipelineState.DONE.value
    assert store.get_task(gid)["completed"] is True
    draft = _sections(store, gid)["draft"]
    assert draft.count("first") == 1
    assert draft.count("second") == 1


def test_finish_node_comment_failure_after_state_write_keeps_done(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, f"work\n{_marker(PipelineState.DONE)}\n")
    runtime.set_task_store(_FailingOnce(store, "add_comment"))  # type: ignore[arg-type]

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.DONE
    assert result.failed is False
    assert "audit comment failed" in result.reason
    assert _state(store, gid) == PipelineState.DONE.value
    assert store.get_task(gid)["completed"] is True


def test_finish_node_unformatted_refetch_still_blocks(store, tmp_path) -> None:
    gid, digest = _running_task(store)
    path = _result(tmp_path, f"work\n{_marker(PipelineState.DONE)}\n")

    class _Unformatted:
        def __init__(self) -> None:
            self.calls = 0

        def __getattr__(self, name: str):
            attr = getattr(store, name)
            if name != "get_task":
                return attr

            def get_task(task_gid):
                self.calls += 1
                task = dict(attr(task_gid))
                if self.calls == 2:
                    task["body"] = "free text"
                return task

            return get_task

    runtime.set_task_store(_Unformatted())  # type: ignore[arg-type]

    result = finish_node(gid, result_path=path, meta_digest=digest)

    assert result.status == FinishNodeStatus.BLOCKED
    assert result.failed is True
    assert _state(store, gid) == PipelineState.BLOCKED.value
