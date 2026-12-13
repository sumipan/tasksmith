"""Convention: documented CLI invocations must be registered (``main --help`` exits 0)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC = _REPO_ROOT / "src" / "tasksmith"

_PYTHON_M_RE = re.compile(r"python3?\s+-m\s+tasksmith\s+")
_QUOTED_TASKSMITH_RE = re.compile(r"(['`])tasksmith\s+")
_WORD_RE = re.compile(r"^[a-z][a-z0-9-]*$")
_STOP_RE = re.compile(r"^<|^[{]|^[A-Z][A-Z0-9_]*$|^\d")
_QUOTE_CHARS = "'`\""
_SLASH_ALT_RE = re.compile(r"\s*/\s*`([^`]*)`")


def _parse_command_tokens(fragment: str) -> tuple[str, ...]:
    tokens = fragment.split()
    path: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok.startswith(("--", "[--")):
            i += 2
            continue
        if _STOP_RE.match(tok):
            break
        if _WORD_RE.match(tok):
            path.append(tok)
            i += 1
            continue
        break
    return tuple(path)


def _fragments_from_line(line: str) -> list[str]:
    fragments: list[str] = []
    for match in _PYTHON_M_RE.finditer(line):
        tail = line[match.end() :]
        end = next((i for i, ch in enumerate(tail) if ch in _QUOTE_CHARS), len(tail))
        for part in tail[:end].split(" / "):
            part = part.strip()
            if part:
                fragments.append(part)
        rest = tail[end + 1 :]
        while alt := _SLASH_ALT_RE.match(rest):
            fragments.append(alt.group(1).strip())
            rest = rest[alt.end() :]
    for match in _QUOTED_TASKSMITH_RE.finditer(line):
        quote = match.group(1)
        rest = line[match.end() :]
        end = rest.find(quote)
        if end == -1:
            continue
        fragments.append(rest[:end].strip())
    return fragments


def mentioned_command_paths(lines: Iterable[str]) -> set[tuple[str, ...]]:
    """Extract command path tuples from CLI documentation lines."""
    paths: set[tuple[str, ...]] = set()
    for line in lines:
        for fragment in _fragments_from_line(line):
            path = _parse_command_tokens(fragment)
            if path:
                paths.add(path)
    return paths


def command_help_exits_zero(path: tuple[str, ...]) -> bool:
    from tasksmith.cli import main

    try:
        return main([*path, "--help"]) == 0
    except SystemExit as exc:
        code = exc.code
        return code == 0 or code is None


def unregistered_paths(paths: Iterable[tuple[str, ...]]) -> list[str]:
    """Return ``'cmd sub'`` strings whose ``main([...], '--help')`` does not exit 0."""
    violations: list[str] = []
    for path in sorted(paths):
        if not command_help_exits_zero(path):
            violations.append(" ".join(path))
    return violations


def unregistered_in_lines(lines: list[str]) -> list[str]:
    return unregistered_paths(mentioned_command_paths(lines))


def unregistered_by_file(paths: list[Path]) -> dict[str, list[str]]:
    """Map repo-relative file path to unregistered command strings."""
    out: dict[str, list[str]] = {}
    for path in paths:
        rel = path.relative_to(_REPO_ROOT).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        bad = unregistered_in_lines(lines)
        if bad:
            out[rel] = bad
    return out


def _documentation_paths() -> list[Path]:
    files: list[Path] = []
    readme = _REPO_ROOT / "README.md"
    llms = _REPO_ROOT / "llms.txt"
    if readme.is_file():
        files.append(readme)
    if llms.is_file():
        files.append(llms)
    for pyfile in sorted(_SRC.rglob("*.py")):
        files.append(pyfile)
    return files


def test_unregistered_mentions_are_reported() -> None:
    """Refs #9831 AC1 — extraction skips prose and flags only missing commands."""
    lines = [
        (
            "See tasksmith convention docs for the workflow."
        ),
        (
            "- `python -m tasksmith --root DIR external add` — create external task."
        ),
        (
            "- `python -m tasksmith done <task_gid> / cancel <task_gid> / frobnicate <task_gid>`."
        ),
        (
            "- `python -m tasksmith done <task_gid>` / `cancel <task_gid>` / `frobnicate <task_gid>`"
            " — Lifecycle transitions (`--note` on done/cancel)."
        ),
        (
            "  hint: run 'tasksmith external frobnicate' to try."
        ),
    ]
    assert unregistered_in_lines(lines) == ["external frobnicate", "frobnicate"]


def test_mentioned_commands_are_registered() -> None:
    """Refs #9831 AC6 — llms.txt, README.md, and src only document registered commands."""
    by_file = unregistered_by_file(_documentation_paths())
    assert by_file == {}, f"unregistered CLI mentions: {by_file}"
