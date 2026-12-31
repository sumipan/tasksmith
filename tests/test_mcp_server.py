import io
import json
from typing import Any

import pytest

import tasksmith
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


def _call(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    request: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        request["params"] = params
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    return json.loads(out.getvalue().strip())


def _tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return _call("tools/call", {"name": name, "arguments": arguments})


def test_initialize_reports_name_version_and_instructions():
    result = _call("initialize")["result"]
    assert result["serverInfo"]["name"] == "tasksmith"
    assert result["serverInfo"]["version"] == tasksmith.__version__
    assert result["instructions"] == mcp._INSTRUCTIONS


def test_successful_object_result_text_matches_structured_content():
    result = _tool("tasksmith_intake_seen", {})["result"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]


def test_successful_array_result_has_text_only():
    result = _tool("tasksmith_fields", {})["result"]
    assert result["isError"] is False
    assert isinstance(json.loads(result["content"][0]["text"]), list)
    assert "structuredContent" not in result


def test_failing_call_reports_error_in_structured_content():
    result = _tool("tasksmith_show", {})["result"]
    assert result["isError"] is True
    assert result["structuredContent"]["error"]["code"] == "CLI_USAGE"
    assert result["content"][0]["text"].startswith("error[CLI_USAGE]")


def test_create_dry_run_returns_result_payload():
    result = _tool(
        "tasksmith_create",
        {"items": [{"text": "write the report"}], "tags": ["docs"], "dry_run": True},
    )["result"]
    assert result["isError"] is False
    assert {"created", "skipped", "failed"} <= set(result["structuredContent"])


def test_unknown_tool_is_invalid_params():
    assert _tool("tasksmith_nope", {})["error"]["code"] == -32602


def test_initialize_appends_extra_instructions():
    request = {"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out, extra_instructions="Ask Bob first.")
    text = json.loads(out.getvalue().strip())["result"]["instructions"]
    assert text.startswith(mcp._INSTRUCTIONS.rstrip("\n"))
    assert text.endswith("\n\nAsk Bob first.")
