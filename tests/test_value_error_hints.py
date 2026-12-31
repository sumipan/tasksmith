import ast
import io
import json
from pathlib import Path
from typing import Any

import pytest

import tasksmith
from tasksmith import LocalTaskStore, cli, mcp, runtime
from tasksmith.body import new_controlled_notes, update_meta_field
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


def test_no_bare_value_or_runtime_error_raises():
    bare = []
    for path in sorted(_SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Raise) or node.exc is None:
                continue
            exc = node.exc.func if isinstance(node.exc, ast.Call) else node.exc
            if isinstance(exc, ast.Name) and exc.id in {"ValueError", "RuntimeError"}:
                bare.append(f"{path.relative_to(_SRC)}:{node.lineno}")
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


def test_external_add_seconds_hint_in_cli_and_mcp(tmp_path, capsys):
    code, err = _cli_error(
        capsys,
        [
            "--root", str(tmp_path), "external", "add", "--title", "t",
            "--check", "time", "--at", "2030-01-01T10:00:30", "--json",
        ],
    )
    assert code == 2
    assert err["code"] == "CLI_USAGE"
    assert "--at" not in err["message"]
    assert "2026-01-31T09:00" in err["hint"]

    runtime.set_task_store(LocalTaskStore(tmp_path))
    result = _mcp(
        "tasksmith_external_add",
        {"title": "t", "check": "time", "at": "2030-01-01T10:00:30"},
    )
    assert result["isError"] is True
    mcp_err = result["structuredContent"]["error"]
    assert (mcp_err["code"], mcp_err["hint"]) == (err["code"], err["hint"])


def test_new_errors_are_value_errors_with_hint():
    for cls in (FieldValueError, ExternalValueError):
        err = cls("boom", hint="h")
        assert isinstance(err, ValueError)
        assert (err.code, err.hint) == ("INVALID_VALUE", "h")




def _running_task(root) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "RUNNING")
    return str(LocalTaskStore(root).create_task("t", body=body))


def test_request_human_unformatted_body_hint(tmp_path, capsys):
    gid = str(LocalTaskStore(tmp_path).create_task("t", body="plain text"))
    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "request-human", gid, "--dry-run", "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"] == "Body is not in the fixed format"
    assert "tasksmith show" in err["hint"] and "tasksmith fields" not in err["hint"]


def test_finish_node_missing_result_hint(tmp_path, capsys):
    gid = _running_task(tmp_path)
    code, err = _cli_error(
        capsys,
        ["--root", str(tmp_path), "finish-node", gid, "--result", str(tmp_path / "none.txt"),
         "--meta-digest", "d", "--json"],
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"].startswith("Result file missing:")
    assert "--result" in err["hint"] and "tasksmith fields" not in err["hint"]


def test_finish_node_missing_completion_marker_hint(tmp_path, capsys):
    gid = _running_task(tmp_path)
    result = tmp_path / "20260101000000-job-result-12345678-1234-1234-1234-123456789012.md"
    result.write_text("x", encoding="utf-8")
    code, err = _cli_error(
        capsys,
        ["--root", str(tmp_path), "finish-node", gid, "--result", str(result),
         "--meta-digest", "d", "--json"],
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"] == "LLM job completion marker missing"
    assert "done" in err["hint"] and "tasksmith fields" not in err["hint"]


def test_tick_negative_max_review_hint(tmp_path, capsys):
    code, err = _cli_error(
        capsys,
        ["--root", str(tmp_path), "--route", "claude:x", "tick", "--dry-run",
         "--max-review", "-1", "--json"],
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"] == "--max-review must be 0 or greater"
    assert "--max-review" in err["hint"] and "tasksmith fields" not in err["hint"]


def _waiting_task(root) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "READY")
    body = update_meta_field(body, "owner", "HUMAN")
    return str(LocalTaskStore(root).create_task("t", body=body))


def test_request_human_missing_request_channel_id(tmp_path):
    from tasksmith.human import request_human

    runtime.set_task_store(LocalTaskStore(tmp_path))
    gid = _waiting_task(tmp_path)
    with pytest.raises(ValueError) as info:
        request_human(gid)
    err = info.value
    assert err.code == "NOT_CONFIGURED"
    assert str(err) == "request_channel_id is not set (Settings.request_channel_id)"
    assert "request_channel_id" in err.hint


def test_request_human_missing_human_channel(tmp_path):
    from tasksmith.human import request_human

    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            request_channel_id="C1",
        )
    )
    runtime.set_task_store(LocalTaskStore(tmp_path))
    gid = _waiting_task(tmp_path)
    with pytest.raises(RuntimeError) as info:
        request_human(gid)
    err = info.value
    assert err.code == "NOT_CONFIGURED"
    assert str(err) == "human channel is not installed"
    assert "set_human_channel" in err.hint


