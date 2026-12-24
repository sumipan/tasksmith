import ast
import importlib
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

KNOWN_EXCEPTIONS: set = set()


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_DIR.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _failing_in_source(importer: str, source: str) -> tuple[set, set]:
    seen, failing = set(), set()
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ImportFrom) or node.level != 0:
            continue
        mod = node.module or ""
        if mod != "ghdag" and not mod.startswith("ghdag."):
            continue
        deep = len(mod.split(".")) > 2
        exported = () if deep else getattr(importlib.import_module(mod), "__all__", ())
        for alias in node.names:
            key = (importer, mod, alias.name)
            seen.add(key)
            if deep or alias.name not in exported:
                failing.add(key)
    return seen, failing


def _failing_imports() -> tuple[set, set]:
    seen, failing = set(), set()
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        s, f = _failing_in_source(_module_name(path), path.read_text(encoding="utf-8"))
        seen |= s
        failing |= f
    return seen, failing


def test_ghdag_imports_come_from_public_all():
    _, failing = _failing_imports()
    assert sorted(failing - KNOWN_EXCEPTIONS) == []


def test_known_exceptions_are_not_stale():
    seen, failing = _failing_imports()
    stale = KNOWN_EXCEPTIONS - (seen & failing)
    assert sorted(stale) == [], "remove stale entries from KNOWN_EXCEPTIONS"


def test_deep_ghdag_path_is_reported():
    source = "from ghdag.io." + "exec_jsonl import extract_uuid"
    _, failing = _failing_in_source("sample", source)
    assert failing == {("sample", "ghdag.io.exec_jsonl", "extract_uuid")}
