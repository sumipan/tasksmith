"""record_human_reply carries a reply through to its final state, body and pending entry."""

import json
from datetime import date

import pytest

from tasksmith import execution, pending, runtime
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections
from tasksmith.file_channel import FileChannel
from tasksmith.human import (
    collect_human_reply_violations,
    record_human_reply,
    request_human,
)
from tasksmith.language import language
from tasksmith.local import LocalTaskStore
from tasksmith.settings import Settings, set_settings

TODAY = date(2030, 1, 1)
DUE = "2030-01-10"


class _ScriptedThinker:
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
    thinker = _ScriptedThinker()
    execution.set_thinker(thinker)
    yield thinker
    execution.set_thinker(None)
    runtime.set_human_channel(None)
    runtime.set_task_store(None)
    set_settings(None)


@pytest.fixture
def thinker(_runtime):
    return _runtime


def _waiting_task(judgments: str = "A: ship now\nB: wait") -> tuple[str, str]:
    """A HUMAN task waiting on the human channel. Returns (gid, ref)."""
    body = build_controlled_notes(
        objective="decide the plan",
        draft="initial draft",
        owner="HUMAN",
        state="READY",
        judgments=judgments,
    )
    gid = str(runtime.task_store().create_task("decide", body=body))
    request_human(gid)
    ref = pending.find_by_loop_id(f"tasksmith:{gid}")
    assert ref is not None
    return gid, ref


def _read(gid: str) -> tuple[dict, dict]:
    task = runtime.task_store().get_task(gid)
    sections = parse_sections(task["body"])
    assert sections is not None
    return task, sections


def _state(gid: str) -> str:
    return parse_meta_field(_read(gid)[1], "state")


def _reply(gid: str, ref: str, **kwargs):
    return record_human_reply(gid, "my answer", ref=ref, today=TODAY, **kwargs)


def test_done_marks_task_done_and_removes_pending(thinker):
    gid, ref = _waiting_task()
    thinker.says(decision="done", choice="A", note="shipped by hand")

    result = _reply(gid, ref)

    assert result.decision == "done"
    assert result.transitioned_to == "DONE"
    task, sections = _read(gid)
    assert parse_meta_field(sections, "state") == "DONE"
    line = language().messages["human_reply.decision_draft_line"].format(decision_label="A")
    assert line in sections["draft"] and "shipped by hand" in sections["draft"]
    assert sections["judgments"].strip() == ""
    assert pending.lookup(ref) is None
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is None


def test_revise_returns_to_ready_with_note_in_draft(thinker):
    gid, ref = _waiting_task(judgments="")
    thinker.says(decision="revise", note="add the rollback plan")

    result = _reply(gid, ref)

    assert result.transitioned_to == "READY"
    _, sections = _read(gid)
    assert parse_meta_field(sections, "state") == "READY"
    assert "add the rollback plan" in sections["draft"]
    assert "initial draft" in sections["draft"]
    assert pending.lookup(ref) is None


def test_revise_with_open_judgments_is_stored_as_reported(thinker, tmp_path):
    gid, ref = _waiting_task()
    thinker.says(decision="revise", note="add the rollback plan")
    events = []

    class _Sink:
        def emit(self, event):
            events.append(event)

    metrics = tmp_path / "metrics.jsonl"

    result = _reply(gid, ref, event_sink=_Sink(), metrics_path=metrics)

    stored = _state(gid)
    assert stored == result.transitioned_to
    records = [json.loads(line) for line in metrics.read_text(encoding="utf-8").splitlines()]
    reply = [r for r in records if r["kind"] == "tasksmith_human_reply"]
    assert reply[-1]["transitioned_to"] == stored
    human_reply = [e for e in events if e.kind == "human_reply"]
    assert human_reply and stored in human_reply[-1].summary


