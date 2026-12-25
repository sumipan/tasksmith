import logging
from datetime import datetime, timezone

import pytest

from tasksmith.frontend import error_from_exception
from tasksmith.human import post_review_digest
from tasksmith.pending import PendingStateError, lookup, register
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

def test_pending_digest_metrics(tmp_path, caplog) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda *_: True))
    node = ReconcileNode("1", "t", ReconcileCategory.OVERDUE, "r", None, "HUMAN", "READY", None)
    try:
        assert lookup("x") is None and register("r", "loop") is None and (tmp_path / "pending.json").is_file() and error_from_exception(PendingStateError("x"), command="reply", gid=None).code == "PENDING_STATE"
        dig = tmp_path / "digest.json"
        dig.write_text("{bad", encoding="utf-8")
        with caplog.at_level(logging.WARNING, logger="tasksmith.human"):
            post_review_digest(review=[], overdue=[node], digest_state_path=dig, now=_NOW)
        assert len(caplog.records) == 1 and str(dig) in caplog.records[0].message and "parse" in caplog.records[0].message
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
