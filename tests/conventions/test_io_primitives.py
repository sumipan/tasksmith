"""Forbid raw file-write, replace and lock primitives in src/tasksmith.

File writes, locks and JSONL appends go through the public ghdag.io helpers.
"""

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

KNOWN_EXCEPTIONS = {
    ("_filelock.py", "fcntl"): (
        "stdlib advisory lock used by store and channel; migration to ghdag.io.file_lock is out of scope"
    ),
    ("file_channel.py", "write_text"): (
        "human-channel request and announcement files; migration to ghdag.io.atomic_write_text is out of scope"
    ),
}


def _mode_has_w(call: ast.Call, positional_index: int) -> bool:
    mode = None
    if len(call.args) > positional_index:
        mode = call.args[positional_index]
    for kw in call.keywords:
        if kw.arg == "mode":
            mode = kw.value
    return isinstance(mode, ast.Constant) and isinstance(mode.value, str) and "w" in mode.value


def _forbidden_uses(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "open" and _mode_has_w(node, 1):
                found.add("open-write")
            elif isinstance(func, ast.Attribute):
                if func.attr == "write_text":
                    found.add("write_text")
                elif (
                    func.attr == "open"
                    and not (isinstance(func.value, ast.Name) and func.value.id == "os")
                    and _mode_has_w(node, 0)
                ):
                    found.add("open-write")
        elif isinstance(node, ast.Attribute):
            if node.attr == "replace" and isinstance(node.value, ast.Name) and node.value.id == "os":
                found.add("os.replace")
        elif isinstance(node, ast.Import):
            if any(a.name == "fcntl" for a in node.names):
                found.add("fcntl")
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            if node.module == "fcntl":
                found.add("fcntl")
            elif node.module == "os" and any(a.name == "replace" for a in node.names):
                found.add("os.replace")
    return found


def _scan(root: Path) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        for label in _forbidden_uses(path.read_text(encoding="utf-8")):
            result.add((rel, label))
    return result


def test_package_uses_no_raw_io_primitives_outside_exceptions():
    offenders = sorted(_scan(PACKAGE_DIR) - KNOWN_EXCEPTIONS.keys())
    assert not offenders, "raw I/O primitives found (use ghdag.io helpers): " + ", ".join(
        f"{path}: {label}" for path, label in offenders
    )


def test_known_exceptions_are_not_stale():
    stale = sorted(KNOWN_EXCEPTIONS.keys() - _scan(PACKAGE_DIR))
    assert not stale, f"stale KNOWN_EXCEPTIONS entries: {stale}"


def test_scanner_reports_each_forbidden_primitive(tmp_path):
    (tmp_path / "sample.py").write_text(
        "import os\n"
        "import fcntl\n"
        "open(p, 'w')\n"
        "p.open('w')\n"
        "p.write_text('x')\n"
        "os.replace(a, b)\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == {
        ("sample.py", "open-write"),
        ("sample.py", "write_text"),
        ("sample.py", "os.replace"),
        ("sample.py", "fcntl"),
    }


def test_scanner_ignores_lookalikes(tmp_path):
    (tmp_path / "ok.py").write_text(
        "import os\n"
        "atomic_write_text(p, 'x')\n"
        "self._write_text_atomic(p, 'x')\n"
        "'a'.replace('a', 'b')\n"
        "p.open('a')\n"
        "open(p)\n"
        "os.open(str(p), 0)\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == set()
