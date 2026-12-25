"""Argument definitions of commands that share a builder stay fixed."""

from __future__ import annotations

import argparse

import pytest

from tasksmith import cli

_NOTE = [
    (("task_gid",), "task_gid", None, "Task GID.", True, None, "_StoreAction"),
    (("--note",), "note", "", "Note text.", False, None, "_StoreAction"),
    (("--json",), "json", False, "Emit JSON on stdout.", False, 0, "_StoreTrueAction"),
    (("--dry-run",), "dry_run", False, "Do not write changes.", False, 0, "_StoreTrueAction"),
]
_PROJECT = [
    (("task_gid",), "task_gid", None, "Task GID.", True, None, "_StoreAction"),
    (("--project",), "project_gid", None, "Project GID filter.", False, None, "_StoreAction"),
    (("--json",), "json", False, "Emit JSON on stdout.", False, 0, "_StoreTrueAction"),
    (("--dry-run",), "dry_run", False, "Do not write changes.", False, 0, "_StoreTrueAction"),
]


def _subparser(name: str) -> argparse.ArgumentParser:
    parser = cli._build_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices[name]
    raise AssertionError("no subparsers")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("done", _NOTE),
        ("cancel", _NOTE),
        ("approve", _NOTE),
        ("recover", _PROJECT),
        ("request-human", _PROJECT),
    ],
)
def test_shared_arguments(command: str, expected: list) -> None:
    actual = [
        (
            tuple(a.option_strings) or (a.dest,),
            a.dest,
            a.default,
            a.help,
            a.required,
            a.nargs,
            type(a).__name__,
        )
        for a in _subparser(command)._actions
        if not isinstance(a, argparse._HelpAction)
    ]
    assert actual == expected
