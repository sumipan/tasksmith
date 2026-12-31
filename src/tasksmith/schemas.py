"""Bundled JSON Schemas (draft 2020-12) for hand-written input files."""

from __future__ import annotations

from typing import Any

from tasksmith._dates import DATE_PATTERN
from tasksmith.errors import InvalidValueError, TasksmithError
from tasksmith.fields import FIELDS, Field
from tasksmith.sections import ALLOWED_KEYS, ALLOWED_TOP_LEVEL_KEYS
from tasksmith.settings import HHMM_PATTERN, SETTINGS_FILE_KEYS

__all__ = ["SCHEMA_NAMES", "field_schema", "get_schema", "intake_item_schema"]

_DRAFT = "https://json-schema.org/draft/2020-12/schema"

SCHEMA_NAMES: tuple[str, ...] = ("intake-items", "sections", "settings")


def field_schema(field: Field) -> dict[str, Any]:
    kind = field.kind
    if kind in ("string", "gid", "text"):
        schema: dict[str, Any] = {"type": "string"}
    elif kind == "date":
        schema = {"type": "string", "pattern": DATE_PATTERN}
    elif kind == "choice":
        schema = {"type": "string", "enum": list(field.choices)}
    elif kind in ("gid_list", "tag_list", "text_list"):
        schema = {"type": "array", "items": {"type": "string"}}
    else:
        raise TasksmithError(
            f"unsupported field kind: {kind!r}",
            hint="this is a bug in tasksmith; please report it",
        )
    if field.description:
        schema["description"] = field.description
    return schema


def intake_item_schema(*, include_name: bool = True) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for field in FIELDS:
        if field.on_create and (include_name or field.name != "name"):
            props[field.name] = field_schema(field)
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


_SECTION_PROPERTY_SCHEMAS: dict[str, dict[str, Any]] = {
    "id": {"type": "string", "description": "Section id."},
    "gid": {"type": "string", "description": "Section GID; must be unique."},
    "name": {"type": "string", "description": "Section name."},
    "description": {"type": "string", "description": "Section description."},
    "default": {
        "type": "boolean",
        "description": "Fallback section; exactly one section must set this to true.",
    },
    "keywords": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Keywords that select this section.",
    },
    "patterns": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Regular expressions that select this section.",
    },
}

_IS_DEFAULT: dict[str, Any] = {
    "properties": {"default": {"const": True}},
    "required": ["default"],
}


def _sections_schema() -> dict[str, Any]:
    top_props: dict[str, Any] = {
        "version": {"type": "integer", "description": "Config version."},
        "project_gid": {"type": "string", "description": "Project GID."},
        "sections": {
            "type": "array",
            "description": "Sections in match order; exactly one has default true.",
            "items": {
                "type": "object",
                "properties": {k: dict(_SECTION_PROPERTY_SCHEMAS[k]) for k in sorted(ALLOWED_KEYS)},
                "additionalProperties": False,
                "if": {"not": _IS_DEFAULT},
                "then": {
                    "anyOf": [
                        {"required": ["keywords"], "properties": {"keywords": {"minItems": 1}}},
                        {"required": ["patterns"], "properties": {"patterns": {"minItems": 1}}},
                    ]
                },
            },
            "contains": _IS_DEFAULT,
            "minContains": 1,
            "maxContains": 1,
        },
    }
    return {
        "$schema": _DRAFT,
        "title": "tasksmith sections file",
        "description": (
            "Section classification config passed with --sections-file. "
            "Rules JSON Schema cannot express: each gid must be unique, every pattern "
            "must compile as a Python regular expression, and keywords that are blank "
            "after stripping count as empty."
        ),
        "type": "object",
        "properties": {k: top_props[k] for k in sorted(ALLOWED_TOP_LEVEL_KEYS)},
        "required": ["sections"],
        "additionalProperties": False,
        "examples": [
            {
                "version": 1,
                "sections": [
                    {"id": "bugs", "gid": "100", "name": "Bugs", "keywords": ["bug", "crash"]},
                    {"id": "other", "gid": "200", "name": "Other", "default": True},
                ],
            }
        ],
    }


def _intake_items_schema() -> dict[str, Any]:
    return {
        "$schema": _DRAFT,
        "title": "tasksmith intake items file",
        "description": "JSON array of intake items passed with 'tasksmith intake --items'.",
        "type": "array",
        "items": intake_item_schema(),
        "examples": [
            [
                {"text": "Review the release notes"},
                {"text": "Rotate the API key", "source_id": "ticket-1", "register": True},
            ]
        ],
    }


_SETTINGS_PROPERTY_SCHEMAS: dict[str, dict[str, Any]] = {
    "state_dir": {
        "type": "string",
        "minLength": 1,
        "description": "Directory for pending.json, metrics.jsonl, digest.json, intake-seen.jsonl.",
    },
    "project_id": {"type": ["string", "null"], "description": "Default project id (may be null locally)."},
    "request_channel_id": {"type": ["string", "null"], "description": "Channel id for human requests."},
    "timezone": {
        "type": "string",
        "description": "IANA zone for local timestamps and external scheduling (default UTC).",
    },
    "remind_after_hours": {
        "type": "integer",
        "minimum": 1,
        "description": "First human reminder threshold in hours (default 24).",
    },
    "remind_max_count": {
        "type": "integer",
        "minimum": 0,
        "description": "Max reminders per wait (default 3).",
    },
    "review_daily_cap": {
        "type": "integer",
        "minimum": 0,
        "description": "Max review requests sent per day (default 3).",
    },
    "quiet_hours": {
        "type": ["array", "null"],
        "items": {"type": "string", "pattern": HHMM_PATTERN},
        "minItems": 2,
        "maxItems": 2,
        "description": "Start and end HH:MM pair in the time zone, or null.",
    },
    "digest_at": {
        "type": ["string", "null"],
        "pattern": HHMM_PATTERN,
        "description": "Earliest local HH:MM for the daily review digest, or null.",
    },
}


def _settings_schema() -> dict[str, Any]:
    return {
        "$schema": _DRAFT,
        "title": "tasksmith settings file",
        "description": (
            "JSON settings file read by tasksmith.settings.load_settings_file. "
            "Rules JSON Schema cannot express: the time zone name must be one zoneinfo loads; "
            "state_dir must be given either in the file or by the state_dir keyword, not both; "
            "a relative state_dir is resolved against the directory of the file; "
            "executor_exists, executor_kinds, probes and sections are keyword arguments of "
            "load_settings_file, not file keys."
        ),
        "type": "object",
        "properties": {k: _SETTINGS_PROPERTY_SCHEMAS[k] for k in SETTINGS_FILE_KEYS},
        "additionalProperties": False,
        "examples": [
            {
                "state_dir": ".tasks/state",
                "project_id": "1200000000000000",
                "timezone": "Asia/Tokyo",
                "quiet_hours": ["22:00", "08:00"],
                "digest_at": "09:00",
                "review_daily_cap": 5,
            }
        ],
    }


def get_schema(name: str) -> dict[str, Any]:
    if name == "settings":
        return _settings_schema()
    if name == "sections":
        return _sections_schema()
    if name == "intake-items":
        return _intake_items_schema()
    raise InvalidValueError(
        f"unknown schema: {name!r}",
        hint=f"available schemas: {', '.join(SCHEMA_NAMES)}",
    )