def test_next_generation_overflow():
    from tasksmith.tick import _next_generation

    class _Always:
        def used(self, key):
            return True

    with pytest.raises(RuntimeError) as info:
        _next_generation("42", _Always())
    assert str(info.value) == "idempotency generation overflow for 42"
    assert info.value.hint


def test_add_tag_with_comma_hint(tmp_path, capsys):
    gid = _create_task(tmp_path)
    runtime.set_task_store(None)
    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "update", gid, "--add-tag", "a,b", "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert err["message"] == "invalid tag name: 'a,b'"
    assert "comma" in err["hint"]
    assert "tasksmith fields" not in err["hint"]


def test_missing_sections_file_hint(tmp_path, capsys):
    missing = str(tmp_path / "missing.json")
    code, err = _cli_error(
        capsys,
        ["--root", str(tmp_path), "section", "--sections-file", missing, "--dry-run", "--json"],
    )
    assert code == 2
    assert err["code"] == "CLI_USAGE"
    assert err["message"] == f"sections file not found: {missing}"
    assert "--sections-file" in err["hint"]
    assert "tasksmith fields" not in err["hint"]


def test_nothing_installed_hints():
    from tasksmith import execution
    from tasksmith.runtime import NotConfiguredError
    from tasksmith.settings import settings

    set_settings(None)
    execution.set_thinker(None)
    execution.set_executor(None)
    for fn, needle in (
        (settings, "set_settings"),
        (execution.thinker, "set_thinker"),
        (execution.executor, "set_executor"),
    ):
        with pytest.raises(NotConfiguredError) as info:
            fn()
        assert needle in info.value.hint


@pytest.mark.parametrize("value", ["tomorrow", "12/31", "2026-02-30"])
def test_list_due_before_hint_in_cli_and_mcp(tmp_path, capsys, value):
    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "list", "--due-before", value, "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert "due_before" in err["message"]
    assert "2026-01-31" in err["hint"]

    runtime.set_task_store(LocalTaskStore(tmp_path))
    result = _mcp("tasksmith_list", {"due_before": value})
    assert result["isError"] is True
    mcp_err = result["structuredContent"]["error"]
    assert (mcp_err["code"], mcp_err["hint"]) == (err["code"], err["hint"])


def test_list_owner_hint_in_cli_and_mcp(tmp_path, capsys):
    from tasksmith.model import OwnerType

    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "list", "--owner", "nobody", "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    for member in OwnerType:
        assert member.value in err["hint"]

    runtime.set_task_store(LocalTaskStore(tmp_path))
    result = _mcp("tasksmith_list", {"owner": "nobody"})
    assert result["isError"] is True
    mcp_err = result["structuredContent"]["error"]
    assert (mcp_err["code"], mcp_err["hint"]) == (err["code"], err["hint"])


def test_unknown_route_engine_hint(tmp_path, capsys):
    code, err = _cli_error(
        capsys, ["--root", str(tmp_path), "--route", "nosuchengine", "list", "--json"]
    )
    assert code == 1
    assert err["code"] == "INVALID_VALUE"
    assert "claude" in err["hint"]
