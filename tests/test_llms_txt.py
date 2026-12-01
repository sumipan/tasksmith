"""Behavioral checks that llms.txt names match importable modules and CLI commands.

Refs sumipan/nexus#8376.
"""

from __future__ import annotations

import importlib
import os
import re
import subprocess
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_LLMS = _REPO_ROOT / "llms.txt"

_MODULE_LINE = re.compile(r"^- `([^`]+)`")
_CLI_LINE = re.compile(r"`python -m tasksmith ([^`]+)`")


def _section_lines(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    try:
        start = next(i for i, line in enumerate(lines) if line.strip() == heading)
    except StopIteration as exc:
        raise AssertionError(f"missing section {heading!r}") from exc
    body: list[str] = []
    for line in lines[start + 1 :]:
        if line.startswith("## "):
            break
        if line.startswith("- "):
            body.append(line)
    return body


def _public_modules(text: str) -> list[str]:
    modules = []
    for line in _section_lines(text, "## Public API"):
        match = _MODULE_LINE.match(line)
        if match:
            modules.append(match.group(1))
    return modules


def _cli_commands(text: str) -> list[str]:
    commands: list[str] = []
    for line in _section_lines(text, "## CLI"):
        match = _CLI_LINE.search(line)
        if match:
            commands.append(match.group(1).strip().split()[0])
    return commands


def test_public_modules_import() -> None:
    """Refs sumipan/nexus#8376 — Public API module names in llms.txt are importable."""
    text = _LLMS.read_text(encoding="utf-8")
    modules = _public_modules(text)
    assert modules, "no module names parsed from ## Public API"
    for name in modules:
        importlib.import_module(name)


def test_cli_commands_have_help() -> None:
    """Refs sumipan/nexus#8376 — CLI commands in llms.txt accept --help with exit 0."""
    text = _LLMS.read_text(encoding="utf-8")
    commands = _cli_commands(text)
    assert commands, "no commands parsed from ## CLI"
    env = {**os.environ, "PYTHONPATH": str(_REPO_ROOT / "src")}
    for command in commands:
        proc = subprocess.run(
            [sys.executable, "-m", "tasksmith", command, "--help"],
            cwd=_REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, (
            f"command {command!r} --help failed: exit {proc.returncode}\n{proc.stderr}"
        )
