import json

from tasksmith import TasksmithError, cli, runtime
from tasksmith.asana.errors import AsanaAPIError
from tasksmith.frontend import error_from_exception
from tasksmith.ops import ExternalInputError
from tasksmith.store import TaskNotFoundError
from tasksmith.transition import InvalidTaskStateError


def _map(exc: Exception, command: str = "show") -> tuple:
    err = error_from_exception(exc, command=command, gid="7")
    return err.code, err.message, err.hint, err.details


def test_maps_by_exception() -> None:
    assert _map(TasksmithError("m", hint="h", details={"k": 1})) == ("INTERNAL", "m", "h", {"k": 1})
    assert _map(TaskNotFoundError("7")) == ("NOT_FOUND", "task not found: 7", "run 'tasksmith list' to find task ids", {"gid": "7"})
    assert _map(ExternalInputError("bad"), "external-add")[2] == "run 'tasksmith external-add --help'"
    assert _map(KeyError("k"))[0] == "INTERNAL"
    for command in ("done", "cancel", "reopen", "approve", "update", "list"):
        assert _map(ValueError("v"), command)[0] == "INVALID_VALUE"
    assert _map(InvalidTaskStateError("m", gid="7"), "approve") == (
        "INVALID_STATE",
        "m",
        "run 'tasksmith show <gid>' to check the current state",
        {"gid": "7"},
    )


class _FailingStore:
    def __getattr__(self, name: str):
        raise AsanaAPIError("server down", status_code=500, body="b")


def test_cli_reports_asana_api_error(capsys) -> None:
    runtime.set_task_store(_FailingStore())
    try:
        assert cli.main(["show", "7", "--json"]) == 1
    finally:
        runtime.set_task_store(None)
    out = capsys.readouterr()
    assert "error[ASANA_API]: server down" in out.err and json.loads(out.out)["error"]["code"] == "ASANA_API"


def _value_global_options() -> list[str]:
    opts = []
    for action in cli._build_parser()._actions:
        if action.option_strings and action.nargs != 0 and "--help" not in action.option_strings:
            opts.extend(o for o in action.option_strings if o.startswith("--"))
    return opts


def test_help_hint_skips_global_option_values(monkeypatch, tmp_path) -> None:
    from tasksmith.frontend import command_help_hint

    options = _value_global_options()
    assert options
    for opt in options:
        monkeypatch.setattr("sys.argv", ["tasksmith", opt, str(tmp_path), "bogus"])
        hint = command_help_hint()
        assert hint == "run 'tasksmith --help'"
        assert str(tmp_path) not in hint
        monkeypatch.setattr("sys.argv", ["tasksmith", opt, str(tmp_path), "list"])
        hint = command_help_hint()
        assert hint == "run 'tasksmith list --help'"
        assert str(tmp_path) not in hint


def test_help_hint_falls_back_for_path_like_token(monkeypatch, tmp_path) -> None:
    from tasksmith.frontend import command_help_hint

    monkeypatch.setattr("sys.argv", ["tasksmith", str(tmp_path)])
    assert command_help_hint() == "run 'tasksmith --help'"


def test_cli_unknown_command_after_root_exits_2(monkeypatch, tmp_path, capsys) -> None:
    import pytest

    monkeypatch.setattr("sys.argv", ["tasksmith", "--root", str(tmp_path), "bogus"])
    with pytest.raises(SystemExit) as exc:
        cli.main(["--root", str(tmp_path), "bogus"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "error[CLI_USAGE]" in err
    assert "hint: run 'tasksmith --help'" in err
    assert "bogus --help" not in err
    assert str(tmp_path) not in err


def test_cli_unknown_command_without_root_hints_root_help(monkeypatch, capsys) -> None:
    import pytest

    monkeypatch.setattr("sys.argv", ["tasksmith", "bogus"])
    with pytest.raises(SystemExit) as exc:
        cli.main(["bogus"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "hint: run 'tasksmith --help'" in err
    assert "bogus --help" not in err


def test_cli_known_command_argument_error_keeps_command_hint(monkeypatch, tmp_path, capsys) -> None:
    import pytest

    argv = ["--root", str(tmp_path), "add", "--tag", "x"]
    monkeypatch.setattr("sys.argv", ["tasksmith", *argv])
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "error[CLI_USAGE]" in err
    assert "hint: run 'tasksmith add --help'" in err


def test_comment_has_no_special_case_in_error_from_exception() -> None:
    assert _map(ValueError("v"), "comment") == _map(ValueError("v"), "show")


def test_cli_comment_empty_text_hint(tmp_path, capsys) -> None:
    from tasksmith.body import new_controlled_notes
    from tasksmith.local import LocalTaskStore

    gid = str(LocalTaskStore(tmp_path).create_task("t", body=new_controlled_notes(objective="o")))
    runtime.set_task_store(None)
    try:
        assert cli.main(["--root", str(tmp_path), "comment", gid, "--text", " "]) == 1
    finally:
        runtime.set_task_store(None)
    lines = capsys.readouterr().err.splitlines()
    assert lines[0].startswith("error[INVALID_VALUE]: comment text must not be empty")
    assert "PIPELINE_STATUS:" in lines[1] and "tasksmith fields" not in lines[1]


def test_cli_list_overdue_with_done_hint(tmp_path, capsys) -> None:
    runtime.set_task_store(None)
    try:
        code = cli.main(["--root", str(tmp_path), "list", "--status", "done", "--overdue"])
    finally:
        runtime.set_task_store(None)
    err = capsys.readouterr().err
    assert code == 1
    assert "error[INVALID_VALUE]: overdue requires status='open'" in err
    assert "--status open" in err and "tasksmith fields" not in err
