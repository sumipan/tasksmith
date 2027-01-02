"""Forbid raw time formatting and parsing outside ``tasksmith._dates``."""

import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"
RAW_ATTRS = {"strftime", "strptime", "isoformat", "fromisoformat"}


def _scan(root: Path) -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel == "_dates.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in RAW_ATTRS:
                found.add((rel, node.attr))
    return found


def test_package_formats_time_only_in_dates() -> None:
    assert _scan(PACKAGE_DIR) == set(), "use the owner functions in tasksmith._dates instead of raw time formatting"


def test_scan_reports_raw_time_calls(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text(
        "from datetime import date, datetime\n"
        "d.isoformat()\n"
        "datetime.fromisoformat(s)\n"
        'x.strftime("%Y")\n'
        "datetime.strptime(s, f)\n"
        "sorted(xs, key=date.fromisoformat)\n",
        encoding="utf-8",
    )
    (tmp_path / "ok.py").write_text(
        '"isoformat strftime strptime fromisoformat"\n# isoformat strftime\n',
        encoding="utf-8",
    )
    (tmp_path / "_dates.py").write_text("d.isoformat()\nx.strftime('%Y')\n", encoding="utf-8")
    assert _scan(tmp_path) == {
        ("bad.py", "isoformat"),
        ("bad.py", "fromisoformat"),
        ("bad.py", "strftime"),
        ("bad.py", "strptime"),
    }
