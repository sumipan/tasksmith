"""Register tasks from a list of line items with shared tags."""

from __future__ import annotations

import contextlib
import difflib
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from tasksmith._dates import DATE_RE, parse_date, parse_timestamp
from tasksmith._filelock import seen_lock
from tasksmith.body import build_controlled_notes, task_state
from tasksmith.errors import TasksmithError
from tasksmith.events import utc_now_iso
from tasksmith.fields import FIELDS, apply, validate
from tasksmith.model import FLOW_DAG, FLOW_PERSONAL, OwnerType, PipelineState
from tasksmith.settings import settings
from tasksmith.store import TaskStore, TaskStoreError
from tasksmith.tags import parse_tags, set_tags

__all__ = [
    "IntakeInputError",
    "IntakeResult",
    "mark_seen",
    "parse_due_on",
    "register_items",
    "result_payload",
    "seen_ids",
    "unseen",
    "seen_lock",
]



class IntakeInputError(TasksmithError, ValueError):
    """Invalid intake input: a malformed date, a broken seen-ledger line, or bad arguments."""

    code = "INVALID_VALUE"


_DUE_ON_HINT = "pass a calendar date in YYYY-MM-DD form, such as 2026-01-31"
_MARK_SEEN_OUTCOME_HINT = (
    "pass outcome='not_registered' or outcome='duplicate'; "
    "created records are written by register_items"
)

_INTAKE_NOTE_REVIEW = (
    "New tasks start in REVIEW; an AI task with no design violations and no judgments "
    "moves to READY on the next tick, anything else waits for a human."
)

_VALID_OUTCOMES = frozenset({"created", "duplicate", "not_registered"})
_CREATE_FIELD_NAMES = {f.name for f in FIELDS if f.on_create}
_KNOWN_ITEM_KEYS = _CREATE_FIELD_NAMES | frozenset(
    {"text", "register", "reason", "source_id"}
)


@dataclass(frozen=True)
class _ItemFailure:
    error: str
    code: str
    hint: str


def _failure_from_exc(exc: Exception) -> _ItemFailure:
    if isinstance(exc, TasksmithError):
        return _ItemFailure(str(exc), exc.code, exc.hint or "")
    return _ItemFailure(str(exc), "INVALID_VALUE", "")


def _failed_row(text: str, failure: _ItemFailure) -> dict:
    return {
        "text": text,
        "error": failure.error,
        "code": failure.code,
        "hint": failure.hint,
    }


def _unknown_keys_hint(unknown: list[str]) -> str:
    known = sorted(_KNOWN_ITEM_KEYS)
    parts = []
    for key in unknown:
        matches = difflib.get_close_matches(key, known, n=3, cutoff=0.6)
        if matches:
            parts.append(f"{key} -> {', '.join(matches)}")
    if parts:
        return (
            f"did you mean: {'; '.join(parts)}; "
            "see 'tasksmith schema show intake-items'"
        )
    return f"accepted keys: {', '.join(known)}"


def _validate_item(item: object) -> tuple[dict | None, _ItemFailure | None]:
    if not isinstance(item, dict):
        return None, _ItemFailure(
            "item must be a JSON object",
            "INVALID_VALUE",
            "pass each item as a JSON object with a text key",
        )
    unknown = sorted(k for k in item if k not in _KNOWN_ITEM_KEYS)
    if unknown:
        return None, _ItemFailure(
            f"unknown keys: {', '.join(unknown)}",
            "INVALID_VALUE",
            _unknown_keys_hint(unknown),
        )
    if not isinstance(item.get("text"), str):
        return None, _ItemFailure(
            "text must be a string", "INVALID_VALUE", "pass text as a string"
        )
    if "register" in item and not isinstance(item.get("register"), bool):
        return None, _ItemFailure(
            "register must be a boolean",
            "INVALID_VALUE",
            "pass register as true or false",
        )
    return item, None


