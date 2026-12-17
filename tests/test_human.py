"""Human reply handling. Refs: issue #7528 AC2–AC4."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import pytest

from tasksmith import pending
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.execution import EngineUnavailable, set_thinker
from tasksmith.human import record_human_reply
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_human_channel, set_task_store
from tasksmith.settings import Settings, set_settings, settings


@dataclass
class ScriptedThinker:
    response: str

    def ask(self, prompt: str, *, weight: str, timeout: float) -> str:
        del prompt, weight, timeout
        return self.response


@dataclass
class RecordingChannel:
    follow_ups: list[tuple[str, str]] = field(default_factory=list)

    def ask(self, text: str) -> str:
        del text
        return "1"

    def follow_up(self, ref: str, text: str) -> None:
        self.follow_ups.append((ref, text))

    def announce(self, text: str) -> None:
        del text

    def link(self, ref: str) -> str | None:
        del ref
        return None


@pytest.fixture
def human_env(tmp_path):
    from tasksmith import LocalTaskStore

    store_root = tmp_path / "store"
    state_dir = tmp_path / "state"
    store = LocalTaskStore(store_root)
    channel = RecordingChannel()
    set_task_store(store)
    set_human_channel(channel)
    set_settings(
        Settings(
            state_dir=state_dir,
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local-file",
        )
    )
    yield store, channel
    set_task_store(None)
    set_human_channel(None)
    set_settings(None)
    set_thinker(None)


def _waiting_body() -> str:
    body = build_controlled_notes(
        objective="human gate",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
    )
    return update_meta_field(body, "_request_id", "req-1", create=True)


def test_record_human_reply_defer_keeps_waiting_and_extends_due(human_env) -> None:
    """Refs: #7528 AC2."""
    store, _ch = human_env
    gid = store.create_task("human gate", body=_waiting_body(), due_on="2026-11-20")
    pending.register("1", f"tasksmith:{gid}")
    payload = json.dumps(
        {"decision": "defer", "choice": "", "note": "", "due_on": "2026-11-27"}
    )
    set_thinker(ScriptedThinker(f"```json\n{payload}\n```"))

    result = record_human_reply(
        gid,
        "next week",
        ref="1",
        today=date(2026, 11, 21),
    )
    assert result.transitioned_to == PipelineState.WAITING_HUMAN.value
    task = store.get_task(gid)
    assert task["due_on"] == "2026-11-27"
    secs = parse_sections(task["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.WAITING_HUMAN.value
    assert pending.lookup("1") is not None


def test_record_human_reply_reject_blocks_and_unregisters(human_env) -> None:
    """Refs: #7528 AC3."""
    store, _ch = human_env
    gid = store.create_task("human gate", body=_waiting_body())
    pending.register("1", f"tasksmith:{gid}")
    payload = json.dumps({"decision": "reject", "choice": "", "note": "", "due_on": ""})
    set_thinker(ScriptedThinker(f"```json\n{payload}\n```"))

    result = record_human_reply(gid, "no", ref="1", today=date(2026, 11, 21))
    assert result.transitioned_to == PipelineState.BLOCKED.value
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.BLOCKED.value
    assert pending.lookup("1") is None


def test_record_human_reply_engine_unavailable_follows_up_once(human_env) -> None:
    """Refs: #7528 AC4."""

    @dataclass
    class UnavailableThinker:
        def ask(self, prompt: str, *, weight: str, timeout: float) -> str:
            del prompt, weight, timeout
            raise EngineUnavailable("paused")

    store, channel = human_env
    gid = store.create_task("human gate", body=_waiting_body())
    pending.register("1", f"tasksmith:{gid}")
    set_thinker(UnavailableThinker())
    before = store.get_task(gid)["body"]

    with pytest.raises(EngineUnavailable):
        record_human_reply(gid, "ok", ref="1")

    assert store.get_task(gid)["body"] == before
    assert len(channel.follow_ups) == 1
    assert channel.follow_ups[0][0] == "1"


def _ready_human_body() -> str:
    return build_controlled_notes(
        objective="human gate",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
    )


def test_request_human_blocks_node_when_ask_raises(human_env) -> None:
    """Refs: #8656 AC5."""
    from tasksmith.human import request_human
    from tasksmith.tick import recover

    store, _ch = human_env

    @dataclass
    class TrackedChannel:
        ask_calls: int = 0
        fail: bool = False

        def ask(self, text: str) -> str:
            del text
            self.ask_calls += 1
            if self.fail:
                raise RuntimeError("down")
            return "local:9"

        def follow_up(self, ref: str, text: str) -> None:
            del ref, text

        def announce(self, text: str) -> None:
            del text

        def link(self, ref: str) -> str | None:
            del ref
            return None

    down = TrackedChannel(fail=True)
    set_human_channel(down)
    gid = store.create_task("human", body=_ready_human_body())
    with pytest.raises(RuntimeError, match="down"):
        request_human(gid)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and parse_meta_field(secs, "state") == PipelineState.BLOCKED.value
    stories = store.get_task_stories(gid)
    assert any("down" in (s.get("text") or "") for s in stories)
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is None

    recover(gid)
    ok = TrackedChannel()
    set_human_channel(ok)
    request_human(gid)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and parse_meta_field(secs, "state") == PipelineState.WAITING_HUMAN.value
    assert ok.ask_calls == 1


def test_remind_blocks_waiting_human_without_pending_ref(human_env) -> None:
    """Refs: #8656 AC6."""
    from datetime import datetime, timedelta, timezone

    from tasksmith.human import remind_waiting_humans
    from tasksmith.reconcile import ReconcileNode

    store, _ch = human_env
    body = _waiting_body()
    body = update_meta_field(
        body,
        "_waiting_since",
        (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        create=True,
    )
    gid = store.create_task("wait", body=body)
    node = ReconcileNode(
        task_gid=gid,
        name="wait",
        category="waiting_human",
        reason="test",
        due_on=None,
        owner_type=OwnerType.HUMAN.value,
        pipeline_state=PipelineState.WAITING_HUMAN.value,
        permalink_url=None,
    )
    remind_waiting_humans([node], remind_after_hours=1)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and parse_meta_field(secs, "state") == PipelineState.BLOCKED.value


def test_remind_continues_after_follow_up_raises(human_env) -> None:
    """Refs: #8656 AC7."""
    from datetime import datetime, timedelta, timezone

    from tasksmith.human import remind_waiting_humans
    from tasksmith.reconcile import ReconcileNode

    store, _ch = human_env

    @dataclass
    class FlakyChannel:
        follow_ups: list[tuple[str, str]] = field(default_factory=list)
        fail_ref: str = ""

        def ask(self, text: str) -> str:
            del text
            return "1"

        def follow_up(self, ref: str, text: str) -> None:
            if ref == self.fail_ref:
                raise RuntimeError("nope")
            self.follow_ups.append((ref, text))

        def announce(self, text: str) -> None:
            del text

        def link(self, ref: str) -> str | None:
            del ref
            return None

    since = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    gid1 = store.create_task("one", body=update_meta_field(_waiting_body(), "_waiting_since", since, create=True))
    gid2 = store.create_task("two", body=update_meta_field(_waiting_body(), "_waiting_since", since, create=True))
    pending.register("r1", f"tasksmith:{gid1}")
    pending.register("r2", f"tasksmith:{gid2}")
    ch = FlakyChannel(fail_ref="r1")
    set_human_channel(ch)
    nodes = [
        ReconcileNode(
            task_gid=gid1,
            name="one",
            category="waiting_human",
            reason="test",
            due_on=None,
            owner_type=OwnerType.HUMAN.value,
            pipeline_state=PipelineState.WAITING_HUMAN.value,
            permalink_url=None,
        ),
        ReconcileNode(
            task_gid=gid2,
            name="two",
            category="waiting_human",
            reason="test",
            due_on=None,
            owner_type=OwnerType.HUMAN.value,
            pipeline_state=PipelineState.WAITING_HUMAN.value,
            permalink_url=None,
        ),
    ]
    acted = remind_waiting_humans(nodes, remind_after_hours=1)
    assert acted == [gid2]
    secs1 = parse_sections(store.get_task(gid1)["body"])
    assert parse_meta_field(secs1, "_reminded_count") in (None, "0")
    secs2 = parse_sections(store.get_task(gid2)["body"])
    assert parse_meta_field(secs2, "_reminded_count") == "1"


def test_record_human_reply_engine_failed_keeps_state_and_raises(human_env) -> None:
    """Refs: #8656 AC8."""
    from tasksmith.execution import EngineFailed

    @dataclass
    class FailedThinker:
        def ask(self, prompt: str, *, weight: str, timeout: float) -> str:
            del prompt, weight, timeout
            raise EngineFailed("bad engine")

    store, channel = human_env
    gid = store.create_task("human gate", body=_waiting_body())
    pending.register("1", f"tasksmith:{gid}")
    set_thinker(FailedThinker())
    before = store.get_task(gid)["body"]

    with pytest.raises(EngineFailed):
        record_human_reply(gid, "ok", ref="1")

    assert store.get_task(gid)["body"] == before
    assert pending.lookup("1") is not None
    assert len(channel.follow_ups) == 1


def test_review_reasons_empty_when_nothing_to_answer_but_build_still_unknown(tmp_path) -> None:
    """Refs: #10203 AC11."""
    from tasksmith.human import _review_reasons, build_review_request_reasons
    from tasksmith.language import language

    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda name: name == "demo",
        )
    )
    try:
        body = build_controlled_notes(
            objective="auto ready candidate",
            owner=OwnerType.AI,
            state=PipelineState.REVIEW,
            flow="dag",
            executor="skill:demo",
            acceptance=["Save output to docs/out.md"],
            deliverables="- docs/out.md",
        )
        sections = parse_sections(body)
        assert sections is not None
        assert _review_reasons(sections, body=body, stories=[]) == []
        unknown = language().messages["review_request.reason_unknown"]
        assert build_review_request_reasons(sections, body=body, stories=[]) == [unknown]
    finally:
        set_settings(None)


def test_review_reasons_take_detail_only_from_marker_lines(tmp_path) -> None:
    """Refs: #9810 AC5."""
    from tasksmith.human import build_review_request_reasons
    from tasksmith.sections import sections_config_from_mapping

    cfg, _ = sections_config_from_mapping(
        {
            "version": 1,
            "sections": [
                {"id": "inbox", "name": "Inbox", "default": True},
                {"id": "docs", "name": "Docs", "keywords": ["manual"]},
            ],
        }
    )
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: False,
                sections=cfg,
            )
        )
        body = build_controlled_notes(
            objective="review me",
            owner=OwnerType.HUMAN,
            state=PipelineState.REVIEW,
            flow="dag",
            acceptance=["Deliver docs/report.md"],
        )
        body = update_meta_field(body, "section", "docs", create=True)
        sections = parse_sections(body)
        assert sections is not None
        stories = [{"text": "see PIPELINE_STATUS: REVIEW later"}]
        reasons = build_review_request_reasons(sections, body=body, stories=stories)
        assert "see" not in " ".join(reasons)
        assert not any("PIPELINE_STATUS" in reason for reason in reasons)
    finally:
        set_settings(None)


