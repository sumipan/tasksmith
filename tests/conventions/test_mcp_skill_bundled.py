import io
import json
import re
import shutil
import subprocess
import tarfile
import tomllib
import zipfile
from pathlib import Path

import pytest

from tasksmith import mcp

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / "src" / "tasksmith" / "skills" / "tasksmith-mcp" / "SKILL.md"
SKILL_REL = "src/tasksmith/skills/tasksmith-mcp/SKILL.md"

NOT_IN_SKILL: dict[str, str] = {}

HEADINGS = [
    "## Read before a change",
    "## What belongs in a task",
    "## Creating a task",
    "## Do not",
    "## On errors",
]


def _listed_tool_names() -> set[str]:
    line = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    out = io.StringIO()
    mcp.serve(io.StringIO(line), out)
    reply = json.loads(out.getvalue().strip())
    return {tool["name"] for tool in reply["result"]["tools"]}


def _text() -> str:
    return SKILL.read_text(encoding="ascii")


def _front_matter(text: str) -> dict[str, str]:
    lines = text.split("\n")
    assert lines[0] == "---"
    end = lines.index("---", 1)
    result: dict[str, str] = {}
    for line in lines[1:end]:
        key, _, value = line.partition(":")
        result[key.strip()] = value.strip()
    return result


def test_skill_front_matter():
    assert SKILL.is_file()
    meta = _front_matter(_text())
    assert set(meta) == {"name", "description"}
    assert meta["name"] == "tasksmith-mcp"
    assert meta["description"]
    assert meta["name"] == SKILL.parent.name == mcp._SKILL_NAME


def test_skill_names_only_listed_tools():
    used = set(re.findall(r"tasksmith_[a-z_]+", _text()))
    assert used <= _listed_tool_names()


def test_every_tool_is_used_or_excused():
    text = _text()
    listed = _listed_tool_names()
    for name in listed:
        if name not in NOT_IN_SKILL:
            assert name in text, f"{name} is neither in the skill nor in NOT_IN_SKILL"
    for name, reason in NOT_IN_SKILL.items():
        assert name in listed
        assert reason.strip()
        assert name not in text


def test_skill_has_required_sections():
    lines = _text().split("\n")
    found = [line for line in lines if line.startswith("## ")]
    assert found == HEADINGS


def test_skill_text_is_ascii():
    SKILL.read_bytes().decode("ascii")


def test_instructions_name_the_skill():
    text = mcp._INSTRUCTIONS
    assert "tasksmith-mcp" in text
    assert str(mcp._SKILL_PATH) in text
    assert mcp._SKILL_PATH.is_file()
    assert 3 <= len([line for line in text.split("\n") if line.strip()]) <= 5
    for needle in ("tasksmith_list", "tasksmith_show", "unless that human asked"):
        assert needle in text


def test_skill_is_packaged():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    targets = config["tool"]["hatch"]["build"]["targets"]
    assert any(SKILL_REL.startswith(p.strip("/") + "/") for p in targets["wheel"]["packages"])
    assert any(SKILL_REL.startswith(p.strip("/") + "/") for p in targets["sdist"]["include"])
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    result = subprocess.run(
        ["git", "check-ignore", "-q", SKILL_REL], cwd=ROOT, capture_output=True, check=False
    )
    assert result.returncode != 0


def test_built_wheel_and_sdist_contain_skill(tmp_path):
    pytest.importorskip("hatchling")
    from hatchling.builders.sdist import SdistBuilder
    from hatchling.builders.wheel import WheelBuilder

    wheel = Path(next(WheelBuilder(str(ROOT)).build(directory=str(tmp_path / "w"))))
    sdist = Path(next(SdistBuilder(str(ROOT)).build(directory=str(tmp_path / "s"))))
    with zipfile.ZipFile(wheel) as zf:
        assert "tasksmith/skills/tasksmith-mcp/SKILL.md" in zf.namelist()
    with tarfile.open(sdist) as tf:
        assert any(n.endswith("/" + SKILL_REL) for n in tf.getnames())
