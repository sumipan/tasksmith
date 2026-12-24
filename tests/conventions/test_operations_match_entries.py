import argparse
import io
import json

from tasksmith import cli, mcp
from tasksmith.operations import OPERATIONS


def _leaf_paths(parser: argparse.ArgumentParser, prefix: tuple[str, ...] = ()) -> set[tuple[str, ...]]:
    leaves: set[tuple[str, ...]] = set()
    for action in parser._actions:
        if not isinstance(action, argparse._SubParsersAction):
            continue
        for name, sub in action.choices.items():
            path = (*prefix, name)
            nested = _leaf_paths(sub, path)
            leaves |= nested or {path}
    return leaves


def _listed_tool_names() -> set[str]:
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    out = io.StringIO()
    mcp.serve(io.StringIO(line), out)
    reply = json.loads(out.getvalue().strip())
    return {tool["name"] for tool in reply["result"]["tools"]}


def test_cli_parser_leaves_match_operation_paths():
    assert _leaf_paths(cli._build_parser()) == {op.cli for op in OPERATIONS}


def test_mcp_tools_list_matches_operation_tool_names():
    assert _listed_tool_names() == {op.mcp for op in OPERATIONS if op.mcp}


def test_operation_names_and_mcp_tool_names_do_not_overlap():
    assert {op.name for op in OPERATIONS}.isdisjoint(_listed_tool_names())
