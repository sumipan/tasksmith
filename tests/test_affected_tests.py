"""Tests for .issuesmith/affected_tests.py (Refs #8313)."""

from __future__ import annotations

import importlib.util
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


def _touch(repo: Path, rel: str, text: str = "# x\n") -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_nested_src_paths_map_to_underscore_test_stems(
    tmp_path: Path, affected_tests
) -> None:
    """Refs #8313 AC1: src/tasksmith/asana/api.py maps to test_asana_api*.py only."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _touch(repo, "src/tasksmith/asana/api.py")
    _touch(repo, "tests/test_asana_api.py")
    _touch(repo, "tests/test_asana_api_extra.py")
    _touch(repo, "tests/test_asana_store.py")
    _touch(repo, "tests/test_body.py")

    result = affected_tests.select_tests(repo, ["src/tasksmith/asana/api.py"])

    assert result == [
        "tests/test_asana_api.py",
        "tests/test_asana_api_extra.py",
    ]


def test_subpackage_init_and_top_level_src_mapping(
    tmp_path: Path, affected_tests
) -> None:
    """Refs #8313 AC2: body.py and asana/__init__.py stems; root __init__ selects nothing."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _touch(repo, "src/tasksmith/body.py")
    _touch(repo, "tests/test_body.py")
    _touch(repo, "src/tasksmith/asana/__init__.py")
    _touch(repo, "tests/test_asana.py")
    _touch(repo, "tests/test_asana_tags.py")
    _touch(repo, "src/tasksmith/__init__.py")

    from_body = affected_tests.select_tests(repo, ["src/tasksmith/body.py"])
    assert from_body == ["tests/test_body.py"]

    from_pkg_init = affected_tests.select_tests(
        repo, ["src/tasksmith/asana/__init__.py"]
    )
    assert from_pkg_init == ["tests/test_asana.py", "tests/test_asana_tags.py"]

    assert affected_tests.select_tests(repo, ["src/tasksmith/__init__.py"]) == []


def test_changed_test_file_selected_when_present(
    tmp_path: Path, affected_tests
) -> None:
    """Refs #8313 AC3: an existing changed test_*.py path is included; missing ones are not."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _touch(repo, "tests/test_tick.py")
    _touch(repo, "tests/test_body.py")

    assert affected_tests.select_tests(repo, ["tests/test_tick.py"]) == [
        "tests/test_tick.py"
    ]
    assert affected_tests.select_tests(repo, ["tests/test_missing.py"]) == []


def test_no_affected_tests_writes_empty_junit(
    tmp_path: Path, affected_tests, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refs #8313 AC4: zero selections skip pytest and write an empty JUnit file."""
    junit = tmp_path / "out" / "junit.xml"
    argv = ["-q", f"--junitxml={junit}"]
    run_mock = mock.MagicMock()

    monkeypatch.chdir(tmp_path)
    with mock.patch.object(affected_tests, "changed_files", return_value=[]):
        with mock.patch.object(affected_tests, "run_pytest", run_mock):
            code = affected_tests.main(argv)

    assert code == 0
    run_mock.assert_not_called()
    assert junit.is_file()
    assert 'tests="0"' in junit.read_text(encoding="utf-8")
