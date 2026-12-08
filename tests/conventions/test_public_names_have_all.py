"""``__all__`` must be importable and public; private names must not cross packages.

See nexus issue #9146.
"""
from __future__ import annotations

import ast
import importlib
import pkgutil
from pathlib import Path

import pytest

import tasksmith

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "tasksmith"


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _all_names(module_name: str) -> list[str]:
    module = importlib.import_module(module_name)
    return list(getattr(module, "__all__", []))


def tasksmith_modules() -> list[str]:
    """All ``tasksmith`` modules except ``tasksmith.__main__``."""
    names: list[str] = []
    for info in pkgutil.walk_packages(tasksmith.__path__, prefix="tasksmith."):
        if info.name == "tasksmith.__main__":
            continue
        names.append(info.name)
    return sorted(names)


def find_unimportable_all(module_names: list[str]) -> list[str]:
    """Return ``"<module>: <name>"`` for ``__all__`` entries that ``getattr`` cannot resolve."""
    violations: list[str] = []
    for module_name in module_names:
        module = importlib.import_module(module_name)
        for name in _all_names(module_name):
            if not hasattr(module, name):
                violations.append(f"{module_name}: {name}")
    return violations


def find_private_in_all(module_names: list[str]) -> list[str]:
    """Return ``"<module>: <name>"`` for ``_``-prefixed (non-dunder) names in ``__all__``."""
    return [
        f"{module_name}: {name}"
        for module_name in module_names
        for name in _all_names(module_name)
        if _is_private(name)
    ]


def _own_top(rel_parts: tuple[str, ...]) -> str:
    return rel_parts[0] if len(rel_parts) > 1 else ""


def _module_top_package(mod_parts: list[str], root_name: str, src_root: Path) -> str:
    if len(mod_parts) < 2 or mod_parts[0] != root_name:
        return ""
    name = mod_parts[1]
    if len(mod_parts) > 2:
        return name
    return name if (src_root / name).is_dir() else ""


def _absolute_module(node: ast.ImportFrom, rel_parts: tuple[str, ...], root_name: str) -> str:
    if node.level == 0:
        return node.module or ""
    package = [root_name, *rel_parts[:-1]]
    if node.level > 1:
        package = package[: len(package) - (node.level - 1)]
    return ".".join([*package, node.module] if node.module else package)


def find_cross_package_private_imports(src_root: Path) -> list[str]:
    """Return imports of ``_``-prefixed names across top-level packages under ``src_root``."""
    root_name = src_root.name
    violations: list[str] = []
    for path in sorted(src_root.rglob("*.py")):
        rel_parts = path.relative_to(src_root).parts
        own_top = _own_top(rel_parts)
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = _absolute_module(node, rel_parts, root_name)
            mod_parts = module.split(".")
            if mod_parts[0] != root_name:
                continue
            target_top = _module_top_package(mod_parts, root_name, src_root)
            if target_top == own_top:
                continue
            for alias in node.names:
                if _is_private(alias.name):
                    rel = path.relative_to(src_root).as_posix()
                    violations.append(f"{rel}:{node.lineno}: from {module} import {alias.name}")
    return violations


def test_all_names_are_importable() -> None:
    """AC-1: every ``__all__`` name on tasksmith modules resolves."""
    assert find_unimportable_all(tasksmith_modules()) == []


def test_unimportable_name_in_all_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-2: a missing ``__all__`` entry is reported."""
    pkg = tmp_path / "conv_fixture_unimportable"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("__all__ = ['missing']\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert find_unimportable_all(["conv_fixture_unimportable"]) == ["conv_fixture_unimportable: missing"]


def test_private_name_in_all_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AC-3: a private name listed in ``__all__`` is reported; tasksmith has none."""
    pkg = tmp_path / "conv_fixture_private"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("_x = 1\n__all__ = ['_x']\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    assert find_private_in_all(["conv_fixture_private"]) == ["conv_fixture_private: _x"]
    assert find_private_in_all(tasksmith_modules()) == []


def test_no_cross_package_private_imports() -> None:
    """AC-4: no cross-package private imports under ``src/tasksmith``."""
    assert find_cross_package_private_imports(SRC_ROOT) == []


def test_cross_package_private_import_is_reported(tmp_path: Path) -> None:
    """AC-5: only cross-package private imports are reported, not within the flat root."""
    root = tmp_path / "tasksmith"
    root.mkdir()
    (root / "reconcile.py").write_text("_hidden = 1\n", encoding="utf-8")
    (root / "tick.py").write_text("from tasksmith.reconcile import _hidden\n", encoding="utf-8")
    (root / "asana").mkdir()
    (root / "asana" / "x.py").write_text("from tasksmith.reconcile import _hidden\n", encoding="utf-8")
    assert find_cross_package_private_imports(root) == [
        "asana/x.py:1: from tasksmith.reconcile import _hidden",
    ]
