"""MCP JSON-RPC 2.0 server over newline-delimited stdio."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import IO, Any

from tasksmith import __version__, ops
from tasksmith.cli import (
    _CliError,
    _error_from_exception,
    _field_rows,
    _filter_tag_groups,
    _validate_update_field_keys,
)
from tasksmith.fields import FIELDS, Field
from tasksmith.intake import parse_due_on as parse_due_on_value
from tasksmith.intake import register_items, result_payload
from tasksmith.operations import OPERATIONS
from tasksmith.runtime import task_store
from tasksmith.tags import summarize

_INSTRUCTIONS = """\
tasksmith tracks work that humans and AI agents finish as nodes of a task DAG.

Before you change anything, read: call tasksmith_list or tasksmith_show and confirm
the task id. Never guess an id.

Use tasksmith for work that someone must still do: a human step (owner HUMAN) or a
later check by an agent (owner AI with an executor). Do not use it for code changes
tracked elsewhere or for notes about decisions.

When you create tasks:
- one task = one action whose completion is observable; name it with a verb
- reuse an existing tag (see tasksmith_tags) instead of inventing a new spelling
- set due_on only when a date was actually given
- put the source (URL, thread) in references and runnable steps in procedure
- run with dry_run first when you create or change more than one task
- check field names and allowed executor values with tasksmith_fields

New tasks start in REVIEW. An AI task with no design violations and no judgments moves to READY on
the next tick; anything else waits for a human.

