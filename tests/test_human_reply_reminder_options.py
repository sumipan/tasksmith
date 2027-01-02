"""Reminder options: posted by remind_waiting_humans, read back by record_human_reply."""

import json
import logging
import re
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from tasksmith import execution, pending, runtime
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.file_channel import FileChannel
from tasksmith.human import record_human_reply, remind_waiting_humans, request_human
from tasksmith.language import language, set_language
from tasksmith.language_en import EN
from tasksmith.local import LocalTaskStore
from tasksmith.reconcile import ReconcileCategory, ReconcileNode
from tasksmith.settings import Settings, set_settings

TODAY = date(2030, 1, 1)
SINCE = datetime(2030, 1, 1, 0, 0, tzinfo=timezone.utc)


class _Thinker:
    def __init__(self) -> None:
        self.reply = ""
        self.prompts: list[str] = []

    def ask(self, prompt, *, weight, timeout):
        self.prompts.append(prompt)
        return self.reply

    def says(self, **payload) -> None:
        self.reply = "```json\n" + json.dumps(payload) + "\n```"


@pytest.fixture(autouse=True)
def _runtime(tmp_path):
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
    runtime.set_human_channel(FileChannel(tmp_path / "channel"))
    thinker = _Thinker()
    execution.set_thinker(thinker)
    yield thinker
    set_language(None)
    execution.set_thinker(None)
    runtime.set_human_channel(None)
    runtime.set_task_store(None)
    set_settings(None)


@pytest.fixture
def thinker(_runtime):
    return _runtime


def _reminded_task(tmp_path) -> tuple[str, str, str]:
    """Waiting task with choices A/B and a due date, already reminded once. Returns (gid, ref, channel text)."""
    body = build_controlled_notes(
        objective="decide the launch",
        owner="HUMAN",
        state="READY",
        judgments="A: ship now\nB: cancel the launch",
    )
    store = runtime.task_store()
    gid = str(store.create_task("decide", body=body, due_on="2030-01-10"))
    request_human(gid)
    body = update_meta_field(
        store.get_task(gid)["body"], "_waiting_since", "2030-01-01T00:00:00Z", create=True
    )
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
    remind_waiting_humans([node], remind_after_hours=2, now=SINCE + timedelta(hours=3))
    ref = pending.find_by_loop_id(f"tasksmith:{gid}")
    assert ref is not None
    text = (tmp_path / "channel" / "requests" / f"{ref}.md").read_text(encoding="utf-8")
    return gid, ref, text


def _sections(gid: str) -> dict:
    sections = parse_sections(runtime.task_store().get_task(gid)["body"])
    assert sections is not None
    return sections


def _reply(gid, ref, **kwargs):
    return record_human_reply(gid, "B", ref=ref, today=TODAY, **kwargs)


def test_reminder_option_defers_to_date_shown(thinker, tmp_path):
    gid, ref, text = _reminded_task(tmp_path)
    assert "R2: defer to 2030-01-11" in text
    before = _sections(gid)["judgments"]
    thinker.says(decision="approve", choice="R2")

    result = _reply(gid, ref)

    task = runtime.task_store().get_task(gid)
    assert task["due_on"] == "2030-01-11"
    assert _sections(gid)["judgments"] == before
    assert parse_meta_field(_sections(gid), "state") == "WAITING_HUMAN"
    assert parse_meta_field(_sections(gid), "_remind_options") is None
    assert result.choice is None
    assert result.decision == "defer"
    assert result.transitioned_to == "WAITING_HUMAN"


def test_reminder_reject_blocks(thinker, tmp_path):
    gid, ref, _ = _reminded_task(tmp_path)
    thinker.says(decision="approve", choice="r4")

    result = _reply(gid, ref)

    assert result.decision == "reject"
    assert parse_meta_field(_sections(gid), "state") == "BLOCKED"


def test_reminder_restart_keeps_due_and_restarts_wait(thinker, tmp_path):
    gid, ref, _ = _reminded_task(tmp_path)
    thinker.says(decision="done", choice="R1")

    result = _reply(gid, ref)

    assert runtime.task_store().get_task(gid)["due_on"] == "2030-01-10"
    sections = _sections(gid)
    assert parse_meta_field(sections, "_reminded_count") == "0"
    assert parse_meta_field(sections, "_waiting_since") != "2030-01-01T00:00:00Z"
    assert parse_meta_field(sections, "_replan_count") is None
    assert parse_meta_field(sections, "_remind_options") is None
    assert result.transitioned_to == "WAITING_HUMAN"
    assert pending.lookup(ref) is not None


def test_prompt_has_today_and_reminder_lines(thinker, tmp_path):
    gid, ref, _ = _reminded_task(tmp_path)
    thinker.says(decision="unclear")

    _reply(gid, ref)

    prompt = thinker.prompts[-1]
    assert "Today: 2030-01-01 (Tuesday)" in prompt
    assert "R2: defer to 2030-01-11" in prompt
    assert "R4: withdraw" in prompt


def test_custom_pack_with_old_texts_and_prompt(thinker, tmp_path):
    old_prompt = EN.prompts["human_reply.prompt"].replace("Today: {today}\n", "")
    head, tail = old_prompt.split("Reminder options", 1)
    old_prompt = head + "Objective:" + tail.split("Objective:", 1)[1]
    set_language(
        replace(
            EN,
            messages={
                **EN.messages,
                "remind.option_a": "A: handle today",
                "remind.option_b": "B: defer to {b_date}",
                "remind.option_c": "C: defer to {c_date}",
                "remind.option_d": "D: withdraw",
            },
            prompts={**EN.prompts, "human_reply.prompt": old_prompt},
        )
    )
    gid, ref, text = _reminded_task(tmp_path)

    option_lines = [line for line in text.splitlines() if re.match(r"R\d", line)]
    assert [line[:2] for line in option_lines] == ["R1", "R2", "R3", "R4"]
    assert "R1: handle today" in text
    assert not any(re.match(r"[A-Za-z]:", line) for line in text.split("Reminder:", 1)[1].splitlines())
    assert not {line[:2] for line in option_lines} & {"A", "B"}

    thinker.says(decision="unclear")
    _reply(gid, ref)
    prompt = thinker.prompts[-1]
    assert "2030-01-01 (Tuesday)" in prompt
    assert "R2: defer to 2030-01-11" in prompt


def test_unreadable_stored_options_warn_and_ask_back(thinker, tmp_path, caplog):
    gid, ref, _ = _reminded_task(tmp_path)
    store = runtime.task_store()
    store.update_task(
        gid, body=update_meta_field(store.get_task(gid)["body"], "_remind_options", "R9=oops")
    )
    thinker.says(decision="approve", choice="R2")

    with caplog.at_level(logging.WARNING):
        result = _reply(gid, ref)

    assert any("_remind_options" in r.getMessage() for r in caplog.records)
    assert result.decision == "unclear"
    assert result.violations
    assert runtime.task_store().get_task(gid)["due_on"] == "2030-01-10"
