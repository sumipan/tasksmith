"""Tick and finish-node. See issue #7527 AC6–AC7."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes, parse_sections, update_meta_field
from tasksmith.execution import ExecutorKind, set_executor
from tasksmith.model import OwnerType, PipelineState
from tasksmith.runtime import set_human_channel, set_task_store
from tasksmith.settings import Settings, set_settings, settings
from tasksmith.tick import aggregate_metrics, finish_node, recover, tick


@dataclass
class RecordingExecutor:
    submits: list[tuple[str, str, str, str]] = field(default_factory=list)

    def used(self, idempotency_key: str) -> bool:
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
        return None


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


def test_tick_enqueues_ai_node_once(orchestration_env) -> None:
    """Refs: #7527 AC6."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)

    first = tick(max_running=1)
    assert first.status == "enqueued"
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: RUNNING" in secs["control"]
    assert len(recorder.submits) == 1
    assert recorder.submits[0][0] == gid

    tick(max_running=1)
    assert len(recorder.submits) == 1


def test_tick_max_running_zero_keeps_ai_ready(orchestration_env) -> None:
    """Refs: #10149."""
    store = orchestration_env
    gid = store.create_task("AI node", body=_ai_ready_body())
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick(max_running=0)
    assert len(recorder.submits) == 0
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]
    assert "skip ai: RUNNING=0 at cap --max=0" in result.message


def test_tick_max_running_zero_still_requests_human(orchestration_env) -> None:
    """Refs: #10149."""
    store = orchestration_env
    set_human_channel(_TickHumanChannel())
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id="local",
        )
    )
    ai_gid = store.create_task("ai", body=_ai_ready_body())
    human_body = build_controlled_notes(
        objective="human gate",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
    )
    human_gid = store.create_task("human", body=human_body)
    set_executor(RecordingExecutor())
    result = tick(max_running=0)
    ai_secs = parse_sections(store.get_task(ai_gid)["body"])
    assert ai_secs and "state: READY" in ai_secs["control"]
    human_secs = parse_sections(store.get_task(human_gid)["body"])
    assert human_secs and "state: WAITING_HUMAN" in human_secs["control"]
    assert result.status == "requested_human"
    set_human_channel(None)


def test_tick_max_running_zero_still_runs_external_probe(orchestration_env) -> None:
    """Refs: #10149."""
    from tasksmith.body import parse_meta_field
    from tasksmith.external import ProbeResult, new_external_body

    probe_calls: list[int] = []

    def recording_probe(_task: dict, _params: dict[str, str]) -> ProbeResult:
        probe_calls.append(1)
        return ProbeResult(status="done")

    store = orchestration_env
    set_human_channel(_TickHumanChannel())
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id="local",
            timezone="UTC",
            probes={"rec": recording_probe},
        )
    )
    store.create_task("ai", body=_ai_ready_body())
    now = datetime(2026, 11, 21, 12, 0, tzinfo=timezone.utc)
    ext_body = new_external_body(
        objective="wait",
        check="rec",
        check_at=datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc),
        check_every=30,
        check_max=5,
    )
    ext_gid = store.create_task("ext", body=ext_body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    tick(max_running=0, now=now)
    assert len(recorder.submits) == 0
    assert len(probe_calls) == 1
    ext_secs = parse_sections(store.get_task(ext_gid)["body"])
    assert ext_secs is not None
    assert parse_meta_field(ext_secs, "state") == PipelineState.DONE.value
    set_human_channel(None)


def test_tick_rejects_negative_max_running(orchestration_env) -> None:
    """Refs: #10149."""
    store = orchestration_env
    store.create_task("AI node", body=_ai_ready_body())
    recorder = RecordingExecutor()
    set_executor(recorder)
    with pytest.raises(ValueError, match="--max must be 0 or greater"):
        tick(max_running=-1)
    assert len(recorder.submits) == 0


def test_finish_node_and_recover(orchestration_env, tmp_path) -> None:
    """Refs: #7527 AC7."""
    store = orchestration_env
    ready_body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=ready_body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    tick()
    digest = recorder.submits[0][3]

    done_path = tmp_path / "done.md"
    done_path.write_text("ok\nPIPELINE_STATUS: DONE\n", encoding="utf-8")
    fr = finish_node(gid, result_path=done_path, meta_digest=digest)
    assert fr.status == "DONE"
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: DONE" in secs["control"]

    ready_body2 = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid2 = store.create_task("AI blocked", body=ready_body2)
    recorder2 = RecordingExecutor()
    set_executor(recorder2)
    tick()
    digest2 = recorder2.submits[-1][3]
    blocked_path = tmp_path / "blocked.md"
    blocked_path.write_text("fail\nPIPELINE_STATUS: BLOCKED\n", encoding="utf-8")
    fr2 = finish_node(gid2, result_path=blocked_path, meta_digest=digest2)
    assert fr2.status == "BLOCKED"

    rr = recover(gid2)
    assert rr.status == "recovered"
    secs2 = parse_sections(store.get_task(gid2)["body"])
    assert secs2 and "state: READY" in secs2["control"]


@pytest.fixture
def multi_executor_env(orchestration_env, tmp_path):
    """Settings with a custom agent executor kind alongside the default skill executor."""
    from tasksmith.settings import set_settings

    store = orchestration_env
    agent_rec = RecordingExecutor()
    skill_rec = RecordingExecutor()
    set_executor(skill_rec)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            executor_kinds={
                "agent": ExecutorKind(
                    exists=lambda name: name == "alice",
                    executor=agent_rec,
                )
            },
        )
    )
    return store, agent_rec, skill_rec


