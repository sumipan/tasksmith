"""Every ghdag name referenced from ``src/tasksmith`` must exist in the installed ghdag.

See nexus issue #9146.
"""
from __future__ import annotations

import ast
import importlib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "tasksmith"


def _is_ghdag(module: str | None) -> bool:
    return module is not None and (module == "ghdag" or module.startswith("ghdag."))


def _resolve_from(module: str, name: str) -> object:
    mod = importlib.import_module(module)
    if hasattr(mod, name):
        return getattr(mod, name)
    return importlib.import_module(f"{module}.{name}")


def _resolve_origin(origin: tuple[str, str | None]) -> object:
    module, name = origin
    return importlib.import_module(module) if name is None else _resolve_from(module, name)


def find_missing_upstream_names(src_root: Path) -> list[str]:
    """Return ``"<rel>:<line>: <reference>"`` for ghdag references that do not resolve."""
    violations: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        rel = path.relative_to(src_root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))

        origins: dict[str, tuple[str, str | None]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and _is_ghdag(node.module):
                assert node.module is not None
                for alias in node.names:
                    try:
                        _resolve_from(node.module, alias.name)
                    except (ImportError, AttributeError):
                        violations.append(f"{rel}:{node.lineno}: from {node.module} import {alias.name}")
                        continue
                    origins[alias.asname or alias.name] = (node.module, alias.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if not _is_ghdag(alias.name):
                        continue
                    try:
                        importlib.import_module(alias.name)
                    except ImportError:
                        violations.append(f"{rel}:{node.lineno}: import {alias.name}")
                        continue
                    if alias.asname:
                        origins[alias.asname] = (alias.name, None)
                    else:
                        origins[alias.name.split(".")[0]] = ("ghdag", None)

        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in origins
                and isinstance(node.ctx, ast.Load)
            ):
                obj = _resolve_origin(origins[node.value.id])
                if not hasattr(obj, node.attr):
                    violations.append(f"{rel}:{node.lineno}: {node.value.id}.{node.attr}")
    return violations


def test_src_references_existing_upstream_names() -> None:
    """AC-6: ``src/tasksmith`` only references ghdag names that resolve."""
    assert find_missing_upstream_names(SRC_ROOT) == []


def test_missing_import_is_reported(tmp_path: Path) -> None:
    """AC-7: a bad ``from ghdag... import`` inside a function is reported."""
    (tmp_path / "bad.py").write_text(
        "def f():\n    from ghdag.pipeline import NoSuchName\n",
        encoding="utf-8",
    )
    assert find_missing_upstream_names(tmp_path) == ["bad.py:2: from ghdag.pipeline import NoSuchName"]


def test_missing_attribute_is_reported(tmp_path: Path) -> None:
    """AC-8: attribute access on a ghdag-imported name must resolve."""
    (tmp_path / "attr.py").write_text(
        "from ghdag.quota import QuotaGate\n"
        "\n"
        "X = QuotaGate.snapshot\n"
        "Y = QuotaGate.no_such_attr\n",
        encoding="utf-8",
    )
    assert find_missing_upstream_names(tmp_path) == ["attr.py:4: QuotaGate.no_such_attr"]
