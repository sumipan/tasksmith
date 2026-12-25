import ast
import io
import json
from pathlib import Path
from typing import Any

import pytest

import tasksmith
from tasksmith import LocalTaskStore, cli, mcp, runtime
from tasksmith.external import ExternalValueError
from tasksmith.fields import FieldValueError
from tasksmith.settings import Settings, set_settings

_SRC = Path(tasksmith.__file__).parent


@pytest.fixture(autouse=True)
def _store(tmp_path):
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda _: True))
    try:
        yield
    finally:
        set_settings(None)
        runtime.set_task_store(None)
        runtime.set_human_channel(None)


@pytest.mark.parametrize("name", ["fields.py", "external.py"])
def test_no_bare_value_or_runtime_error_raises(name):
    tree = ast.parse((_SRC / name).read_text(encoding="utf-8"))
    bare = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Raise) or node.exc is None:
            continue
        exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
        if isinstance(exc, ast.Name) and exc.id in {"ValueError", "RuntimeError"}:
            bare.append(node.lineno)
    assert bare == []


def _create_task(root) -> str:
    runtime.set_task_store(LocalTaskStore(root))
    payload = _mcp(
        "tasksmith_create",
        {"items": [{"text": "target"}], "tags": ["t"]},
    )
    return json.loads(payload["content"][0]["text"])["created"][0]["gid"]


def _mcp(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    out = io.StringIO()
    mcp.serve(io.StringIO(json.dumps(request) + "\n"), out)
    return json.loads(out.getvalue().splitlines()[0])["result"]


def _cli_error(capsys, argv: list[str]) -> tuple[int, dict[str, Any]]:
    code = cli.main(argv)
    captured = capsys.readouterr()
    text = captured.err if captured.err.strip().startswith("{") else captured.out
    return code, json.loads(text)["error"]


def test_update_owner_hint_in_cli_and_mcp(tmp_path, capsys):
    gid = _create_task(tmp_path)
    runtime.set_task_store(None)
    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "update", gid, "--set", "owner=robot", "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"] == "invalid owner: 'robot'"
    assert "AI" in err["hint"] and "HUMAN" in err["hint"]

    runtime.set_task_store(LocalTaskStore(tmp_path))
    result = _mcp("tasksmith_update", {"gid": gid, "changes": {"owner": "robot"}})
    assert result["isError"] is True
    mcp_err = result["structuredContent"]["error"]
    assert (mcp_err["code"], mcp_err["hint"]) == (err["code"], err["hint"])


def test_external_add_bad_at_hint_in_cli_and_mcp(tmp_path, capsys):
    code, err = _cli_error(
        capsys,
        [
            "--root", str(tmp_path), "external", "add", "--title", "t",
            "--check", "time", "--at", "tomorrow", "--json",
        ],
    )
    assert code == 2
    assert err["code"] == "CLI_USAGE"
    assert "YYYY-MM-DDTHH:MM" in err["hint"]

    runtime.set_task_store(LocalTaskStore(tmp_path))
    result = _mcp(
        "tasksmith_external_add", {"title": "t", "check": "time", "at": "tomorrow"}
    )
    assert result["isError"] is True
    mcp_err = result["structuredContent"]["error"]
    assert (mcp_err["code"], mcp_err["hint"]) == (err["code"], err["hint"])


def test_new_errors_are_value_errors_with_hint():
    for cls in (FieldValueError, ExternalValueError):
        err = cls("boom", hint="h")
        assert isinstance(err, ValueError)
        assert (err.code, err.hint) == ("INVALID_VALUE", "h")