def test_tick_submits_to_registered_kind_executor(multi_executor_env, tmp_path) -> None:
    """Refs: #8413 AC6."""
    store, agent_rec, skill_rec = multi_executor_env
    agent_body = build_controlled_notes(
        objective="Agent run",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="agent:alice",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    store.create_task("Agent", body=agent_body)
    result = tick()
    assert result.status == "enqueued"
    assert len(agent_rec.submits) == 1
    assert not skill_rec.submits
    prompt = agent_rec.submits[0][1]
    assert any(line.strip() == "executor: agent:alice" for line in prompt.splitlines())
    assert not any(line.startswith("skill:") for line in prompt.splitlines())


def test_tick_submits_skill_node_to_default_executor(multi_executor_env, tmp_path) -> None:
    """Refs: #8413 AC7."""
    store, agent_rec, skill_rec = multi_executor_env
    skill_body = build_controlled_notes(
        objective="Skill run",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    store.create_task("Skill", body=skill_body)
    result = tick()
    assert result.status == "enqueued"
    assert len(skill_rec.submits) == 1
    assert not agent_rec.submits
    prompt = skill_rec.submits[0][1]
    assert any(line.strip() == "skill: demo" for line in prompt.splitlines())


def test_tick_blocks_node_with_unavailable_executor(multi_executor_env, tmp_path) -> None:
    """Refs: #8413 AC8."""
    from tasksmith.settings import set_settings

    store, agent_rec, skill_rec = multi_executor_env
    bob_available = [True]

    def agent_exists(name: str) -> bool:
        if name == "bob":
            if bob_available[0]:
                bob_available[0] = False
                return True
            return False
        return name == "alice"

    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            executor_kinds={
                "agent": ExecutorKind(
                    exists=agent_exists,
                    executor=agent_rec,
                )
            },
        )
    )
    body = build_controlled_notes(
        objective="Missing agent",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="agent:bob",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("Blocked agent", body=body)
    result = tick()
    assert result.status == "noop"
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: BLOCKED" in secs["control"]
    assert not agent_rec.submits
    assert not skill_rec.submits


def test_tick_relaxed_agent_enqueue_without_strict_sections(tmp_path, multi_executor_env) -> None:
    """Refs: #8413 AC3."""
    from tasksmith.settings import set_settings

    store, agent_rec, _skill_rec = multi_executor_env
    agent_rec = RecordingExecutor()
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            executor_kinds={
                "agent": ExecutorKind(
                    exists=lambda name: name == "alice",
                    executor=agent_rec,
                    relaxed_design_doc=True,
                )
            },
        )
    )
    body = build_controlled_notes(
        objective="Loose task",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="agent:alice",
        acceptance=[],
        deliverables="",
    )
    store.create_task("Loose", body=body)
    result = tick()
    assert result.status == "enqueued"
    assert len(agent_rec.submits) == 1


