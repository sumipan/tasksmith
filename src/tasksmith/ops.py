"""CLI-facing task operations built on the unified field table."""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta

from tasksmith.body import control_problem, is_controlled_notes, parse_meta_field, parse_sections, task_state
from tasksmith.errors import TasksmithError
from tasksmith.external import external_violations, new_external_body, parse_check_at
from tasksmith.fields import apply, read, validate
from tasksmith.gates import check_design_doc, format_violations_comment
from tasksmith.intake import IntakeInputError, parse_due_on
from tasksmith.model import OwnerType, PipelineState
from tasksmith.pending import clear_review_request
from tasksmith.runtime import task_store
from tasksmith.settings import local_today, local_tz
from tasksmith.store import TaskStore
from tasksmith.tags import parse_tags, set_tags
from tasksmith.transition import (
    InvalidTaskStateError,
    InvalidValueError,
    has_pipeline_status_line,
    transition_task,
)

__all__ = [
    "ExternalInputError",
    "approve",
    "cancel",
    "comment",
    "done",
    "external_add",
    "list_tasks",
    "preview_update",
    "reopen",
    "show",
    "update",
    "task_state",
]

_AT_HAS_SECONDS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:")
_AT_EXAMPLE = "2026-01-31T09:00"
_EXTERNAL_VIOLATION_HINTS = {
    "design_doc.external_check_unknown": "set check to a registered probe name, for example time",
    "design_doc.external_meta_invalid": (
        "fix check_every (1 or more, for example 60), check_window "
        "(HH:MM-HH:MM, for example 09:00-18:00) and params (key=value strings)"
    ),
}
_EXTERNAL_VIOLATION_FALLBACK_HINT = "check, check_every, check_window and params"


class ExternalInputError(TasksmithError, ValueError):
    """Invalid arguments for external task creation."""

    code = "CLI_USAGE"


def _gid_key(gid: str) -> tuple[int, str]:
    try:
        return (int(gid), gid)
    except ValueError:
        return (0, gid)


def _flatten_tasks(rows: list[dict]) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for row in rows:
        gid = str(row.get("gid") or "")
        if gid and gid not in seen:
            seen.add(gid)
            out.append(row)
        for sub in row.get("subtasks") or []:
            sgid = str(sub.get("gid") or "")
            if sgid and sgid not in seen:
                seen.add(sgid)
                out.append(sub)
    return out


def _days_overdue(due_on: str | None, today: date) -> int | None:
    if not due_on:
        return None
    try:
        due_date = date.fromisoformat(due_on)
    except ValueError:
        return None
    if due_date >= today:
        return None
    return (today - due_date).days


def _list_row(task: dict, *, today: date) -> dict:
    body = task.get("body") or ""
    sections = parse_sections(body) if body else None
    parent = task.get("parent")
    parent_gid = parent.get("gid") if isinstance(parent, dict) else None
    due_on = task.get("due_on")
    fields = read(task)
    return {
        "gid": task["gid"],
        "name": task.get("name", ""),
        "state": task_state(task),
        "owner": parse_meta_field(sections, "owner") if sections else None,
        "due_on": due_on,
        "days_overdue": _days_overdue(due_on, today),
        "start_on": fields.get("start_on"),
        "not_before": fields.get("not_before"),
        "tags": parse_tags(body),
        "section": task.get("section_gid"),
        "parent": parent_gid,
        "executor": fields.get("executor"),
        "problem": (
            control_problem(sections)
            if sections is not None and is_controlled_notes(body)
            else None
        ),
    }


def show(task_gid: str, *, history: int = 5) -> dict:
    store = task_store()
    task = store.get_task(task_gid)
    fields = read(task)
    stories = store.get_task_stories(task_gid)
    tail = stories[-history:] if history > 0 else []
    history_rows = [
        {
            "created_at": s.get("created_at"),
            "text": s.get("text", ""),
        }
        for s in tail
    ]
    subtasks = []
    for child in task.get("subtasks") or []:
        subtasks.append(
            {
                "gid": child["gid"],
                "name": child.get("name", ""),
                "state": task_state(child),
            }
        )
    return {
        **fields,
        "gid": task_gid,
        "state": task_state(task),
        "completed": bool(task.get("completed")),
        "completed_at": task.get("completed_at"),
        "permalink_url": task.get("permalink_url", ""),
        "subtasks": subtasks,
        "history": history_rows,
    }


