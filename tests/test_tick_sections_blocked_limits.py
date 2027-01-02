"""``tick`` section step, failed-job sweep, start-time holds, executor block, caps, ghdag results.

Everything runs against a real ``LocalTaskStore``, ``FileChannel`` and ``GhdagExecutor`` in
``tmp_path``. ``GhdagExecutor.submit`` only writes order files; no engine CLI is started.
A failed job is simulated with a hand-written done marker.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith import runtime
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.execution import GhdagExecutor, set_executor
from tasksmith.external import format_check_at
from tasksmith.file_channel import FileChannel
from tasksmith.intake import register_items
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import FinishNodeStatus, TickStatus, finish_node, tick

PROJECT = "p1"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
DEFAULT_GID = "sec-default"
LANE_GID = "sec-ops"
SECTIONS_MAPPING = {
    "version": 1,
    "sections": [
        {"id": "inbox", "gid": DEFAULT_GID, "name": "Inbox", "default": True},
        {"id": "ops", "gid": LANE_GID, "name": "Ops", "keywords": ["deploy"]},
    ],
}


@dataclass
class Env:
    root: Path
    store: LocalTaskStore

    @property
    def queue(self) -> Path:
        return self.root / "q"

    @property
    def requests(self) -> list[Path]:
        return sorted((self.root / "channel" / "requests").glob("*.md"))

    def tick(self, **kwargs):
        kwargs.setdefault("max_section", 0)
        return tick(
            project_gid=PROJECT,
            now=kwargs.pop("now", NOW),
            metrics_path=self.root / "metrics.jsonl",
            digest_state_path=self.root / "digest.json",
            **kwargs,
        )

    def state(self, gid: str) -> str | None:
        return meta(self.store, gid, "state")

    def mark_done(self, llm_uuid: str, first_line: str) -> None:
        (self.queue / "done" / llm_uuid).write_text(first_line + "\n", encoding="utf-8")

    def digest(self, llm_uuid: str) -> str:
        """The meta digest the enqueuing tick passed (the finish template echoes it)."""
        for path in self.queue.glob("*-shell-order-*.md"):
            found = re.search(r"^true (\w+)$", path.read_text(encoding="utf-8"), re.M)
            if found:
                return found.group(1)
        raise AssertionError("no shell order with a digest")

    def result_file(self, llm_uuid: str, text: str) -> Path:
        path = self.queue / f"20260110120000-claude-result-{llm_uuid}.md"
        path.write_text(text, encoding="utf-8")
        return path


@pytest.fixture
def env(tmp_path: Path):
    store = LocalTaskStore(tmp_path / "store")
    runtime.set_task_store(store)
    runtime.set_human_channel(FileChannel(tmp_path / "channel"))
    (tmp_path / "q" / "done").mkdir(parents=True)
    set_executor(
        GhdagExecutor(
            queue_dir=tmp_path / "q",
            state_dir=tmp_path / "qstate",
            route=[("claude", "m")],
            finish_template="true ${meta_digest}",
        )
    )
    config, violations = sections_config_from_mapping(SECTIONS_MAPPING)
    assert violations == []
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=PROJECT,
            executor_exists=lambda _n: True,
            timezone="UTC",
            sections=config,
            request_channel_id="c",
        )
    )
    try:
        yield Env(tmp_path, store)
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        set_executor(None)
        set_settings(None)


def meta(store: LocalTaskStore, gid: str, key: str) -> str | None:
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    return parse_meta_field(sections, key)


def body(
    *,
    owner: OwnerType = OwnerType.AI,
    state: PipelineState = PipelineState.READY,
    executor: str = "skill:writer",
    **fields: str,
) -> str:
    text = build_controlled_notes(
        objective="Write the weekly report",
        draft="initial draft",
        acceptance=["first criterion", "second criterion", "third criterion"],
        deliverables="- `docs/report.md`",
        owner=owner,
        state=state,
        flow="dag",
        executor="skill:writer",
    )
    # write the control lines raw, so a malformed value can be tested
    text = text.replace("- executor: skill:writer", f"- executor: {executor}")
    for key, value in fields.items():
        text = text.replace("- inputs:", f"- {key}: {value}\n- inputs:", 1)
    return text


def add(env: Env, name: str, **kwargs) -> str:
    return env.store.create_task(
        name, project_gid=PROJECT, section_gid=kwargs.pop("section_gid", DEFAULT_GID), body=body(**kwargs)
    )


def enqueue(env: Env, name: str = "write report", **kwargs) -> tuple[str, str]:
    """Create a READY AI task, tick it into RUNNING and return (gid, llm_uuid)."""
    gid = add(env, name, **kwargs)
    result = env.tick(max_running=5)
    assert result.status == TickStatus.ENQUEUED
    assert env.state(gid) == PipelineState.RUNNING.value
    found = re.search(rf"enqueued gid={gid} llm_uuid=(\S+)", result.message)
    assert found
    return gid, found.group(1)


# --- section step -----------------------------------------------------------------------


def test_section_step_stops_at_max_section(env) -> None:
    gids = [
        add(env, f"deploy service {i}", owner=OwnerType.HUMAN, state=PipelineState.REVIEW)
        for i in range(3)
    ]

    result = env.tick(max_section=2)

    assert [meta(env.store, g, "section") for g in gids] == ["ops", "ops", None]
    assert [env.store.get_task(g)["section_gid"] for g in gids] == [LANE_GID, LANE_GID, DEFAULT_GID]
    assert result.counts["sectioned"] == 2


def _review_then_ready(env: Env) -> tuple[str, str]:
    """Only human-owned tasks are sectioned, so the READY task is human-owned too."""
    review = add(env, "deploy review", owner=OwnerType.HUMAN, state=PipelineState.REVIEW)
    ready = add(env, "deploy report", owner=OwnerType.HUMAN)
    return review, ready


def test_ready_task_is_held_when_section_cap_runs_out(env) -> None:
    _review, ready = _review_then_ready(env)

    result = env.tick(max_section=1)

    assert env.state(ready) == PipelineState.READY.value
    assert result.status != TickStatus.REQUESTED_HUMAN
    assert f"held gid={ready}" in result.message


def test_ready_task_proceeds_with_assigned_section_when_cap_allows(env) -> None:
    _review, ready = _review_then_ready(env)

    result = env.tick(max_section=2)

    assert result.status == TickStatus.REQUESTED_HUMAN
    assert result.task_gid == ready
    assert env.state(ready) == PipelineState.WAITING_HUMAN.value
    assert meta(env.store, ready, "section") == "ops"
    assert f"held gid={ready}" not in result.message


# --- failed-job sweep --------------------------------------------------------------------


def test_failed_job_blocks_only_the_running_node_whose_job_failed(env) -> None:
    failed, failed_uuid = enqueue(env, "first")
    healthy, _healthy_uuid = enqueue(env, "second")
    env.mark_done(failed_uuid, "1")

    result = env.tick(max_running=5)

    assert env.state(failed) == PipelineState.BLOCKED.value
    assert env.state(healthy) == PipelineState.RUNNING.value
    assert f"failed_job gid={failed}" in result.message
    assert "llm: 1" in result.message
    assert f"failed_job gid={healthy}" not in result.message


@pytest.mark.parametrize("method", ["used", "failure"])
def test_unreadable_job_status_is_reported_once_and_keeps_state(env, monkeypatch, method) -> None:
    broken, _broken_uuid = enqueue(env, "first")
    failed, failed_uuid = enqueue(env, "second")
    env.mark_done(failed_uuid, "1")
    original = getattr(GhdagExecutor, method)

    def patched(self, key):
        if f":{broken}:" in key:
            raise RuntimeError("queue unreadable")
        return original(self, key)

    monkeypatch.setattr(GhdagExecutor, method, patched)

    result = env.tick(max_running=5)

    line = f"failed_job gid={broken}: could not read job status (queue unreadable)"
    assert result.message.count(line) == 1
    assert env.state(broken) == PipelineState.RUNNING.value
    assert env.state(failed) == PipelineState.BLOCKED.value


# --- start time --------------------------------------------------------------------------


def test_not_before_holds_task_until_the_time_has_passed(env) -> None:
    gid = add(env, "later", not_before=format_check_at(NOW + timedelta(hours=1)))

    early = env.tick()
    assert early.status != TickStatus.ENQUEUED
    assert env.state(gid) == PipelineState.READY.value

    late = env.tick(now=NOW + timedelta(hours=2))
    assert late.status == TickStatus.ENQUEUED
    assert env.state(gid) == PipelineState.RUNNING.value


def test_unreadable_not_before_holds_task_and_reports_it(env) -> None:
    gid = add(env, "broken", not_before="garbage")

    result = env.tick()

    assert env.state(gid) == PipelineState.READY.value
    assert f"held gid={gid}: unreadable not_before" in result.message


def test_start_on_in_the_future_holds_ai_task(env) -> None:
    gid = add(env, "tomorrow", start_on=(NOW + timedelta(days=1)).date().isoformat())

    result = env.tick()

    assert result.status != TickStatus.ENQUEUED
    assert env.state(gid) == PipelineState.READY.value


def test_unreadable_start_on_holds_ai_task(env) -> None:
    gid = add(env, "broken day", start_on="someday")

    result = env.tick()

    assert env.state(gid) == PipelineState.READY.value
    assert f"held gid={gid}: unreadable start_on" in result.message


# --- executor resolution -----------------------------------------------------------------


def test_executor_that_stops_resolving_during_tick_blocks_the_node(env) -> None:
    gid = add(env, "edited mid tick")

    def edit_executor(_reconciled) -> None:
        env.store.update_task(gid, body=body(executor="not an executor"))

    result = env.tick(on_reconcile=edit_executor)

    assert env.state(gid) == PipelineState.BLOCKED.value
    assert result.status == TickStatus.NOOP
    assert result.task_gid == gid
    assert f"ai_executor: {gid} → BLOCKED" in result.message
    assert not (env.queue / "exec.jsonl").exists()


# --- dry run -----------------------------------------------------------------------------


def _snapshot(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_dry_run_changes_no_file_and_reports_planned_work(env) -> None:
    _running, llm_uuid = enqueue(env, "running")
    add(env, "deploy unsorted", owner=OwnerType.HUMAN, state=PipelineState.REVIEW)
    human = add(env, "human work", owner=OwnerType.HUMAN, section_gid=LANE_GID, section="ops")
    env.mark_done(llm_uuid, "1")
    before = _snapshot(env.root)

    result = env.tick(dry_run=True, max_section=5)

    assert _snapshot(env.root) == before
    assert result.status == TickStatus.DRY_RUN
    assert result.task_gid == human
    assert result.request_text
    for fragment in ("dry-run section gid=", "dry-run assign_sections:", "failed_job gid="):
        assert fragment in result.message


# --- human cap ---------------------------------------------------------------------------


def _human_ready(env: Env, name: str = "human work") -> str:
    return add(env, name, owner=OwnerType.HUMAN, section_gid=LANE_GID, section="ops")


def test_ready_human_task_is_requested_when_below_cap(env) -> None:
    gid = _human_ready(env)

    result = env.tick(max_human=1)

    assert result.status == TickStatus.REQUESTED_HUMAN
    assert result.task_gid == gid
    assert env.state(gid) == PipelineState.WAITING_HUMAN.value
    assert len(env.requests) == 1


def test_human_dag_task_from_intake_is_requested_after_dependency_done(env) -> None:
    dep = add(env, "dependency", state=PipelineState.DONE)
    env.store.update_task(dep, completed=True)
    result = register_items(
        [
            {
                "text": "human step",
                "owner": "HUMAN",
                "flow": "dag",
                "depends_on": [dep],
                "acceptance": ["first criterion", "second criterion", "third criterion"],
            }
        ],
        project_id=PROJECT,
        tags=["t"],
        store=env.store,
        use_seen=False,
    )
    gid = result.created[0]
    assert meta(env.store, gid, "flow") == "dag"
    task = env.store.get_task(gid)
    env.store.update_task(
        gid,
        body=update_meta_field(
            update_meta_field(task["body"], "state", PipelineState.READY.value),
            "section",
            "ops",
            create=True,
        ),
        section_gid=LANE_GID,
    )

    tick_result = env.tick(max_human=1)

    assert tick_result.status == TickStatus.REQUESTED_HUMAN
    assert tick_result.task_gid == gid
    assert env.state(gid) == PipelineState.WAITING_HUMAN.value


def test_ready_human_task_waits_when_waiting_human_cap_is_reached(env) -> None:
    first = _human_ready(env, "first")
    env.tick(max_human=1)
    assert env.state(first) == PipelineState.WAITING_HUMAN.value
    posted = _snapshot(env.root / "channel")
    second = _human_ready(env, "second")

    result = env.tick(max_human=1)

    assert env.state(second) == PipelineState.READY.value
    assert result.status != TickStatus.REQUESTED_HUMAN
    assert _snapshot(env.root / "channel") == posted


# --- finish_node with ghdag result files -------------------------------------------------


def test_finish_node_blocks_when_ghdag_job_failed(env) -> None:
    gid, llm_uuid = enqueue(env)
    env.mark_done(llm_uuid, "1")

    result = finish_node(
        gid, result_path=env.result_file(llm_uuid, ""), meta_digest=env.digest(llm_uuid)
    )

    assert result.status == FinishNodeStatus.BLOCKED
    assert result.failed is True
    assert result.reason.startswith("LLM job")
    assert env.state(gid) == PipelineState.BLOCKED.value


def test_finish_node_without_completion_marker_raises_and_keeps_running(env) -> None:
    gid, llm_uuid = enqueue(env)
    path = env.result_file(llm_uuid, "PIPELINE_STATUS: DONE\n")

    with pytest.raises(ValueError, match="completion marker"):
        finish_node(gid, result_path=path, meta_digest=env.digest(llm_uuid))

    assert env.state(gid) == PipelineState.RUNNING.value


def test_finish_node_applies_status_line_of_successful_ghdag_job(env) -> None:
    gid, llm_uuid = enqueue(env)
    env.mark_done(llm_uuid, "0")
    path = env.result_file(llm_uuid, "work finished\nPIPELINE_STATUS: DONE\n")

    result = finish_node(gid, result_path=path, meta_digest=env.digest(llm_uuid))

    assert result.status == FinishNodeStatus.DONE
    assert env.state(gid) == PipelineState.DONE.value



# --- tick applies again a stored result whose finish step failed -------------------------


def _step_uuid(env: Env, gid: str, step: str) -> str:
    from tasksmith.execution import executor

    records = executor()._queue.find_records_by_idempotency_key(f"tasksmith:run:{gid}:0")  # type: ignore[attr-defined]
    for rec in records:
        if rec["annotations"]["step_name"] == step:
            return str(rec["uuid"])
    raise AssertionError(step)


def test_tick_applies_stored_result_when_finish_step_failed(env) -> None:
    gid, llm_uuid = enqueue(env)
    env.mark_done(llm_uuid, "0")
    (env.queue / "done" / _step_uuid(env, gid, "finish")).write_text("1\n", encoding="utf-8")
    from tasksmith.execution import executor

    llm_record = next(
        r
        for r in executor()._queue.find_records_by_idempotency_key(f"tasksmith:run:{gid}:0")  # type: ignore[attr-defined]
        if r["annotations"]["step_name"] == "llm"
    )
    Path(llm_record["result_path"]).write_text(
        "NOTE: stored note\nPIPELINE_STATUS: DONE\n", encoding="utf-8"
    )
    queued_before = sorted(p.name for p in env.queue.glob("*-order-*.md"))

    result = env.tick(max_running=5)

    assert f"finish_retry gid={gid} → DONE" in result.message
    assert env.state(gid) == PipelineState.DONE.value
    assert env.store.get_task(gid)["completed"] is True
    assert sorted(p.name for p in env.queue.glob("*-order-*.md")) == queued_before
    draft = parse_sections(env.store.get_task(gid)["body"])["draft"]
    assert draft.count("stored note") == 1


def test_tick_still_blocks_when_llm_step_failed(env) -> None:
    gid, llm_uuid = enqueue(env)
    env.mark_done(llm_uuid, "1")
    (env.queue / "done" / _step_uuid(env, gid, "finish")).write_text("1\n", encoding="utf-8")

    result = env.tick(max_running=5)

    assert f"failed_job gid={gid}" in result.message
    assert env.state(gid) == PipelineState.BLOCKED.value