class FailureTrackingExecutor:
    def __init__(self) -> None:
        self.failure_calls: list[str] = []
        self.used_keys: set[str] = set()

    def used(self, idempotency_key: str) -> bool:
        return idempotency_key in self.used_keys

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        self.used_keys.add(idempotency_key)
        return "job-uuid"

    def failure(self, idempotency_key: str) -> str | None:
        self.failure_calls.append(idempotency_key)
        return "llm: boom" if idempotency_key in self.used_keys else None


def test_failed_job_sweep_asks_kind_executor(tmp_path, orchestration_env) -> None:
    """Refs: #8413 AC9."""
    from tasksmith.settings import set_settings

    store = orchestration_env
    agent_fail = FailureTrackingExecutor()
    skill_track = FailureTrackingExecutor()
    set_executor(skill_track)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda name: name == "demo",
            executor_kinds={"agent": ExecutorKind(exists=lambda n: n == "alice", executor=agent_fail)},
        )
    )
    body = build_controlled_notes(
        objective="Agent run",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="agent:alice",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("Running agent", body=body)
    key = "tasksmith:run:{0}:0".format(gid)
    agent_fail.used_keys.add(key)

    tick()
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: BLOCKED" in secs["control"]
    assert agent_fail.failure_calls == [key]
    assert not skill_track.failure_calls


def test_tick_failed_job_blocked_even_if_name_no_longer_exists(tmp_path, orchestration_env) -> None:
    """Refs: #8413 — the failure sweep routes by kind and does not require exists(name)."""
    from tasksmith.settings import set_settings

    store = orchestration_env
    skill_track = FailureTrackingExecutor()
    set_executor(skill_track)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: False,
        )
    )
    body = build_controlled_notes(
        objective="Skill run",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("Running skill", body=body)
    key = "tasksmith:run:{0}:0".format(gid)
    skill_track.used_keys.add(key)

    tick()
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: BLOCKED" in secs["control"]
    assert skill_track.failure_calls == [key]


def _language_without_waiting_external(monkeypatch):
    from tasksmith.language import LanguagePack
    from tasksmith.language_en import EN

    messages = {k: v for k, v in EN.messages.items() if k != "reconcile.waiting_external"}
    pack = LanguagePack(
        headings=EN.headings,
        original_notes_heading=EN.original_notes_heading,
        meta_tip=EN.meta_tip,
        messages=messages,
        violations=EN.violations,
        word_lists=EN.word_lists,
        prompts=EN.prompts,
    )
    monkeypatch.setattr("tasksmith.reconcile.language", lambda: pack)
    return pack


def test_tick_raises_and_writes_error_metrics_on_reconcile_failure(
    orchestration_env, tmp_path, monkeypatch
) -> None:
    """Refs: #8656 AC3."""
    from tasksmith.body import build_controlled_notes
    from tasksmith.model import OwnerType, PipelineState

    store = orchestration_env
    store.create_task(
        "external gate",
        body=build_controlled_notes(
            objective="vendor",
            owner=OwnerType.EXTERNAL,
            state=PipelineState.READY,
            flow="dag",
        ),
    )
    _language_without_waiting_external(monkeypatch)
    metrics_path = tmp_path / "metrics.jsonl"
    with pytest.raises(KeyError):
        tick(metrics_path=metrics_path)
    last = json.loads(metrics_path.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert last["status"] == "error"
    assert "KeyError" in last["message"]


@dataclass
class BoomExecutor:
    def used(self, idempotency_key: str) -> bool:
        return False

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        del task_id, prompt, idempotency_key, meta_digest
        raise RuntimeError("boom")

    def failure(self, idempotency_key: str) -> str | None:
        del idempotency_key
        return None


@dataclass
class _NoneSubmitUnusedExecutor:
    """submit always returns None; idempotency key never marked used."""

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
        del task_id, prompt, idempotency_key, meta_digest
        return None

    def failure(self, idempotency_key: str) -> str | None:
        del idempotency_key
        return None


@dataclass
class _NoneSubmitUsedAfterExecutor:
    """submit returns None; used is False until submit, then True for that key."""

    _submitted_keys: set[str] = field(default_factory=set)

    def used(self, idempotency_key: str) -> bool:
        return idempotency_key in self._submitted_keys

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        del task_id, prompt, meta_digest
        self._submitted_keys.add(idempotency_key)
        return None

    def failure(self, idempotency_key: str) -> str | None:
        del idempotency_key
        return None


@dataclass
class _NoneSubmitRecheckBoomExecutor:
    _submitted: bool = False

    def used(self, idempotency_key: str) -> bool:
        del idempotency_key
        if self._submitted:
            raise RuntimeError("recheck boom")
        return False

    def submit(
        self,
        task_id: str,
        prompt: str,
        *,
        idempotency_key: str,
        meta_digest: str,
    ) -> str | None:
        del task_id, prompt, idempotency_key, meta_digest
        self._submitted = True
        return None

    def failure(self, idempotency_key: str) -> str | None:
        del idempotency_key
        return None


def test_tick_blocks_ai_node_when_submit_returns_none_and_key_is_unused(
    orchestration_env,
) -> None:
    """Refs: #9837 AC1."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=body)
    set_executor(_NoneSubmitUnusedExecutor())
    result = tick()
    assert result.status == "noop"
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: BLOCKED" in secs["control"]
    idem = f"tasksmith:run:{gid}:0"
    stories = store.get_task_stories(gid)
    assert any(idem in (s.get("text") or "") for s in stories)
    assert idem in result.message


def test_tick_keeps_ai_node_running_when_submit_returns_none_and_key_is_used(
    orchestration_env,
) -> None:
    """Refs: #9837 AC2."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=body)
    set_executor(_NoneSubmitUsedAfterExecutor())
    result = tick()
    assert result.status == "noop"
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: RUNNING" in secs["control"]


def test_tick_blocks_ai_node_when_key_recheck_raises(orchestration_env) -> None:
    """Refs: #9837 AC3."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=body)
    set_executor(_NoneSubmitRecheckBoomExecutor())
    with pytest.raises(RuntimeError, match="recheck boom"):
        tick()
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: BLOCKED" in secs["control"]


def test_tick_blocks_ai_node_when_submit_raises(orchestration_env) -> None:
    """Refs: #8656 AC4."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("AI node", body=body)
    set_executor(BoomExecutor())
    with pytest.raises(RuntimeError, match="boom"):
        tick()
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: BLOCKED" in secs["control"]
    stories = store.get_task_stories(gid)
    assert any("boom" in (s.get("text") or "") for s in stories)

    recover(gid)
    set_executor(RecordingExecutor())
    tick()
    task = store.get_task(gid)
    secs = parse_sections(task["body"])
    assert secs and "state: RUNNING" in secs["control"]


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


def _ai_review_body() -> str:
    return build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )


@dataclass
class _TickHumanChannel:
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


@dataclass
class _RecordingTickHumanChannel:
    asks: list[str] = field(default_factory=list)

    def ask(self, text: str) -> str:
        self.asks.append(text)
        return "1"

    def follow_up(self, ref: str, text: str) -> None:
        del ref, text

    def announce(self, text: str) -> None:
        del text

    def link(self, ref: str) -> str | None:
        del ref
        return None


def _enable_review_channel(channel: _RecordingTickHumanChannel) -> None:
    set_human_channel(channel)
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id="local",
        )
    )