Only approve a task or mark a human's task done, cancelled or changed when that human asked you to.
On errors, read error.code and error.hint and fix the call; do not retry blindly.
"""

__all__: list[str] = []

JSONRPC_VERSION = "2.0"
SUPPORTED_PROTOCOL_VERSION = "2025-06-18"

_MCP_TOOL_NAMES = frozenset(op.mcp for op in OPERATIONS if op.mcp)

_SCHEMA_HINT = "see the tool's inputSchema in tools/list"


def _field_schema(field: Field) -> dict[str, Any]:
    kind = field.kind
    if kind in ("string", "gid", "text"):
        schema: dict[str, Any] = {"type": "string"}
    elif kind == "date":
        schema = {"type": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"}
    elif kind == "choice":
        schema = {"type": "string", "enum": list(field.choices)}
    elif kind in ("gid_list", "tag_list", "text_list"):
        schema = {"type": "array", "items": {"type": "string"}}
    else:
        raise ValueError(f"unsupported field kind: {kind!r}")
    if field.description:
        schema["description"] = field.description
    return schema


def _create_item_schema() -> dict[str, Any]:
    props: dict[str, Any] = {}
    for field in FIELDS:
        if field.on_create and field.name != "name":
            props[field.name] = _field_schema(field)
    props["text"] = {"type": "string", "description": "Task title."}
    props["source_id"] = {"type": "string", "description": "Optional intake source id."}
    props["register"] = {"type": "boolean", "description": "When false, skip registration."}
    props["reason"] = {"type": "string", "description": "Skip or failure reason."}
    return {
        "type": "object",
        "properties": props,
        "required": ["text"],
        "additionalProperties": False,
    }


def _update_changes_schema() -> dict[str, Any]:
    props = {
        field.name: _field_schema(field)
        for field in FIELDS
        if field.on_update
    }
    return {
        "type": "object",
        "properties": props,
        "additionalProperties": False,
    }


_DRY_RUN_PROPERTY = {
    "type": "boolean",
    "description": "When true, do not write the store.",
}


def _input_schemas() -> dict[str, dict[str, Any]]:
    list_schema = {
        "type": "object",
        "properties": {
            "project": {"type": "string", "description": "Project GID filter."},
            "status": {
                "type": "string",
                "enum": ["open", "done", "all"],
                "description": "Status filter.",
            },
            "owner": {"type": "string", "description": "Owner filter."},
            "executor": {
                "type": "string",
                "description": "Executor filter (exact match, e.g. persona:alice).",
            },
            "tag": {"type": "string", "description": "Tag filter."},
            "due_before": {
                "type": "string",
                "description": "Due before YYYY-MM-DD.",
            },
            "overdue": {
                "type": "boolean",
                "description": (
                    "Only open tasks whose due date is before today in the configured timezone."
                ),
            },
            "sort": {
                "type": "string",
                "enum": ["due", "id"],
                "description": "Sort order.",
            },
        },
        "additionalProperties": False,
    }
    show_schema = {
        "type": "object",
        "properties": {
            "gid": {"type": "string", "description": "Task GID."},
            "history": {
                "type": "integer",
                "description": "Story count (default 5).",
            },
        },
        "required": ["gid"],
        "additionalProperties": False,
    }
    tags_schema = {
        "type": "object",
        "properties": {
            "project": {"type": "string", "description": "Project GID filter."},
            "finished_since": {
                "type": "string",
                "description": "ISO instant lower bound for tag finish time.",
            },
            "finished_until": {
                "type": "string",
                "description": "ISO instant upper bound (exclusive) for tag finish time.",
            },
        },
        "additionalProperties": False,
    }
    fields_schema = {
        "type": "object",
        "properties": {},
        "additionalProperties": False,
    }
    create_schema = {
        "type": "object",
        "properties": {
            "items": {
                "type": "array",
                "items": _create_item_schema(),
                "description": "Intake items to register.",
            },
            "project": {"type": "string", "description": "Project GID."},
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tags applied to every item.",
            },
            "reference": {"type": "string", "description": "Reference text for intake."},
        },
        "required": ["items"],
        "additionalProperties": False,
    }
    update_schema = {
        "type": "object",
        "properties": {
            "gid": {"type": "string", "description": "Task GID."},
            "changes": _update_changes_schema(),
            "add_tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tags to add.",
            },
            "remove_tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tags to remove.",
            },
        },
        "required": ["gid"],
        "additionalProperties": False,
    }
    gid_note_schema = {
        "type": "object",
        "properties": {
            "gid": {"type": "string", "description": "Task GID."},
            "note": {"type": "string", "description": "Note text."},
        },
        "required": ["gid"],
        "additionalProperties": False,
    }
    gid_schema = {
        "type": "object",
        "properties": {
            "gid": {"type": "string", "description": "Task GID."},
        },
        "required": ["gid"],
        "additionalProperties": False,
    }
    comment_schema = {
        "type": "object",
        "properties": {
            "gid": {"type": "string", "description": "Task GID."},
            "text": {"type": "string", "description": "Comment text."},
        },
        "required": ["gid", "text"],
        "additionalProperties": False,
    }
    intake_seen_schema = {
        "type": "object",
        "properties": {
            "unseen": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Source IDs to filter as unseen.",
            },
        },
        "additionalProperties": False,
    }
    external_add_schema = {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "Task title."},
            "check": {"type": "string", "description": "Probe name."},
            "at": {
                "type": "string",
                "description": "Check at (YYYY-MM-DDTHH:MM).",
            },
            "in_minutes": {"type": "integer", "description": "Minutes from now."},
            "check_every": {
                "type": "integer",
                "description": "Check interval minutes (default 60).",
            },
            "check_max": {
                "type": "integer",
                "description": "Max check attempts (default 5).",
            },
            "check_window": {
                "type": "string",
                "description": "Check window HH:MM-HH:MM.",
            },
            "params": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": "Probe parameters.",
            },
            "report_to": {"type": "string", "description": "Report destination."},
            "depends_on": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Dependency gids.",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Tags.",
            },
            "project": {"type": "string", "description": "Project GID."},
        },
        "required": ["title", "check"],
        "additionalProperties": False,
    }
    return {
        "tasksmith_list": list_schema,
        "tasksmith_show": show_schema,
        "tasksmith_tags": tags_schema,
        "tasksmith_fields": fields_schema,
        "tasksmith_create": create_schema,
        "tasksmith_update": update_schema,
        "tasksmith_done": gid_note_schema,
        "tasksmith_cancel": gid_note_schema,
        "tasksmith_reopen": gid_schema,
        "tasksmith_comment": comment_schema,
        "tasksmith_approve": gid_note_schema,
        "tasksmith_intake_seen": intake_seen_schema,
        "tasksmith_external_add": external_add_schema,
    }


_INPUT_SCHEMAS: dict[str, dict[str, Any]] = _input_schemas()


def _tool_definitions() -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = []
    mcp_ops = sorted((op for op in OPERATIONS if op.mcp), key=lambda op: op.mcp or "")
    for op in mcp_ops:
        name = op.mcp
        assert name is not None
        base = _INPUT_SCHEMAS.get(name)
        if base is None:
            raise KeyError(f"missing input schema for MCP tool {name!r}")
        schema = json.loads(json.dumps(base))
        if op.kind != "read":
            props = dict(schema.setdefault("properties", {}))
            props["dry_run"] = dict(_DRY_RUN_PROPERTY)
            schema["properties"] = props
        read_only = op.kind == "read"
        tools.append(
            {
                "name": name,
                "description": op.summary,
                "inputSchema": schema,
                "annotations": {
                    "readOnlyHint": read_only,
                    "destructiveHint": (op.kind == "destructive") if not read_only else False,
                },
            }
        )
    return tools


def _usage_error(message: str) -> _CliError:
    return _CliError(
        "CLI_USAGE",
        message,
        hint=_SCHEMA_HINT,
        details={},
    )


def _error_payload(err: _CliError) -> dict[str, Any]:
    return {
        "error": {
            "code": err.code,
            "message": err.message,
            "hint": err.hint,
            "details": err.details,
        }
    }


def _command_from_tool(name: str) -> str:
    if name.startswith("tasksmith_"):
        return name[len("tasksmith_") :]
    return name


def _optional_str(arguments: dict[str, Any], key: str) -> str | None:
    if key not in arguments or arguments[key] is None:
        return None
    value = arguments[key]
    if not isinstance(value, str):
        raise _usage_error(f"{key} must be a string")
    return value


def _optional_bool(arguments: dict[str, Any], key: str) -> bool:
    if key not in arguments or arguments[key] is None:
        return False
    value = arguments[key]
    if not isinstance(value, bool):
        raise _usage_error(f"{key} must be a boolean")
    return value


def _optional_int(arguments: dict[str, Any], key: str) -> int | None:
    if key not in arguments or arguments[key] is None:
        return None
    value = arguments[key]
    if not isinstance(value, int):
        raise _usage_error(f"{key} must be an integer")
    return value


def _optional_string_list(arguments: dict[str, Any], key: str) -> list[str]:
    if key not in arguments or arguments[key] is None:
        return []
    value = arguments[key]
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise _usage_error(f"{key} must be an array of strings")
    return list(value)


def _require_gid(arguments: dict[str, Any]) -> str:
    if "gid" not in arguments:
        raise _usage_error("missing required argument: gid")
    gid = arguments["gid"]
    if not isinstance(gid, str):
        raise _usage_error("gid must be a string")
    return gid


def _invoke_tool(name: str, arguments: dict[str, Any]) -> tuple[Any, bool]:
    command = _command_from_tool(name)
    gid: str | None = None
    try:
        if name == "tasksmith_list":
            return (
                ops.list_tasks(
                    project_id=_optional_str(arguments, "project"),
                    status=arguments.get("status") or "open",
                    owner=_optional_str(arguments, "owner"),
                    tag=_optional_str(arguments, "tag"),
                    due_before=_optional_str(arguments, "due_before"),
                    overdue=_optional_bool(arguments, "overdue"),
                    sort=arguments.get("sort") or "due",
                    executor=_optional_str(arguments, "executor"),
                ),
                False,
            )

        if name == "tasksmith_show":
            gid = _require_gid(arguments)
            history = arguments.get("history", 5)
            if not isinstance(history, int):
                raise _usage_error("history must be an integer")
            return ops.show(gid, history=history), False

        if name == "tasksmith_tags":
            groups = summarize(
                task_store().list_tasks(_optional_str(arguments, "project"))
            )
            groups = _filter_tag_groups(
                groups,
                _optional_str(arguments, "finished_since"),
                _optional_str(arguments, "finished_until"),
            )
            return [asdict(g) for g in groups], False

        if name == "tasksmith_fields":
            return _field_rows(), False

        if name == "tasksmith_create":
            if "items" not in arguments:
                raise _usage_error("missing required argument: items")
            items = arguments["items"]
            if not isinstance(items, list):
                raise _usage_error("items must be an array")
            dry_run = _optional_bool(arguments, "dry_run")
            tags = _optional_string_list(arguments, "tags")
            result = register_items(
                items,
                project_id=_optional_str(arguments, "project"),
                tags=tags,
                store=task_store(),
                reference=_optional_str(arguments, "reference"),
                dry_run=dry_run,
            )
            payload = result_payload(
                result, store=task_store(), dry_run=dry_run
            )
            is_error = bool(result.failed)
            return payload, is_error

        if name == "tasksmith_update":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            changes_raw = arguments.get("changes") or {}
            if not isinstance(changes_raw, dict):
                raise _usage_error("changes must be an object")
            changes = dict(changes_raw)
            add_tags = _optional_string_list(arguments, "add_tags")
            remove_tags = _optional_string_list(arguments, "remove_tags")
            _validate_update_field_keys(list(changes.keys()))
            if "due_on" in changes:
                changes["due_on"] = parse_due_on_value(changes["due_on"])
            if not changes and not add_tags and not remove_tags:
                raise _usage_error("update requires at least one change")
            if dry_run:
                preview = ops.preview_update(
                    gid,
                    changes,
                    add_tags=add_tags,
                    remove_tags=remove_tags,
                )
                return (
                    {
                        "dry_run": True,
                        "gid": gid,
                        "changes": changes,
                        **preview,
                    },
                    False,
                )
            return (
                ops.update(
                    gid,
                    changes,
                    add_tags=add_tags,
                    remove_tags=remove_tags,
                ),
                False,
            )

        if name == "tasksmith_done":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            note = _optional_str(arguments, "note") or ""
            if dry_run:
                task_store().get_task(gid)
                return {"dry_run": True, "gid": gid, "command": "done"}, False
            return ops.done(gid, note=note), False

        if name == "tasksmith_cancel":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            note = _optional_str(arguments, "note") or ""
            if dry_run:
                task_store().get_task(gid)
                return {"dry_run": True, "gid": gid, "command": "cancel"}, False
            return ops.cancel(gid, note=note), False

        if name == "tasksmith_reopen":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            if dry_run:
                task_store().get_task(gid)
                return {"dry_run": True, "gid": gid, "command": "reopen"}, False
            return ops.reopen(gid), False

        if name == "tasksmith_approve":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            note = _optional_str(arguments, "note") or ""
            if dry_run:
                task_store().get_task(gid)
                return {"dry_run": True, "gid": gid, "command": "approve"}, False
            return ops.approve(gid, note=note), False

        if name == "tasksmith_intake_seen":
            from tasksmith import intake as intake_mod

            unseen_ids = _optional_string_list(arguments, "unseen")
            if unseen_ids:
                return intake_mod.unseen(unseen_ids), False
            return {"count": len(intake_mod.seen_ids())}, False

        if name == "tasksmith_external_add":
            if "title" not in arguments or not isinstance(arguments["title"], str):
                raise _usage_error("missing required argument: title")
            if "check" not in arguments or not isinstance(arguments["check"], str):
                raise _usage_error("missing required argument: check")
            params_raw = arguments.get("params")
            params = None
            if params_raw is not None:
                if not isinstance(params_raw, dict) or not all(
                    isinstance(v, str) for v in params_raw.values()
                ):
                    raise _usage_error("params must be an object of strings")
                params = dict(params_raw)
            check_every = arguments.get("check_every", 60)
            check_max = arguments.get("check_max", 5)
            if not isinstance(check_every, int):
                raise _usage_error("check_every must be an integer")
            if not isinstance(check_max, int):
                raise _usage_error("check_max must be an integer")
            dry_run = _optional_bool(arguments, "dry_run")
            return (
                ops.external_add(
                    title=arguments["title"],
                    check=arguments["check"],
                    at=_optional_str(arguments, "at"),
                    in_minutes=_optional_int(arguments, "in_minutes"),
                    check_every=check_every,
                    check_max=check_max,
                    check_window=_optional_str(arguments, "check_window"),
                    params=params,
                    report_to=_optional_str(arguments, "report_to"),
                    depends_on=_optional_string_list(arguments, "depends_on") or None,
                    tags=_optional_string_list(arguments, "tags") or None,
                    project_id=_optional_str(arguments, "project"),
                    dry_run=dry_run,
                ),
                False,
            )

        if name == "tasksmith_comment":
            gid = _require_gid(arguments)
            dry_run = _optional_bool(arguments, "dry_run")
            if "text" not in arguments:
                raise _usage_error("missing required argument: text")
            text = arguments["text"]
            if not isinstance(text, str):
                raise _usage_error("text must be a string")
            if dry_run:
                task_store().get_task(gid)
                return {"dry_run": True, "gid": gid}, False
            ops.comment(gid, text)
            return {"gid": gid}, False

        raise _usage_error(f"unknown tool: {name}")
    except Exception as exc:
        err = _error_from_exception(exc, command=command, gid=gid)
        return _error_payload(err), True


def _handle_tools_call(msg_id: Any, params: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    if not isinstance(name, str) or not name:
        return _jsonrpc_error(msg_id, -32602, "Invalid params: name is required")

    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        return _jsonrpc_error(msg_id, -32602, "Invalid params: arguments must be an object")

    if name not in _MCP_TOOL_NAMES:
        return _jsonrpc_error(msg_id, -32602, f"Unknown tool: {name}")

    try:
        structured, is_error = _invoke_tool(name, arguments)
    except Exception as exc:
        return _jsonrpc_error(msg_id, -32603, str(exc))

    payload = json.dumps(structured, ensure_ascii=False)
    return _jsonrpc_result(
        msg_id,
        {
            "content": [{"type": "text", "text": payload}],
            "isError": is_error,
        },
    )


def _jsonrpc_result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": JSONRPC_VERSION, "id": msg_id, "result": result}


def _jsonrpc_error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": JSONRPC_VERSION,
        "id": msg_id,
        "error": {"code": code, "message": message},
    }


def _handle_message(message: dict[str, Any]) -> dict[str, Any] | None:
    if message.get("jsonrpc") != JSONRPC_VERSION:
        return _jsonrpc_error(message.get("id"), -32600, "Invalid Request")

    method = message.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_error(message.get("id"), -32600, "Invalid Request")

    msg_id = message.get("id")
    is_notification = "id" not in message

    if method == "notifications/initialized":
        return None

    if is_notification:
        return None

    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _jsonrpc_error(msg_id, -32600, "Invalid Request")

    if method == "initialize":
        return _jsonrpc_result(
            msg_id,
            {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "tasksmith", "version": __version__},
                "instructions": _INSTRUCTIONS,
            },
        )
    if method == "ping":
        return _jsonrpc_result(msg_id, {})
    if method == "tools/list":
        return _jsonrpc_result(msg_id, {"tools": _tool_definitions()})
    if method == "tools/call":
        return _handle_tools_call(msg_id, params)
    return _jsonrpc_error(msg_id, -32601, f"Method not found: {method}")


def serve(stdin: IO[str], stdout: IO[str]) -> None:
    """Read newline-delimited JSON-RPC requests until EOF."""
    for raw_line in stdin:
        line = raw_line.strip()
        if not line:
            continue
        msg_id: Any = None
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            stdout.write(
                json.dumps(_jsonrpc_error(None, -32700, "Parse error"), ensure_ascii=False)
                + "\n"
            )
            stdout.flush()
            continue

        if isinstance(message, dict):
            msg_id = message.get("id")

        try:
            response = (
                _handle_message(message)
                if isinstance(message, dict)
                else _jsonrpc_error(msg_id, -32600, "Invalid Request")
            )
        except Exception as exc:
            response = _jsonrpc_error(msg_id, -32603, str(exc))

        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
