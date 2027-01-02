"""remind_waiting_humans reminds overdue waiting tasks and escalates them at the cap."""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith import pending, runtime
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections, update_meta_field
from tasksmith.file_channel import FileChannel
from tasksmith.human import remind_waiting_humans, request_human
from tasksmith.language import language
from tasksmith.local import LocalTaskStore
from tasksmith.reconcile import ReconcileCategory, ReconcileNode
from tasksmith.settings import Settings, set_settings

SINCE = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)
HOURS = 2
MAX_COUNT = 2


_channel_root: Path


@pytest.fixture(autouse=True)
def _runtime(tmp_path):
    global _channel_root
    _channel_root = tmp_path / "channel"
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda *_: True,
            timezone="UTC",
            request_channel_id="C1",
        )
    )
    runtime.set_task_store(LocalTaskStore(tmp_path / "store"))
    runtime.set_human_channel(FileChannel(_channel_root))
    yield
    runtime.set_human_channel(None)
    runtime.set_task_store(None)
    set_settings(None)


def _waiting(*, reminded: int = 0) -> tuple[ReconcileNode, str]:
    """A task waiting on a human since SINCE. Returns (node, ref)."""
    body = build_controlled_notes(objective="decide", owner="HUMAN", state="READY", judgments="A: yes\nB: no")
    store = runtime.task_store()
    gid = str(store.create_task("decide", body=body, due_on="2030-01-10"))
    request_human(gid)
    body = store.get_task(gid)["body"]
    body = update_meta_field(body, "_waiting_since", SINCE.strftime("%Y-%m-%dT%H:%M:%SZ"), create=True)
    body = update_meta_field(body, "_reminded_count", str(reminded), create=True)
    store.update_task(gid, body=body)
    node = ReconcileNode(
        task_gid=gid,
        name="decide",
        category=ReconcileCategory.WAITING_HUMAN,
        reason="",
        due_on="2030-01-10",
        owner_type="HUMAN",
        pipeline_state="WAITING_HUMAN",
        permalink_url=None,
    )
    ref = pending.find_by_loop_id(f"tasksmith:{gid}")
    assert ref is not None
    return node, ref


def _meta(gid: str, key: str) -> str | None:
    sections = parse_sections(runtime.task_store().get_task(gid)["body"])
    assert sections is not None
    return parse_meta_field(sections, key)


def _channel_text(ref: str) -> str:
    return (_channel_root / "requests" / f"{ref}.md").read_text(encoding="utf-8")


def _remind(node, *, after: timedelta, **kwargs):
    return remind_waiting_humans(
        [node],
        remind_after_hours=HOURS,
        remind_max_count=MAX_COUNT,
        now=SINCE + after,
        **kwargs,
    )


def test_overdue_task_gets_reminder_with_choices_and_count_incremented():
    node, ref = _waiting()

    acted = _remind(node, after=timedelta(hours=HOURS))

    assert acted == [node.task_gid]
    assert _meta(node.task_gid, "_reminded_count") == "1"
    assert _meta(node.task_gid, "state") == "WAITING_HUMAN"
    text = _channel_text(ref)
    messages = language().messages
    assert messages["remind.waiting"].format(name=node.name) in text
    assert f"R1: {messages['remind.option_a']}" in text
    assert f"R4: {messages['remind.option_d']}" in text
    reminder_part = text.split(messages["remind.waiting"].format(name=node.name), 1)[1]
    assert not re.search(r"^[A-Z]:", reminder_part, re.M)
    assert _meta(node.task_gid, "_remind_options") == "R1, R2=2030-01-11, R3=2030-01-07, R4"
    assert pending.lookup(ref) is not None


def test_task_inside_threshold_gets_nothing():
    node, ref = _waiting()
    before = runtime.task_store().get_task(node.task_gid)
    channel_before = _channel_text(ref)

    acted = _remind(node, after=timedelta(hours=HOURS) - timedelta(minutes=1))

    assert acted == []
    assert runtime.task_store().get_task(node.task_gid) == before
    assert _channel_text(ref) == channel_before


def test_threshold_grows_with_each_reminder():
    node, _ = _waiting(reminded=1)

    assert _remind(node, after=timedelta(hours=HOURS)) == []
    assert _remind(node, after=timedelta(hours=3 * HOURS)) == [node.task_gid]
    assert _meta(node.task_gid, "_reminded_count") == "2"


def test_task_with_reminders_off_is_skipped():
    node, _ = _waiting()
    store = runtime.task_store()
    body = update_meta_field(store.get_task(node.task_gid)["body"], "_remind", "off", create=True)
    store.update_task(node.task_gid, body=body)

    assert _remind(node, after=timedelta(days=30)) == []
    assert _meta(node.task_gid, "_reminded_count") == "0"


def test_escalates_to_review_and_removes_pending_at_max_count():
    node, ref = _waiting(reminded=MAX_COUNT)

    acted = _remind(node, after=timedelta(days=30))

    assert acted == [node.task_gid]
    assert _meta(node.task_gid, "state") == "REVIEW"
    assert pending.lookup(ref) is None
    assert _meta(node.task_gid, "_remind_options") is None
    assert pending.find_by_loop_id(f"tasksmith:{node.task_gid}") is None
    assert language().messages["remind.escalated"].format(name=node.name) in _channel_text(ref)


def test_dry_run_lists_tasks_without_writing():
    node, ref = _waiting()
    escalating, escalating_ref = _waiting(reminded=MAX_COUNT)
    store = runtime.task_store()
    before = {n.task_gid: store.get_task(n.task_gid) for n in (node, escalating)}
    channel_before = {r: _channel_text(r) for r in (ref, escalating_ref)}

    acted = remind_waiting_humans(
        [node, escalating],
        remind_after_hours=HOURS,
        remind_max_count=MAX_COUNT,
        now=SINCE + timedelta(days=30),
        dry_run=True,
    )

    assert acted == [node.task_gid, escalating.task_gid]
    for n in (node, escalating):
        assert store.get_task(n.task_gid) == before[n.task_gid]
    assert {r: _channel_text(r) for r in (ref, escalating_ref)} == channel_before
    assert pending.lookup(ref) is not None
    assert pending.lookup(escalating_ref) is not None
