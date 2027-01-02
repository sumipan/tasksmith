"""Unified task field definitions for intake, update, and show."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import cast

from tasksmith._dates import format_timestamp
from tasksmith.body import (
    is_controlled_notes,
    parse_meta_field,
    parse_sections,
    remove_meta_field,
    replace_editable_sections,
    serialize_sections,
    set_start_on,
    update_meta_field,
)
from tasksmith.errors import TasksmithError
from tasksmith.execution import parse_executor
from tasksmith.external import parse_check_at
from tasksmith.model import FLOW_DAG, FLOW_PERSONAL, OwnerType
from tasksmith.reconcile import body_depends_on
from tasksmith.store import TaskNotFoundError, TaskStore
from tasksmith.tags import parse_tags, set_tags

__all__ = ["FIELDS", "Field", "FieldValueError", "apply", "read", "validate"]


class FieldValueError(TasksmithError, ValueError):
    """A wrong task field value."""

    code = "INVALID_VALUE"


_OWNER_HINT = f"pass owner={OwnerType.AI.value} or owner={OwnerType.HUMAN.value}"
_NOT_BEFORE_HINT = (
    "pass not_before as a local time in YYYY-MM-DDTHH:MM form, such as 2026-01-31T09:00, "
    "optionally with Z or +HH:MM; pass an empty value to clear it"
)
_DEPENDS_ON_HINT = "pass depends_on as a comma-separated list of task ids"
_TASK_ID_HINT = "run 'tasksmith list' to find task ids"
_LOCATION_HINT = "pass location as one line of text"
_EXECUTOR_HINT = (
    "pass executor as <kind>:<name>, such as skill:review; "
    "see 'tasksmith fields' for the kinds"
)
_TAGS_HINT = "pass tags as a list of names without commas or line breaks"
_BODY_HINT = (
    "the task body is not in the fixed format; run 'tasksmith show <gid>' to inspect it"
)
_FLOW_HINT = f"pass flow={FLOW_DAG} or flow={FLOW_PERSONAL}"
_EXTERNAL_FLOW_HINT = "EXTERNAL tasks keep flow dag; cancel the task and add a new one instead"
_EXTERNAL_OWNER_HINT = "EXTERNAL tasks keep their owner; cancel the task and add a new one instead"
_META_FIELD_HINT = "see 'tasksmith fields'"
_NAME_HINT = "pass name as non-empty text"
_SECTION_HINT = "pass section as non-empty text"
_DUE_ON_EMPTY_HINT = "pass due_on as non-empty text"
_PARENT_HINT = "pass parent as a task id"

_SECTION_FIELDS = frozenset(
    {"objective", "deliverables", "procedure", "acceptance", "judgments", "references"}
)


def _read_depends_on(task: dict) -> list[str]:
    return body_depends_on(task.get("body"))


def _norm_depends_on(value: object, store: TaskStore) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, Sequence) and not isinstance(value, str):
        parts = [str(p).strip() for p in value if str(p).strip()]
    else:
        raise FieldValueError(f"invalid depends_on: {value!r}", hint=_DEPENDS_ON_HINT)
    for gid in parts:
        try:
            store.get_task(gid)
        except TaskNotFoundError as exc:
            raise FieldValueError(
                f"depends_on task not found: {gid}", hint=_TASK_ID_HINT
            ) from exc
    return parts


def _norm_owner(value: object) -> str:
    if not isinstance(value, str):
        raise FieldValueError(f"invalid owner: {value!r}", hint=_OWNER_HINT)
    text = value.strip()
    if text not in (OwnerType.HUMAN.value, OwnerType.AI.value):
        raise FieldValueError(f"invalid owner: {value!r}", hint=_OWNER_HINT)
    return text


def _norm_flow(value: object) -> str:
    if not isinstance(value, str):
        raise FieldValueError(f"invalid flow: {value!r}", hint=_FLOW_HINT)
    text = value.strip()
    if text not in (FLOW_DAG, FLOW_PERSONAL):
        raise FieldValueError(f"invalid flow: {value!r}", hint=_FLOW_HINT)
    return text


def _norm_not_before(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise FieldValueError(f"invalid not_before: {value!r}", hint=_NOT_BEFORE_HINT)
    try:
        return format_timestamp(parse_check_at(value))
    except ValueError:
        raise FieldValueError(
            f"invalid not_before: {value!r}", hint=_NOT_BEFORE_HINT
        ) from None


def _norm_location(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise FieldValueError(f"invalid location: {value!r}", hint=_LOCATION_HINT)
    text = value.strip()
    if not text:
        return None
    if "\n" in text or "\r" in text:
        raise FieldValueError(f"invalid location: {value!r}", hint=_LOCATION_HINT)
    return text


def _norm_executor(value: object) -> str | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise FieldValueError(f"invalid executor: {value!r}", hint=_EXECUTOR_HINT)
    text = value.strip()
    if not text:
        return None
    if parse_executor(text) is None:
        raise FieldValueError(f"invalid executor: {value!r}", hint=_EXECUTOR_HINT)
    return text


def _norm_tags(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raise FieldValueError(f"invalid tags: {value!r}", hint=_TAGS_HINT)
    if not isinstance(value, Sequence):
        raise FieldValueError(f"invalid tags: {value!r}", hint=_TAGS_HINT)
    out: list[str] = []
    seen: set[str] = set()
    for raw in value:
        if not isinstance(raw, str):
            raise FieldValueError(f"invalid tag name: {raw!r}", hint=_TAGS_HINT)
        name = raw.strip()
        if not name:
            raise FieldValueError("tag name must not be empty", hint=_TAGS_HINT)
        if "," in name or "\n" in name or "\r" in name:
            raise FieldValueError(f"invalid tag name: {raw!r}", hint=_TAGS_HINT)
        if name not in seen:
            seen.add(name)
            out.append(name)
    return out


def _norm_section_text(value: object, field: str) -> str | list[str]:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if field in ("acceptance", "deliverables") and isinstance(value, Sequence):
        return [str(x) for x in value]
    shape = "text or a list of strings" if field in ("acceptance", "deliverables") else "text"
    raise FieldValueError(f"invalid {field}: {value!r}", hint=f"pass {field} as {shape}")


@dataclass(frozen=True)
class Field:
    name: str
    on_create: bool
    on_update: bool
    location: str  # store | meta | section
    kind: str
    choices: tuple[str, ...] = ()
    description: str = ""


FIELDS: tuple[Field, ...] = (
    Field(
        "name",
        True,
        True,
        "store",
        "string",
        (),
        "Task title.",
    ),
    Field(
        "due_on",
        True,
        True,
        "store",
        "date",
        (),
        "Due date (YYYY-MM-DD).",
    ),
    Field(
        "section",
        True,
        True,
        "store",
        "string",
        (),
        "Section identifier for grouping.",
    ),
    Field(
        "owner",
        True,
        True,
        "meta",
        "choice",
        (OwnerType.HUMAN.value, OwnerType.AI.value),
        "Who owns the task (human or AI).",
    ),
    Field(
        "flow",
        True,
        True,
        "meta",
        "choice",
        (FLOW_DAG, FLOW_PERSONAL),
        "Graph flow: dag (tick requests and starts the node when its dependencies are done) "
        "or personal. Default: personal for HUMAN, dag otherwise; an owner change resets it "
        "unless flow is passed in the same call.",
    ),
    Field(
        "executor",
        True,
        True,
        "meta",
        "string",
        (),
        "Executor route `<kind>:<name>`; see `executors` on this row for allowed values.",
    ),
    Field(
        "depends_on",
        True,
        True,
        "meta",
        "gid_list",
        (),
        "Comma-separated task gids this task depends on.",
    ),
    Field(
        "start_on",
        True,
        True,
        "meta",
        "date",
        (),
        (
            "Earliest start date (YYYY-MM-DD). Tick will not start an AI node before this date, "
            "compared with the current date in Settings.timezone. Empty string removes it."
        ),
    ),
    Field(
        "not_before",
        True,
        True,
        "meta",
        "string",
        (),
        (
            "Earliest start datetime (YYYY-MM-DDTHH:MM; timezone optional). "
            "Tick will not start the node before this time. Empty string removes it."
        ),
    ),
    Field(
        "location",
        True,
        True,
        "meta",
        "string",
        (),
        "Place id (e.g. office, home). Empty string removes it.",
    ),
    Field(
        "tags",
        True,
        True,
        "meta",
        "tag_list",
        (),
        "Labels; on update use --add-tag / --remove-tag instead of --set.",
    ),
    Field(
        "objective",
        True,
        True,
        "section",
        "text",
        (),
        "Objective section text.",
    ),
    Field(
        "deliverables",
        True,
        True,
        "section",
        "text_list",
        (),
        "Deliverables checklist items.",
    ),
    Field(
        "procedure",
        True,
        True,
        "section",
        "text",
        (),
        "Procedure section text.",
    ),
    Field(
        "acceptance",
        True,
        True,
        "section",
        "text_list",
        (),
        "Acceptance criteria checklist items.",
    ),
    Field(
        "judgments",
        True,
        True,
        "section",
        "text",
        (),
        "Judgments section text.",
    ),
    Field(
        "references",
        True,
        True,
        "section",
        "text",
        (),
        "References section text.",
    ),
    Field(
        "parent",
        True,
        False,
        "store",
        "gid",
        (),
        "Parent task gid (create only).",
    ),
)

_FIELD_BY_NAME = {f.name: f for f in FIELDS}
_CREATE_NAMES = {f.name for f in FIELDS if f.on_create}
_UPDATE_NAMES = {f.name for f in FIELDS if f.on_update}


def _names_hint(for_create: bool) -> str:
    if for_create:
        names = ", ".join(f.name for f in FIELDS if f.on_create)
        return f"creatable fields: {names}; see 'tasksmith fields'"
    names = ", ".join(f.name for f in FIELDS if f.on_update)
    return f"updatable fields: {names}; see 'tasksmith fields'"


def validate(
    values: Mapping[str, object],
    *,
    for_create: bool,
    store: TaskStore,
) -> dict[str, object]:
    allowed = _CREATE_NAMES if for_create else _UPDATE_NAMES
    unknown = sorted(k for k in values if k not in _FIELD_BY_NAME)
    if unknown:
        raise FieldValueError(f"unknown fields: {', '.join(unknown)}", hint=_names_hint(for_create))
    disallowed = sorted(k for k in values if k not in allowed)
    if disallowed:
        mode = "create" if for_create else "update"
        raise FieldValueError(
            f"fields not allowed on {mode}: {', '.join(disallowed)}", hint=_names_hint(for_create)
        )

    out: dict[str, object] = {}
    for key, raw in values.items():
        if key == "name":
            if not isinstance(raw, str) or not raw.strip():
                raise FieldValueError("name must be a non-empty string", hint=_NAME_HINT)
            out["name"] = raw.strip()
        elif key == "due_on":
            if raw is None or raw == "":
                if for_create:
                    continue
                raise FieldValueError("due_on must not be empty", hint=_DUE_ON_EMPTY_HINT)
            from tasksmith.intake import parse_due_on

            out["due_on"] = parse_due_on(raw)
        elif key == "section":
            if not isinstance(raw, str) or not raw.strip():
                raise FieldValueError("section must be a non-empty string", hint=_SECTION_HINT)
            out["section"] = raw.strip()
        elif key == "owner":
            out["owner"] = _norm_owner(raw)
        elif key == "flow":
            out["flow"] = _norm_flow(raw)
        elif key == "executor":
            out["executor"] = _norm_executor(raw)
        elif key == "depends_on":
            out["depends_on"] = _norm_depends_on(raw, store)
        elif key == "start_on":
            if raw is None or raw == "":
                out["start_on"] = None
            else:
                from tasksmith.intake import parse_due_on

                out["start_on"] = parse_due_on(raw)
        elif key == "not_before":
            out["not_before"] = _norm_not_before(raw)
        elif key == "location":
            out["location"] = _norm_location(raw)
        elif key == "tags":
            out["tags"] = _norm_tags(raw)
        elif key == "parent":
            if not isinstance(raw, str) or not raw.strip():
                raise FieldValueError(f"invalid parent: {raw!r}", hint=_PARENT_HINT)
            parent_gid = raw.strip()
            try:
                store.get_task(parent_gid)
            except TaskNotFoundError as exc:
                raise FieldValueError(
                    f"parent task not found: {parent_gid}", hint=_TASK_ID_HINT
                ) from exc
            out["parent"] = parent_gid
        elif key in _SECTION_FIELDS:
            out[key] = _norm_section_text(raw, key)
        else:
            raise FieldValueError(f"unknown field: {key}", hint=_names_hint(for_create))
    return out


def _apply_meta(body: str, key: str, value: object) -> str:
    if key == "owner":
        assert isinstance(value, str)
        sections = parse_sections(body)
        if sections is None:
            raise FieldValueError("body is not controlled", hint=_BODY_HINT)
        current = parse_meta_field(sections, "owner")
        if current == OwnerType.EXTERNAL.value and value != OwnerType.EXTERNAL.value:
            raise FieldValueError(
                "cannot change owner on EXTERNAL tasks", hint=_EXTERNAL_OWNER_HINT
            )
        current_flow = parse_meta_field(sections, "flow")
        body = update_meta_field(body, "owner", value)
        if value == current and current_flow is not None:
            return body
        flow = FLOW_PERSONAL if value == OwnerType.HUMAN.value else FLOW_DAG
        return update_meta_field(body, "flow", flow, create=True)
    if key == "flow":
        assert isinstance(value, str)
        sections = parse_sections(body)
        if sections is None:
            raise FieldValueError("body is not controlled", hint=_BODY_HINT)
        if (
            parse_meta_field(sections, "owner") == OwnerType.EXTERNAL.value
            and value != parse_meta_field(sections, "flow")
        ):
            raise FieldValueError(
                "cannot change flow on EXTERNAL tasks", hint=_EXTERNAL_FLOW_HINT
            )
        return update_meta_field(body, "flow", value)
    if key == "executor":
        if value is None or value == "":
            return update_meta_field(body, "executor", "", create=True)
        return update_meta_field(body, "executor", str(value), create=True)
    if key == "depends_on":
        assert isinstance(value, list)
        if not value:
            return remove_meta_field(body, "depends_on")
        joined = ", ".join(value)
        return update_meta_field(body, "depends_on", joined, create=True)
    if key == "start_on":
        return set_start_on(body, value if value else None)  # type: ignore[arg-type]
    if key in ("location", "not_before"):
        if value is None:
            return remove_meta_field(body, key)
        assert isinstance(value, str)
        return update_meta_field(body, key, value, create=True)
    if key == "tags":
        assert isinstance(value, list)
        return set_tags(body, value)
    raise FieldValueError(f"not a meta field: {key}", hint=_META_FIELD_HINT)


def _apply_section(body: str, key: str, value: object) -> str:
    if value is None or value == "":
        sections = parse_sections(body)
        if sections is None:
            raise FieldValueError("body is not controlled", hint=_BODY_HINT)
        sections[key] = ""
        return serialize_sections(sections)
    if key == "acceptance":
        return replace_editable_sections(body, acceptance=cast("str | Sequence[str]", value))
    if key == "deliverables":
        return replace_editable_sections(body, deliverables=cast("str | Sequence[str]", value))
    sections = parse_sections(body)
    if sections is None:
        raise FieldValueError("body is not controlled", hint=_BODY_HINT)
    sections[key] = str(value).strip() if isinstance(value, str) else str(value)
    return serialize_sections(sections)


def apply(body: str, values: Mapping[str, object]) -> tuple[str, dict[str, object]]:
    if not is_controlled_notes(body):
        raise FieldValueError("body is not controlled", hint=_BODY_HINT)
    store_args: dict[str, object] = {}
    updated = body
    ordered = [k for k in values if k != "flow"] + (["flow"] if "flow" in values else [])
    for key in ordered:
        value = values[key]
        field = _FIELD_BY_NAME.get(key)
        if field is None or key == "parent":
            continue
        if field.location == "store":
            if key == "section":
                store_args["section_gid"] = value
            elif key in ("name", "due_on"):
                store_args[key] = value
        elif field.location == "meta":
            updated = _apply_meta(updated, key, value)
        elif field.location == "section":
            updated = _apply_section(updated, key, value)
    return updated, store_args


def _strip_checklist_item(line: str) -> str:
    import re

    return re.sub(r"^\[( |x|X)\]\s*", "", (line or "").strip()).strip()


def _read_section(task: dict, sid: str) -> object:
    body = task.get("body") or ""
    sections = parse_sections(body) if body else None
    if sections is None:
        return "" if sid not in ("acceptance", "deliverables") else []
    text = sections.get(sid) or ""
    if sid in ("acceptance", "deliverables"):
        from tasksmith.body import section_items
        from tasksmith.language import language

        items = [_strip_checklist_item(item) for item in section_items(text)]
        if sid == "acceptance":
            placeholder = language().messages["body_format.checklist_empty"]
            if len(items) == 1 and items[0] == placeholder:
                return []
        return items
    return text


def read(task: dict) -> dict[str, object]:
    body = task.get("body") or ""
    sections = parse_sections(body) if body else None
    parent = task.get("parent")
    parent_gid = parent.get("gid") if isinstance(parent, dict) else None
    out: dict[str, object] = {
        "name": task.get("name", ""),
        "due_on": task.get("due_on"),
        "section": task.get("section_gid"),
        "parent": parent_gid,
        "depends_on": _read_depends_on(task),
        "tags": parse_tags(body),
    }
    if sections is not None:
        out["owner"] = parse_meta_field(sections, "owner")
        out["flow"] = parse_meta_field(sections, "flow")
        exec_raw = parse_meta_field(sections, "executor")
        out["executor"] = exec_raw or None
        from tasksmith.body import parse_start_on

        out["start_on"] = parse_start_on(body)
        out["not_before"] = parse_meta_field(sections, "not_before")
        out["location"] = parse_meta_field(sections, "location")
    else:
        out["owner"] = None
        out["flow"] = None
        out["executor"] = None
        out["start_on"] = None
        out["not_before"] = None
        out["location"] = None
    for sid in _SECTION_FIELDS:
        out[sid] = _read_section(task, sid)
    return out
