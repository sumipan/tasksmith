#!/usr/bin/env python3
"""Run pytest only on tests that mirror changed files (P1 / CP2 affected scope)."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path, PurePosixPath

TIMEOUT_SEC = 300

_CONVENTIONS_DIR = "tests/conventions"

_EMPTY_JUNIT = (
    '<testsuites><testsuite name="affected" tests="0" failures="0" '
    'errors="0" skipped="0"/></testsuites>'
)

def _run_git(repo: Path, args: list[str]) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return proc.stdout


def changed_files(root: Path) -> list[str]:
    """Paths changed vs origin/main plus untracked files (sorted POSIX paths)."""
    try:
        base = _run_git(root, ["merge-base", "origin/main", "HEAD"]).strip()
    except subprocess.CalledProcessError as exc:
        raise RuntimeError("cannot resolve merge-base") from exc
    diff_out = _run_git(
        root,
        [
            "-c",
            "core.quotePath=false",
            "diff",
            "--name-only",
            "--diff-filter=d",
            base,
        ],
    )
    diff_names = [p for p in diff_out.splitlines() if p]
    untracked_out = _run_git(
        root,
        ["ls-files", "--others", "--exclude-standard"],
    )
    untracked = [p for p in untracked_out.splitlines() if p]
    return sorted(set(diff_names) | set(untracked))


def _test_stem_from_src(posix: str) -> str | None:
    """Map src/<pkg>/<path>.py to its test stem (None when no mirror test)."""
    parts = PurePosixPath(posix).parts
    if len(parts) < 3 or parts[0] != "src":
        return None
    path = PurePosixPath(*parts[2:])
    if path.as_posix() in ("__init__.py", "__main__.py"):
        return None
    if path.name == "__init__.py":
        if len(path.parts) == 1:
            return None
        return path.parent.as_posix().replace("/", "_")
    if path.suffix != ".py":
        return None
    return path.with_suffix("").as_posix().replace("/", "_")


def _convention_tests(root: Path) -> list[str]:
    """Return sorted POSIX paths for tests/conventions/test_*.py (top level only)."""
    conv_dir = root / _CONVENTIONS_DIR
    if not conv_dir.is_dir():
        return []
    found: list[str] = []
    for path in sorted(conv_dir.glob("test_*.py")):
        if path.is_file():
            found.append(path.relative_to(root).as_posix())
    return found


def _matching_test_paths(repo: Path, stem: str) -> list[str]:
    tests_dir = repo / "tests"
    if not tests_dir.is_dir():
        return []
    found: set[str] = set()
    exact = tests_dir / f"test_{stem}.py"
    if exact.is_file():
        found.add(exact.relative_to(repo).as_posix())
    for path in sorted(tests_dir.glob(f"test_{stem}_*.py")):
        if path.is_file():
            found.add(path.relative_to(repo).as_posix())
    return sorted(found)


def select_tests(root: Path, changed: Iterable[str]) -> list[str]:
    """Pick existing test_*.py paths for changed files (no git calls)."""
    selected: set[str] = set()
    needs_conventions = False
    for raw in changed:
        posix = raw.replace("\\", "/")
        if posix.startswith("tests/"):
            needs_conventions = True
            path = PurePosixPath(posix)
            name = path.name
            if name.startswith("test_") and name.endswith(".py"):
                candidate = root / posix
                if candidate.is_file():
                    selected.add(posix)
            continue
        if posix.startswith("src/"):
            needs_conventions = True
            stem = _test_stem_from_src(posix)
            if stem is not None:
                selected.update(_matching_test_paths(root, stem))
    if needs_conventions:
        selected.update(_convention_tests(root))
    return sorted(selected)


def write_empty_junit(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_EMPTY_JUNIT, encoding="utf-8")


def _junit_path_from_argv(argv: list[str]) -> Path | None:
    for arg in argv:
        if arg.startswith("--junitxml="):
            return Path(arg.split("=", 1)[1])
    return None


def _pytest_launcher() -> Path:
    """The pytest console script next to the running interpreter (no resolve)."""
    name = "pytest.exe" if os.name == "nt" else "pytest"
    return Path(sys.executable).parent / name


def run_pytest(root: Path, args: list[str]) -> int:
    launcher = _pytest_launcher()
    if not launcher.is_file():
        print(
            f"affected tests: pytest console script not found next to {sys.executable}",
            file=sys.stderr,
        )
        return 2
    cmd = [str(launcher), *args]
    try:
        proc = subprocess.run(cmd, cwd=root, timeout=TIMEOUT_SEC)
        return proc.returncode
    except subprocess.TimeoutExpired:
        print("affected tests exceeded 300s", file=sys.stderr)
        return 124


def collect_all(root: Path, argv: list[str]) -> int:
    """Import every test file under testpaths; exit 5 (nothing collected) is ok."""
    code = run_pytest(root, [*argv, "--collect-only"])
    return 0 if code == 5 else code


def main(argv: list[str]) -> int:
    try:
        root = Path(_run_git(Path.cwd(), ["rev-parse", "--show-toplevel"]).strip())
        changed = changed_files(root)
    except (RuntimeError, subprocess.CalledProcessError):
        print(
            "affected tests: cannot resolve git root or merge-base with origin/main",
            file=sys.stderr,
        )
        return 2

    selected = select_tests(root, changed)

    collect_code = collect_all(root, argv)
    if collect_code != 0:
        print("affected tests: full collection failed", file=sys.stderr)
        return collect_code

    if not selected:
        junit = _junit_path_from_argv(argv)
        if junit is not None:
            write_empty_junit(junit)
        print("no affected tests", file=sys.stderr)
        return 0

    return run_pytest(root, [*argv, *selected])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
