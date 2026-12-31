"""CLI flow commands: sections, adopt, reconcile, metrics, intake and human steps."""

import json
import re

import pytest

from tasksmith import cli, execution, runtime, settings
from tasksmith.body import new_controlled_notes, update_meta_field
from tasksmith.local import LocalTaskStore


@pytest.fixture(autouse=True)
def clean_globals(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)

    def reset():
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        settings.set_settings(None)
        execution.set_thinker(None)
        execution.set_executor(None)

    reset()
    yield
    reset()


class ScriptedThinker:
    def __init__(self, reply):
        self.reply = reply
        self.prompts = []

    def ask(self, prompt, *, weight, timeout):
        self.prompts.append(prompt)
        return self.reply


def run(tmp_path, capsys, *argv):
    code = cli.main(["--root", str(tmp_path), *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_json(tmp_path, capsys, *argv, expect=0):
    code, out, err = run(tmp_path, capsys, *argv, "--json")
    assert code == expect, err
    return json.loads(out)


def add(tmp_path, capsys, name, tag="t"):
    payload = run_json(tmp_path, capsys, "add", "--name", name, "--tag", tag)
    return payload["created"][0]["gid"]


def state_of(tmp_path, capsys, gid):
    return run_json(tmp_path, capsys, "show", gid)["state"]


def create_in_state(tmp_path, state, name="t"):
    body = update_meta_field(new_controlled_notes(objective="o"), "state", state)
    return str(LocalTaskStore(tmp_path).create_task(name, body=body))


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


# --- section --------------------------------------------------------------

SECTIONS = {
    "sections": [
        {"id": "docs", "gid": "10", "name": "Docs", "keywords": ["docs"]},
        {"id": "other", "gid": "20", "name": "Other", "default": True},
    ]
}


def test_section_assigns_and_reports_json(tmp_path, capsys):
    cfg = write_json(tmp_path / "sections.json", SECTIONS)
    gid = add(tmp_path, capsys, "update the docs")
    payload = run_json(tmp_path, capsys, "section", "--sections-file", cfg)
    assert set(payload) == {"assignments", "counts"}
    assert [a["section_id"] for a in payload["assignments"]] == ["docs"]
    assert run_json(tmp_path, capsys, "show", gid)["section"] == "10"


def test_section_text_output_lists_assignment(tmp_path, capsys):
    cfg = write_json(tmp_path / "sections.json", SECTIONS)
    gid = add(tmp_path, capsys, "update the docs")
    code, out, _ = run(tmp_path, capsys, "section", "--sections-file", cfg)
    assert code == 0
    assert out.split()[0] == gid


def test_section_dry_run_writes_nothing(tmp_path, capsys):
    cfg = write_json(tmp_path / "sections.json", SECTIONS)
    gid = add(tmp_path, capsys, "update the docs")
    payload = run_json(tmp_path, capsys, "section", "--sections-file", cfg, "--dry-run")
    assert payload["dry_run"] is True
    assert [a["task_gid"] for a in payload["assignments"]] == [gid]
    assert run_json(tmp_path, capsys, "show", gid)["section"] is None


def test_section_requires_sections_file_with_root(tmp_path, capsys):
    code, _, err = run(tmp_path, capsys, "section")
    assert code == 2
    assert "error[CLI_USAGE]" in err


# --- adopt / reconcile / metrics -----------------------------------------


def _completed_in_store(tmp_path, capsys):
    gid = add(tmp_path, capsys, "finished elsewhere")
    run_json(tmp_path, capsys, "approve", gid)
    runtime.task_store().update_task(gid, completed=True)
    return gid


def test_adopt_moves_externally_completed_task_to_done(tmp_path, capsys):
    gid = _completed_in_store(tmp_path, capsys)
    code, out, _ = run(tmp_path, capsys, "adopt")
    assert code == 0 and "adopted=1" in out
    assert state_of(tmp_path, capsys, gid) == "DONE"


def test_adopt_json_reports_adopted_gids(tmp_path, capsys):
    gid = _completed_in_store(tmp_path, capsys)
    payload = run_json(tmp_path, capsys, "adopt")
    assert payload["adopted"] == [gid]
    assert payload["dry_run"] is False


def test_adopt_dry_run_writes_nothing(tmp_path, capsys):
    gid = _completed_in_store(tmp_path, capsys)
    payload = run_json(tmp_path, capsys, "adopt", "--dry-run")
    assert payload["dry_run"] is True and payload["adopted"] == [gid]
    assert state_of(tmp_path, capsys, gid) == "READY"
    code, out, _ = run(tmp_path, capsys, "adopt", "--dry-run")
    assert code == 0 and out.startswith("dry-run ")


def test_reconcile_buckets_tasks(tmp_path, capsys):
    review = add(tmp_path, capsys, "needs review")
    ready = add(tmp_path, capsys, "is ready")
    run_json(tmp_path, capsys, "approve", ready)
    payload = run_json(tmp_path, capsys, "reconcile")
    assert [n["gid"] for n in payload["review"]] == [review]
    code, out, _ = run(tmp_path, capsys, "reconcile")
    assert code == 0
    assert out.splitlines()[0].startswith("ready=")
    assert "review=1" in out.splitlines()[0]


def test_metrics_text_and_json(tmp_path, capsys):
    payload = run_json(tmp_path, capsys, "metrics", "--days", "3")
    assert payload["period_days"] == 3
    code, out, _ = run(tmp_path, capsys, "metrics")
    assert code == 0 and "period_days: 7" in out


def test_metrics_rejects_zero_days(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        run(tmp_path, capsys, "metrics", "--days", "0")
    assert exc.value.code == 2
    assert "error[CLI_USAGE]" in capsys.readouterr().err


# --- intake ---------------------------------------------------------------

ITEMS = [{"text": "alpha", "source_id": "s1"}, {"text": "beta", "source_id": "s2"}]


def test_intake_registers_tasks_and_records_source_ids(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", ITEMS)
    payload = run_json(tmp_path, capsys, "intake", "--items", items, "--tag", "inbox")
    assert [c["name"] for c in payload["created"]] == ["alpha", "beta"]
    tasks = run_json(tmp_path, capsys, "list")
    assert sorted(t["name"] for t in tasks) == ["alpha", "beta"]
    assert all(t["tags"] == ["inbox"] for t in tasks)
    assert run_json(tmp_path, capsys, "intake-seen") == {"count": 2}
    code, out, _ = run(tmp_path, capsys, "intake-seen")
    assert code == 0 and out.strip() == "2"


def test_intake_repeat_skips_everything(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", ITEMS)
    run_json(tmp_path, capsys, "intake", "--items", items, "--tag", "inbox")
    code, out, _ = run(tmp_path, capsys, "intake", "--items", items, "--tag", "inbox")
    assert code == 0
    assert "created=0" in out and "skipped=2" in out
    assert len(run_json(tmp_path, capsys, "list")) == 2


def test_intake_dry_run_creates_nothing(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", ITEMS)
    code, out, _ = run(tmp_path, capsys, "intake", "--items", items, "--tag", "x", "--dry-run")
    assert code == 0 and out.startswith("dry-run ")
    assert run_json(tmp_path, capsys, "list", "--status", "all") == []
    assert run_json(tmp_path, capsys, "intake-seen") == {"count": 0}


def test_intake_non_array_is_usage_error(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", {"text": "x"})
    code, _, err = run(tmp_path, capsys, "intake", "--items", items, "--tag", "x")
    assert code == 2
    assert "error[CLI_USAGE]" in err


def test_intake_failed_item_exits_one(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", [{"text": "ok"}, {"text": "bad", "source_id": 5}])
    code, _, err = run(tmp_path, capsys, "intake", "--items", items, "--tag", "x")
    assert code == 1
    assert "failed:" in err


def test_intake_seen_unseen_drops_recorded_ids(tmp_path, capsys):
    items = write_json(tmp_path / "items.json", ITEMS)
    run_json(tmp_path, capsys, "intake", "--items", items, "--tag", "x")
    unseen = run_json(tmp_path, capsys, "intake-seen", "--unseen", "s1", "--unseen", "s9")
    assert unseen == ["s9"]
    code, out, _ = run(tmp_path, capsys, "intake-seen", "--unseen", "s2", "--unseen", "s8")
    assert code == 0 and out.split() == ["s8"]


# --- finish-node / request-human / record-human-reply / recover -----------


def test_finish_node_wrong_digest_fails(tmp_path, capsys):
    gid = create_in_state(tmp_path, "RUNNING")
    result = tmp_path / "result.txt"
    result.write_text("done", encoding="utf-8")
    payload = run_json(
        tmp_path, capsys, "finish-node", gid,
        "--result", str(result), "--meta-digest", "wrong", expect=1,
    )
    assert payload["task_gid"] == gid
    assert payload["status"] not in ("DONE", "RUNNING")
    assert state_of(tmp_path, capsys, gid) != "DONE"


def test_finish_node_text_output_and_exit_code(tmp_path, capsys):
    gid = create_in_state(tmp_path, "RUNNING")
    result = tmp_path / "result.txt"
    result.write_text("done", encoding="utf-8")
    code, out, _ = run(
        tmp_path, capsys, "finish-node", gid, "--result", str(result), "--meta-digest", "wrong"
    )
    assert code == 1
    assert f"gid={gid}" in out


def test_request_human_prints_text_and_records_wait(tmp_path, capsys):
    gid = add(tmp_path, capsys, "ask a person")
    run_json(tmp_path, capsys, "approve", gid)
    code, out, _ = run(tmp_path, capsys, "request-human", gid)
    assert code == 0
    assert "ask a person" in out
    assert state_of(tmp_path, capsys, gid) == "WAITING_HUMAN"
    assert list((tmp_path / ".tasks").rglob("*.md"))


def test_request_human_dry_run_keeps_state(tmp_path, capsys):
    gid = add(tmp_path, capsys, "ask a person")
    run_json(tmp_path, capsys, "approve", gid)
    payload = run_json(tmp_path, capsys, "request-human", gid, "--dry-run")
    assert payload["dry_run"] is True and "ask a person" in payload["request_text"]
    assert state_of(tmp_path, capsys, gid) == "READY"


def test_request_human_requires_ready_state(tmp_path, capsys):
    gid = add(tmp_path, capsys, "still in review")
    code, _, err = run(tmp_path, capsys, "request-human", gid)
    assert code == 1
    assert "error[INVALID_STATE]" in err


def _waiting_task(tmp_path, capsys):
    gid = add(tmp_path, capsys, "needs an answer")
    run_json(tmp_path, capsys, "approve", gid)
    ref = run_json(tmp_path, capsys, "request-human", gid)["channel_id"]
    return gid, ref


def test_record_human_reply_prints_decision_and_state(tmp_path, capsys):
    execution.set_thinker(ScriptedThinker('{"decision": "approve"}'))
    gid, ref = _waiting_task(tmp_path, capsys)
    code, out, err = run(
        tmp_path, capsys, "record-human-reply", gid, "--message", "go ahead", "--ref", ref
    )
    assert code == 0, err
    new_state = state_of(tmp_path, capsys, gid)
    assert out.strip() == f"approve -> {new_state}"
    assert new_state != "WAITING_HUMAN"


def test_record_human_reply_unclear_goes_back_to_review(tmp_path, capsys):
    execution.set_thinker(ScriptedThinker("no json here"))
    gid, ref = _waiting_task(tmp_path, capsys)
    code, out, _ = run(tmp_path, capsys, "record-human-reply", gid, "--message", "hm", "--ref", ref)
    assert code == 0
    assert out.strip() == "unclear -> REVIEW"
    assert state_of(tmp_path, capsys, gid) == "REVIEW"


def test_record_human_reply_without_thinker_needs_route(tmp_path, capsys):
    gid, ref = _waiting_task(tmp_path, capsys)
    code, _, err = run(tmp_path, capsys, "record-human-reply", gid, "--message", "x", "--ref", ref)
    assert code == 2
    assert "error[CLI_USAGE]" in err


def test_record_human_reply_dry_run_does_not_interpret(tmp_path, capsys):
    thinker = ScriptedThinker('{"decision": "approve"}')
    execution.set_thinker(thinker)
    gid, ref = _waiting_task(tmp_path, capsys)
    code, out, _ = run(
        tmp_path, capsys, "record-human-reply", gid, "--message", "x", "--ref", ref, "--dry-run"
    )
    assert code == 0 and out.startswith("dry-run")
    assert thinker.prompts == []
    assert state_of(tmp_path, capsys, gid) == "WAITING_HUMAN"


def test_recover_unblocks_blocked_task(tmp_path, capsys):
    gid = create_in_state(tmp_path, "BLOCKED")
    code, out, _ = run(tmp_path, capsys, "recover", gid)
    assert code == 0 and gid in out
    assert state_of(tmp_path, capsys, gid) == "READY"


def test_recover_dry_run_keeps_state(tmp_path, capsys):
    gid = create_in_state(tmp_path, "BLOCKED")
    payload = run_json(tmp_path, capsys, "recover", gid, "--dry-run")
    assert payload["dry_run"] is True
    assert state_of(tmp_path, capsys, gid) == "BLOCKED"


def test_recover_not_blocked_is_invalid_state(tmp_path, capsys):
    gid = add(tmp_path, capsys, "fine")
    code, _, err = run(tmp_path, capsys, "recover", gid)
    assert code == 1
    assert "error[INVALID_STATE]" in err


def _raw_task(store, line: str, *, name: str, due_on: str | None = None, depends_on: str | None = None) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "READY")
    body = update_meta_field(body, "owner", "AI")
    key = line.split(":")[0].removeprefix("- ")
    body = re.sub(rf"^- {key}: .*$", line, body, flags=re.M)
    if depends_on:
        body = update_meta_field(body, "depends_on", depends_on, create=True)
    kwargs = {"due_on": due_on} if due_on else {}
    return str(store.create_task(name, body=body, **kwargs))


def test_reconcile_and_list_text_show_unreadable_owner_and_state(tmp_path, capsys):
    store = LocalTaskStore(tmp_path)
    ok = add(tmp_path, capsys, "fine")
    bad_owner = _raw_task(store, "- owner: HUMNA", name="bo")
    bad_state = _raw_task(store, "- state: REDAY", name="bs")
    code, out, _ = run(tmp_path, capsys, "reconcile")
    assert code == 0
    assert f"  warning: task {bad_owner}: invalid owner: 'HUMNA'" in out
    assert f"  warning: task {bad_state}: invalid state: 'REDAY'" in out
    payload = run_json(tmp_path, capsys, "reconcile")
    assert sorted(n["gid"] for n in payload["unmanaged"]) == sorted([bad_owner, bad_state])
    code, out, _ = run(tmp_path, capsys, "list")
    with_problem = [ln for ln in out.splitlines() if "problem:" in ln]
    assert len(with_problem) == 2
    assert not any(ln.startswith(ok) and "problem:" in ln for ln in out.splitlines())
    rows = {r["gid"]: r for r in run_json(tmp_path, capsys, "list")}
    assert rows[ok]["problem"] is None
    assert rows[bad_owner]["problem"] and rows[bad_state]["problem"]
