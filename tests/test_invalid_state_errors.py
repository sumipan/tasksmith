import pytest

from tasksmith import TasksmithError, cli, ops, runtime
from tasksmith.body import new_controlled_notes, update_meta_field
from tasksmith.local import LocalTaskStore


@pytest.fixture(autouse=True)
def _reset_runtime():
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    try:
        yield
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


def _make_task(tmp_path, state: str, owner: str | None = None) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", state)
    if owner is not None:
        body = update_meta_field(body, "owner", owner)
    return str(LocalTaskStore(tmp_path).create_task("t", body=body))


def _assert_invalid_state(capsys, code: int, gid: str, message: str) -> None:
    captured = capsys.readouterr()
    lines = captured.err.splitlines()
    assert code == 1
    assert lines[0] == f"error[INVALID_STATE]: {message}"
    assert lines[1].strip().startswith("hint:") and "tasksmith show" in lines[1]
    assert "tasksmith fields" not in lines[1]
    assert captured.out == ""


def test_finish_node_not_running(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY")
    result = tmp_path / "result.txt"
    result.write_text("x", encoding="utf-8")
    argv = ["--root", str(tmp_path), "finish-node", gid, "--result", str(result), "--meta-digest", "d"]
    _assert_invalid_state(capsys, cli.main(argv), gid, "task is not RUNNING (current: READY)")


def test_request_human_owner_not_human(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY", owner="AI")
    code = cli.main(["--root", str(tmp_path), "request-human", gid, "--dry-run"])
    _assert_invalid_state(capsys, code, gid, "owner is not HUMAN (current: AI)")


def test_request_human_not_ready(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "REVIEW", owner="HUMAN")
    code = cli.main(["--root", str(tmp_path), "request-human", gid, "--dry-run"])
    _assert_invalid_state(capsys, code, gid, "task is not READY (current: REVIEW)")


def test_record_human_reply_wrong_state(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "READY")
    argv = ["--root", str(tmp_path), "record-human-reply", gid, "--message", "m", "--ref", "r", "--dry-run"]
    message = "task is not WAITING_HUMAN or REVIEW (current: READY)"
    _assert_invalid_state(capsys, cli.main(argv), gid, message)


def test_record_human_reply_ref_mismatch(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "REVIEW")
    argv = ["--root", str(tmp_path), "record-human-reply", gid, "--message", "m", "--ref", "r", "--dry-run"]
    _assert_invalid_state(capsys, cli.main(argv), gid, f"ref does not match task {gid}")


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
    assert code == 1 and err.startswith("error[INVALID_VALUE]: Body is not in the fixed format")


def test_result_file_missing_stays_invalid_value(capsys, tmp_path) -> None:
    gid = _make_task(tmp_path, "RUNNING")
    argv = ["--root", str(tmp_path), "finish-node", gid, "--result", str(tmp_path / "none.txt"), "--meta-digest", "d"]
    code = cli.main(argv)
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("error[INVALID_VALUE]: Result file missing:")


def _run(tmp_path, *args: str) -> int:
    return cli.main(["--root", str(tmp_path), *args])


def _complete(tmp_path, gid: str) -> None:
    LocalTaskStore(tmp_path).update_task(gid, completed=True)


@pytest.mark.parametrize(
    ("command", "state", "message"),
    [
        ("approve", "DONE", "cannot approve DONE task; only REVIEW tasks can be approved"),
        ("done", "CANCELLED", "cannot mark CANCELLED task done"),
        (
            "done",
            "RUNNING",
            "cannot mark RUNNING task done; wait for execution or use finish-node",
        ),
        ("cancel", "DONE", "cannot cancel DONE task"),
        ("reopen", "REVIEW", "cannot reopen REVIEW task"),
    ],
)
def test_state_refusals_are_invalid_state(capsys, tmp_path, command, state, message) -> None:
    gid = _make_task(tmp_path, state)
    _assert_invalid_state(capsys, _run(tmp_path, command, gid), gid, message)


def test_approve_design_doc_violations(capsys, tmp_path) -> None:
    body = update_meta_field(new_controlled_notes(objective=""), "state", "REVIEW")
    gid = str(LocalTaskStore(tmp_path).create_task("t", body=body))
    code = _run(tmp_path, "approve", gid)
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("error[INVALID_STATE]: cannot approve: design doc violations")


def _unformatted(state: str) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", state)
    return "\n".join(line for line in body.splitlines() if "format: tasksmith/v1" not in line)


def test_approve_unformatted_body(capsys, tmp_path) -> None:
    gid = str(LocalTaskStore(tmp_path).create_task("t", body=_unformatted("REVIEW")))
    code = _run(tmp_path, "approve", gid)
    err = capsys.readouterr().err
    assert code == 1
    assert err.startswith("error[INVALID_STATE]: Task body is not in the tasksmith/v1 body format.")
    assert f"tasksmith show {gid}" in err and "Control metadata" in err


@pytest.mark.parametrize(
    ("command", "state"), [("done", "READY"), ("cancel", "READY"), ("reopen", "CANCELLED")]
)
def test_unformatted_body_is_invalid_state_and_unchanged(capsys, tmp_path, command, state) -> None:
    store = LocalTaskStore(tmp_path)
    body = _unformatted(state)
    gid = str(store.create_task("t", body=body))
    if state == "CANCELLED":
        _complete(tmp_path, gid)
    before = store.get_task(gid)
    code = _run(tmp_path, command, gid)
    err = capsys.readouterr().err
    assert code == 1
    assert err.splitlines()[0] == "error[INVALID_STATE]: Task body is not in the tasksmith/v1 body format."
    assert f"tasksmith show {gid}" in err and "Control metadata" in err
    after = store.get_task(gid)
    assert after["body"] == before["body"]
    assert after.get("completed") == before.get("completed")


def test_list_overdue_with_done_stays_invalid_value(capsys, tmp_path) -> None:
    code = _run(tmp_path, "list", "--status", "done", "--overdue")
    err = capsys.readouterr().err
    assert code == 1 and err.startswith("error[INVALID_VALUE]: overdue requires status='open'")


def _direct_cases(tmp_path):
    store = LocalTaskStore(tmp_path)
    runtime.set_task_store(store)
    refused = {
        ops.approve: "DONE",
        ops.done: "CANCELLED",
        ops.cancel: "DONE",
        ops.reopen: "REVIEW",
    }
    for func, state in refused.items():
        yield func, _make_task(tmp_path, state)
    for func in refused:
        yield func, str(store.create_task("no state", body="plain"))
        bogus = new_controlled_notes(objective="o").replace("- state: REVIEW", "- state: BOGUS")
        yield func, str(store.create_task("bogus", body=bogus))


def test_ops_raise_coded_invalid_state(tmp_path) -> None:
    count = 0
    for func, gid in _direct_cases(tmp_path):
        with pytest.raises(ValueError) as info:
            func(gid)
        exc = info.value
        assert isinstance(exc, TasksmithError)
        assert exc.code == "INVALID_STATE"
        assert exc.details == {"gid": gid}
        count += 1
    assert count == 12
