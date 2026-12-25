"""Error mapping and field-table helpers shared by the CLI and the MCP server."""

from __future__ import annotations

import sys

from tasksmith.errors import TasksmithError
from tasksmith.operations import OPERATIONS
from tasksmith.store import TaskNotFoundError

__all__ = [
    "CliError",
    "command_help_hint",
    "error_from_exception",
    "field_rows",
    "filter_tag_groups",
    "validate_field_keys",
    "validate_update_field_keys",
]


class CliError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        hint: str | None = None,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.details = details if details is not None else {}


_GLOBAL_VALUE_OPTIONS = frozenset({"--root", "--queue-dir", "--route", "--timezone"})


def command_help_hint(command: str | None = None) -> str:
    if command:
        return f"run 'tasksmith {command} --help'"
    argv = sys.argv[1:]
    idx = 0
    while idx < len(argv):
        token = argv[idx]
        if token in _GLOBAL_VALUE_OPTIONS:
            idx += 2
        elif token.startswith("-"):
            idx += 1
        else:
            if token in {op.cli[0] for op in OPERATIONS}:
                return f"run 'tasksmith {token} --help'"
            break
    return "run 'tasksmith --help'"


def _updatable_field_names() -> list[str]:
    from tasksmith.fields import FIELDS

    return [f.name for f in FIELDS if f.on_update]


def _creatable_field_names() -> list[str]:
    from tasksmith.fields import FIELDS

    return [f.name for f in FIELDS if f.on_create]


def _fields_hint(*, for_create: bool) -> str:
    if for_create:
        names = ", ".join(_creatable_field_names())
        return f"creatable fields: {names}; see 'tasksmith fields'"
    names = ", ".join(_updatable_field_names())
    return f"updatable fields: {names}; see 'tasksmith fields'"


def validate_field_keys(keys: list[str], *, for_create: bool = False) -> None:
    from tasksmith.fields import FIELDS

    by_name = {f.name: f for f in FIELDS}
    unknown = sorted(k for k in keys if k not in by_name)
    hint = _fields_hint(for_create=for_create)
    if unknown:
        raise CliError(
            "UNKNOWN_FIELD",
            f"unknown fields: {', '.join(unknown)}",
            hint=hint,
            details={"fields": unknown},
        )
    if for_create:
        disallowed = sorted(k for k in keys if not by_name[k].on_create)
        msg_prefix = "fields not allowed on create"
    else:
        disallowed = sorted(k for k in keys if not by_name[k].on_update)
        msg_prefix = "fields not allowed on update"
    if disallowed:
        raise CliError(
            "UNKNOWN_FIELD",
            f"{msg_prefix}: {', '.join(disallowed)}",
            hint=hint,
            details={"fields": disallowed},
        )


def validate_update_field_keys(keys: list[str]) -> None:
    validate_field_keys(keys, for_create=False)


def _executor_kind_rows() -> list[dict]:
    from tasksmith.settings import settings

    rows: list[dict] = [{"kind": "skill", "names": None}]
    kinds = settings().executor_kinds
    for kind in sorted(kinds):
        entry = kinds[kind]
        if entry.names is not None:
            rows.append({"kind": kind, "names": list(entry.names())})
        else:
            rows.append({"kind": kind, "names": None})
    return rows


def field_rows() -> list[dict]:
    from tasksmith.fields import FIELDS

    rows: list[dict] = []
    for f in FIELDS:
        row = {
            "name": f.name,
            "kind": f.kind,
            "choices": list(f.choices) if f.kind == "choice" else [],
            "on_create": f.on_create,
            "on_update": f.on_update,
            "description": f.description,
        }
        if f.name == "executor":
            row["executors"] = _executor_kind_rows()
        rows.append(row)
    return rows


def error_from_exception(
    exc: Exception, *, command: str, gid: str | None
) -> CliError:
    if isinstance(exc, CliError):
        return exc
    if isinstance(exc, TaskNotFoundError):
        missing = gid or "?"
        return CliError(
            "NOT_FOUND",
            f"task not found: {missing}",
            hint="run 'tasksmith list' to find task ids",
            details={"gid": str(missing)},
        )
    if isinstance(exc, TasksmithError):
        hint = exc.hint
        if hint is None and exc.code == "CLI_USAGE":
            hint = command_help_hint(command)
        return CliError(
            exc.code,
            exc.message or str(exc),
            hint=hint,
            details=exc.details,
        )
    if isinstance(exc, ValueError):
        g = gid or "?"
        if command in ("done", "cancel", "reopen", "approve"):
            return CliError(
                "INVALID_STATE",
                str(exc),
                hint="run 'tasksmith show <gid>' to check the current state",
                details={"gid": str(g)},
            )
        if command == "comment":
            return CliError(
                "INVALID_VALUE",
                str(exc),
                hint=(
                    "pass non-empty text without lines starting with 'PIPELINE_STATUS:'; "
                    "change the state with done, cancel or reopen"
                ),
                details={},
            )
        return CliError(
            "INVALID_VALUE",
            str(exc),
            hint="see 'tasksmith fields' for value formats",
            details={},
        )
    return CliError(
        "INTERNAL",
        f"{type(exc).__name__}: {exc}",
        hint=None,
        details={},
    )


def filter_tag_groups(
    groups: list,
    finished_since: str | None,
    finished_until: str | None,
) -> list:
    from datetime import datetime, timezone

    from tasksmith.tags import TagGroup

    if finished_since is None and finished_until is None:
        return groups

    def _parse_instant(raw: str) -> datetime:

        text = raw.strip()
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt

    try:
        since = _parse_instant(finished_since) if finished_since is not None else None
        until = _parse_instant(finished_until) if finished_until is not None else None
    except ValueError as exc:
        raise CliError(
            "CLI_USAGE",
            str(exc),
            hint=command_help_hint("tags"),
            details={},
        ) from exc
    filtered: list[TagGroup] = []
    for group in groups:
        if not group.finished or group.finished_at is None:
            continue
        try:
            at = _parse_instant(group.finished_at)
        except ValueError:
            raise CliError(
                "CLI_USAGE",
                f"invalid finished_at on tag {group.tag!r}",
                hint=command_help_hint("tags"),
                details={},
            )
        if since is not None and at < since:
            continue
        if until is not None and at >= until:
            continue
        filtered.append(group)
    return filtered
