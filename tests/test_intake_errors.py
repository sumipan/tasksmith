import io
import json

import pytest

from tasksmith import LocalTaskStore, TasksmithError, cli, fields, mcp, runtime
from tasksmith.intake import IntakeInputError, mark_seen, parse_due_on, register_items, seen_ids
from tasksmith.settings import Settings, set_settings

_BAD_ITEM = {"text": "a", "due_on": "2026-13-01"}
_BAD_DUE_ERROR = "invalid due_on: '2026-13-01' (expected YYYY-MM-DD)"


@pytest.fixture(autouse=True)
def _env(tmp_path):
    runtime.set_task_store(LocalTaskStore(tmp_path))
    set_settings(Settings(state_dir=tmp_path / ".tasks" / "state", project_id=None, executor_exists=lambda _: True))
    try:
        yield
    finally:
        set_settings(None)
        runtime.set_task_store(None)


def _check(exc: IntakeInputError, message: str | None = None):
    assert isinstance(exc, TasksmithError)
    assert isinstance(exc, ValueError)
    assert exc.code == "INVALID_VALUE"
    assert exc.hint
    if message is not None:
        assert str(exc) == message


@pytest.mark.parametrize("value", ["2026-13-01", "2026/01/01", 20260101])
def test_parse_due_on(value):
    with pytest.raises(IntakeInputError) as info:
        parse_due_on(value)
    _check(info.value, f"invalid due_on: {value!r} (expected YYYY-MM-DD)")


@pytest.mark.parametrize(
    "bad",
    ["{not json", "[1, 2]", json.dumps({"source_id": "a", "outcome": "duplicate", "task_gid": None})],
)
def test_seen_ids_broken_line(tmp_path, bad):
    path = tmp_path / "intake-seen.jsonl"
    good = json.dumps(
        {"source_id": "x", "outcome": "duplicate", "task_gid": None, "at": "2026-01-01T00:00:00+00:00"}
    )
    path.write_text(good + "\n" + bad + "\n")
    with pytest.raises(IntakeInputError) as info:
        seen_ids(path)
    _check(info.value)
    assert str(path) in info.value.hint
    assert "line 2" in info.value.hint
    assert str(info.value).startswith("intake-seen.jsonl line 2:")


@pytest.mark.parametrize(
    "kwargs, message",
    [
        ({"source_ids": ["a"], "outcome": "bogus"}, "unknown outcome: 'bogus'"),
        (
            {"source_ids": ["a"], "outcome": "created"},
            "mark_seen cannot record a created outcome without a task_gid",
        ),
        ({"source_ids": [""]}, "source_id must be a non-empty string"),
    ],
)
def test_mark_seen_errors(tmp_path, kwargs, message):
    source_ids = kwargs.pop("source_ids")
    with pytest.raises(IntakeInputError) as info:
        mark_seen(source_ids, path=tmp_path / "seen.jsonl", **kwargs)
    _check(info.value, message)


def test_register_items_without_tags(tmp_path):
    with pytest.raises(IntakeInputError) as info:
        register_items(
            [{"text": "a"}],
            project_id=None,
            tags=[],
            store=LocalTaskStore(tmp_path),
            seen_path=tmp_path / "seen.jsonl",
        )
    _check(info.value, "at least one tag is required")


def test_register_items_non_object_item_fails_without_raising(tmp_path):
    result = register_items(
        ["not an object"],
        project_id=None,
        tags=["x"],
        store=LocalTaskStore(tmp_path),
        seen_path=tmp_path / "seen.jsonl",
        dry_run=True,
    )
    assert len(result.failed) == 1
    assert result.failed[0]["error"] == "item must be a JSON object"


