import ast
import importlib
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

# No public ghdag package exports QUEUE_FILE_RE yet. Remove this entry once one does.
KNOWN_EXCEPTIONS = {
    ("tasksmith.tick", "ghdag.core.vocabulary", "QUEUE_FILE_RE"),
}


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_DIR.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _failing_imports() -> tuple[set, set]:
    seen, failing = set(), set()
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        importer = _module_name(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom) or node.level != 0:
                continue
            mod = node.module or ""
            if mod != "ghdag" and not mod.startswith("ghdag."):
                continue
            exported = getattr(importlib.import_module(mod), "__all__", ())
            for alias in node.names:
                key = (importer, mod, alias.name)
                seen.add(key)
                if alias.name not in exported:
                    failing.add(key)
    return seen, failing


def test_ghdag_imports_come_from_public_all():
    _, failing = _failing_imports()
    assert sorted(failing - KNOWN_EXCEPTIONS) == []


def test_known_exceptions_are_not_stale():
    seen, failing = _failing_imports()
    stale = KNOWN_EXCEPTIONS - (seen & failing)
    assert sorted(stale) == [], "remove stale entries from KNOWN_EXCEPTIONS"
