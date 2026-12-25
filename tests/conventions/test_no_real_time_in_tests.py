"""Forbid real-time waits and process-wide time patching in tests.

Tests must inject a clock or sleep function, or patch the name in the module
under test only. See the "Time and concurrency" section of TESTING.md.
"""

import ast
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[1]

TIME_NAMES = {"sleep", "time", "monotonic"}
DOTTED_TARGETS = {f"time.{name}" for name in TIME_NAMES}


def _str_const(node: ast.expr) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _func_name(func: ast.expr) -> str | None:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _is_patch_object(func: ast.expr) -> bool:
    return (
        isinstance(func, ast.Attribute)
        and func.attr == "object"
        and _func_name(func.value) == "patch"
    )


def _labels(call: ast.Call) -> list[str]:
    func = call.func
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "sleep"
        and isinstance(func.value, ast.Name)
        and func.value.id == "time"
    ):
        return ["time.sleep call"]
    args = call.args
    if not args:
        return []
    name = _func_name(func)
    first = args[0]
    if name == "setattr" or _is_patch_object(func):
        if (
            len(args) >= 2
            and isinstance(first, ast.Name)
            and first.id == "time"
            and _str_const(args[1]) in TIME_NAMES
        ):
            return ["process-wide patch"]
    if name in {"setattr", "patch"} and _str_const(first) in DOTTED_TARGETS:
        return ["process-wide patch"]
    return []


def _scan(root: Path) -> set[tuple[str, int, str]]:
    result: set[tuple[str, int, str]] = set()
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                for label in _labels(node):
                    result.add((rel, node.lineno, label))
    return result


def test_tests_do_not_use_real_time():
    offenders = sorted(_scan(TESTS_DIR))
    assert not offenders, "real time used in tests:\n" + "\n".join(
        f"{path}:{line}: {label}" for path, line, label in offenders
    )


def test_scanner_reports_time_sleep_call(tmp_path):
    (tmp_path / "test_a.py").write_text(
        "import time\n\n\ndef test_x():\n    time.sleep(0.1)\n", encoding="utf-8"
    )
    assert _scan(tmp_path) == {("test_a.py", 5, "time.sleep call")}


def test_scanner_reports_process_wide_patches(tmp_path):
    (tmp_path / "test_b.py").write_text(
        "def test_x(monkeypatch, mock):\n"
        '    monkeypatch.setattr("time.sleep", None)\n'
        '    monkeypatch.setattr(time, "monotonic", None)\n'
        '    mock.patch("time.time")\n',
        encoding="utf-8",
    )
    assert _scan(tmp_path) == {
        ("test_b.py", 2, "process-wide patch"),
        ("test_b.py", 3, "process-wide patch"),
        ("test_b.py", 4, "process-wide patch"),
    }


def test_scanner_ignores_module_local_patches_and_references(tmp_path):
    (tmp_path / "test_c.py").write_text(
        "import time\n\n\n"
        "def test_x(monkeypatch, some_module, x):\n"
        '    monkeypatch.setattr("tasksmith.some_module.time.sleep", None)\n'
        '    monkeypatch.setattr(some_module, "sleep", None)\n'
        "    assert x is time.sleep\n"
        '    s = "time.sleep(1)"\n'
        "    # time.sleep(1)\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == set()
