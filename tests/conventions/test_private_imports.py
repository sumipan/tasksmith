import ast
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "src" / "tasksmith"

# Only until the follow-up change removes these mcp -> cli imports.
KNOWN_EXCEPTIONS = {
    ("tasksmith.mcp", "tasksmith.cli", "_CliError"),
    ("tasksmith.mcp", "tasksmith.cli", "_error_from_exception"),
    ("tasksmith.mcp", "tasksmith.cli", "_field_rows"),
    ("tasksmith.mcp", "tasksmith.cli", "_filter_tag_groups"),
    ("tasksmith.mcp", "tasksmith.cli", "_validate_update_field_keys"),
}


def _module_name(path: Path) -> str:
    parts = path.relative_to(PACKAGE_DIR.parent).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _is_private(name: str) -> bool:
    return name.startswith("_") and not (name.startswith("__") and name.endswith("__"))


def test_modules_do_not_import_private_names_from_other_modules():
    offenders = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        importer = _module_name(path)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom):
                continue
            module = node.module or ""
            if not (node.level or module == "tasksmith" or module.startswith("tasksmith.")):
                continue
            owner = "." * node.level + module
            for alias in node.names:
                if _is_private(alias.name) and (importer, owner, alias.name) not in KNOWN_EXCEPTIONS:
                    offenders.append(f"{importer}:{node.lineno} {owner}.{alias.name}")
    assert not offenders, "private names imported across modules:\n" + "\n".join(offenders)