def test_tick_auto_readies_clean_ai_review_without_human_channel_message(orchestration_env) -> None:
    """Refs: #10203 AC1."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    gid = store.create_task("review-ai", body=_ai_review_body())
    set_executor(RecordingExecutor())
    result = tick(max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]
    assert "state: RUNNING" not in secs["control"]
    assert channel.asks == []
    assert f"auto_ready gid={gid}" in result.message
    assert result.counts.get("auto_ready") == 1
    set_human_channel(None)


def test_tick_keeps_ai_review_when_judgments_need_human_input(orchestration_env) -> None:
    """Refs: #10203 AC2."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
        executor="skill:demo",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
        judgments="Pick A or B",
    )
    gid = store.create_task("judgment", body=body)
    tick(max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]
    assert len(channel.asks) == 1
    set_human_channel(None)


def test_tick_keeps_ai_review_when_design_doc_violates_and_requests_review(orchestration_env) -> None:
    """Refs: #10203 AC3."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    body = build_controlled_notes(
        objective="Run demo skill",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
        executor="",
        acceptance=["Save output to docs/out.md"],
        deliverables="- docs/out.md",
    )
    gid = store.create_task("violating", body=body)
    tick(max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]
    assert len(channel.asks) == 1
    assert "executor" in channel.asks[0].lower() or "Executor" in channel.asks[0]
    set_human_channel(None)


def test_tick_keeps_ai_review_when_review_comment_has_detail(orchestration_env) -> None:
    """Refs: #10203 AC4."""
    from tasksmith.transition import transition_task

    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    gid = store.create_task("detail", body=_ai_review_body())
    transition_task(
        gid,
        state=PipelineState.REVIEW,
        actor="test",
        execution_id="test-detail",
        detail="needs clarification from a human",
    )
    tick(max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]
    set_human_channel(None)


