import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

KNOWN_EXCEPTIONS: set[tuple[str, str, str]] = set()


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_DIR.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def _is_package_module(dotted: str) -> bool:
    parts = dotted.split(".")
    if parts[0] != "tasksmith":
        return False
    base = PACKAGE_DIR.joinpath(*parts[1:])
    return base.with_suffix(".py").is_file() or (base / "__init__.py").is_file()


def _absolute(importer: str, node: ast.ImportFrom) -> str:
    module = node.module or ""
    if not node.level:
        return module
    # The importer's package: drop the last part unless the importer is a package.
    importer_parts = importer.split(".")
    is_package = (PACKAGE_DIR.parent.joinpath(*importer_parts) / "__init__.py").is_file()
    package = importer_parts if is_package else importer_parts[:-1]
    base = package[: len(package) - (node.level - 1)]
    return ".".join([*base, *([module] if module else [])])


def _dotted(node: ast.expr) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def _private_uses(source: str, importer: str) -> list[str]:
    tree = ast.parse(source)
    offenders = []
    bindings: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if not alias.name.startswith("tasksmith"):
                    continue
                if alias.asname:
                    bindings[alias.asname] = alias.name
                else:
                    bindings["tasksmith"] = "tasksmith"
        elif isinstance(node, ast.ImportFrom):
            owner = _absolute(importer, node)
            if not (node.level or owner == "tasksmith" or owner.startswith("tasksmith.")):
                continue
            shown = "." * node.level + (node.module or "")
            for alias in node.names:
                if _is_private(alias.name) and (importer, owner, alias.name) not in KNOWN_EXCEPTIONS:
                    offenders.append(f"{importer}:{node.lineno} {shown}.{alias.name}")
                if _is_package_module(f"{owner}.{alias.name}"):
                    bindings[alias.asname or alias.name] = f"{owner}.{alias.name}"
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute) or not _is_private(node.attr):
            continue
        chain = _dotted(node.value)
        if chain is None:
            continue
        head, _, rest = chain.partition(".")
        if head not in bindings:
            continue
        owner = bindings[head] + ("." + rest if rest else "")
        if not _is_package_module(owner) or owner == importer:
            continue
        if (importer, owner, node.attr) in KNOWN_EXCEPTIONS:
            continue
        offenders.append(f"{importer}:{node.lineno} {owner}.{node.attr}")
    return offenders


def test_modules_do_not_import_private_names_from_other_modules():
    offenders = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        offenders += _private_uses(path.read_text(encoding="utf-8"), _module_name(path))
    assert not offenders, "private names used across modules:\n" + "\n".join(offenders)


def test_reports_private_attribute_of_imported_module():
    source = (
        "from tasksmith import body as bf\n"
        "import tasksmith.store as st\n"
        "import tasksmith.language\n"
        "bf._fence_for('x')\n"
        "st._x\n"
        "tasksmith.language._y\n"
        "bf.__name__\n"
        "result._duplicate_gids\n"
    )
    found = _private_uses(source, "tasksmith.sample")
    assert len(found) == 3
    assert any(f.endswith("tasksmith.body._fence_for") for f in found)
    assert any(f.endswith("tasksmith.store._x") for f in found)
    assert any(f.endswith("tasksmith.language._y") for f in found)
