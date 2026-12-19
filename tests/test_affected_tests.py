"""Tests for .issuesmith/affected_tests.py (Refs sumipan/nexus#8313)."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
_AFFECTED = ROOT / ".issuesmith" / "affected_tests.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("affected_tests", _AFFECTED)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def affected_tests():
    return _load_module()


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def _touch(repo: Path, rel: str, text: str = "# x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_repo(tmp_path: Path, files: list[str]) -> Path:
    """Create a git repo with ``files`` committed and origin/main at HEAD."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _touch(repo, "README.md", "readme\n")
    for rel in files:
        _touch(repo, rel)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def test_mirror_tests_selected_for_changed_module(
    tmp_path: Path, affected_tests
) -> None:
    """AC1: src/<pkg>/foo.py selects test_foo.py and test_foo_*.py only."""
    repo = _make_repo(
        tmp_path,
        [
            "src/pkg/foo.py",
            "tests/test_foo.py",
            "tests/test_foo_bar.py",
            "tests/test_other.py",
        ],
    )
    _touch(repo, "src/pkg/foo.py", "# changed\n")

    changed = affected_tests.changed_files(repo)
    assert changed == ["src/pkg/foo.py"]
    assert affected_tests.select_tests(repo, changed) == [
        "tests/test_foo.py",
        "tests/test_foo_bar.py",
    ]


def test_subpackage_module_selects_prefixed_tests(
    tmp_path: Path, affected_tests
) -> None:
    """AC2: src/<pkg>/asana/api.py selects test_asana_api.py, not test_api.py."""
    repo = _make_repo(
        tmp_path,
        [
            "src/pkg/asana/__init__.py",
            "src/pkg/asana/api.py",
            "tests/test_asana_api.py",
            "tests/test_api.py",
        ],
    )
    _touch(repo, "src/pkg/asana/api.py", "# changed\n")

    selected = affected_tests.select_tests(repo, affected_tests.changed_files(repo))
    assert selected == ["tests/test_asana_api.py"]


def test_subpackage_init_and_package_root_mapping(
    tmp_path: Path, affected_tests
) -> None:
    """Subpackage __init__ maps to the package stem; package-root files map to none."""
    repo = tmp_path / "repo"
    repo.mkdir()
    for rel in ("tests/test_asana.py", "tests/test_asana_tags.py", "tests/test_x.py"):
        _touch(repo, rel)

    assert affected_tests.select_tests(repo, ["src/pkg/asana/__init__.py"]) == [
        "tests/test_asana.py",
        "tests/test_asana_tags.py",
    ]
    assert affected_tests.select_tests(repo, ["src/pkg/__init__.py"]) == []
    assert affected_tests.select_tests(repo, ["src/pkg/__main__.py"]) == []


def test_changed_test_file_selected(tmp_path: Path, affected_tests) -> None:
    """AC3: an untracked new tests/test_new.py is returned."""
    repo = _make_repo(tmp_path, ["tests/test_old.py"])
    _touch(repo, "tests/test_new.py")

    changed = affected_tests.changed_files(repo)
    assert changed == ["tests/test_new.py"]
    assert affected_tests.select_tests(repo, changed) == ["tests/test_new.py"]


def test_no_affected_tests_writes_empty_junit(
    tmp_path: Path, affected_tests, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC4: README.md-only change skips pytest, returns 0, writes tests="0" JUnit."""
    repo = _make_repo(tmp_path, ["src/pkg/foo.py", "tests/test_foo.py"])
    _touch(repo, "README.md", "changed\n")
    out = tmp_path / "out"
    junit = out / "junit.xml"
    run_mock = mock.MagicMock()

    monkeypatch.chdir(repo)
    with mock.patch.object(affected_tests, "run_pytest", run_mock):
        code = affected_tests.main(["-q", f"--junitxml={junit}"])

    assert code == 0
    run_mock.assert_not_called()
    assert junit.is_file()
    assert 'tests="0"' in junit.read_text(encoding="utf-8")


def test_conventions_added_for_src_change(tmp_path: Path, affected_tests) -> None:
    """Refs #10493: src changes include tests/conventions/test_*.py when present."""
    repo = _make_repo(
        tmp_path,
        [
            "src/pkg/foo.py",
            "tests/test_foo.py",
            "tests/conventions/test_a.py",
            "tests/conventions/helper.txt",
        ],
    )
    assert affected_tests.select_tests(repo, ["src/pkg/foo.py"]) == [
        "tests/conventions/test_a.py",
        "tests/test_foo.py",
    ]


def test_conventions_added_when_changed_is_iterator(
    tmp_path: Path, affected_tests
) -> None:
    """Refs #10493: iter([src/...]) still includes tests/conventions/test_a.py."""
    repo = _make_repo(
        tmp_path,
        [
            "src/pkg/foo.py",
            "tests/test_foo.py",
            "tests/conventions/test_a.py",
        ],
    )
    assert affected_tests.select_tests(repo, iter(["src/pkg/foo.py"])) == [
        "tests/conventions/test_a.py",
        "tests/test_foo.py",
    ]


def test_no_conventions_dir_keeps_selection(tmp_path: Path, affected_tests) -> None:
    """Refs #10493: without tests/conventions/, only mirrored tests are selected."""
    repo = _make_repo(tmp_path, ["src/pkg/foo.py", "tests/test_foo.py"])
    assert affected_tests.select_tests(repo, ["src/pkg/foo.py"]) == [
        "tests/test_foo.py",
    ]


def test_docs_only_change_skips_conventions(tmp_path: Path, affected_tests) -> None:
    """Refs #10493: docs/README-only changes do not add convention tests."""
    repo = _make_repo(tmp_path, ["tests/conventions/test_a.py"])
    assert affected_tests.select_tests(repo, ["README.md", "docs/x.md"]) == []