def parse_due_on(value: object) -> str:
    """Return value unchanged if it is a real YYYY-MM-DD date; else raise IntakeInputError (a ValueError)."""
    if not isinstance(value, str) or not DATE_RE.match(value):
        raise IntakeInputError(
            f"invalid due_on: {value!r} (expected YYYY-MM-DD)", hint=_DUE_ON_HINT
        )
    try:
        parse_date(value)
    except ValueError as exc:
        raise IntakeInputError(
            f"invalid due_on: {value!r} (expected YYYY-MM-DD)", hint=_DUE_ON_HINT
        ) from exc
    return value


@dataclass
class IntakeResult:
    created: list[str]
    skipped: list[dict]
    failed: list[dict]
    _duplicate_gids: dict[str, str] = field(default_factory=dict, repr=False, compare=False)


def _resolve_seen_path(path: Path | None) -> Path:
    if path is not None:
        return path
    return settings().state_dir / "intake-seen.jsonl"


def _parse_record_line(line: str, line_no: int, seen_path: Path) -> dict:
    hint = f"fix or remove line {line_no} of {seen_path}"
    try:
        raw = json.loads(line)
    except json.JSONDecodeError as exc:
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: invalid JSON: {exc}", hint=hint) from exc
    if not isinstance(raw, dict):
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: expected JSON object", hint=hint)
    for key in ("source_id", "outcome", "task_gid", "at"):
        if key not in raw:
            raise IntakeInputError(f"intake-seen.jsonl line {line_no}: missing {key!r}", hint=hint)
    outcome = raw["outcome"]
    if outcome not in _VALID_OUTCOMES:
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: unknown outcome {outcome!r}", hint=hint)
    source_id = raw["source_id"]
    if not isinstance(source_id, str) or not source_id:
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: invalid source_id", hint=hint)
    task_gid = raw["task_gid"]
    if outcome == "created":
        if not isinstance(task_gid, str) or not task_gid:
            raise IntakeInputError(
                f"intake-seen.jsonl line {line_no}: created outcome requires task_gid",
                hint=hint,
            )
    elif task_gid is not None:
        raise IntakeInputError(
            f"intake-seen.jsonl line {line_no}: {outcome} outcome requires null task_gid",
            hint=hint,
        )
    at = raw["at"]
    if not isinstance(at, str):
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: invalid at", hint=hint)
    try:
        parsed_at = parse_timestamp(at)
    except ValueError as exc:
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: invalid at", hint=hint) from exc
    if parsed_at.tzinfo is None or parsed_at.utcoffset() != timedelta(0):
        raise IntakeInputError(f"intake-seen.jsonl line {line_no}: at must be UTC timezone-aware", hint=hint)
    return raw


def _load_seen_ids(seen_path: Path) -> set[str]:
    if not seen_path.exists():
        return set()
    ids: set[str] = set()
    with seen_path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            stripped = line.strip()
            if not stripped:
                continue
            record = _parse_record_line(stripped, line_no, seen_path)
            ids.add(record["source_id"])
    return ids


def _append_record(seen_path: Path, *, source_id: str, outcome: str, task_gid: str | None) -> None:
    record = {
        "source_id": source_id,
        "outcome": outcome,
        "task_gid": task_gid,
        "at": utc_now_iso(),
    }
    seen_path.parent.mkdir(parents=True, exist_ok=True)
    with seen_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        handle.flush()


def seen_ids(path: Path | None = None) -> set[str]:
    """Return all source IDs recorded in the intake seen ledger."""
    return _load_seen_ids(_resolve_seen_path(path))


def unseen(source_ids: Sequence[str], path: Path | None = None) -> list[str]:
    """Return source IDs from the input that are not yet recorded, in input order."""
    known = seen_ids(path)
    out: list[str] = []
    seen_input: set[str] = set()
    for raw in source_ids:
        if raw in seen_input or raw in known:
            continue
        seen_input.add(raw)
        out.append(raw)
    return out


