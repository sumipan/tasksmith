"""tasksmith CLI: reconcile, tick, human commands, finish-node."""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
from dataclasses import asdict
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tasksmith import ops
from tasksmith.execution import GhdagExecutor, GhdagThinker, set_executor, set_thinker
from tasksmith.external import new_external_body, parse_check_at
from tasksmith.file_channel import FileChannel
from tasksmith.human import record_human_reply, request_human
from tasksmith.intake import (
    parse_due_on,
    register_items,
    result_payload,
    seen_ids,
    unseen,
)
from tasksmith.local import LocalTaskStore
from tasksmith.reconcile import ReconcileResult, reconcile
from tasksmith.runtime import set_human_channel, set_task_store, task_store
from tasksmith.sections import SectionsConfig, sections_config_from_mapping
from tasksmith.settings import Settings, set_settings, settings, settings_installed
from tasksmith.store import TaskNotFoundError, TaskStoreError
from tasksmith.tags import summarize
from tasksmith.tick import (
    adopt_completions,
    aggregate_metrics,
    assign_sections,
    finish_node,
    format_metrics_text,
    recover,
    section_counts,
    tick,
)

__all__ = ["main"]

_AT_HAS_SECONDS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:")


class _CliError(Exception):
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


def _command_help_hint(command: str | None = None) -> str:
    if command:
        return f"run 'tasksmith {command} --help'"
    argv = sys.argv[1:]
    idx = 0
    while idx < len(argv) and argv[idx].startswith("-"):
        idx += 1
    if idx < len(argv):
        return f"run 'tasksmith {argv[idx]} --help'"
    return "run 'tasksmith --help'"