def test_tick_skips_new_review_request_when_already_requested(orchestration_env) -> None:
    """Refs: #10203 AC5."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    body = update_meta_field(
        _ai_review_body(), "_review_requested", "2026-12-16T12:00:00Z", create=True,
    )
    gid = store.create_task("waiting", body=body)
    tick(max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]
    assert channel.asks == []
    set_human_channel(None)


def test_tick_keeps_personal_review_tasks(orchestration_env) -> None:
    """Refs: #10203 AC6."""
    store = orchestration_env
    body = build_controlled_notes(
        objective="personal item",
        owner=OwnerType.HUMAN,
        state=PipelineState.REVIEW,
        flow="personal",
    )
    gid = store.create_task("personal", body=body)
    tick()
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]


def test_tick_dry_run_reports_auto_ready_without_state_change(orchestration_env) -> None:
    """Refs: #10203 AC7."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    gid = store.create_task("dry", body=_ai_review_body())
    result = tick(dry_run=True, max_review=3)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: REVIEW" in secs["control"]
    assert f"dry-run auto_ready gid={gid}" in result.message
    set_human_channel(None)


def test_tick_auto_readies_all_clean_ai_reviews_beyond_daily_cap(orchestration_env) -> None:
    """Refs: #10203 AC8."""
    store = orchestration_env
    channel = _RecordingTickHumanChannel()
    _enable_review_channel(channel)
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id="local",
            review_daily_cap=3,
        )
    )
    gids = [store.create_task(f"r{i}", body=_ai_review_body()) for i in range(5)]
    result = tick(max_review=1)
    for gid in gids:
        secs = parse_sections(store.get_task(gid)["body"])
        assert secs and "state: READY" in secs["control"]
    assert result.counts.get("auto_ready") == 5
    assert channel.asks == []
    set_human_channel(None)


def test_tick_auto_readies_ai_review_during_quiet_hours(orchestration_env) -> None:
    """Refs: #10203 AC9."""
    store = orchestration_env
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            timezone="UTC",
            quiet_hours=("22:00", "07:00"),
        )
    )
    gid = store.create_task("quiet", body=_ai_review_body())
    now = datetime(2026, 12, 17, 23, 0, tzinfo=timezone.utc)
    result = tick(now=now)
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]
    assert f"auto_ready gid={gid}" in result.message


def test_tick_does_not_start_auto_readied_ai_until_not_before(orchestration_env) -> None:
    """Refs: #10203 AC10."""
    store = orchestration_env
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    nb = (now + timedelta(minutes=5)).isoformat()
    body = update_meta_field(_ai_review_body(), "not_before", nb, create=True)
    gid = store.create_task("held", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    first = tick(now=now)
    assert f"auto_ready gid={gid}" in first.message
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]
    tick(now=now)
    assert len(recorder.submits) == 0


