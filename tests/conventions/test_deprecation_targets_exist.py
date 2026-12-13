"""Convention: deprecation warnings must name resolvable alternatives."""

from __future__ import annotations

import pkgutil
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src" / "tasksmith"

_DEPRECATED_LINE = re.compile(r"DeprecationWarning|FutureWarning|deprecated", re.IGNORECASE)
_DOTTED_NAME = re.compile(r"tasksmith(?:\.[a-zA-Z_][a-zA-Z0-9_]*)+")
_PYTHON_M_CMD = re.compile(r"python3?\s+-m\s+tasksmith\s+([^\"'`\n]+)")
_QUOTED_CMD = re.compile(r"(['`])tasksmith\s+([^'`]+)\1")


def _command_path_from_fragment(fragment: str) -> tuple[str, ...] | None:
    tokens = fragment.split()
    path: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith("--"):
            i += 2
            continue
        if re.fullmatch(r"[a-z][a-z0-9-]*", tok):
            path.append(tok)
            i += 1
            continue
        break
    return tuple(path) if path else None


def _alternatives_in_text(text: str) -> list[str | tuple[str, ...]]:
    """Return dotted names (str) and command paths (tuple) found in text."""
    alts: list[str | tuple[str, ...]] = []
    for match in _DOTTED_NAME.finditer(text):
        alts.append(match.group())
    for match in _PYTHON_M_CMD.finditer(text):
        path = _command_path_from_fragment(match.group(1).strip())
        if path:
            alts.append(path)
    for match in _QUOTED_CMD.finditer(text):
        path = _command_path_from_fragment(match.group(2).strip())
        if path:
            alts.append(path)
    return alts


def deprecation_alternatives(source: str) -> list[tuple[int, list[str | tuple[str, ...]]]]:
    """Return (line_no, alternatives) for each deprecation line in source."""
    lines = source.splitlines()
    results: list[tuple[int, list[str | tuple[str, ...]]]] = []
    for i, line in enumerate(lines):
        if not _DEPRECATED_LINE.search(line):
            continue
        window = "\n".join(lines[i : i + 4])
        alts = _alternatives_in_text(window)
        results.append((i + 1, alts))
    return results


def _dotted_resolves(name: str) -> bool:
    try:
        pkgutil.resolve_name(name)
        return True
    except (ImportError, AttributeError, ValueError, ModuleNotFoundError):
        return False


def _command_resolves(path: tuple[str, ...]) -> bool:
    from tasksmith.cli import main

    try:
        return main([*path, "--help"]) == 0
    except SystemExit as exc:
        code = exc.code
        return code == 0 or code is None


def unresolved_deprecation_violations(
    entries: list[tuple[int, list[str | tuple[str, ...]]]],
) -> list[str]:
    violations: list[str] = []
    for line_no, alts in entries:
        if not alts:
            violations.append(f"line {line_no}: no alternative named")
            continue
        for alt in alts:
            if isinstance(alt, str):
                if not _dotted_resolves(alt):
                    violations.append(f"line {line_no}: cannot resolve {alt!r}")
            elif not _command_resolves(alt):
                violations.append(f"line {line_no}: unknown command {' '.join(alt)}")
    return violations


def test_deprecation_replacements_exist() -> None:
    for path in sorted(_SRC.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        entries = deprecation_alternatives(source)
        if not entries:
            continue
        viols = unresolved_deprecation_violations(entries)
        assert viols == [], f"{path.relative_to(_SRC)}: {viols}"


def test_missing_replacements_are_reported() -> None:
    """Refs #9831 AC7 — missing, bogus name, and bogus command each yield one violation."""
    missing = 'warnings.warn("x is deprecated", DeprecationWarning)\n'
    assert unresolved_deprecation_violations(deprecation_alternatives(missing)) == [
        "line 1: no alternative named",
    ]

    bogus_name = (
        'warnings.warn("x is deprecated; use tasksmith.no_such_mod.Thing", DeprecationWarning)\n'
    )
    assert len(unresolved_deprecation_violations(deprecation_alternatives(bogus_name))) == 1

    valid_name = (
        'warnings.warn("x is deprecated; use tasksmith.body.parse_sections", DeprecationWarning)\n'
    )
    assert unresolved_deprecation_violations(deprecation_alternatives(valid_name)) == []

    bogus_cmd = (
        "warnings.warn(\"use 'tasksmith external frobnicate'\", DeprecationWarning)\n"
    )
    assert len(unresolved_deprecation_violations(deprecation_alternatives(bogus_cmd))) == 1

    valid_cmd = (
        "warnings.warn(\"use 'tasksmith external add'\", DeprecationWarning)\n"
    )
    assert unresolved_deprecation_violations(deprecation_alternatives(valid_cmd)) == []
