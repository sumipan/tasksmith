import logging
from datetime import datetime, timezone

import pytest

from tasksmith.frontend import error_from_exception
from tasksmith.human import post_review_digest
from tasksmith.pending import PendingLoop, PendingStateError, find_by_loop_id, lookup, register, set_question
from tasksmith.reconcile import ReconcileCategory, ReconcileNode
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import aggregate_metrics

_NOW = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)
_TICK = '{"kind":"tasksmith_tick","timestamp":"2026-06-14T12:00:00Z","status":"ok","counts":{"review":1}}\n'

@pytest.mark.parametrize("body,reason", (("{bad", "parse"), ('["x"]', "type")))
@pytest.mark.parametrize("use_register", (False, True))
def test_pending_bad(tmp_path, body, reason, use_register) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    p = tmp_path / "pending.json"
    p.write_text(body, encoding="utf-8")
    try:
        with pytest.raises(PendingStateError) as ei:
            register("r", "loop") if use_register else lookup("r")
        assert ei.value.details == {"path": str(p), "reason": reason} and p.read_text() == body
    finally:
        set_settings(None)

def test_round_trip_pending_map(tmp_path) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    try:
        register("ref-1", "tasksmith:1")
        set_question("ref-1", "q-1")
        register("ref-2", "tasksmith:2")
        assert lookup("ref-1") == PendingLoop(loop_id="tasksmith:1", question_id="q-1")
        assert lookup("ref-2") == PendingLoop(loop_id="tasksmith:2", question_id=None)
        assert find_by_loop_id("tasksmith:1") == "ref-1"
        assert find_by_loop_id("tasksmith:2") == "ref-2"
    finally:
        set_settings(None)


def test_pending_digest_metrics(tmp_path, caplog) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    node = ReconcileNode("1", "t", ReconcileCategory.OVERDUE, "r", None, "HUMAN", "READY", None)
    try:
        assert lookup("x") is None and register("r", "loop") is None and (tmp_path / "pending.json").is_file() and error_from_exception(PendingStateError("x"), command="reply", gid=None).code == "PENDING_STATE"
        dig = tmp_path / "digest.json"
        dig.write_text("{bad", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="tasksmith.human"):
            post_review_digest(review=[], overdue=[node], digest_state_path=dig, now=_NOW)
        assert len(caplog.records) == 1 and str(dig) in caplog.records[0].message and "parse" in caplog.records[0].message and "delete the file" in caplog.records[0].message
        caplog.clear()
        good, bad = tmp_path / "good.jsonl", tmp_path / "bad.jsonl"
        good.write_text(_TICK, encoding="utf-8")
        bad.write_text(_TICK + "!!\n[]\n{}\n", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="tasksmith.tick"):
            assert aggregate_metrics(bad, now=_NOW) == aggregate_metrics(good, now=_NOW)
            aggregate_metrics(good, now=_NOW)
        assert len(caplog.records) == 1 and str(bad) in caplog.records[0].message and "3" in caplog.records[0].message
        non_dict = tmp_path / "counts.jsonl"
        non_dict.write_text(
            '{"kind":"tasksmith_tick","timestamp":"2026-06-14T12:00:00Z","status":"ok","counts":"x"}\n',
            encoding="utf-8",
        )
        summary = aggregate_metrics(non_dict, now=_NOW)
        assert summary["review_daily_max"].get("2026-06-14") == 0
    finally:
        set_settings(None)