def test_fill_keeps_review_when_section_is_unknown(human_env, tmp_path) -> None:
    """Refs: #9832 AC5."""
    from tasksmith import pending
    from tasksmith.human import record_human_reply
    from tasksmith.sections import sections_config_from_mapping

    store, _ch = human_env
    cfg, _ = sections_config_from_mapping(
        {
            "version": 1,
            "sections": [
                {"id": "inbox", "name": "Inbox", "default": True},
                {"id": "docs", "name": "Docs", "keywords": ["manual"]},
            ],
        }
    )
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id=st.request_channel_id,
            sections=cfg,
        )
    )
    body = build_controlled_notes(
        objective="fill gaps",
        owner=OwnerType.HUMAN,
        state=PipelineState.REVIEW,
        flow="dag",
        acceptance=["Deliver docs/report.md"],
    )
    body = update_meta_field(body, "section", "nowhere", create=True)
    gid = store.create_task("review", body=body)
    pending.register("9", f"tasksmith:{gid}")
    payload = json.dumps({"decision": "fill", "sections": {"objective": "filled objective text here"}})
    set_thinker(ScriptedThinker(f"```json\n{payload}\n```"))

    result = record_human_reply(gid, "here", ref="9")
    assert result.transitioned_to == PipelineState.REVIEW.value
    assert any("design_doc.section_unknown" in v for v in result.violations)


def test_remind_comment_is_not_a_status_marker(human_env) -> None:
    """Refs: #9810 AC6."""
    from tasksmith.human import remind_waiting_humans
    from tasksmith.reconcile import ReconcileNode

    store, _ch = human_env
    since = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    body = update_meta_field(_waiting_body(), "_waiting_since", since, create=True)
    gid = store.create_task("wait", body=body)
    pending.register("r1", f"tasksmith:{gid}")
    node = ReconcileNode(
        task_gid=gid,
        name="wait",
        category="waiting_human",
        reason="test",
        due_on=None,
        owner_type=OwnerType.HUMAN.value,
        pipeline_state=PipelineState.WAITING_HUMAN.value,
        permalink_url=None,
    )
    remind_waiting_humans([node], remind_after_hours=1)
    last_text = store.get_task_stories(gid)[-1]["text"]
    assert "_reminded_count: 1" in last_text
    assert not re.search(r"^PIPELINE_STATUS:", last_text, re.M)
