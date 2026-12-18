"""Operation registry. Refs: issue #10286."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tasksmith.mcp import serve
from tasksmith.operations import OPERATIONS, Operation

WORKTREE = Path(__file__).resolve().parents[1]

_USER_CLI = frozenset(
    {
        "fields",
        "list",
        "show",
        "tags",
        "intake",
        "intake-seen",
        "external-add",
        "update",
        "done",
        "cancel",
        "reopen",
        "approve",
        "comment",
    }
)

_USER_MCP = frozenset(
    {
        "tasksmith_fields",
        "tasksmith_list",
        "tasksmith_show",
        "tasksmith_tags",
        "tasksmith_create",
        "tasksmith_intake_seen",
        "tasksmith_external_add",
        "tasksmith_update",
        "tasksmith_done",
        "tasksmith_cancel",
        "tasksmith_reopen",
        "tasksmith_approve",
        "tasksmith_comment",
    }
)

_OPERATOR_OR_LOCAL = frozenset(
    {
        "reconcile",
        "tick",
        "section",
        "adopt",
        "finish-node",
        "recover",
        "request-human",
        "record-human-reply",
        "metrics",
        "add",
        "mcp",
    }
)

_DRY_RUN = {"type": "boolean", "description": "When true, do not write the store."}


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    return env


def _mcp_tools_list() -> dict[str, dict]:
    out = io.StringIO()
    serve(
        io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"),
        out,
    )
    payload = json.loads(out.getvalue().strip())
    return {t["name"]: t for t in payload["result"]["tools"]}


def test_user_operations_are_on_cli_and_mcp() -> None:
    """Refs: #10286 AC1."""
    by_name = {op.name: op for op in OPERATIONS}
    assert _USER_CLI <= set(by_name)
    for name in _USER_CLI:
        op = by_name[name]
        assert op.mcp in _USER_MCP, name
        assert len(op.cli) >= 1
    mcp_exposed = {op.mcp for op in OPERATIONS if op.mcp}
    assert _USER_MCP <= mcp_exposed


def test_cli_only_operations_have_reasons_and_no_tool() -> None:
    """Refs: #10286 AC2."""
    by_name = {op.name: op for op in OPERATIONS}
    assert _OPERATOR_OR_LOCAL <= set(by_name)
    for name in _OPERATOR_OR_LOCAL:
        op = by_name[name]
        assert op.mcp is None, name
        assert op.not_on_mcp.strip(), name


def test_operation_without_reason_is_rejected() -> None:
    """Refs: #10286 AC3."""
    with pytest.raises(ValueError):
        Operation(
            name="x",
            summary="x",
            kind="write",
            cli=("x",),
            mcp=None,
            not_on_mcp="",
        )
    with pytest.raises(ValueError):
        Operation(
            name="y",
            summary="y",
            kind="write",
            cli=("y",),
            mcp=None,
            not_on_mcp="  ",
        )


def test_kind_sets_dry_run_and_annotations() -> None:
    """Refs: #10286 AC4."""
    env = _cli_env()
    for op in OPERATIONS:
        if len(op.cli) == 2:
            argv = ["external", op.cli[1], "--help"]
        else:
            argv = [op.cli[0], "--help"]
        proc = subprocess.run(
            [sys.executable, "-m", "tasksmith", *argv],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            cwd=WORKTREE,
        )
        assert proc.returncode == 0, (op.name, proc.stderr)
        has_dry = "--dry-run" in proc.stdout
        if op.kind == "read":
            assert not has_dry, op.name
        else:
            assert has_dry, op.name

    tools = _mcp_tools_list()
    for op in OPERATIONS:
        if not op.mcp:
            continue
        tool = tools[op.mcp]
        props = tool["inputSchema"].get("properties", {})
        annotations = tool["annotations"]
        if op.kind == "read":
            assert "dry_run" not in props, op.mcp
            assert annotations["readOnlyHint"] is True
            assert annotations["destructiveHint"] is False
        elif op.kind == "write":
            assert props.get("dry_run") == _DRY_RUN
            assert annotations["readOnlyHint"] is False
            assert annotations["destructiveHint"] is False
        else:
            assert props.get("dry_run") == _DRY_RUN
            assert annotations["readOnlyHint"] is False
            assert annotations["destructiveHint"] is True
