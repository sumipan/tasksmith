"""Behavioral checks that llms.txt names match importable modules.

Refs sumipan/nexus#8376.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_LLMS = _REPO_ROOT / "llms.txt"

_MODULE_LINE = re.compile(r"^- `([^`]+)`")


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


def test_public_modules_import() -> None:
    """Refs sumipan/nexus#8376 — Public API module names in llms.txt are importable."""
    text = _LLMS.read_text(encoding="utf-8")
    modules = _public_modules(text)
    assert modules, "no module names parsed from ## Public API"
    for name in modules:
        importlib.import_module(name)