def test_defer_keeps_waiting_and_applies_due_date(thinker):
    gid, ref = _waiting_task()
    thinker.says(decision="defer", due_on=DUE, note="after the release")

    result = _reply(gid, ref)

    assert result.decision == "defer"
    assert result.transitioned_to == "WAITING_HUMAN"
    task, sections = _read(gid)
    assert task["due_on"] == DUE
    assert parse_meta_field(sections, "state") == "WAITING_HUMAN"
    assert parse_meta_field(sections, "_reminded_count") == "0"
    comments = [c.get("text", "") for c in runtime.task_store().get_task_stories(gid)]
    assert any(f"due_on → {DUE}" in c for c in comments)
    assert pending.lookup(ref) is not None


def test_unclear_moves_to_review_and_keeps_pending(thinker, tmp_path):
    gid, ref = _waiting_task()
    thinker.says(decision="unclear")

    result = _reply(gid, ref)

    assert result.decision == "unclear"
    assert result.transitioned_to == "REVIEW"
    assert result.violations == []
    assert _state(gid) == "REVIEW"
    assert pending.lookup(ref) is not None
    follow_up = (tmp_path / "channel" / "requests" / f"{ref}.md").read_text(encoding="utf-8")
    assert language().messages["human_reply.clarify_unclear"] in follow_up


def test_fill_with_choice_writes_only_given_fields_and_returns_to_ready(thinker):
    gid, ref = _waiting_task()
    before = _read(gid)[1]
    thinker.says(
        decision="fill",
        judgment_choice="B",
        acceptance=["the plan is reviewed"],
        deliverables="",
        executor="",
    )

    result = _reply(gid, ref)

    assert result.decision == "fill"
    assert result.transitioned_to == "READY"
    _, sections = _read(gid)
    assert parse_meta_field(sections, "state") == "READY"
    assert "the plan is reviewed" in sections["acceptance"]
    assert language().messages["judgment_replace.decided"].format(choice="B") in sections["draft"]
    assert sections["judgments"].strip() == ""
    assert sections["deliverables"] == before["deliverables"]
    assert parse_meta_field(sections, "executor") == parse_meta_field(before, "executor")
    assert pending.lookup(ref) is None


def test_fill_leaving_choices_open_keeps_waiting_with_violations(thinker):
    gid, ref = _waiting_task()
    thinker.says(decision="fill", acceptance=["the plan is reviewed"])

    result = _reply(gid, ref)

    assert result.decision == "fill"
    assert result.transitioned_to == "WAITING_HUMAN"
    assert result.violations
    _, sections = _read(gid)
    assert "the plan is reviewed" in sections["acceptance"]
    assert _state(gid) == "WAITING_HUMAN"


def test_fill_with_malformed_executor_reports_violation_without_raising(thinker):
    gid, ref = _waiting_task()
    task, _ = _read(gid)
    ai_body = task["body"].replace("- owner: HUMAN", "- owner: AI")
    runtime.task_store().update_task(gid, body=ai_body)
    thinker.says(decision="fill", judgment_choice="B", executor="not an executor")

    result = _reply(gid, ref)

    assert result.transitioned_to == "WAITING_HUMAN"
    assert any(v.startswith("design_doc.executor_not_found") for v in result.violations)
    _, sections = _read(gid)
    assert parse_meta_field(sections, "executor") != "not an executor"


@pytest.mark.parametrize(
    "reply",
    ["no json here", json.dumps({"decision": "maybe"}), json.dumps({"decision": "done", "choice": "Z"})],
)
def test_uninterpretable_reply_applies_nothing_and_goes_to_review(thinker, reply):
    gid, ref = _waiting_task()
    before = _read(gid)[1]
    thinker.reply = reply

    result = _reply(gid, ref)

    assert result.decision == "unclear"
    assert result.transitioned_to == "REVIEW"
    assert result.violations
    _, sections = _read(gid)
    assert parse_meta_field(sections, "state") == "REVIEW"
    assert sections["draft"] == before["draft"]
    assert sections["judgments"] == before["judgments"]
    assert pending.lookup(ref) is not None


def _block(**payload) -> str:
    return "```json\n" + json.dumps(payload) + "\n```"


def test_last_fenced_block_wins_over_example(thinker):
    gid, ref = _waiting_task()
    thinker.reply = (
        "The format looks like this:\n"
        + _block(decision="approve")
        + "\nThe human declined, so the answer is:\n"
        + _block(decision="reject")
    )

    result = _reply(gid, ref)

    assert result.decision == "reject"
    assert _state(gid) != "DONE"