@pytest.mark.parametrize("argv_tail", ("list", "show"))
def test_corrupt_task_file_cli_list_and_show(tmp_path, capsys, argv_tail) -> None:
    from tasksmith import cli, runtime
    from tasksmith.local import LocalTaskStore
    from tasksmith.store import TaskDataCorruptError

    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        gid = LocalTaskStore(tmp_path).create_task("t")
        root = ["--root", str(tmp_path)]
        assert cli.main([*root, "list", "--json"]) == 0
        assert gid in capsys.readouterr().out
        path = tmp_path / ".tasks" / "tasks" / f"{gid}.json"
        path.write_text("{bad", encoding="utf-8")
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        argv = [*root, "list"] if argv_tail == "list" else [*root, "show", gid]
        assert cli.main(argv) == 1
        err = capsys.readouterr().err
        assert f"error[{TaskDataCorruptError.code}]" in err
        assert "INVALID_VALUE" not in err and "tasksmith fields" not in err
        assert str(path) in err
        assert path.read_text(encoding="utf-8") == "{bad"
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def _cli_store(tmp_path):
    from tasksmith import runtime
    from tasksmith.local import LocalTaskStore

    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    store = LocalTaskStore(tmp_path)
    gid = store.create_task("t")
    return store, gid, tmp_path / ".tasks" / "tasks" / f"{gid}.stories.jsonl"


def test_damaged_comment_line_show(tmp_path, capsys) -> None:
    from tasksmith import cli, runtime

    try:
        _store, gid, path = _cli_store(tmp_path)
        path.write_text('{"text": "ok"}\n', encoding="utf-8")
        n = 2
        with path.open("a", encoding="utf-8") as f:
            f.write("{bad\n")
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        assert cli.main(["--root", str(tmp_path), "show", gid]) == 1
        err = capsys.readouterr().err
        assert "error[STORE_CORRUPT]" in err and str(path) in err and f"line {n}" in err
        assert "INVALID_VALUE" not in err and "tasksmith fields" not in err
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def test_non_utf8_comment_file(tmp_path) -> None:
    from tasksmith.store import TaskDataCorruptError

    store, gid, path = _cli_store(tmp_path)
    path.write_bytes(b"\xff\xfe\x00bad\n")
    with pytest.raises(TaskDataCorruptError) as ei:
        store.get_task_stories(gid)
    assert ei.value.details["gid"] == gid and ei.value.details["path"] == str(path)


def test_pending_damaged_entry(tmp_path) -> None:
    from tasksmith.pending import find_by_loop_id, unregister

    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    p = tmp_path / "pending.json"
    try:
        p.write_text('{"r": {"question_id": null}}', encoding="utf-8")
        for call in (lambda: lookup("r"), lambda: find_by_loop_id("x")):
            with pytest.raises(PendingStateError) as ei:
                call()
            assert ei.value.code == "PENDING_STATE"
            assert ei.value.details["key"] == "r"
            assert ei.value.details["path"] == str(p)
            assert ei.value.details["reason"] == "loop_id"
        assert lookup("absent") is None
        unregister("r")
        assert lookup("r") is None
    finally:
        set_settings(None)


@pytest.mark.parametrize("argv_tail", ("list", "show"))
@pytest.mark.parametrize(("content", "key"), (("[]", None), ('{"name": 1}', "name")))
def test_wrong_shape_task_file_cli(tmp_path, capsys, argv_tail, content, key) -> None:
    from tasksmith import cli, runtime

    store, gid, _ = _cli_store(tmp_path)
    path = tmp_path / ".tasks" / "tasks" / f"{gid}.json"
    path.write_text(content, encoding="utf-8")
    try:
        argv = ["--root", str(tmp_path), "list"] if argv_tail == "list" else ["--root", str(tmp_path), "show", gid]
        assert cli.main(argv) == 1
        err = capsys.readouterr().err
        assert "error[STORE_CORRUPT]" in err and str(path) in err and "INTERNAL" not in err
        if key:
            assert key in err
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def test_legacy_and_extra_task_keys_still_load(tmp_path) -> None:
    import json

    store, gid, _ = _cli_store(tmp_path)
    path = tmp_path / ".tasks" / "tasks" / f"{gid}.json"
    base = json.loads(path.read_text(encoding="utf-8"))
    base.pop("body", None)
    for key, text in (("html_notes", "<body>h</body>"), ("notes", "plain")):
        data = {k: v for k, v in base.items() if k not in ("html_notes", "notes")}
        data[key] = text
        data["extra_key"] = {"x": 1}
        path.write_text(json.dumps(data), encoding="utf-8")
        task = store.get_task(gid)
        assert task["gid"] == gid
        assert task["body"] == text