def list_tasks(
    *,
    project_id: str | None = None,
    status: str = "open",
    owner: str | None = None,
    tag: str | None = None,
    due_before: str | None = None,
    overdue: bool = False,
    sort: str = "due",
    executor: str | None = None,
) -> list[dict]:
    if overdue and status != "open":
        raise InvalidValueError(
            "overdue requires status='open'",
            hint="pass status='open' (CLI --status open) with overdue",
        )
    if status not in ("open", "done", "all"):
        raise InvalidValueError(
            f"invalid status: {status!r}",
            hint="status must be one of: open, done, all",
        )
    if sort not in ("due", "id"):
        raise InvalidValueError(
            f"invalid sort: {sort!r}",
            hint="sort must be one of: due, id",
        )
    if due_before is not None:
        try:
            parse_due_on(due_before)
        except IntakeInputError as exc:
            raise InvalidValueError(
                f"invalid due_before: {due_before!r} (expected YYYY-MM-DD)",
                hint="pass due_before as a calendar date in YYYY-MM-DD form, such as 2026-01-31",
            ) from exc
    if owner is not None:
        owners = [o.value for o in OwnerType]
        if owner not in owners:
            raise InvalidValueError(
                f"invalid owner: {owner!r}",
                hint=f"owner must be one of: {', '.join(owners)}",
            )
    store = task_store()
    today = local_today()
    today_s = today.isoformat()
    rows = _flatten_tasks(store.list_tasks(project_id))
    filtered: list[dict] = []
    for row in rows:
        completed = bool(row.get("completed"))
        if status == "open" and completed:
            continue
        if status == "done" and not completed:
            continue
        if owner is not None:
            body = row.get("body") or ""
            sections = parse_sections(body)
            row_owner = parse_meta_field(sections, "owner") if sections else None
            if row_owner != owner:
                continue
        if tag is not None:
            if tag not in parse_tags(row.get("body")):
                continue
        if due_before is not None:
            due = row.get("due_on")
            if not due or due >= due_before:
                continue
        if overdue:
            due = row.get("due_on")
            if not due or due >= today_s or completed:
                continue
        list_row = _list_row(row, today=today)
        if executor is not None and list_row.get("executor") != executor:
            continue
        filtered.append(list_row)

    if sort == "id":
        filtered.sort(key=lambda r: _gid_key(str(r["gid"])))
    else:
        filtered.sort(
            key=lambda r: (
                0 if r.get("due_on") else 1,
                r.get("due_on") or "",
                _gid_key(str(r["gid"])),
            )
        )
    return filtered


def _diff_changed(before: dict, after: dict) -> dict[str, dict[str, object]]:
    before_fields = read(before)
    after_fields = read(after)
    changed: dict[str, dict[str, object]] = {}
    for key in before_fields:
        if before_fields[key] != after_fields[key]:
            changed[key] = {"before": before_fields[key], "after": after_fields[key]}
    return changed


def _plan_update(
    before: dict,
    changes: Mapping[str, object],
    *,
    add_tags: Sequence[str] = (),
    remove_tags: Sequence[str] = (),
    store: TaskStore,
) -> tuple[dict[str, object], dict]:
    normalized = validate(dict(changes), for_create=False, store=store)
    body = before.get("body") or ""
    if not body:
        raise InvalidValueError(
            "task has no body",
            hint=f"run 'tasksmith show {before.get('gid') or '<gid>'}' to check the task body",
        )
    new_body, store_args = apply(body, normalized)
    if add_tags or remove_tags:
        current = parse_tags(new_body)
        remove_set = {t.strip() for t in remove_tags if t and str(t).strip()}
        kept = [t for t in current if t not in remove_set]
        for raw in add_tags:
            name = str(raw).strip()
            if name and name not in kept:
                kept.append(name)
        new_body = set_tags(new_body, kept)
    patch: dict[str, object] = {"body": new_body}
    if "name" in store_args:
        patch["name"] = store_args["name"]
    if "due_on" in store_args:
        patch["due_on"] = store_args["due_on"]
    if "section_gid" in store_args:
        patch["section_gid"] = store_args["section_gid"]
    hypothetical = dict(before)
    hypothetical.update(patch)
    return patch, hypothetical


