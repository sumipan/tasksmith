import pytest

from tasksmith import cli
from tasksmith.body import new_controlled_notes, update_meta_field
from tasksmith.local import LocalTaskStore


def _make_task(tmp_path, state: str) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", state)
    return str(LocalTaskStore(tmp_path).create_task("t", body=body))


def _assert_invalid_state(capsys, code: int, gid: str) -> None:
    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    assert code == 1
    assert lines[0].startswith("error[INVALID_STATE]:")
    assert "hint:" in lines[1] and "tasksmith show" in lines[1]
    assert captured.out == ""


def test_finish_node_not_running(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY")
    result = tmp_path / "result.txt"
    result.write_text("x", encoding="utf-8")
    argv = ["--root", str(tmp_path), "finish-node", gid, "--result", str(result), "--meta-digest", "d"]
    _assert_invalid_state(capsys, cli.main(argv), gid)


def test_request_human_owner_not_human(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY")
    code = cli.main(["--root", str(tmp_path), "request-human", gid, "--dry-run"])
    _assert_invalid_state(capsys, code, gid)


def test_record_human_reply_wrong_state(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY")
    argv = ["--root", str(tmp_path), "record-human-reply", gid, "--message", "m", "--ref", "r", "--dry-run"]
    _assert_invalid_state(capsys, cli.main(argv), gid)


@pytest.mark.parametrize("command", ["finish-node", "request-human", "record-human-reply"])
def test_unformatted_body_stays_invalid_value(capsys, tmp_path, command) -> None:
    gid = str(LocalTaskStore(tmp_path).create_task("t", body="plain text"))
    extra = {
        "finish-node": ["--result", str(tmp_path / "r.txt"), "--meta-digest", "d"],
        "request-human": ["--dry-run"],
        "record-human-reply": ["--message", "m", "--ref", "r", "--dry-run"],
    }[command]
    code = cli.main(["--root", str(tmp_path), command, gid, *extra])
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("error[INVALID_VALUE]:")


def test_result_file_missing_stays_invalid_value(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "RUNNING")
    argv = ["--root", str(tmp_path), "finish-node", gid, "--result", str(tmp_path / "none.txt"), "--meta-digest", "d"]
    code = cli.main(argv)
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("error[INVALID_VALUE]:")
