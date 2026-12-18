"""CLI and MCP expose the same operations as the registry table."""

from __future__ import annotations

import argparse
import io
import json
from collections.abc import Sequence

from tasksmith.cli import _build_parser
from tasksmith.mcp import serve
from tasksmith.operations import OPERATIONS, Operation


def _collect_cli_paths(parser: argparse.ArgumentParser) -> set[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                paths |= _collect_cli_paths_from_sub(sub, (name,))
    return paths


def _collect_cli_paths_from_sub(
    parser: argparse.ArgumentParser,
    prefix: tuple[str, ...],
) -> set[tuple[str, ...]]:
    paths: set[tuple[str, ...]] = set()
    has_nested = False
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            has_nested = True
            for name, sub in action.choices.items():
                paths |= _collect_cli_paths_from_sub(sub, prefix + (name,))
    if not has_nested:
        paths.add(prefix)
    return paths


def cli_command_paths() -> set[tuple[str, ...]]:
    parser = _build_parser()
    return _collect_cli_paths(parser)


def mcp_tool_names() -> set[str]:
    out = io.StringIO()
    serve(
        io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"),
        out,
    )
    line = out.getvalue().strip()
    payload = json.loads(line)
    return {tool["name"] for tool in payload["result"]["tools"]}


def mismatches(
    cli_paths: set[tuple[str, ...]],
    mcp_names: set[str],
    operations: Sequence[Operation],
) -> list[str]:
    issues: list[str] = []
    table_cli = {op.cli for op in operations}
    table_mcp = {op.mcp for op in operations if op.mcp}

    for path in sorted(cli_paths):
        if path not in table_cli:
            issues.append(f"CLI command not in operations table: {path!r}")
    for name in sorted(mcp_names):
        if name not in table_mcp:
            issues.append(f"MCP tool not in operations table: {name!r}")

    for op in operations:
        if op.cli not in cli_paths:
            issues.append(f"operations table CLI path missing from parser: {op.cli!r}")
        if op.mcp and op.mcp not in mcp_names:
            issues.append(f"operations table MCP tool missing from tools/list: {op.mcp!r}")

    return issues


def test_entries_expose_same_operations() -> None:
    """Refs: #10286 AC5."""
    assert mismatches(cli_command_paths(), mcp_tool_names(), OPERATIONS) == []


def test_extra_cli_command_is_reported() -> None:
    """Refs: #10286 AC6."""
    cli_paths = cli_command_paths() | {("frobnicate",)}
    issues = mismatches(cli_paths, mcp_tool_names(), OPERATIONS)
    assert any("frobnicate" in line for line in issues)


def test_extra_mcp_tool_is_reported() -> None:
    """Refs: #10286 AC7."""
    mcp = mcp_tool_names() | {"tasksmith_frobnicate"}
    issues = mismatches(cli_command_paths(), mcp, OPERATIONS)
    assert any("tasksmith_frobnicate" in line for line in issues)