def preview_update(
    task_gid: str,
    changes: Mapping[str, object],
    *,
    add_tags: Sequence[str] = (),
    remove_tags: Sequence[str] = (),
) -> dict:
    if not changes and not add_tags and not remove_tags:
        raise InvalidValueError(
            "no changes specified",
            hint="pass at least one field change or a tag to add or remove",
        )
    store = task_store()
    before = store.get_task(task_gid)
    _, hypothetical = _plan_update(
        before,
        changes,
        add_tags=add_tags,
        remove_tags=remove_tags,
        store=store,
    )
    return {"changed": _diff_changed(before, hypothetical)}


def update(
    task_gid: str,
    changes: Mapping[str, object],
    *,
    add_tags: Sequence[str] = (),
    remove_tags: Sequence[str] = (),
) -> dict:
    if not changes and not add_tags and not remove_tags:
        raise InvalidValueError(
            "no changes specified",
            hint="pass at least one field change or a tag to add or remove",
        )
    store = task_store()
    before = store.get_task(task_gid)
    patch, hypothetical = _plan_update(
        before,
        changes,
        add_tags=add_tags,
        remove_tags=remove_tags,
        store=store,
    )
    changed = _diff_changed(before, hypothetical)
    store.update_task(task_gid, **patch)  # type: ignore[arg-type]
    result = show(task_gid)
    result["changed"] = changed
    return result


def _execution_id() -> str:
    return f"cli-{uuid.uuid4().hex[:8]}"


def _current_state(task_gid: str) -> PipelineState:
    task = task_store().get_task(task_gid)
    raw = task_state(task)
    if raw is None:
        raise InvalidTaskStateError("task has no pipeline state", gid=task_gid)
    try:
        return PipelineState(raw)
    except ValueError as exc:
        raise InvalidTaskStateError(str(exc), gid=task_gid) from exc


def _require_fixed_format(task_gid: str) -> None:
    body = task_store().get_task(task_gid).get("body")
    if not isinstance(body, str) or parse_sections(body) is None or not is_controlled_notes(body):
        raise InvalidTaskStateError.unformatted_body(task_gid)


def done(task_gid: str, *, note: str = "") -> dict:
    state = _current_state(task_gid)
    if state == PipelineState.DONE:
        return show(task_gid)
    if state == PipelineState.RUNNING:
        raise InvalidTaskStateError(
            "cannot mark RUNNING task done; wait for execution or use finish-node",
            gid=task_gid,
        )
    if state not in (
        PipelineState.READY,
        PipelineState.REVIEW,
        PipelineState.WAITING_HUMAN,
        PipelineState.BLOCKED,
    ):
        raise InvalidTaskStateError(f"cannot mark {state.value} task done", gid=task_gid)
    _require_fixed_format(task_gid)
    transition_task(
        task_gid,
        state=PipelineState.DONE,
        actor="tasksmith-cli",
        execution_id=_execution_id(),
        detail=note,
    )
    return show(task_gid)


def cancel(task_gid: str, *, note: str = "") -> dict:
    state = _current_state(task_gid)
    if state in (PipelineState.DONE, PipelineState.RUNNING, PipelineState.CANCELLED):
        raise InvalidTaskStateError(f"cannot cancel {state.value} task", gid=task_gid)
    _require_fixed_format(task_gid)
    detail = "cancelled"
    if note.strip():
        detail = f"{detail}\n{note.strip()}"
    transition_task(
        task_gid,
        state=PipelineState.CANCELLED,
        actor="tasksmith-cli",
        execution_id=_execution_id(),
        detail=detail,
    )
    return show(task_gid)


def reopen(task_gid: str) -> dict:
    store = task_store()
    state = _current_state(task_gid)
    if state not in (PipelineState.DONE, PipelineState.BLOCKED, PipelineState.CANCELLED):
        raise InvalidTaskStateError(f"cannot reopen {state.value} task", gid=task_gid)
    _require_fixed_format(task_gid)
    if state in (PipelineState.DONE, PipelineState.CANCELLED):
        store.update_task(task_gid, completed=False)
    transition_task(
        task_gid,
        state=PipelineState.READY,
        actor="tasksmith-cli",
        execution_id=_execution_id(),
    )
    return show(task_gid)


