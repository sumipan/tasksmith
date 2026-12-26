"""The affected-tests stage must fail where CI fails (console script launch, full collection)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / ".issuesmith" / "affected_tests.py"
CHECKS = REPO_ROOT / ".issuesmith" / "checks.yaml"

BASE_TEST = "HELPER = 1\n\n\ndef test_base():\n    assert HELPER == 1\n"
USES_BASE = (
    "from tests.test_base import HELPER\n\n\n"
    "def test_uses_base():\n    assert HELPER == 1\n"
)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@example.com",
            *args,
        ],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    work = tmp_path / "work"
    bare = tmp_path / "bare.git"
    work.mkdir()
    (work / "tests").mkdir()
    (work / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n', encoding="utf-8"
    )
    (work / "tests" / "test_base.py").write_text(BASE_TEST, encoding="utf-8")
    _git(work, "init", "-q", "-b", "main")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", "base")
    subprocess.run(
        ["git", "init", "-q", "--bare", str(bare)], check=True, capture_output=True
    )
    _git(work, "remote", "add", "origin", str(bare))
    _git(work, "push", "-q", "origin", "main")
    _git(work, "fetch", "-q", "origin")
    return work


def run_script(
    repo: Path, *extra: str, python: str | None = None
) -> tuple[subprocess.CompletedProcess[str], Path]:
    junit = repo / "junit.xml"
    proc = subprocess.run(
        [
            python or sys.executable,
            str(SCRIPT),
            "-q",
            f"--junitxml={junit}",
            *extra,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=240,
    )
    return proc, junit


def _commit_broken_on_main(repo: Path) -> None:
    (repo / "tests" / "test_uses_base.py").write_text(USES_BASE, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "add broken")
    _git(repo, "push", "-q", "origin", "main")
    _git(repo, "fetch", "-q", "origin")


def test_tests_package_import_fails_like_ci(repo: Path) -> None:
    (repo / "tests" / "test_uses_base.py").write_text(USES_BASE, encoding="utf-8")
    proc, _ = run_script(repo)
    assert proc.returncode != 0


def test_unselected_broken_file_fails_collection(repo: Path) -> None:
    _commit_broken_on_main(repo)
    (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    proc, junit = run_script(repo)
    assert proc.returncode != 0
    assert junit.exists()
    text = junit.read_text(encoding="utf-8")
    assert "ModuleNotFoundError" in text or "test_uses_base" in text


def test_unselected_broken_file_skips_selected_tests(repo: Path, tmp_path: Path) -> None:
    _commit_broken_on_main(repo)
    marker = tmp_path / "marker.txt"
    (repo / "tests" / "test_base.py").write_text(
        BASE_TEST
        + f"\n\ndef test_marker():\n    open({str(marker)!r}, 'w').close()\n",
        encoding="utf-8",
    )
    proc, _ = run_script(repo)
    assert proc.returncode != 0
    assert not marker.exists()


def test_clean_repo_passes_with_selection(repo: Path) -> None:
    (repo / "tests" / "test_base.py").write_text(
        BASE_TEST + "\n# changed\n", encoding="utf-8"
    )
    proc, junit = run_script(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert junit.exists()


def test_clean_repo_passes_with_empty_selection(repo: Path) -> None:
    (repo / "notes.txt").write_text("x\n", encoding="utf-8")
    proc, junit = run_script(repo)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert junit.exists()


def test_missing_console_script_exits_2(repo: Path, tmp_path: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("os.symlink not available")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    link = bindir / "python3"
    try:
        os.symlink(sys.executable, link)
    except (OSError, NotImplementedError):
        pytest.skip("cannot create symlink")
    proc, _ = run_script(repo, python=str(link))
    assert proc.returncode == 2
    assert "pytest console script not found" in proc.stderr


def test_script_has_no_module_launch() -> None:
    text = SCRIPT.read_text(encoding="utf-8")
    assert '"-m", "pytest"' not in text


def test_checks_yaml_documents_test_launch() -> None:
    lines = CHECKS.read_text(encoding="utf-8").splitlines()
    idx = lines.index("test:")
    block: list[str] = []
    for line in reversed(lines[:idx]):
        if not line.startswith("#"):
            break
        block.append(line)
    comment = "\n".join(block)
    assert "console script" in comment
    assert "CI" in comment