@pytest.mark.parametrize("tail", ['```json\n{"decision": \n```', '```json\n{"decision": "done"}'])
def test_broken_or_unclosed_last_block_is_json_missing(thinker, tail):
    gid, ref = _waiting_task()
    before = _read(gid)[1]
    thinker.reply = _block(decision="approve") + "\n" + tail

    result = _reply(gid, ref)

    assert result.decision == "unclear"
    assert _state(gid) == "REVIEW"
    assert language().violations["human_reply.json_missing"] in result.violations
    _, sections = _read(gid)
    assert sections["draft"] == before["draft"]
    assert sections["judgments"] == before["judgments"]


def test_bare_object_without_fence_is_read(thinker):
    gid, ref = _waiting_task()
    thinker.reply = json.dumps({"decision": "done", "choice": "A"})

    _reply(gid, ref)

    assert _state(gid) == "DONE"


def test_backticks_inside_note_do_not_split_block(thinker):
    gid, ref = _waiting_task()
    note = "use ```code``` here"
    thinker.says(decision="done", choice="A", note=note)

    result = _reply(gid, ref)

    assert result.note == note


def test_violation_reasons():
    messages = language().violations
    assert collect_human_reply_violations(None, choices=["A"]) == [messages["human_reply.json_missing"]]
    assert messages["human_reply.decision_invalid"] in collect_human_reply_violations(
        {"decision": "maybe"}, choices=[]
    )
    in_options = collect_human_reply_violations({"decision": "done", "choice": "a"}, choices=["A", "B"])
    assert in_options == []
    bad = collect_human_reply_violations({"decision": "done", "choice": "Z"}, choices=["A", "B"])
    assert bad == [messages["human_reply.choice_not_in_options"].format(choice="Z", choices=["A", "B"])]
    for decision in ("approve", "done"):
        missing = collect_human_reply_violations({"decision": decision}, choices=["A", "B"])
        assert missing == [messages["human_reply.choice_not_in_options"].format(choice="", choices=["A", "B"])]
        assert collect_human_reply_violations({"decision": decision}, choices=[]) == []
    jc = collect_human_reply_violations(
        {"decision": "fill", "judgment_choice": "Z totally other"}, choices=["A", "B"]
    )
    assert len(jc) == 1
    assert collect_human_reply_violations({"decision": "fill", "judgment_choice": "b"}, choices=["A", "B"]) == []
    assert collect_human_reply_violations(
        {"decision": "approve", "choice": "R2"},
        choices=["A", "B"],
        reminder_options={"R2": date(2030, 1, 11)},
    ) == []
    assert collect_human_reply_violations(
        {"decision": "fill", "judgment_choice": "R2"},
        choices=["A", "B"],
        reminder_options={"R2": date(2030, 1, 11)},
    )


def test_dry_run_reports_not_interpreted_and_changes_nothing(thinker):
    gid, ref = _waiting_task()
    before = runtime.task_store().get_task(gid)

    class _Forbidden:
        def ask(self, *args, **kwargs):
            raise AssertionError("thinker must not run in dry-run")

    execution.set_thinker(_Forbidden())
    result = _reply(gid, ref, dry_run=True)

    assert result.decision == "not_interpreted"
    assert result.transitioned_to == "WAITING_HUMAN"
    assert result.violations == []
    assert runtime.task_store().get_task(gid) == before
    assert pending.lookup(ref) is not None


def _channel_text(tmp_path, ref: str) -> str:
    return (tmp_path / "channel" / "requests" / f"{ref}.md").read_text(encoding="utf-8")


def _comments(gid: str) -> list[str]:
    return [c.get("text", "") for c in runtime.task_store().get_task_stories(gid)]