def approve(task_gid: str, *, note: str = "") -> dict:
    state = _current_state(task_gid)
    if state == PipelineState.READY:
        return show(task_gid)
    if state != PipelineState.REVIEW:
        raise InvalidTaskStateError(
            f"cannot approve {state.value} task; only REVIEW tasks can be approved",
            gid=task_gid,
        )
    current = task_store().get_task(task_gid)
    body = current.get("body")
    if not isinstance(body, str):
        raise InvalidTaskStateError("Task has no body.", gid=task_gid)
    sections = parse_sections(body)
    if sections is None or not is_controlled_notes(body):
        raise InvalidTaskStateError.unformatted_body(task_gid)
    parent = current.get("parent")
    is_subtask = isinstance(parent, dict) and bool(parent.get("gid"))
    violations = check_design_doc(sections, body=body, is_subtask=is_subtask)
    if violations:
        raise InvalidTaskStateError(
            "cannot approve: design doc violations\n"
            + format_violations_comment(violations),
            gid=task_gid,
        )
    transition_task(
        task_gid,
        state=PipelineState.READY,
        actor="tasksmith-cli",
        execution_id=_execution_id(),
        detail=note,
    )
    clear_review_request(task_gid)
    return show(task_gid)


_COMMENT_HINT = (
    "pass non-empty text without lines starting with 'PIPELINE_STATUS:'; "
    "change the state with done, cancel or reopen"
)


def comment(task_gid: str, text: str) -> None:
    if not text or not text.strip():
        raise InvalidValueError("comment text must not be empty", hint=_COMMENT_HINT)
    body = text.strip()
    if has_pipeline_status_line(body):
        raise InvalidValueError(
            "comment text must not contain a line starting with 'PIPELINE_STATUS:'",
            hint=_COMMENT_HINT,
        )
    task_store().add_comment(task_gid, body)


def external_add(
    *,
    title: str,
    check: str,
    at: str | None = None,
    in_minutes: int | None = None,
    check_every: int = 60,
    check_max: int = 5,
    check_window: str | None = None,
    params: Mapping[str, str] | None = None,
    report_to: str | None = None,
    depends_on: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
    project_id: str | None = None,
    dry_run: bool = False,
) -> dict:
    if at is not None and in_minutes is not None:
        raise ExternalInputError(
            "at and in_minutes are mutually exclusive",
            hint=f"pass only one of at (for example {_AT_EXAMPLE}) or in_minutes (for example 30)",
        )
    if at is None and in_minutes is None:
        raise ExternalInputError(
            "at or in_minutes is required",
            hint=f"pass at (for example {_AT_EXAMPLE}) or in_minutes (for example 30)",
        )
    if at is not None and _AT_HAS_SECONDS_RE.match(at.strip()):
        raise ExternalInputError(
            "at must not include seconds",
            hint=f"write at as YYYY-MM-DDTHH:MM, for example {_AT_EXAMPLE}",
        )
    if in_minutes is not None and in_minutes < 0:
        raise ExternalInputError(
            "in_minutes must be non-negative",
            hint="pass in_minutes as 0 or more, for example 30",
        )
    if check_max < 1:
        raise ExternalInputError(
            "check_max must be at least 1",
            hint="pass check_max as 1 or more, for example 5",
        )
    tz = local_tz()
    if in_minutes is not None:
        check_at = datetime.now(tz) + timedelta(minutes=in_minutes)
    else:
        try:
            check_at = parse_check_at(at or "")
        except ValueError as exc:
            raise ExternalInputError(str(exc), hint=getattr(exc, "hint", None)) from exc
    body = new_external_body(
        objective=title,
        check=check,
        check_at=check_at,
        check_every=check_every,
        check_max=check_max,
        check_window=check_window,
        params=dict(params) if params else None,
        report_to=report_to,
    )
    ext_secs = parse_sections(body)
    violations = external_violations(ext_secs) if ext_secs else []
    if violations:
        raise ExternalInputError(
            violations[0].message,
            hint=_EXTERNAL_VIOLATION_HINTS.get(
                violations[0].rule_id, _EXTERNAL_VIOLATION_FALLBACK_HINT
            ),
        )
    if dry_run:
        return {"dry_run": True, "title": title}
    field_values: dict[str, object] = {}
    if depends_on:
        field_values["depends_on"] = list(depends_on)
    if tags:
        field_values["tags"] = list(tags)
    if field_values:
        validated = validate(field_values, for_create=True, store=task_store())
        body, _store_args = apply(body, validated)
    gid = task_store().create_task(
        title,
        body=body,
        project_gid=project_id,
    )
    return {"gid": gid}
