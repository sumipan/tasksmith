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


def _readme_public_api() -> dict[str, list[str]]:
    lines = README.splitlines()
    start = lines.index("## Public API") + 1
    table: dict[str, list[str]] = {}
    for line in lines[start:]:
        if line.startswith("## "):
            break
        if not line.startswith("| `tasksmith"):
            continue
        cells = line.split("|")
        module = re.findall(r"`([^`]+)`", cells[1])
        assert len(module) == 1, line
        table[module[0]] = re.findall(r"`([^`]+)`", cells[2])
    return table


def _llms_public_api() -> dict[str, list[str]]:
    table: dict[str, list[str]] = {}
    for line in _section("Public API"):
        if not line.startswith("- `"):
            continue
        m = re.match(r"- `([\w.]+)` \u2014 (.+)$", line)
        assert m, line
        table[m.group(1)] = [n.strip() for n in m.group(2).split(",")]
    return table


def test_readme_public_api_names_are_exported():
    table = _readme_public_api()
    assert table
    for module_name, names in table.items():
        assert names, module_name
        module = importlib.import_module(module_name)
        for name in names:
            assert name in module.__all__, f"{module_name}.{name}"


def test_llms_public_api_matches_readme():
    readme = _readme_public_api()
    llms = _llms_public_api()
    assert readme and llms
    assert set(llms) == set(readme)
    for module_name, names in readme.items():
        assert set(llms[module_name]) == set(names), module_name


def test_public_exceptions_are_in_readme_table():
    table = _readme_public_api()
    lines = README.splitlines()
    start = lines.index("## Errors and exit codes") + 1
    dotted: list[str] = []
    for line in lines[start:]:
        if line.startswith("## "):
            break
        m = re.match(r"\| `[A-Z_]+` \| .* \| `\d` \| (.*) \|$", line)
        if m:
            dotted += re.findall(r"`([\w.]+)`", m.group(1))
    assert dotted
    for full in dotted:
        module_name, name = full.rsplit(".", 1)
        assert name in table.get(module_name, []), full
