"""Forbid print and logging setup in the library side of src/tasksmith.

Only the root cli.py may call print. No module may configure logging for the
application that imports the package; modules only create loggers.
"""

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

LOGGING_SETUP_CALLS = {"basicConfig", "setLevel", "addHandler"}
PRINT_ALLOWED_FILE = "cli.py"


def _forbidden_calls(source: str, rel: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name):
            if func.id == "print" and rel != PRINT_ALLOWED_FILE:
                found.add("print")
            elif func.id in LOGGING_SETUP_CALLS:
                found.add(func.id)
        elif isinstance(func, ast.Attribute) and func.attr in LOGGING_SETUP_CALLS:
            found.add(func.attr)
    return found


def _scan(root: Path) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        for label in _forbidden_calls(path.read_text(encoding="utf-8"), rel):
            result.add((rel, label))
    return result


def test_package_has_no_print_or_logging_setup():
    offenders = sorted(_scan(PACKAGE_DIR))
    assert not offenders, "print or logging setup found in the package: " + ", ".join(
        f"{path}: {label}" for path, label in offenders
    )


def test_scanner_reports_print_outside_cli(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "mod.py").write_text('print("x")\n', encoding="utf-8")
    (tmp_path / "cli.py").write_text('print("x")\n', encoding="utf-8")
    (tmp_path / "sub" / "cli.py").write_text('print("x")\n', encoding="utf-8")
    assert _scan(tmp_path) == {("mod.py", "print"), ("sub/cli.py", "print")}


def test_scanner_reports_logging_setup(tmp_path):
    (tmp_path / "mod.py").write_text(
        "import logging\n"
        "logging.basicConfig()\n"
        "logging.getLogger(__name__).setLevel(10)\n"
        "log.addHandler(h)\n",
        encoding="utf-8",
    )
    (tmp_path / "cli.py").write_text(
        "from logging import basicConfig\nbasicConfig()\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == {
        ("mod.py", "basicConfig"),
        ("mod.py", "setLevel"),
        ("mod.py", "addHandler"),
        ("cli.py", "basicConfig"),
    }


def test_scanner_ignores_print_in_strings_and_comments(tmp_path):
    (tmp_path / "mod.py").write_text(
        '"""Docstring with print("a") inside."""\n'
        "import logging\n"
        "s = 'print(\"b\")'\n"
        '# print("c")\n'
        "logger = logging.getLogger(__name__)\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == set()