def mark_seen(
    source_ids: Sequence[str],
    *,
    outcome: str = "not_registered",
    path: Path | None = None,
) -> None:
    """Append ledger records for source IDs that are not yet recorded."""
    if outcome not in _VALID_OUTCOMES:
        raise IntakeInputError(
            f"unknown outcome: {outcome!r}", hint=_MARK_SEEN_OUTCOME_HINT
        )
    if outcome == "created":
        raise IntakeInputError(
            "mark_seen cannot record a created outcome without a task_gid",
            hint=_MARK_SEEN_OUTCOME_HINT,
        )
    for source_id in source_ids:
        if not isinstance(source_id, str) or not source_id:
            raise IntakeInputError(
                "source_id must be a non-empty string",
                hint="pass every source ID as a non-empty string",
            )
    seen_path = _resolve_seen_path(path)
    with seen_lock(seen_path):
        known = _load_seen_ids(seen_path)
        for source_id in source_ids:
            if source_id in known:
                continue
            _append_record(seen_path, source_id=source_id, outcome=outcome, task_gid=None)
            known.add(source_id)


def _source_id_value(item: dict) -> str | None | bool:
    if "source_id" not in item:
        return None
    raw = item.get("source_id")
    if raw is None:
        return None
    if not isinstance(raw, str):
        return False  # type: ignore[return-value]
    text = raw.strip()
    if not text:
        return None
    return text


def _item_field_values(item: dict) -> dict[str, object]:
    values: dict[str, object] = {}
    if "text" in item:
        values["name"] = item["text"]
    for key in _CREATE_FIELD_NAMES:
        if key in item and key != "name":
            values[key] = item[key]
    return values


def _create_task_from_item(
    item: dict,
    *,
    normalized_tags: Sequence[str],
    existing: list[dict],
    store: TaskStore,
    project_id: str | None,
    reference: str | None,
    dry_run: bool,
) -> tuple[str | None, dict | None, _ItemFailure | None]:
    """Return (task_gid, created_task_row, failure)."""
    text = str(item.get("text", "")).strip()
    field_values = _item_field_values(item)
    if "name" not in field_values:
        field_values["name"] = text
    try:
        validated = validate(field_values, for_create=True, store=store)
    except ValueError as exc:
        return None, None, _failure_from_exc(exc)

    name = str(validated["name"])
    parent_gid = validated.get("parent")
    owner_raw = validated.get("owner", OwnerType.HUMAN.value)
    owner = OwnerType(owner_raw)
    objective = validated.get("objective") or name
    flow = str(validated.get("flow") or (FLOW_PERSONAL if owner is OwnerType.HUMAN else FLOW_DAG))
    apply_values = {
        k: v
        for k, v in validated.items()
        if k not in ("name", "parent", "objective", "tags", "owner", "flow")
    }
    tags_raw = validated.get("tags")
    item_extra_tags = list(tags_raw) if isinstance(tags_raw, list) else []
    body = build_controlled_notes(
        objective=str(objective),
        owner=owner,
        state=PipelineState.REVIEW,
        flow=flow,
        context=reference or "",
    )
    # Item-level tags merge with command tags after apply.
    body = set_tags(body, normalized_tags)
    if apply_values:
        body, store_args = apply(body, apply_values)
    else:
        store_args = {}
    merged_tags = list(parse_tags(body))
    for tag in item_extra_tags:
        if tag not in merged_tags:
            merged_tags.append(tag)
    body = set_tags(body, merged_tags)
    section_gid = store_args.get("section_gid")
    due_on = store_args.get("due_on")

    if dry_run:
        return name, None, None

    try:
        if parent_gid:
            task_gid = store.create_subtask(
                str(parent_gid),
                name,
                project_gid=project_id,
                section_gid=section_gid if isinstance(section_gid, str) else None,
                body=body,
                due_on=due_on if isinstance(due_on, str) else None,
            )
        else:
            task_gid = store.create_task(
                name,
                project_gid=project_id,
                section_gid=section_gid if isinstance(section_gid, str) else None,
                body=body,
                due_on=due_on if isinstance(due_on, str) else None,
            )
    except TaskStoreError as exc:
        return None, None, _failure_from_exc(exc)

    return task_gid, store.get_task(task_gid), None


