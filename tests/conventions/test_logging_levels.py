"""LG7: library code must not configure logging handlers or levels (nexus OSS_QUALITY §2.6)."""

from __future__ import annotations

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_TASKSMITH = REPO_ROOT / "src" / "tasksmith"

ALLOWED_CONFIG_MODULES: frozenset[str] = frozenset()

_FORBIDDEN_CONFIG_ATTRS = frozenset({"basicConfig", "addHandler", "setLevel"})


def _module_name_from_path(path: str) -> str:
    parts = list(Path(path).parts)
    if parts and parts[0] == "src":
        parts = parts[1:]
    if parts and parts[-1].endswith(".py"):
        stem = parts[-1][:-3]
        parts[-1] = stem
        if stem == "__init__":
            parts = parts[:-1]
    return ".".join(parts)


def _get_logger_arg_ok(args: list[ast.expr]) -> bool:
    return len(args) == 1 and isinstance(args[0], ast.Name) and args[0].id == "__name__"


def find_logging_violations(source: str, path: str) -> list[str]:
    """Return ``path:line: LG7 …`` for disallowed logging configuration in library code."""
    try:
        tree = ast.parse(source, filename=path)
    except SyntaxError as exc:
        return [f"{path}:{exc.lineno or 1}: LG7 syntax error: {exc.msg}"]

    module_name = _module_name_from_path(path)
    allow_config = module_name in ALLOWED_CONFIG_MODULES
    violations: list[str] = []

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            if func.attr in _FORBIDDEN_CONFIG_ATTRS and not allow_config:
                violations.append(
                    f"{path}:{node.lineno}: LG7 must not call logging.{func.attr} in library modules"
                )
            if func.attr == "getLogger" and not _get_logger_arg_ok(list(node.args)):
                violations.append(
                    f"{path}:{node.lineno}: LG7 getLogger must be called with __name__ only"
                )
        elif isinstance(func, ast.Name) and func.id == "getLogger":
            if not _get_logger_arg_ok(list(node.args)):
                violations.append(
                    f"{path}:{node.lineno}: LG7 getLogger must be called with __name__ only"
                )

    return violations


def test_src_follows_lg7() -> None:
    """Every module under src/tasksmith must satisfy LG7 logging configuration rules."""
    violations: list[str] = []
    for py_path in sorted(SRC_TASKSMITH.rglob("*.py")):
        rel = py_path.relative_to(REPO_ROOT).as_posix()
        violations.extend(find_logging_violations(py_path.read_text(encoding="utf-8"), rel))
    assert not violations, "\n".join(violations)


def test_basic_config_in_library_module_is_reported() -> None:
    """basicConfig in a tasksmith module path is an LG7 violation."""
    source = "import logging\nlogging.basicConfig()\n"
    path = "src/tasksmith/foo.py"
    hits = find_logging_violations(source, path)
    assert len(hits) == 1
    assert "LG7" in hits[0]
