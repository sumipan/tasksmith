"""Commands named in README.md, llms.txt and hint strings must exist in the CLI."""

import argparse
import ast
import re
from pathlib import Path
from typing import NamedTuple

import pytest

from tasksmith import cli

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = ROOT / "src" / "tasksmith"

_PROGRAM = r"(?:python3? -m )?tasksmith(?=\s|$|['\"`])"
_SEARCH = re.compile(r"(?<![A-Za-z0-9_./-])" + _PROGRAM)
_COMMAND_POSITION = re.compile(r"(?:\$ )?" + _PROGRAM)
_COMMAND_WORD = re.compile(r"[a-z][a-z0-9-]*")
_INLINE_CODE = re.compile(r"`([^`\n]+)`")


class Occurrence(NamedTuple):
    source: str
    line: int
    words: tuple[str, ...]


def _global_options(parser: argparse.ArgumentParser) -> dict[str, bool]:
    """Map each option string to whether it takes a value."""
    return {opt: action.nargs != 0 for action in parser._actions for opt in action.option_strings}


def _command_words(after: str, options: dict[str, bool]) -> tuple[str, ...]:
    text = re.split(r"['\"`;\n]", after, maxsplit=1)[0]
    tokens = text.split()
    index = 0
    while index < len(tokens) and tokens[index].startswith("-"):
        token = tokens[index]
        if token.startswith("--") and "=" in token:
            index += 1
        elif token in options:
            index += 2 if options[token] else 1
        else:
            return ()
    words: list[str] = []
    for token in tokens[index:]:
        if not _COMMAND_WORD.fullmatch(token):
            break
        words.append(token)
    return tuple(words)


def collect_from_text(name: str, text: str, options: dict[str, bool]) -> list[Occurrence]:
    found: list[Occurrence] = []
    in_fence = False
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        segments = [line.strip()] if in_fence else _INLINE_CODE.findall(line)
        for segment in segments:
            match = _COMMAND_POSITION.match(segment)
            if match:
                words = _command_words(segment[match.end() :], options)
                found.append(Occurrence(name, number, words))
    return found


def _strings(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant):
        return [node.value] if isinstance(node.value, str) else []
    out: list[str] = []
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                parts.append("{}")
                out.extend(_strings(value))
        out.append("".join(parts))
        return out
    for child in ast.iter_child_nodes(node):
        out.extend(_strings(child))
    return out


def _hint_expressions(tree: ast.AST) -> list[ast.expr]:
    exprs: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "hint":
            exprs.append(node.value)
        elif isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and "hint" in t.id.lower() for t in targets):
                exprs.append(node.value)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            if "hint" in node.name.lower():
                exprs.extend(
                    sub.value for sub in ast.walk(node) if isinstance(sub, ast.Return) and sub.value is not None
                )
    return exprs


def collect_from_source(name: str, source: str, options: dict[str, bool]) -> list[Occurrence]:
    found: list[Occurrence] = []
    for expr in _hint_expressions(ast.parse(source)):
        for text in _strings(expr):
            for match in _SEARCH.finditer(text):
                words = _command_words(text[match.end() :], options)
                found.append(Occurrence(name, expr.lineno, words))
    return found


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser] | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return None


def resolve(parser: argparse.ArgumentParser, words: tuple[str, ...]) -> tuple[str, ...] | None:
    """Return the command path, or None when a word is not a registered command."""
    path: list[str] = []
    current = parser
    for word in words:
        choices = _subcommands(current)
        if choices is None:
            break
        if word not in choices:
            return None
        path.append(word)
        current = choices[word]
    return tuple(path)


def check(parser: argparse.ArgumentParser, occurrences: list[Occurrence]) -> tuple[list[str], set[tuple[str, ...]]]:
    failures: list[str] = []
    paths: set[tuple[str, ...]] = set()
    for occ in occurrences:
        if not occ.words:
            continue
        path = resolve(parser, occ.words)
        if path is None:
            failures.append(f"{occ.source}:{occ.line}: tasksmith {' '.join(occ.words)}")
        else:
            paths.add(path)
    return sorted(set(failures)), paths


def _hint_occurrences(options: dict[str, bool]) -> list[Occurrence]:
    found: list[Occurrence] = []
    for path in sorted(PACKAGE_DIR.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        found.extend(collect_from_source(rel, path.read_text(encoding="utf-8"), options))
    return found


def test_guided_commands_are_registered(capsys: pytest.CaptureFixture[str]) -> None:
    parser = cli._build_parser()
    options = _global_options(parser)
    readme = collect_from_text("README.md", (ROOT / "README.md").read_text(encoding="utf-8"), options)
    llms = collect_from_text("llms.txt", (ROOT / "llms.txt").read_text(encoding="utf-8"), options)
    hints = _hint_occurrences(options)

    assert readme and llms and hints
    assert any(o.words for o in readme)
    assert any(o.words for o in hints)

    failures, paths = check(parser, [*readme, *llms, *hints])
    assert not failures, "commands that do not exist:\n" + "\n".join(failures)

    for path in sorted(paths):
        with pytest.raises(SystemExit) as exc:
            cli.main([*path, "--help"])
        assert exc.value.code == 0, f"--help failed for {' '.join(path)}"
    capsys.readouterr()


def test_unknown_command_in_readme_text_is_reported() -> None:
    parser = cli._build_parser()
    text = "Intro\n```\npython -m tasksmith --root d frobnicate\n```\nThen run `tasksmith schema frobnicate` here.\n"
    found = collect_from_text("doc.md", text, _global_options(parser))
    failures, _ = check(parser, found)
    assert failures == [
        "doc.md:3: tasksmith frobnicate",
        "doc.md:5: tasksmith schema frobnicate",
    ]


def test_unknown_command_in_hint_source_is_reported() -> None:
    parser = cli._build_parser()
    source = (
        'raise E("x", hint="run \'tasksmith frobnicate\'")\nraise E("x", hint=f"run \'tasksmith frobnicate {gid}\'")\n'
    )
    found = collect_from_source("mod.py", source, _global_options(parser))
    failures, _ = check(parser, found)
    assert failures == ["mod.py:1: tasksmith frobnicate", "mod.py:2: tasksmith frobnicate"]


def test_prose_and_module_names_are_not_commands() -> None:
    parser = cli._build_parser()
    options = _global_options(parser)
    text = "tasksmith is a coordinator for tasks.\nUse `tasksmith.tags` and `tasksmith/v1`.\n"
    source = 'raise E("x", hint="a bug in tasksmith; please report it")\n'
    found = [
        *collect_from_text("doc.md", text, options),
        *collect_from_source("mod.py", source, options),
    ]
    failures, _ = check(parser, found)
    assert failures == []
    assert all(not o.words for o in found)