def test_cli_intake_bad_due_on(tmp_path, capsys):
    items = tmp_path / "items.json"
    items.write_text(json.dumps([_BAD_ITEM]))
    code = cli.main(["--root", str(tmp_path), "intake", "--items", str(items), "--tag", "x", "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["failed"][0]["error"] == _BAD_DUE_ERROR


def test_mcp_create_bad_due_on():
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "tasksmith_create",
            "arguments": {"items": [_BAD_ITEM], "tags": ["x"], "dry_run": True},
        },
    }
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    result = json.loads(out.getvalue().strip())["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["failed"][0]["error"] == _BAD_DUE_ERROR


def test_cli_intake_seen_broken_ledger(tmp_path, capsys):
    state = tmp_path / ".tasks" / "state"
    state.mkdir(parents=True)
    ledger = state / "intake-seen.jsonl"
    ledger.write_text("{broken\n")
    code = cli.main(["--root", str(tmp_path), "intake-seen"])
    assert code == 1
    err = capsys.readouterr().err
    assert "error[INVALID_VALUE]" in err
    hint = next(line for line in err.splitlines() if line.strip().startswith("hint:"))
    assert str(ledger) in hint
    assert "line 1" in hint


def _failed_for(tmp_path, item):
    result = register_items(
        [item],
        project_id=None,
        tags=["x"],
        store=LocalTaskStore(tmp_path),
        seen_path=tmp_path / "seen.jsonl",
        dry_run=True,
    )
    assert len(result.failed) == 1
    return result.failed[0]


@pytest.mark.parametrize(
    ("item", "error", "hint_part"),
    [
        ({"text": "a", "owner": "ME"}, "invalid owner: 'ME'", "HUMAN"),
        ({"text": "a", "owner": "ME"}, "invalid owner: 'ME'", "AI"),
        ({"text": "a", "flow": "graph"}, "invalid flow: 'graph'", "personal"),
        ({"text": "a", "executer": "shell"}, "unknown keys: executer", "executor"),
        ({"text": "a", "zzzzzz": 1}, "unknown keys: zzzzzz", "accepted keys:"),
        ({"text": "a", "not_before": "9am"}, "invalid not_before: '9am'", "YYYY-MM-DDTHH:MM"),
        ("nope", "item must be a JSON object", "JSON object"),
        ({"text": "x", "source_id": 99}, "invalid source_id", "source_id"),
    ],
)
def test_failed_entry_has_code_and_hint(tmp_path, item, error, hint_part):
    row = _failed_for(tmp_path, item)
    assert set(row) == {"text", "error", "code", "hint"}
    assert row["error"] == error
    assert row["code"] == "INVALID_VALUE"
    assert row["hint"]
    assert hint_part in row["hint"]


def test_unknown_key_without_match_lists_accepted_keys(tmp_path):
    row = _failed_for(tmp_path, {"text": "a", "zzzzzz": 1})
    assert row["hint"].startswith("accepted keys:")
    assert "text" in row["hint"]


def test_unknown_key_with_match_points_to_schema(tmp_path):
    row = _failed_for(tmp_path, {"text": "a", "executer": "shell"})
    assert row["hint"].startswith("did you mean: executer -> executor")
    assert row["hint"].endswith("see 'tasksmith schema show intake-items'")


def test_mcp_create_failed_has_code_and_hint():
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "tasksmith_create",
            "arguments": {"items": [{"text": "a", "owner": "ME"}], "tags": ["x"], "dry_run": True},
        },
    }
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    result = json.loads(out.getvalue().strip())["result"]
    assert result["isError"] is True
    row = result["structuredContent"]["failed"][0]
    assert row["code"] == "INVALID_VALUE"
    assert row["hint"]


def test_cli_intake_failed_has_hint_on_stdout_only(tmp_path, capsys):
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "a", "owner": "ME"}]))
    code = cli.main(["--root", str(tmp_path), "intake", "--items", str(items), "--tag", "x", "--json", "--dry-run"])
    assert code == 1
    captured = capsys.readouterr()
    row = json.loads(captured.out)["failed"][0]
    assert row["code"] == "INVALID_VALUE"
    assert row["hint"]
    assert row["hint"] not in captured.err


def test_cli_intake_failed_stderr_has_no_hint(tmp_path, capsys):
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "a", "owner": "ME"}]))
    code = cli.main(["--root", str(tmp_path), "intake", "--items", str(items), "--tag", "x", "--dry-run"])
    assert code == 1
    err = capsys.readouterr().err
    assert "failed: a invalid owner: 'ME'" in err
    assert "pass owner=" not in err


@pytest.mark.parametrize(
    ("item", "flow"),
    [
        ({"text": "human step"}, "personal"),
        ({"text": "human step", "owner": "HUMAN"}, "personal"),
        ({"text": "ai step", "owner": "AI"}, "dag"),
        ({"text": "human dag step", "owner": "HUMAN", "flow": "dag"}, "dag"),
    ],
)
def test_register_items_default_flow(tmp_path, item, flow):
    store = LocalTaskStore(tmp_path)
    result = register_items(
        [item],
        project_id=None,
        tags=["x"],
        store=store,
        seen_path=tmp_path / "seen.jsonl",
    )
    assert not result.failed
    (gid,) = result.created
    assert fields.read(store.get_task(gid))["flow"] == flow