def _find_registered(
    existing: list[dict],
    *,
    tags: Sequence[str],
    text: str,
) -> dict | None:
    tag_set = set(tags)
    for task in existing:
        if task.get("name") != text:
            continue
        if tag_set.intersection(parse_tags(task.get("body"))):
            return task
    return None


def _process_plain_item(
    item: dict,
    *,
    normalized_tags: Sequence[str],
    existing: list[dict],
    seen_texts: set[str],
    store: TaskStore,
    project_id: str | None,
    reference: str | None,
    created: list[str],
    skipped: list[dict],
    failed: list[dict],
    duplicate_gids: dict[str, str],
    dry_run: bool = False,
) -> None:
    text = str(item.get("text", "")).strip()
    register = item.get("register", True)
    reason = item.get("reason") or "no reason"

    if not register:
        skipped.append({"text": text or str(item.get("text", "")), "reason": reason})
        return

    if not text:
        skipped.append({"text": str(item.get("text", "")), "reason": "empty text"})
        return

    matched = _find_registered(existing, tags=normalized_tags, text=text)
    if matched is not None or text in seen_texts:
        skipped.append({"text": text, "reason": "already registered"})
        if matched is not None:
            duplicate_gids[text] = str(matched["gid"])
        seen_texts.add(text)
        return

    task_gid, row, failure = _create_task_from_item(
        item,
        normalized_tags=normalized_tags,
        existing=existing,
        store=store,
        project_id=project_id,
        reference=reference,
        dry_run=dry_run,
    )
    if failure is not None:
        failed.append(_failed_row(text, failure))
        return
    if dry_run:
        created.append(str(task_gid))
        seen_texts.add(text)
        return
    assert task_gid is not None and row is not None
    created.append(task_gid)
    seen_texts.add(text)
    existing.append(row)


def _process_seen_item(
    item: dict,
    *,
    source_id: str,
    seen_path: Path,
    seen_in_call: set[str],
    normalized_tags: Sequence[str],
    existing: list[dict],
    store: TaskStore,
    project_id: str | None,
    reference: str | None,
    created: list[str],
    skipped: list[dict],
    failed: list[dict],
    dry_run: bool = False,
) -> None:
    text = str(item.get("text", "")).strip()
    register = item.get("register", True)
    reason = item.get("reason") or "no reason"

    def _record(outcome: str, task_gid: str | None) -> None:
        if not dry_run:
            _append_record(seen_path, source_id=source_id, outcome=outcome, task_gid=task_gid)

    lock = contextlib.nullcontext() if dry_run else seen_lock(seen_path)
    with lock:
        known = _load_seen_ids(seen_path)
        if source_id in known or source_id in seen_in_call:
            skipped.append({"text": text or str(item.get("text", "")), "reason": "already processed"})
            seen_in_call.add(source_id)
            return

        if not register:
            skipped.append({"text": text or str(item.get("text", "")), "reason": reason})
            _record("not_registered", None)
            seen_in_call.add(source_id)
            return

        if not text:
            skipped.append({"text": str(item.get("text", "")), "reason": "empty text"})
            _record("not_registered", None)
            seen_in_call.add(source_id)
            return

        if _find_registered(existing, tags=normalized_tags, text=text) is not None:
            skipped.append({"text": text, "reason": "already registered"})
            _record("duplicate", None)
            seen_in_call.add(source_id)
            return

        task_gid, row, failure = _create_task_from_item(
            item,
            normalized_tags=normalized_tags,
            existing=existing,
            store=store,
            project_id=project_id,
            reference=reference,
            dry_run=dry_run,
        )
        if failure is not None:
            failed.append(_failed_row(text, failure))
            return
        if dry_run:
            created.append(str(task_gid))
            seen_in_call.add(source_id)
            return
        assert task_gid is not None and row is not None
        _append_record(
            seen_path,
            source_id=source_id,
            outcome="created",
            task_gid=task_gid,
        )
        created.append(task_gid)
        seen_in_call.add(source_id)
        existing.append(row)


