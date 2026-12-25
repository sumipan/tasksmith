import json

import pytest

from tasksmith import LocalTaskStore, TasksmithError, cli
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

@pytest.fixture
def clean_runtime():
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    yield
    runtime.set_task_store(None)
    runtime.set_human_channel(None)


_ROOT_MSG = (
    "TASKSMITH_ROOT is no longer supported; pass --root DIR on the CLI "
    "or call tasksmith.runtime.set_task_store(...) / set_human_channel(...) in library code"
)
_STORE_MSG = "tasksmith TaskStore is not set; call tasksmith.runtime.set_task_store(...)"
_CHANNEL_MSG = "human channel is not installed; call set_human_channel()"


def test_removed_env_error(monkeypatch: pytest.MonkeyPatch, tmp_path, clean_runtime) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    with pytest.raises(runtime.RemovedEnvError) as ei:
        runtime.reject_root_env()
    exc = ei.value
    assert isinstance(exc, TasksmithError) and isinstance(exc, RuntimeError)
    assert exc.code == "REMOVED_ENV"
    assert str(exc) == _ROOT_MSG
    assert "TASKSMITH_ROOT" in exc.hint and "--root DIR" in exc.hint
    with pytest.raises(runtime.RemovedEnvError):
        runtime.task_store()
    with pytest.raises(runtime.RemovedEnvError):
        runtime.human_channel()


def test_not_configured_errors(monkeypatch: pytest.MonkeyPatch, clean_runtime) -> None:
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    with pytest.raises(runtime.NotConfiguredError) as ei:
        runtime.task_store()
    exc = ei.value
    assert isinstance(exc, TasksmithError) and isinstance(exc, RuntimeError)
    assert exc.code == "NOT_CONFIGURED"
    assert str(exc) == _STORE_MSG
    assert "set_task_store(" in exc.hint
    with pytest.raises(runtime.NotConfiguredError) as ei:
        runtime.human_channel()
    exc = ei.value
    assert isinstance(exc, TasksmithError) and isinstance(exc, RuntimeError)
    assert exc.code == "NOT_CONFIGURED"
    assert str(exc) == _CHANNEL_MSG
    assert "set_human_channel(" in exc.hint


def test_cli_removed_env_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys, clean_runtime
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    assert cli.main(["--root", str(tmp_path), "list"]) == 2
    err = capsys.readouterr().err
    assert "error[REMOVED_ENV]" in err
    assert "error[CLI_USAGE]" not in err
    hint_lines = [ln for ln in err.splitlines() if "hint:" in ln]
    assert hint_lines and "--root DIR" in hint_lines[0]
    assert "--help" not in err


def test_cli_removed_env_json(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys, clean_runtime
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    assert cli.main(["--root", str(tmp_path), "list", "--json"]) == 2
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "REMOVED_ENV"
    assert error["hint"]


def test_cli_missing_root_is_still_usage(
    monkeypatch: pytest.MonkeyPatch, capsys, clean_runtime
) -> None:
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    assert cli.main(["list"]) == 2
    err = capsys.readouterr().err
    assert "error[CLI_USAGE]" in err
    assert "--root is required" in err


def test_fields_rejects_removed_env_like_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys, clean_runtime
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    assert cli.main(["--root", str(tmp_path), "list"]) == 2
    list_err = capsys.readouterr().err
    assert cli.main(["--root", str(tmp_path), "fields"]) == 2
    fields_err = capsys.readouterr().err
    assert fields_err == list_err
    assert fields_err.startswith("error[REMOVED_ENV]: ")
    assert "  hint: " in fields_err


def test_fields_json_rejects_removed_env_like_list(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys, clean_runtime
) -> None:
    monkeypatch.setenv("TASKSMITH_ROOT", str(tmp_path))
    assert cli.main(["--root", str(tmp_path), "list", "--json"]) == 2
    list_out = json.loads(capsys.readouterr().out)
    assert cli.main(["--root", str(tmp_path), "fields", "--json"]) == 2
    fields_out = json.loads(capsys.readouterr().out)
    assert fields_out == list_out
    assert fields_out["error"]["code"] == "REMOVED_ENV"
