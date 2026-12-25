"""Forbid clock reads without a time zone in src/tasksmith.

Every date in tasksmith is judged in ``Settings.timezone``; use
``tasksmith.settings.local_today()`` / ``local_tz()`` instead of the machine zone.
"""

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"


def _receiver_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _has_tz_keyword(call: ast.Call) -> bool:
    return any(kw.arg == "tz" for kw in call.keywords)


def _forbidden_uses(source: str) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        attr = node.func.attr
        receiver = _receiver_name(node.func.value)
        if attr == "today" and receiver == "date":
            found.add("date.today")
        elif attr == "now" and receiver == "datetime":
            if not node.args and not _has_tz_keyword(node):
                found.add("datetime.now")
        elif attr == "utcnow" and receiver == "datetime":
            found.add("datetime.utcnow")
        elif attr == "fromtimestamp":
            if len(node.args) < 2 and not _has_tz_keyword(node):
                found.add("fromtimestamp")
    return found


def _scan(root: Path) -> set[tuple[str, str]]:
    result: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        for label in _forbidden_uses(path.read_text(encoding="utf-8")):
            result.add((rel, label))
    return result


def test_package_reads_clock_only_with_timezone():
    offenders = sorted(_scan(PACKAGE_DIR))
    assert not offenders, "clock read without a time zone (use tasksmith.settings.local_today): " + ", ".join(
        f"{path}: {label}" for path, label in offenders
    )


def test_scan_reports_naive_clock_reads(tmp_path):
    (tmp_path / "bad.py").write_text(
        "import datetime\n"
        "from datetime import date\n"
        "date.today()\n"
        "datetime.datetime.now()\n"
        "datetime.datetime.utcnow()\n"
        "datetime.datetime.fromtimestamp(ts)\n",
        encoding="utf-8",
    )
    (tmp_path / "ok.py").write_text(
        "from datetime import datetime\n"
        "datetime.now(tz)\n"
        "datetime.now(tz=tz)\n"
        "datetime.fromtimestamp(ts, tz)\n"
        "datetime.fromtimestamp(ts, tz=tz)\n",
        encoding="utf-8",
    )
    assert _scan(tmp_path) == {
        ("bad.py", "date.today"),
        ("bad.py", "datetime.now"),
        ("bad.py", "datetime.utcnow"),
        ("bad.py", "fromtimestamp"),
    }