def _emit_error(err: _CliError, *, json_out: bool) -> int:
    exit_code = 2 if err.code == "CLI_USAGE" else 1
    print(f"error[{err.code}]: {err.message}", file=sys.stderr)
    if err.hint:
        print(f"  hint: {err.hint}", file=sys.stderr)
    if json_out:
        print(
            json.dumps(
                {
                    "error": {
                        "code": err.code,
                        "message": err.message,
                        "hint": err.hint,
                        "details": err.details,
                    }
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    return exit_code


def _cli_usage(message: str, *, hint: str | None = None, command: str | None = None) -> None:
    raise _CliError(
        "CLI_USAGE",
        message,
        hint=hint or _command_help_hint(command),
        details={},
    )


class _ArgParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        hint = _command_help_hint()
        print(f"error[CLI_USAGE]: {message}", file=sys.stderr)
        print(f"  hint: {hint}", file=sys.stderr)
        sys.exit(2)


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


def _validate_field_keys(keys: list[str], *, for_create: bool = False) -> None:
    from tasksmith.fields import FIELDS

    by_name = {f.name: f for f in FIELDS}
    unknown = sorted(k for k in keys if k not in by_name)
    hint = _fields_hint(for_create=for_create)
    if unknown:
        raise _CliError(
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
        raise _CliError(
            "UNKNOWN_FIELD",
            f"{msg_prefix}: {', '.join(disallowed)}",
            hint=hint,
            details={"fields": disallowed},
        )


def _validate_update_field_keys(keys: list[str]) -> None:
    _validate_field_keys(keys, for_create=False)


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


def _field_rows() -> list[dict]:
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


def _error_from_exception(
    exc: Exception, *, command: str, gid: str | None
) -> _CliError:
    if isinstance(exc, _CliError):
        return exc
    if isinstance(exc, TaskNotFoundError):
        missing = gid or "?"
        return _CliError(
            "NOT_FOUND",
            f"task not found: {missing}",
            hint="run 'tasksmith list' to find task ids",
            details={"gid": str(missing)},
        )
    if isinstance(exc, TaskStoreError):
        return _CliError("STORE_ERROR", str(exc), hint=None, details={})
    if isinstance(exc, ValueError):
        g = gid or "?"
        if command in ("done", "cancel", "reopen", "approve"):
            return _CliError(
                "INVALID_STATE",
                str(exc),
                hint="run 'tasksmith show <gid>' to check the current state",
                details={"gid": str(g)},
            )
        if command == "comment":
            return _CliError(
                "INVALID_VALUE",
                str(exc),
                hint=(
                    "pass non-empty text without lines starting with 'PIPELINE_STATUS:'; "
                    "change the state with done, cancel or reopen"
                ),
                details={},
            )
        return _CliError(
            "INVALID_VALUE",
            str(exc),
            hint="see 'tasksmith fields' for value formats",
            details={},
        )
    return _CliError(
        "INTERNAL",
        f"{type(exc).__name__}: {exc}",
        hint=None,
        details={},
    )


def _filter_tag_groups(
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
        raise _CliError(
            "CLI_USAGE",
            str(exc),
            hint=_command_help_hint("tags"),
            details={},
        ) from exc
    filtered: list[TagGroup] = []
    for group in groups:
        if not group.finished or group.finished_at is None:
            continue
        try:
            at = _parse_instant(group.finished_at)
        except ValueError:
            raise _CliError(
                "CLI_USAGE",
                f"invalid finished_at on tag {group.tag!r}",
                hint=_command_help_hint("tags"),
                details={},
            )
        if since is not None and at < since:
            continue
        if until is not None and at >= until:
            continue
        filtered.append(group)
    return filtered


def _cmd_fields(args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(_field_rows(), ensure_ascii=False, indent=2))
    else:
        for row in _field_rows():
            choices_part = ""
            if row["kind"] == "choice" and row["choices"]:
                choices_part = f" ({', '.join(row['choices'])})"
            create_yes = "yes" if row["on_create"] else "no"
            update_yes = "yes" if row["on_update"] else "no"
            print(
                f"{row['name']}  {row['kind']}{choices_part}  "
                f"create={create_yes} update={update_yes}  {row['description']}"
            )
    return 0


def _parse_timezone(name: str) -> str:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return name


def _at_least_one(value: str) -> int:
    iv = int(value)
    if iv < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return iv


def _at_least_zero(value: str) -> int:
    iv = int(value)
    if iv < 0:
        raise argparse.ArgumentTypeError("must be 0 or greater")
    return iv


def _load_sections_file(path: str) -> SectionsConfig:
    spec = Path(path)
    if not spec.is_file():
        raise ValueError(f"sections file not found: {path}")
    try:
        raw = json.loads(spec.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(str(exc)) from exc
    cfg, violations = sections_config_from_mapping(raw)
    if violations:
        raise ValueError(violations[0].message)
    if cfg is None:
        raise ValueError("invalid sections config")
    return cfg


def _parse_routes(route_args: list[str]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for spec in route_args:
        if ":" in spec:
            engine, model = spec.split(":", 1)
        else:
            engine, model = spec, ""
        out.append((engine.strip(), model.strip()))
    return out


def _install_root(
    root: Path,
    *,
    routes: list[tuple[str, str]],
    queue_dir: Path | None,
    timezone: str,
    sections: SectionsConfig | None,
) -> None:
    root = root.resolve()
    tasks = root / ".tasks"
    jobs = queue_dir if queue_dir is not None else root / "jobs"
    state = root / ".pipeline-state"
    set_task_store(LocalTaskStore(root))
    set_human_channel(FileChannel(tasks))
    set_settings(
        Settings(
            state_dir=tasks / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id=str(tasks),
            timezone=timezone,
            sections=sections,
        )
    )
    if routes:
        quoted_root = shlex.quote(str(root))
        tz_flag = ""
        if timezone != "UTC":
            tz_flag = f" --timezone {shlex.quote(timezone)}"
        finish_template = (
            f"python3 -m tasksmith --root {quoted_root}{tz_flag} finish-node "
            "${task_id} --result ${queue_dir}/${llm_result_filename} "
            "--meta-digest ${meta_digest}"
        )
        set_executor(
            GhdagExecutor(
                queue_dir=jobs,
                state_dir=state,
                route=routes,
                finish_template=finish_template,
            )
        )
        set_thinker(
            GhdagThinker(
                queue_dir=jobs,
                state_dir=state,
                routes={"light": routes, "heavy": routes},
            )
        )


def _resolve_root(args: argparse.Namespace) -> Path | None:
    raw = args.root or os.environ.get("TASKSMITH_ROOT", "").strip()
    return Path(raw).resolve() if raw else None


def _maybe_install_from_args(
    args: argparse.Namespace,
    *,
    sections: SectionsConfig | None,
) -> list[tuple[str, str]]:
    routes = _parse_routes(args.route or [])
    root = _resolve_root(args)
    if root is not None:
        qd = Path(args.queue_dir).resolve() if args.queue_dir else None
        _install_root(
            root,
            routes=routes,
            queue_dir=qd,
            timezone=args.timezone or "UTC",
            sections=sections,
        )
    return routes


def _require_route(
    command: str, routes: list[tuple[str, str]], *, dry_run: bool = False
) -> None:
    if command not in ("tick", "record-human-reply") or routes:
        return
    from tasksmith.execution import executor as executor_fn
    from tasksmith.execution import thinker as thinker_fn

    missing_executor = False
    missing_thinker = False
    try:
        executor_fn()
    except RuntimeError:
        missing_executor = True
    try:
        thinker_fn()
    except RuntimeError:
        missing_thinker = True
    if command == "record-human-reply" and missing_thinker and not dry_run:
        _cli_usage(f"--route is required for {command}", command=command)
    if command == "tick" and missing_executor and missing_thinker:
        _cli_usage(f"--route is required for {command}", command=command)


_ADD_SET_FIELDS = frozenset({"name", "due_on", "tags"})


def _parse_set_changes(
    set_specs: list[str] | None,
    *,
    command: str = "update",
) -> dict[str, object]:
    changes: dict[str, object] = {}
    for spec in set_specs or []:
        if "=" not in spec:
            _cli_usage("--set requires field=value", command=command)
        key, raw = spec.split("=", 1)
        key = key.strip()
        if key == "tags":
            if command == "add":
                _cli_usage(
                    "tags cannot be set via --set; use --tag",
                    hint="use --tag",
                    command=command,
                )
            _cli_usage(
                "tags cannot be set directly; use --add-tag / --remove-tag",
                hint="use --add-tag / --remove-tag",
                command=command,
            )
        if key == "depends_on":
            changes[key] = [p.strip() for p in raw.split(",") if p.strip()]
        else:
            changes[key] = raw
    return changes


def _reject_add_set_dedicated_fields(set_specs: list[str] | None) -> None:
    for spec in set_specs or []:
        if "=" not in spec:
            continue
        key = spec.split("=", 1)[0].strip()
        if key in _ADD_SET_FIELDS:
            _cli_usage(
                f"{key} cannot be set via --set; use dedicated options",
                command="add",
            )


def _emit_task_view(data: dict, *, json_out: bool) -> None:
    if json_out:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(f"{data['gid']} {data.get('state')} {data.get('name')!r}")


def result_to_dict(result: ReconcileResult) -> dict:
    d = asdict(result)
    d.pop("section_notes", None)
    for value in d.values():
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict):
                    item.pop("body", None)
                    if "task_gid" in item:
                        item["gid"] = item.pop("task_gid")
    return d


def _format_reconcile_text(result: ReconcileResult) -> str:
    lines = [
        f"ready={len(result.ready)} review={len(result.review)} "
        f"waiting_human={len(result.waiting_human)} blocked={len(result.blocked)} "
        f"drift={len(result.drift)}"
    ]
    for node in result.ready:
        lines.append(f"  ready: {node.task_gid} {node.name!r}")
    return "\n".join(lines)



def _build_parser() -> _ArgParser:
    parser = _ArgParser(prog="tasksmith", allow_abbrev=False)
    parser.add_argument(
        "--root",
        default=None,
        help="Local task store root (or TASKSMITH_ROOT).",
    )
    parser.add_argument(
        "--queue-dir",
        default=None,
        help="Ghdag queue directory (default: <root>/jobs).",
    )
    parser.add_argument(
        "--route",
        action="append",
        default=None,
        help="Engine[:model] route (repeatable; required for tick / record-human-reply).",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        type=_parse_timezone,
        help="IANA timezone name for local-mode Settings (default UTC; requires --root).",
    )

    subs = parser.add_subparsers(dest="command", required=True)

    fld = subs.add_parser("fields", allow_abbrev=False, help="List task field definitions.")
    fld.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    rec = subs.add_parser("reconcile", allow_abbrev=False, help="Classify incomplete tasks.")
    rec.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    rec.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    tick_p = subs.add_parser("tick", allow_abbrev=False, help="Advance the pipeline.")
    tick_p.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    tick_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    tick_p.add_argument("--dry-run", action="store_true", help="Do not write changes.")
    tick_p.add_argument("--max", type=_at_least_zero, default=None, help="Max concurrent AI runs (>=0).")
    tick_p.add_argument("--max-human", dest="max_human", type=int, default=3, help="Max human requests.")
    tick_p.add_argument("--max-review", dest="max_review", type=int, default=1, help="Max review transitions.")
    tick_p.add_argument("--max-rollup", dest="max_rollup", type=int, default=5, help="Max rollup actions.")
    tick_p.add_argument("--max-adopt", dest="max_adopt", type=int, default=10, help="Max adoption actions.")
    tick_p.add_argument(
        "--max-section",
        dest="max_section",
        type=int,
        default=5,
        help="Max section assignments per tick.",
    )
    tick_p.add_argument(
        "--max-external",
        dest="max_external",
        type=int,
        default=3,
        help="Max external probes per tick.",
    )
    tick_p.add_argument(
        "--sections-file",
        dest="sections_file",
        default=None,
        help="JSON file describing section rules.",
    )

    sec = subs.add_parser("section", allow_abbrev=False, help="Assign section metadata.")
    sec.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    sec.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    sec.add_argument("--dry-run", action="store_true", help="Do not write changes.")
    sec.add_argument(
        "--max-section",
        dest="max_section",
        type=_at_least_zero,
        default=200,
        help="Max section assignments (>=0).",
    )
    sec.add_argument(
        "--sections-file",
        dest="sections_file",
        default=None,
        help="JSON file describing section rules (required with --root).",
    )

    adopt_p = subs.add_parser("adopt", allow_abbrev=False, help="Adopt store completion flags.")
    adopt_p.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    adopt_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    adopt_p.add_argument("--dry-run", action="store_true", help="Do not write changes.")
    adopt_p.add_argument("--max-adopt", dest="max_adopt", type=int, default=10, help="Max adoptions.")

    fin = subs.add_parser("finish-node", allow_abbrev=False, help="Apply a job result to a task.")
    fin.add_argument("task_gid", help="Task GID.")
    fin.add_argument("--result", dest="result_path", required=True, help="Result file path.")
    fin.add_argument("--meta-digest", dest="meta_digest", required=True, help="Control meta digest.")
    fin.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    fin.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    recov = subs.add_parser("recover", allow_abbrev=False, help="Retry a stuck AI node.")
    recov.add_argument("task_gid", help="Task GID.")
    recov.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    recov.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    recov.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    rh = subs.add_parser("request-human", allow_abbrev=False, help="Send a human request.")
    rh.add_argument("task_gid", help="Task GID.")
    rh.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    rh.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    rh.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    rhr = subs.add_parser("record-human-reply", allow_abbrev=False, help="Record a human reply.")
    rhr.add_argument("task_gid", help="Task GID.")
    rhr.add_argument("--message", required=True, help="Reply message text.")
    rhr.add_argument("--ref", required=True, help="Pending request reference.")
    rhr.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    rhr.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    rhr.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    metrics_p = subs.add_parser("metrics", allow_abbrev=False, help="Show rolling metrics.")
    metrics_p.add_argument(
        "--days",
        type=_at_least_one,
        default=7,
        help="Number of days to include (>=1).",
    )
    metrics_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    intake_p = subs.add_parser("intake", allow_abbrev=False, help="Register tasks from a JSON file.")
    intake_p.add_argument("--items", required=True, help="JSON file of intake items.")
    intake_p.add_argument("--tag", action="append", required=True, dest="tag", help="Tag (repeatable).")
    intake_p.add_argument("--reference", default=None, help="Reference text for intake.")
    intake_p.add_argument("--project", dest="project_gid", default=None, help="Project GID.")
    intake_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    intake_p.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    add_p = subs.add_parser(
        "add",
        allow_abbrev=False,
        help="Register a single task from CLI arguments.",
    )
    add_p.add_argument("--name", required=True, help="Task name.")
    add_p.add_argument("--tag", action="append", required=True, dest="tag", help="Tag (repeatable).")
    add_p.add_argument(
        "--set",
        action="append",
        default=None,
        help="field=value (repeatable). List fields with 'tasksmith fields'.",
    )
    add_p.add_argument("--due", dest="due_on", default=None, help="Due date YYYY-MM-DD.")
    add_p.add_argument("--reference", default=None, help="Reference text for intake.")
    add_p.add_argument("--project", dest="project_gid", default=None, help="Project GID.")
    add_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    add_p.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    seen_p = subs.add_parser("intake-seen", allow_abbrev=False, help="Query intake seen state.")
    seen_p.add_argument(
        "--unseen",
        action="append",
        default=None,
        dest="unseen_ids",
        help="Source IDs to filter as unseen (repeatable).",
    )
    seen_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    tags_p = subs.add_parser("tags", allow_abbrev=False, help="Summarize tasks by tag.")
    tags_p.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    tags_p.add_argument("--finished-since", dest="finished_since", default=None, help="Filter ISO instant.")
    tags_p.add_argument("--finished-until", dest="finished_until", default=None, help="Filter ISO instant.")
    tags_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    ext = subs.add_parser("external", allow_abbrev=False, help="External-owner tasks.")
    ext_sub = ext.add_subparsers(dest="external_command", required=True)
    add = ext_sub.add_parser("add", allow_abbrev=False, help="Create an EXTERNAL task.")
    add.add_argument("--title", required=True, help="Task title.")
    add.add_argument("--check", dest="external_check", required=True, help="Probe name.")
    at_group = add.add_mutually_exclusive_group(required=True)
    at_group.add_argument("--at", dest="at_iso", default=None, help="Check at (YYYY-MM-DDTHH:MM).")
    at_group.add_argument("--in", dest="in_minutes", type=int, default=None, help="Minutes from now.")
    add.add_argument("--every", dest="check_every", type=int, default=60, help="Check interval minutes.")
    add.add_argument(
        "--check-max",
        dest="check_max",
        type=_at_least_one,
        default=5,
        help="Max check attempts (>=1).",
    )
    add.add_argument("--window", dest="check_window", default=None, help="Check window HH:MM-HH:MM.")
    add.add_argument("--param", action="append", default=[], help="Probe param key=value.")
    add.add_argument("--report-to", dest="report_to", default=None, help="Report destination.")
    add.add_argument("--depends-on", action="append", default=None, dest="depends_on", help="Dependency gid.")
    add.add_argument("--tag", action="append", default=None, dest="tag", help="Tag (repeatable).")
    add.add_argument("--project", dest="project_gid", default=None, help="Project GID.")
    add.add_argument("--json", action="store_true", help='Emit {"gid": "..."} on stdout.')
    add.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    show_p = subs.add_parser("show", allow_abbrev=False, help="Show one task.")
    show_p.add_argument("task_gid", help="Task GID.")
    show_p.add_argument("--history", type=int, default=5, help="Story count.")
    show_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    list_p = subs.add_parser("list", allow_abbrev=False, help="List tasks.")
    list_p.add_argument("--project", dest="project_gid", default=None, help="Project GID filter.")
    list_p.add_argument(
        "--status",
        default="open",
        choices=("open", "done", "all"),
        help="Status filter.",
    )
    list_p.add_argument("--owner", default=None, help="Owner filter.")
    list_p.add_argument(
        "--executor",
        default=None,
        help="Executor filter (exact match, e.g. persona:alice).",
    )
    list_p.add_argument("--tag", default=None, help="Tag filter.")
    list_p.add_argument("--due-before", dest="due_before", default=None, help="Due before YYYY-MM-DD.")
    list_p.add_argument(
        "--overdue",
        action="store_true",
        help="Only open tasks whose due date is before today in the configured timezone.",
    )
    list_p.add_argument("--sort", default="due", choices=("due", "id"), help="Sort order.")
    list_p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")

    upd = subs.add_parser("update", allow_abbrev=False, help="Patch task fields.")
    upd.add_argument("task_gid", help="Task GID.")
    upd.add_argument(
        "--set",
        action="append",
        default=None,
        help="field=value (repeatable). List fields with 'tasksmith fields'.",
    )
    upd.add_argument("--add-tag", action="append", default=None, dest="add_tag", help="Add tag.")
    upd.add_argument("--remove-tag", action="append", default=None, dest="remove_tag", help="Remove tag.")
    upd.add_argument("--due", dest="due_on", default=None, help="Due date YYYY-MM-DD.")
    upd.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
    upd.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    for name, has_note in (
        ("done", True),
        ("cancel", True),
        ("reopen", False),
        ("approve", True),
    ):
        help_text = (
            "Approve a REVIEW task (human approval) and move it to READY."
            if name == "approve"
            else f"Mark task {name}."
        )
        p = subs.add_parser(name, allow_abbrev=False, help=help_text)
        p.add_argument("task_gid", help="Task GID.")
        if has_note:
            p.add_argument("--note", default="", help="Note text.")
        p.add_argument("--json", action="store_true", help="Emit JSON on stdout.")
        p.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    com = subs.add_parser("comment", allow_abbrev=False, help="Append a comment.")
    com.add_argument("task_gid", help="Task GID.")
    com.add_argument("--text", required=True, help="Comment text.")
    com.add_argument("--json", action="store_true", help='Emit {"gid": "..."} on stdout.')
    com.add_argument("--dry-run", action="store_true", help="Do not write changes.")

    subs.add_parser("mcp", allow_abbrev=False, help="MCP server over stdio.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "fields":
        if not settings_installed():
            root_opt = args.root
            tz = args.timezone or "UTC"
            if root_opt is not None:
                _install_root(
                    Path(root_opt),
                    routes=[],
                    queue_dir=None,
                    timezone=tz,
                    sections=None,
                )
            else:
                set_settings(
                    Settings(
                        state_dir=Path.cwd() / ".tasks" / "state",
                        project_id=None,
                        executor_exists=lambda _name: True,
                        timezone=tz,
                    )
                )
        return _cmd_fields(args)

    json_out = getattr(args, "json", False)
    command = args.command
    if command == "external":
        command = "external-add"

    try:
        root = _resolve_root(args)
        sections_path = getattr(args, "sections_file", None)
        if root is None and (args.timezone is not None or sections_path is not None):
            _cli_usage("--timezone and --sections-file require --root")

        sections: SectionsConfig | None = None
        if sections_path is not None:
            try:
                sections = _load_sections_file(sections_path)
            except ValueError as exc:
                _cli_usage(str(exc), command=command)

        if root is not None and not root.is_dir():
            _cli_usage(f"root does not exist: {root}")

        routes = _maybe_install_from_args(args, sections=sections)
        if root is None:
            try:
                task_store()
            except RuntimeError:
                _cli_usage("--root or TASKSMITH_ROOT is required")

        _require_route(
            args.command,
            routes,
            dry_run=getattr(args, "dry_run", False),
        )

        if command == "section" and root is not None and settings().sections is None:
            _cli_usage(
                "section requires --sections-file when using --root",
                command="section",
            )

        return _run_command(args, command, routes)
    except _CliError as err:
        return _emit_error(err, json_out=json_out)
    except Exception as exc:
        gid = getattr(args, "task_gid", None)
        return _emit_error(
            _error_from_exception(exc, command=command, gid=gid),
            json_out=json_out,
        )


def _run_command(args: argparse.Namespace, command: str, routes: list[tuple[str, str]]) -> int:
    from datetime import datetime, timedelta

    if command == "metrics":
        summary = aggregate_metrics(days=args.days)
        if args.json:
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        else:
            print(format_metrics_text(summary))
        return 0

    if command == "intake":
        items_path = Path(args.items)
        if not items_path.is_file():
            _cli_usage(f"items file not found: {items_path}", command="intake")
        try:
            raw_items = json.loads(items_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            _cli_usage(str(exc), command="intake")
        if not isinstance(raw_items, list):
            _cli_usage("items file must contain a JSON array", command="intake")
        result = register_items(
            raw_items,
            project_id=args.project_gid,
            tags=args.tag,
            store=task_store(),
            reference=args.reference,
            dry_run=args.dry_run,
        )
        if args.json:
            payload = result_payload(
                result, store=task_store(), dry_run=args.dry_run
            )
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            prefix = "dry-run " if args.dry_run else ""
            print(
                f"{prefix}created={len(result.created)} "
                f"skipped={len(result.skipped)} failed={len(result.failed)}"
            )
        return 0 if not result.failed else 1

    if command == "add":
        from tasksmith.fields import validate

        name = str(args.name).strip()
        if not name:
            _cli_usage("--name requires non-empty text", command="add")
        _reject_add_set_dedicated_fields(args.set)
        changes = _parse_set_changes(args.set, command="add")
        _validate_field_keys(list(changes.keys()), for_create=True)
        if args.due_on:
            try:
                changes["due_on"] = parse_due_on(args.due_on)
            except ValueError as exc:
                _cli_usage(str(exc), command="add")
        changes["name"] = name
        validated = validate(changes, for_create=True, store=task_store())
        item: dict[str, object] = {"text": str(validated["name"])}
        for key, value in validated.items():
            if key == "name":
                continue
            item[key] = value
        result = register_items(
            [item],
            project_id=args.project_gid,
            tags=args.tag,
            store=task_store(),
            reference=args.reference,
            dry_run=args.dry_run,
        )
        if result.failed:
            for row in result.failed:
                print(
                    f"failed: {row.get('text', '')} {row.get('error', '')}".strip(),
                    file=sys.stderr,
                )
            if args.json:
                payload = result_payload(result, store=task_store(), dry_run=args.dry_run)
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 1
        dup_gid = result._duplicate_gids.get(name)
        if dup_gid is not None:
            if args.json:
                payload = result_payload(result, store=task_store(), dry_run=args.dry_run)
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"duplicate gid={dup_gid}")
            return 0
        if args.json:
            payload = result_payload(result, store=task_store(), dry_run=args.dry_run)
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif args.dry_run:
            print(f"dry-run name={name} state=REVIEW")
        else:
            gid = result.created[0]
            print(f"created gid={gid} state=REVIEW")
        return 0

    if command == "show":
        data = ops.show(args.task_gid, history=args.history)
        _emit_task_view(data, json_out=args.json)
        return 0

    if command == "list":
        rows = ops.list_tasks(
            project_id=args.project_gid,
            status=args.status,
            owner=args.owner,
            tag=args.tag,
            due_before=args.due_before,
            overdue=args.overdue,
            sort=args.sort,
            executor=args.executor,
        )
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        else:
            for row in rows:
                print(f"{row['gid']} {row.get('state')} {row.get('name')!r}")
        return 0

    if command == "update":
        changes = _parse_set_changes(args.set, command="update")
        _validate_field_keys(list(changes.keys()), for_create=False)
        if args.due_on:
            try:
                changes["due_on"] = parse_due_on(args.due_on)
            except ValueError as exc:
                _cli_usage(str(exc), command="update")
        if not changes and not args.add_tag and not args.remove_tag:
            _cli_usage("update requires at least one change", command="update")
        if args.dry_run:
            preview = ops.preview_update(
                args.task_gid,
                changes,
                add_tags=args.add_tag or (),
                remove_tags=args.remove_tag or (),
            )
            if args.json:
                print(
                    json.dumps(
                        {
                            "dry_run": True,
                            "gid": args.task_gid,
                            "changes": changes,
                            **preview,
                        },
                        ensure_ascii=False,
                    )
                )
            else:
                print(f"dry-run: would update task {args.task_gid}")
            return 0
        data = ops.update(
            args.task_gid,
            changes,
            add_tags=args.add_tag or (),
            remove_tags=args.remove_tag or (),
        )
        _emit_task_view(data, json_out=args.json)
        return 0

    if command in ("done", "cancel", "reopen", "approve"):
        if args.dry_run:
            task_store().get_task(args.task_gid)
            if args.json:
                print(
                    json.dumps(
                        {"dry_run": True, "gid": args.task_gid, "command": command},
                        ensure_ascii=False,
                    )
                )
            else:
                print(f"dry-run: would {command} task {args.task_gid}")
            return 0
        if command == "done":
            data = ops.done(args.task_gid, note=args.note or "")
        elif command == "cancel":
            data = ops.cancel(args.task_gid, note=args.note or "")
        elif command == "approve":
            data = ops.approve(args.task_gid, note=args.note or "")
        else:
            data = ops.reopen(args.task_gid)
        if args.json:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        else:
            print(f"{data['gid']} {data.get('state')}")
        return 0

    if command == "comment":
        if args.dry_run:
            task_store().get_task(args.task_gid)
            if args.json:
                print(json.dumps({"dry_run": True, "gid": args.task_gid}, ensure_ascii=False))
            else:
                print(f"dry-run: would comment on task {args.task_gid}")
            return 0
        ops.comment(args.task_gid, args.text)
        if args.json:
            print(json.dumps({"gid": args.task_gid}, ensure_ascii=False))
        return 0

    if command == "intake-seen":
        if args.unseen_ids:
            ids = unseen(args.unseen_ids)
            if args.json:
                print(json.dumps(ids, ensure_ascii=False))
            else:
                for sid in ids:
                    print(sid)
        else:
            count = len(seen_ids())
            if args.json:
                print(json.dumps({"count": count}, ensure_ascii=False))
            else:
                print(count)
        return 0

    if command == "tags":
        groups = summarize(task_store().list_tasks(args.project_gid))
        groups = _filter_tag_groups(
            groups,
            args.finished_since,
            args.finished_until,
        )

        if args.json:
            print(json.dumps([asdict(g) for g in groups], ensure_ascii=False, indent=2))
        else:
            for group in groups:
                print(
                    f"{group.tag} open={len(group.open)} "
                    f"done={len(group.done)} finished={group.finished}"
                )
        return 0

    if command == "external-add":
        if _AT_HAS_SECONDS_RE.match((args.at_iso or "").strip()):
            _cli_usage("--at must not include seconds", command="external add")
        params: dict[str, str] = {}
        for spec in args.param:
            if "=" not in spec:
                _cli_usage("--param requires key=value", command="external add")
            key, val = spec.split("=", 1)
            params[key] = val
        st = settings()
        tz = ZoneInfo(st.timezone)
        if args.in_minutes is not None:
            if args.in_minutes < 0:
                _cli_usage("--in must be non-negative", command="external add")
            check_at = datetime.now(tz) + timedelta(minutes=args.in_minutes)
        else:
            try:
                check_at = parse_check_at(args.at_iso or "")
            except ValueError as exc:
                _cli_usage(str(exc), command="external add")
        body = new_external_body(
            objective=args.title,
            check=args.external_check,
            check_at=check_at,
            check_every=args.check_every,
            check_max=args.check_max,
            check_window=args.check_window,
            params=params or None,
            report_to=args.report_to,
        )
        from tasksmith.body import parse_sections
        from tasksmith.external import external_violations

        ext_secs = parse_sections(body)
        violations = external_violations(ext_secs) if ext_secs else []
        if violations:
            _cli_usage(violations[0].message, command="external add")
        if args.dry_run:
            if args.json:
                print(json.dumps({"dry_run": True, "title": args.title}, ensure_ascii=False))
            else:
                print(f"dry-run: would create external task {args.title}")
            return 0
        from tasksmith.fields import apply, validate

        field_values: dict[str, object] = {}
        if args.depends_on:
            field_values["depends_on"] = list(args.depends_on)
        if args.tag:
            field_values["tags"] = list(args.tag)
        if field_values:
            validated = validate(field_values, for_create=True, store=task_store())
            body, _store_args = apply(body, validated)
        gid = task_store().create_task(
            args.title,
            body=body,
            project_gid=args.project_gid,
        )
        if args.json:
            print(json.dumps({"gid": gid}, ensure_ascii=False))
        else:
            print(gid)
        return 0

    if command == "reconcile":
        result = reconcile(args.project_gid)
        if args.json:
            print(json.dumps(result_to_dict(result), ensure_ascii=False, indent=2))
        else:
            print(_format_reconcile_text(result))
        return 0

    if command == "section":
        rec = reconcile(args.project_gid)
        config = settings().sections
        warns: list[str] = []
        if config is None:
            # Host-installed Settings without sections (no --root): keep the
            # previous skip; the --root form is rejected earlier in main().
            print("assign_sections skipped: sections config missing", file=sys.stderr)
            assignments = []
        else:
            assignments = assign_sections(
                rec,
                config=config,
                max_section=args.max_section,
                dry_run=args.dry_run,
                warnings=warns,
            )
        sec_counts = section_counts(assignments)
        sec_counts["section_unresolved"] = len(rec.section_unresolved)
        if args.json:
            section_payload = {
                "assignments": [asdict(a) for a in assignments],
                "counts": sec_counts,
            }
            if args.dry_run:
                section_payload["dry_run"] = True
            print(json.dumps(section_payload, ensure_ascii=False, indent=2))
        else:
            for a in assignments:
                print(f"{a.task_gid} {a.outcome} {a.section_id or '-'} {a.name}")
            for w in warns:
                print(w)
        return 0

    if command == "adopt":
        rec = reconcile(args.project_gid)
        ar = adopt_completions(rec, max_adopt=args.max_adopt, dry_run=args.dry_run)
        if args.json:
            adopt_payload = asdict(ar)
            if args.dry_run:
                adopt_payload["dry_run"] = True
            print(json.dumps(adopt_payload, ensure_ascii=False, indent=2))
        else:
            print(
                f"{'dry-run ' if ar.dry_run else ''}adopted={len(ar.adopted)}"
                f" reopened={len(ar.reopened)} errors={len(ar.errors)}"
            )
        return 0 if not ar.errors else 1

    if command == "tick":
        max_running = args.max if args.max is not None else 1
        tr = tick(
            args.project_gid,
            dry_run=args.dry_run,
            max_running=max_running,
            max_human=args.max_human,
            max_review=args.max_review,
            max_rollup=args.max_rollup,
            max_adopt=args.max_adopt,
            max_section=args.max_section,
            max_external=args.max_external,
        )
        if args.json:
            tick_payload = {
                "status": tr.status,
                "task_gid": tr.task_gid,
                "name": tr.name,
                "message": tr.message,
                "request_text": tr.request_text,
                "reminded_gids": list(tr.reminded_gids),
                "counts": tr.counts,
                "warnings": list(tr.warnings),
            }
            if args.dry_run:
                tick_payload["dry_run"] = True
            print(json.dumps(tick_payload, ensure_ascii=False, indent=2))
        else:
            print(tr.message)
        return 0

    if command == "finish-node":
        rr = finish_node(
            args.task_gid,
            result_path=Path(args.result_path),
            meta_digest=args.meta_digest,
            dry_run=args.dry_run,
        )
        if args.json:
            payload = asdict(rr)
            if args.dry_run:
                payload["dry_run"] = True
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"{rr.status}: {rr.reason} (gid={rr.task_gid})")
        return 1 if rr.failed else 0

    if command == "request-human":
        hr = request_human(
            args.task_gid,
            project_gid=args.project_gid,
            dry_run=args.dry_run,
        )
        if args.json:
            payload = asdict(hr)
            if args.dry_run:
                payload["dry_run"] = True
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(hr.request_text)
        return 0

    if command == "record-human-reply":
        rr = record_human_reply(
            args.task_gid,
            args.message,
            ref=args.ref,
            project_gid=args.project_gid,
            dry_run=args.dry_run,
        )
        if args.json:
            payload = asdict(rr)
            if args.dry_run:
                payload["dry_run"] = True
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif args.dry_run:
            print(
                f"dry-run: reply not interpreted; would interpret it for the "
                f"wait {args.ref} of task {args.task_gid}"
            )
        else:
            print(f"{rr.decision} -> {rr.transitioned_to}")
        return 0

    if command == "recover":
        rec = recover(
            args.task_gid,
            project_gid=args.project_gid,
            dry_run=args.dry_run,
        )
        if args.json:
            payload = {
                "status": rec.status,
                "task_gid": rec.task_gid,
                "message": rec.message,
            }
            if args.dry_run:
                payload["dry_run"] = True
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        elif rec.status == "recovered":
            print(rec.message)
        else:
            print(rec.message, file=sys.stderr)
        return 0 if rec.status == "recovered" else 1

    if command == "mcp":
        from tasksmith.mcp import serve

        serve(sys.stdin, sys.stdout)
        return 0

    raise RuntimeError(f"unhandled command {command!r}")
