"""`tools/call` requests through `mcp.serve`, against a real LocalTaskStore."""

import io
import json
from typing import Any

import pytest

from tasksmith import LocalTaskStore, mcp, runtime
from tasksmith.settings import Settings, set_settings


@pytest.fixture(autouse=True)
def _store(tmp_path):
    runtime.set_task_store(LocalTaskStore(tmp_path))
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda _: True))
    try:
        yield
    finally:
        set_settings(None)
        runtime.set_task_store(None)


def _reply(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    lines = out.getvalue().splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def _tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return _reply(name, arguments)["result"]


def _ok(name: str, arguments: dict[str, Any]) -> Any:
    result = _tool(name, arguments)
    assert result["isError"] is False, result
    return json.loads(result["content"][0]["text"])


def _error(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result = _tool(name, arguments)
    assert result["isError"] is True
    return result["structuredContent"]["error"]


def _create(text: str, tags: list[str] | None = None, **item: Any) -> str:
    payload = _ok("tasksmith_create", {"items": [{"text": text, **item}], "tags": tags or ["t"]})
    return payload["created"][0]["gid"]


def _ai_task(text: str = "write notes", **item: Any) -> str:
    return _create(text, owner="AI", executor="skill:demo", deliverables=["docs/notes.md"], **item)


def _show(gid: str) -> dict[str, Any]:
    return _ok("tasksmith_show", {"gid": gid})


def _state(gid: str) -> str:
    return _show(gid)["state"]


def _names(status: str, **filters: Any) -> set[str]:
    rows = _ok("tasksmith_list", {"status": status, **filters})
    return {row["name"] for row in rows}


# 1. list filters


def test_list_status_filter_separates_open_and_done():
    open_gid = _create("still open")
    done_gid = _create("finished")
    _ok("tasksmith_done", {"gid": done_gid})
    assert open_gid != done_gid
    assert _names("open") == {"still open"}
    assert _names("done") == {"finished"}
    assert _names("all") == {"still open", "finished"}


def test_list_tag_filter_excludes_other_tags():
    _create("alpha task", tags=["alpha"])
    _create("beta task", tags=["beta"])
    assert _names("open", tag="alpha") == {"alpha task"}


def test_list_owner_filter_excludes_other_owners():
    _ai_task("by ai")
    _create("by human", owner="HUMAN")
    assert _names("open", owner="AI") == {"by ai"}


# 2. create


def test_create_dry_run_stores_nothing():
    payload = _ok("tasksmith_create", {"items": [{"text": "draft"}], "tags": ["t"], "dry_run": True})
    assert isinstance(payload, dict)
    assert _ok("tasksmith_list", {"status": "all"}) == []


def test_create_returns_gid_that_show_finds():
    gid = _create("real task")
    assert _show(gid)["name"] == "real task"


def test_create_duplicate_is_skipped_not_error():
    args = {"items": [{"text": "same text"}], "tags": ["dup"]}
    first = _ok("tasksmith_create", args)
    assert len(first["created"]) == 1
    second = _ok("tasksmith_create", args)
    assert second["created"] == []
    assert len(second["skipped"]) == 1
    assert second["skipped"][0]["reason"]
    assert len(_ok("tasksmith_list", {"status": "all"})) == 1


# 3. update


def test_update_name_leaves_other_fields_unchanged():
    gid = _ai_task("old name", tags=["keep"])
    before = _show(gid)
    _ok("tasksmith_update", {"gid": gid, "changes": {"name": "new name"}})
    after = _show(gid)
    assert after["name"] == "new name"
    for key in ("tags", "owner", "executor"):
        assert after[key] == before[key]


def test_create_human_task_with_flow_dag():
    gid = _create("human step", owner="HUMAN", flow="dag")
    shown = _show(gid)
    assert shown["owner"] == "HUMAN"
    assert shown["flow"] == "dag"


def test_update_flow_changes_human_task():
    gid = _create("human step", owner="HUMAN")
    assert _show(gid)["flow"] == "personal"
    _ok("tasksmith_update", {"gid": gid, "changes": {"flow": "dag"}})
    assert _show(gid)["flow"] == "dag"


def test_update_unknown_field_is_rejected_with_details():
    gid = _create("target")
    err = _error("tasksmith_update", {"gid": gid, "changes": {"nonsense_field": "x"}})
    assert err["code"] == "UNKNOWN_FIELD"
    assert "nonsense_field" in err["details"]["fields"]
    assert isinstance(err["hint"], str) and err["hint"]


# 4. state tools


def test_done_moves_review_task_to_done():
    gid = _create("to finish")
    assert _state(gid) == "REVIEW"
    _ok("tasksmith_done", {"gid": gid})
    assert _state(gid) == "DONE"


def test_done_moves_ready_task_to_done():
    gid = _ai_task()
    _ok("tasksmith_approve", {"gid": gid})
    assert _state(gid) == "READY"
    _ok("tasksmith_done", {"gid": gid})
    assert _state(gid) == "DONE"


def test_cancel_moves_open_task_to_cancelled():
    gid = _create("to cancel")
    _ok("tasksmith_cancel", {"gid": gid})
    assert _state(gid) == "CANCELLED"


@pytest.mark.parametrize("closer", ["tasksmith_done", "tasksmith_cancel"])
def test_reopen_moves_closed_task_to_ready(closer):
    gid = _create("closed once")
    _ok(closer, {"gid": gid})
    _ok("tasksmith_reopen", {"gid": gid})
    assert _state(gid) == "READY"


def test_cancel_on_done_task_is_invalid_state():
    gid = _create("already done")
    _ok("tasksmith_done", {"gid": gid})
    error = _error("tasksmith_cancel", {"gid": gid})
    assert error["code"] == "INVALID_STATE"
    assert error["details"]["gid"] == gid
    assert _state(gid) == "DONE"


def test_reopen_on_review_task_is_invalid_state():
    gid = _create("in review")
    error = _error("tasksmith_reopen", {"gid": gid})
    assert error["code"] == "INVALID_STATE"
    assert error["details"]["gid"] == gid
    assert _state(gid) == "REVIEW"


def test_approve_on_done_task_is_invalid_state():
    gid = _create("already done")
    _ok("tasksmith_done", {"gid": gid})
    error = _error("tasksmith_approve", {"gid": gid})
    assert error["code"] == "INVALID_STATE"
    assert error["details"]["gid"] == gid
    assert _state(gid) == "DONE"


def test_done_on_cancelled_task_is_invalid_state():
    gid = _create("cancelled")
    _ok("tasksmith_cancel", {"gid": gid})
    error = _error("tasksmith_done", {"gid": gid})
    assert error["code"] == "INVALID_STATE"
    assert error["details"]["gid"] == gid
    assert _state(gid) == "CANCELLED"


# 5. approve


def test_approve_moves_valid_review_task_to_ready():
    gid = _ai_task()
    assert _state(gid) == "REVIEW"
    _ok("tasksmith_approve", {"gid": gid})
    assert _state(gid) == "READY"


# 6. external_add


def test_external_add_with_in_minutes_creates_external_task():
    payload = _ok(
        "tasksmith_external_add",
        {"title": "wait for time", "check": "time", "in_minutes": 5},
    )
    assert _show(payload["gid"])["owner"] == "EXTERNAL"


@pytest.mark.parametrize(
    "schedule",
    [
        {"at": "2030-01-01T10:00:30"},
        {"at": "2030-01-01T10:00", "in_minutes": 5},
    ],
)
def test_external_add_malformed_schedule_creates_nothing(schedule):
    result = _tool(
        "tasksmith_external_add",
        {"title": "bad schedule", "check": "time", **schedule},
    )
    assert result["isError"] is True
    assert _ok("tasksmith_list", {"status": "all"}) == []


# 7. comment


def test_comment_is_stored_in_history():
    gid = _create("discussed")
    assert _ok("tasksmith_comment", {"gid": gid, "text": "remember the milk"}) == {"gid": gid}
    assert "remember the milk" in json.dumps(_show(gid)["history"])


# 8. argument and dispatch errors


def test_show_history_must_be_integer():
    gid = _create("any")
    err = _error("tasksmith_show", {"gid": gid, "history": "5"})
    assert err["code"] == "CLI_USAGE"


def test_external_add_in_minutes_must_be_integer():
    err = _error(
        "tasksmith_external_add",
        {"title": "t", "check": "time", "in_minutes": "5"},
    )
    assert err["code"] == "CLI_USAGE"
    assert _ok("tasksmith_list", {"status": "all"}) == []


def test_unknown_tool_returns_jsonrpc_error():
    reply = _reply("tasksmith_nope", {})
    assert "result" not in reply
    assert reply["error"]["code"] == -32602


@pytest.mark.parametrize("tool", ["done", "cancel", "reopen", "approve"])
def test_state_tool_dry_run_leaves_state_unchanged(tool):
    gid = _ai_task()
    payload = _ok(f"tasksmith_{tool}", {"gid": gid, "dry_run": True})
    assert payload["dry_run"] is True
    assert payload["gid"] == gid
    assert _state(gid) == "REVIEW"


def test_update_dry_run_does_not_change_task():
    gid = _create("before")
    payload = _ok(
        "tasksmith_update",
        {"gid": gid, "changes": {"name": "after"}, "dry_run": True},
    )
    assert payload["dry_run"] is True
    assert _show(gid)["name"] == "before"


def test_update_add_and_remove_tags():
    gid = _create("tagged", tags=["old"])
    _ok("tasksmith_update", {"gid": gid, "add_tags": ["new"], "remove_tags": ["old"]})
    assert _show(gid)["tags"] == ["new"]


def test_update_without_changes_is_usage_error():
    gid = _create("untouched")
    assert _error("tasksmith_update", {"gid": gid})["code"] == "CLI_USAGE"


def test_update_changes_must_be_object():
    gid = _create("untouched")
    err = _error("tasksmith_update", {"gid": gid, "changes": ["name"]})
    assert err["code"] == "CLI_USAGE"


def test_tags_summarizes_created_tags():
    _create("one", tags=["grouped"])
    groups = _ok("tasksmith_tags", {})
    assert "grouped" in json.dumps(groups)


def test_create_items_must_be_array():
    assert _error("tasksmith_create", {"items": "text"})["code"] == "CLI_USAGE"


@pytest.mark.parametrize(
    "arguments",
    [
        {"check": "time"},
        {"title": "t"},
        {"title": "t", "check": "time", "params": ["x"]},
        {"title": "t", "check": "time", "check_every": "1"},
        {"title": "t", "check": "time", "check_max": "1"},
    ],
)
def test_external_add_rejects_bad_arguments(arguments):
    assert _error("tasksmith_external_add", arguments)["code"] == "CLI_USAGE"
    assert _ok("tasksmith_list", {"status": "all"}) == []


def test_comment_requires_string_text():
    gid = _create("quiet")
    assert _error("tasksmith_comment", {"gid": gid})["code"] == "CLI_USAGE"
    assert _error("tasksmith_comment", {"gid": gid, "text": 5})["code"] == "CLI_USAGE"
    assert _show(gid)["history"] == []


def _advertised_tools() -> list[dict[str, Any]]:
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    return json.loads(out.getvalue().splitlines()[0])["result"]["tools"]


_SAMPLE_VALUES: dict[str, Any] = {
    "string": "1",
    "integer": 1,
    "boolean": True,
    "array": [],
    "object": {},
}


def _sample_arguments(tool: dict[str, Any], names: list[str]) -> dict[str, Any]:
    props = tool["inputSchema"]["properties"]
    return {n: _SAMPLE_VALUES[props[n]["type"]] for n in names}


def test_done_refuses_misspelled_dry_run_and_changes_nothing():
    gid = _ai_task()
    before = _state(gid)
    error = _error("tasksmith_done", {"gid": gid, "dryrun": True})
    assert error["code"] == "CLI_USAGE"
    assert "dryrun" in error["message"]
    assert _state(gid) == before


@pytest.mark.parametrize("name", [t["name"] for t in _advertised_tools()])
def test_every_tool_refuses_unknown_argument_and_leaves_store_unchanged(name, tmp_path):
    tool = next(t for t in _advertised_tools() if t["name"] == name)
    _create("existing")
    before = LocalTaskStore(tmp_path).list_tasks()
    arguments = _sample_arguments(tool, tool["inputSchema"].get("required", []))
    arguments["unknown_arg"] = True
    error = _error(name, arguments)
    assert error["code"] == "CLI_USAGE"
    assert "unknown_arg" in error["message"]
    assert LocalTaskStore(tmp_path).list_tasks() == before


@pytest.mark.parametrize("name", [t["name"] for t in _advertised_tools()])
def test_every_advertised_argument_name_is_accepted(name):
    tool = next(t for t in _advertised_tools() if t["name"] == name)
    names = list(tool["inputSchema"]["properties"])
    result = _tool(name, _sample_arguments(tool, names))
    if result["isError"]:
        error = result["structuredContent"]["error"]
        assert "unknown argument" not in error["message"]


def test_show_with_path_id_is_not_found(tmp_path):
    _create("seed")
    (tmp_path / "outside.json").write_text(
        json.dumps({"gid": "../../outside", "name": "x"}), encoding="utf-8"
    )
    error = _error("tasksmith_show", {"gid": "../../outside"})
    assert error["code"] == "NOT_FOUND"
