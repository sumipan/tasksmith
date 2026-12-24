from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"


def _workflow_files() -> list[Path]:
    files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(WORKFLOWS_DIR.glob("*.yaml"))
    return files


def _top_level_permissions_block(text: str) -> list[str] | None:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if line != "permissions:":
            continue
        block: list[str] = []
        for j in range(i + 1, len(lines)):
            nxt = lines[j]
            if not nxt or nxt.lstrip().startswith("#"):
                continue
            if nxt[0] not in (" ", "\t"):
                break
            block.append(nxt)
        return block
    return None


WORKFLOW_PATHS = _workflow_files()
assert WORKFLOW_PATHS, "expected at least one workflow file under .github/workflows/"


@pytest.mark.parametrize("workflow_path", WORKFLOW_PATHS, ids=lambda p: p.name)
def test_workflow_has_top_level_permissions_contents_read(workflow_path: Path) -> None:
    text = workflow_path.read_text(encoding="utf-8")
    block = _top_level_permissions_block(text)
    assert block is not None, f"missing top-level permissions: in {workflow_path.name}"
    stripped = [line.strip() for line in block]
    assert "contents: read" in stripped, (
        f"top-level permissions must include contents: read in {workflow_path.name}"
    )
    for line in stripped:
        assert not line.endswith(": write"), (
            f"top-level permissions must not grant write in {workflow_path.name}: {line!r}"
        )