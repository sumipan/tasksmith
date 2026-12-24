import json

import pytest

from tasksmith import LocalTaskStore, cli
from tasksmith import runtime


def test_cli_rejects_tasksmith_root_even_when_root_passed(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        assert cli.main(["--root", str(tmp_path), "list"]) == 2
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
    err = capsys.readouterr().err
    assert "TASKSMITH_ROOT" in err
    assert "--root" in err


def test_library_raises_when_tasksmith_root_set_without_override(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        with pytest.raises(RuntimeError, match="TASKSMITH_ROOT") as exc_info:
            runtime.task_store()
        assert "set_task_store" in str(exc_info.value)

        with pytest.raises(RuntimeError, match="TASKSMITH_ROOT") as exc_info:
            runtime.human_channel()
        assert "set_human_channel" in str(exc_info.value)
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def test_cli_list_with_root_and_no_env(tmp_path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        assert cli.main(["--root", str(tmp_path), "list", "--json"]) == 0
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
    out = capsys.readouterr().out
    assert json.loads(out) == []


def test_task_store_override_wins_over_tasksmith_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    other = tmp_path / "other"
    other.mkdir()
    store = LocalTaskStore(other)
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    runtime.set_task_store(store)
    runtime.set_human_channel(None)
    try:
        assert runtime.task_store() is store
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)