def register_items(
    items: list[dict],
    *,
    project_id: str | None,
    tags: Sequence[str],
    store: TaskStore,
    reference: str | None = None,
    seen_path: Path | None = None,
    use_seen: bool = True,
    dry_run: bool = False,
) -> IntakeResult:
    """Create tasks from intake items; skip duplicates under the same tag set.

    Items may carry an optional ``source_id`` (non-empty string). When ``use_seen``
    is true, each distinct ``source_id`` is processed at most once per ledger; callers
    that emit multiple tasks from one origin record should suffix IDs (``<id>#1``,
    ``<id>#2``) and call ``mark_seen([origin_id])`` after all sibling items finish.
    """
    if not tags:
        raise IntakeInputError(
            "at least one tag is required", hint="pass at least one tag in tags"
        )
    tagged = set_tags(
        build_controlled_notes(objective="x", state=PipelineState.REVIEW),
        tags,
    )
    normalized = parse_tags(tagged)

    existing = store.list_tasks(project_id)
    created: list[str] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    seen_texts: set[str] = set()
    seen_in_call: set[str] = set()
    resolved_seen: Path | None = None
    duplicate_gids: dict[str, str] = {}

    for item in items:
        validated, val_err = _validate_item(item)
        if val_err is not None:
            text_hint = ""
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                text_hint = item["text"]
            elif isinstance(item, dict):
                text_hint = str(item.get("text", ""))
            else:
                text_hint = repr(item)[:80]
            failed.append(_failed_row(text_hint, val_err))
            continue
        assert validated is not None
        item = validated

        sid = _source_id_value(item) if use_seen else None
        if use_seen and sid is False:
            text = str(item.get("text", "")).strip() or str(item.get("text", ""))
            failed.append(
                _failed_row(
                    text,
                    _ItemFailure(
                        "invalid source_id",
                        "INVALID_VALUE",
                        "pass source_id as a non-empty string, or omit it",
                    ),
                )
            )
            continue

        if use_seen and isinstance(sid, str):
            if resolved_seen is None:
                resolved_seen = _resolve_seen_path(seen_path)
            _process_seen_item(
                item,
                source_id=sid,
                seen_path=resolved_seen,
                seen_in_call=seen_in_call,
                normalized_tags=normalized,
                existing=existing,
                store=store,
                project_id=project_id,
                reference=reference,
                created=created,
                skipped=skipped,
                failed=failed,
                dry_run=dry_run,
            )
            continue

        _process_plain_item(
            item,
            normalized_tags=normalized,
            existing=existing,
            seen_texts=seen_texts,
            store=store,
            project_id=project_id,
            reference=reference,
            created=created,
            skipped=skipped,
            failed=failed,
            duplicate_gids=duplicate_gids,
            dry_run=dry_run,
        )

    return IntakeResult(
        created=created,
        skipped=skipped,
        failed=failed,
        _duplicate_gids=duplicate_gids,
    )


def result_payload(result: IntakeResult, *, store: TaskStore, dry_run: bool) -> dict:
    """JSON-ready intake outcome with enriched created rows."""
    created_rows: list[dict] = []
    for entry in result.created:
        if dry_run:
            created_rows.append(
                {
                    "gid": None,
                    "name": entry,
                    "state": PipelineState.REVIEW.value,
                    "permalink_url": None,
                }
            )
            continue
        task = store.get_task(entry)
        created_rows.append(
            {
                "gid": entry,
                "name": task.get("name", ""),
                "state": task_state(task),
                "permalink_url": task.get("permalink_url", ""),
            }
        )
    payload: dict = {
        "created": created_rows,
        "skipped": result.skipped,
        "failed": result.failed,
    }
    if dry_run:
        payload["dry_run"] = True
    if created_rows:
        payload["note"] = _INTAKE_NOTE_REVIEW
    return payload