@pytest.mark.parametrize("decision", ["approve", "done"])
def test_approval_without_choice_is_asked_back_when_task_has_choices(thinker, tmp_path, decision):
    gid, ref = _waiting_task()
    before = _read(gid)[1]["judgments"]
    thinker.says(decision=decision)

    result = _reply(gid, ref)

    assert result.decision == "unclear"
    assert language().violations["human_reply.choice_not_in_options"].format(
        choice="", choices=["A", "B"]
    ) in result.violations
    assert _read(gid)[1]["judgments"] == before
    assert _state(gid) != "DONE"
    assert language().messages["human_reply.clarify_unresolved"].format(
        reasons="; ".join(result.violations)
    ) in _channel_text(tmp_path, ref)


@pytest.mark.parametrize("decision", ["approve", "done"])
def test_approval_without_choice_is_done_when_task_has_no_choices(thinker, decision):
    gid, ref = _waiting_task(judgments="")
    thinker.says(decision=decision)

    result = _reply(gid, ref)

    assert result.transitioned_to == "DONE"
    assert _state(gid) == "DONE"


def test_fill_with_foreign_judgment_choice_writes_nothing(thinker, tmp_path):
    gid, ref = _waiting_task()
    _, before = _read(gid)
    thinker.says(decision="fill", judgment_choice="Z totally other")

    result = _reply(gid, ref)

    assert result.violations
    _, after = _read(gid)
    assert after["judgments"] == before["judgments"]
    assert after["draft"] == before["draft"]
    assert language().messages["human_reply.clarify_unresolved"].format(
        reasons="; ".join(result.violations)
    ) in _channel_text(tmp_path, ref)


@pytest.mark.parametrize("decision", ["defer", "replan"])
def test_defer_and_replan_on_review_task_report_stored_state(thinker, tmp_path, decision):
    gid, ref = _waiting_task()
    store = runtime.task_store()
    body = store.get_task(gid)["body"]
    from tasksmith.body import update_meta_field

    store.update_task(gid, body=update_meta_field(body, "state", "REVIEW"))
    metrics = tmp_path / "metrics.jsonl"
    thinker.says(decision=decision, due_on=DUE, cascade=False)

    result = _reply(gid, ref, metrics_path=metrics)

    assert result.transitioned_to == "REVIEW"
    assert _state(gid) == "REVIEW"
    assert any("REVIEW" in c and "due_on" in c for c in _comments(gid))
    records = [json.loads(line) for line in metrics.read_text().splitlines()]
    human = [r for r in records if r["kind"] == "tasksmith_human_reply"]
    assert [r["transitioned_to"] for r in human] == ["REVIEW"]


def test_incomplete_fill_reports_stored_state_in_comment(thinker):
    gid, ref = _waiting_task()
    thinker.says(decision="fill", acceptance=["the plan is reviewed"])

    result = _reply(gid, ref)

    assert result.transitioned_to == _state(gid) == "WAITING_HUMAN"
    assert any("WAITING_HUMAN" in c for c in _comments(gid))


class _EditingThinker:
    def __init__(self, gid: str, edit) -> None:
        self.gid = gid
        self.edit = edit

    def ask(self, prompt, *, weight, timeout):
        self.edit(self.gid)
        return "```json\n" + json.dumps({"decision": "defer", "due_on": DUE}) + "\n```"


def _edit_objective(gid: str) -> None:
    from tasksmith.body import replace_editable_sections

    store = runtime.task_store()
    store.update_task(gid, body=replace_editable_sections(store.get_task(gid)["body"], draft="edited meanwhile"))


def _complete(gid: str) -> None:
    runtime.task_store().update_task(gid, completed=True)


@pytest.mark.parametrize("edit", [_edit_objective, _complete])
def test_change_during_interpretation_is_not_overwritten(thinker, tmp_path, edit):
    gid, ref = _waiting_task()
    execution.set_thinker(_EditingThinker(gid, edit))
    result = _reply(gid, ref)
    after = runtime.task_store().get_task(gid)

    assert result.decision == "not_applied"
    assert result.violations
    assert not any("my answer" in c or "due_on" in c for c in _comments(gid))
    assert after["due_on"] != DUE
    if edit is _complete:
        assert after.get("completed")
    else:
        assert "edited meanwhile" in after["body"]
    assert result.violations[0] in _channel_text(tmp_path, ref)
    assert pending.lookup(ref) is not None