def test_tick_does_not_start_ai_node_while_not_before_is_in_the_future(orchestration_env) -> None:
    """Refs: #9772 AC1."""
    store = orchestration_env
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    nb = (now + timedelta(minutes=1)).isoformat()
    body = update_meta_field(_ai_ready_body(), "not_before", nb, create=True)
    gid = store.create_task("held", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    tick(now=now)
    assert len(recorder.submits) == 0
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]


def test_tick_starts_ai_node_when_not_before_is_in_the_past(orchestration_env) -> None:
    """Refs: #9772 AC2."""
    store = orchestration_env
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    nb = (now - timedelta(minutes=1)).isoformat()
    body = update_meta_field(_ai_ready_body(), "not_before", nb, create=True)
    gid = store.create_task("ready", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick(now=now)
    assert result.status == "enqueued"
    assert result.task_gid == gid
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: RUNNING" in secs["control"]


def test_tick_starts_later_ready_ai_node_when_earlier_one_is_held_by_not_before(
    orchestration_env,
) -> None:
    """Refs: #9772 AC3."""
    store = orchestration_env
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    nb = (now + timedelta(minutes=5)).isoformat()
    gid_first = store.create_task(
        "first",
        body=update_meta_field(_ai_ready_body(), "not_before", nb, create=True),
    )
    gid_second = store.create_task("second", body=_ai_ready_body())
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick(now=now)
    assert result.task_gid == gid_second
    assert recorder.submits[0][0] == gid_second
    secs_first = parse_sections(store.get_task(gid_first)["body"])
    assert secs_first and "state: READY" in secs_first["control"]


def test_tick_requests_human_for_later_ready_node_when_earlier_is_held_by_not_before(
    orchestration_env,
) -> None:
    """Refs: #9772 AC4."""
    store = orchestration_env
    set_human_channel(_TickHumanChannel())
    st = settings()
    set_settings(
        Settings(
            state_dir=st.state_dir,
            project_id=st.project_id,
            executor_exists=st.executor_exists,
            request_channel_id="local-file",
        )
    )
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    human_body = build_controlled_notes(
        objective="human gate",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
    )
    nb = (now + timedelta(minutes=5)).isoformat()
    gid_first = store.create_task(
        "first",
        body=update_meta_field(human_body, "not_before", nb, create=True),
    )
    gid_second = store.create_task("second", body=human_body)
    result = tick(now=now)
    assert result.status == "requested_human"
    assert result.task_gid == gid_second
    secs_first = parse_sections(store.get_task(gid_first)["body"])
    assert secs_first and "state: READY" in secs_first["control"]
    secs_second = parse_sections(store.get_task(gid_second)["body"])
    assert secs_second and "state: WAITING_HUMAN" in secs_second["control"]
    set_human_channel(None)


def test_tick_holds_ai_node_with_unreadable_not_before_and_reports_hold(
    orchestration_env,
) -> None:
    """Refs: #9772 AC5."""
    store = orchestration_env
    now = datetime(2026, 12, 13, 10, 0, tzinfo=ZoneInfo("UTC"))
    body = update_meta_field(_ai_ready_body(), "not_before", "tomorrow", create=True)
    gid = store.create_task("bad-nb", body=body)
    recorder = RecordingExecutor()
    set_executor(recorder)
    result = tick(now=now)
    assert gid in result.message
    assert "unreadable not_before" in result.message
    assert len(recorder.submits) == 0
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs and "state: READY" in secs["control"]


def test_aggregate_metrics_counts_non_numeric_task_ids(tmp_path) -> None:
    """Refs: #8675 AC6."""
    metrics_path = tmp_path / "metrics.jsonl"
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc)
    record = {
        "kind": "tasksmith_tick",
        "task_gid": "abc-1",
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "status": "ok",
    }
    metrics_path.write_text(json.dumps(record) + "\n", encoding="utf-8")
    summary = aggregate_metrics(metrics_path, days=7, now=now)
    assert summary["tick_count"] == 1
    assert "fixture_excluded" not in summary
