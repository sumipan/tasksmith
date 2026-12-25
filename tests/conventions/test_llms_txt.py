"""llms.txt must stay consistent with README.md, OPERATIONS and module __all__."""

import importlib
import re
from pathlib import Path

from tasksmith.operations import OPERATIONS

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
LLMS = (ROOT / "llms.txt").read_text(encoding="utf-8")


def _anchor(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"[^a-z0-9 \-]", "", text)
    return text.replace(" ", "-")


def _section(name: str) -> list[str]:
    lines = LLMS.splitlines()
    start = lines.index(f"## {name}") + 1
    body: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        body.append(line)
    return body


def test_readme_links_match_headings():
    in_fence = False
    anchors = set()
    for line in README.splitlines():
        if line.startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            m = re.match(r"#{1,6} (.+)", line)
            if m:
                anchors.add(_anchor(m.group(1)))
    links = re.findall(r"README\.md#([\w-]+)", LLMS)
    assert links
    assert [a for a in links if a not in anchors] == []


def test_cli_commands_match_operations():
    lines = [ln for ln in _section("CLI") if ln.startswith("- Commands:")]
    assert len(lines) == 1
    listed = set(re.findall(r"`([^`]+)`", lines[0]))
    assert listed == {" ".join(op.cli) for op in OPERATIONS}


def test_public_api_names_are_exported():
    entries = [ln for ln in _section("Public API") if ln.startswith("- `")]
    assert entries
    for line in entries:
        m = re.match(r"- `([\w.]+)` \u2014 (.+)$", line)
        assert m, line
        module = importlib.import_module(m.group(1))
        for name in (n.strip() for n in m.group(2).split(",")):
            assert name in module.__all__, f"{m.group(1)}.{name}"
