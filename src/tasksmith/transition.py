"""Task state transitions and parent due-date rollup."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from tasksmith._dates import DATE_RE
from tasksmith.body import (
    is_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.errors import InvalidValueError, TasksmithError
from tasksmith.gates import check_design_doc, format_violations_comment
from tasksmith.language import language
from tasksmith.model import PipelineState
from tasksmith.runtime import task_store

__all__ = [
    "InvalidTaskStateError",
    "InvalidValueError",
    "RollupResult",
    "finish_running_task",
    "has_pipeline_status_line",
    "parse_pipeline_status",
    "pipeline_status_comment",
    "rollup_parent_due",
    "rollup_parent_of_task",
    "transition_task",
    "validate_subtask_row",
]

_log = logging.getLogger(__name__)


class InvalidTaskStateError(TasksmithError, ValueError):
    """The operation is not valid for the task's current state."""

    code = "INVALID_STATE"

    def __init__(
        self,
        message: str = "",
        *,
        gid: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(
            message,
            hint=hint if hint is not None else "run 'tasksmith show <gid>' to check the current state",
            details={"gid": str(gid)} if gid is not None else {},
        )

    @classmethod
    def unformatted_body(cls, gid: str) -> "InvalidTaskStateError":
        return cls(
            "Task body is not in the tasksmith/v1 body format.",
            gid=gid,
            hint=(
                f"run 'tasksmith show {gid}' to check the body; the body format is "
                "described in the \"Control metadata\" section of the README"
            ),
        )


_PIPELINE_STATUS_RE = re.compile(r"^PIPELINE_STATUS:(.*)$", re.M)

_TRANSITIONS: dict[PipelineState, frozenset[PipelineState]] = {
    PipelineState.READY: frozenset(
        {
            PipelineState.RUNNING,
            PipelineState.WAITING_HUMAN,
            PipelineState.REVIEW,
            PipelineState.DONE,
            PipelineState.BLOCKED,
            PipelineState.CANCELLED,
        }
    ),
    PipelineState.RUNNING: frozenset(
        {PipelineState.REVIEW, PipelineState.BLOCKED}
    ),
    PipelineState.WAITING_HUMAN: frozenset(
        {
            PipelineState.READY,
            PipelineState.REVIEW,
            PipelineState.DONE,
            PipelineState.BLOCKED,
            PipelineState.CANCELLED,
        }
    ),
    PipelineState.REVIEW: frozenset(
        {
            PipelineState.READY,
            PipelineState.REVIEW,
            PipelineState.DONE,
            PipelineState.BLOCKED,
            PipelineState.CANCELLED,
        }
    ),
    PipelineState.BLOCKED: frozenset(
        {
            PipelineState.READY,
            PipelineState.DONE,
            PipelineState.BLOCKED,
            PipelineState.CANCELLED,
        }
    ),
    PipelineState.CANCELLED: frozenset({PipelineState.READY}),
    PipelineState.DONE: frozenset({PipelineState.READY, PipelineState.REVIEW}),
}

_RUN_END_TRANSITIONS: dict[PipelineState, frozenset[PipelineState]] = {
    PipelineState.RUNNING: frozenset({PipelineState.DONE}),
    PipelineState.DONE: frozenset({PipelineState.BLOCKED}),
}


@dataclass(frozen=True)
class PipelineStatusMark:
    state: PipelineState
    detail: str


def parse_pipeline_status(
    text: str, *, accept: Collection[PipelineState] | None = None
) -> PipelineStatusMark | None:
    """Read a line-start PIPELINE_STATUS marker and the body text before it.

    Only the last marker line is read. It gives ``None`` when its value is unknown,
    or when ``accept`` is given and the state is not in it.
    """
    if not text:
        return None
    matches = list(_PIPELINE_STATUS_RE.finditer(text))
    if not matches:
        return None
    match = matches[-1]
    try:
        state = PipelineState(match.group(1).strip())
    except ValueError:
        return None
    if accept is not None and state not in accept:
        return None
    detail = text[: match.start()].strip()
    return PipelineStatusMark(state=state, detail=detail)


def has_pipeline_status_line(text: str) -> bool:
    """True when the text has a line starting with PIPELINE_STATUS: (value may be unknown)."""
    return bool(text and _PIPELINE_STATUS_RE.search(text))


def pipeline_status_comment(
    *, state: PipelineState, actor: str, execution_id: str, detail: str = ""
) -> str:
    """Audit marker at the end of a story, readable by both machines and people."""
    body = detail.strip()
    if body:
        body += "\n\n"
    return f"{body}PIPELINE_STATUS: {state.value}\nACTOR: {actor}\nEXECUTION_ID: {execution_id}"

def _transition_not_allowed(task_gid: str, from_label: str, to_state: PipelineState) -> InvalidTaskStateError:
    return InvalidTaskStateError(
        f"task {task_gid}: transition {from_label} -> {to_state.value} is not allowed",
        gid=task_gid,
    )


def _parse_current_pipeline_state(
    task_gid: str, sections: Mapping[str, str], *, requested: PipelineState
) -> PipelineState:
    old_state_raw = parse_meta_field(sections, "state")
    if not old_state_raw:
        raise InvalidTaskStateError("Control metadata has no state: line.", gid=task_gid)
    try:
        return PipelineState(old_state_raw)
    except ValueError as exc:
        raise _transition_not_allowed(task_gid, old_state_raw, requested) from exc


def _assert_transition_allowed(
    task_gid: str,
    from_state: PipelineState,
    to_state: PipelineState,
    *,
    allow_run_end: bool,
) -> None:
    if to_state in _TRANSITIONS.get(from_state, frozenset()):
        return
    if allow_run_end and to_state in _RUN_END_TRANSITIONS.get(from_state, frozenset()):
        return
    raise _transition_not_allowed(task_gid, from_state.value, to_state)


def _apply_task_transition(
    task_gid: str,
    *,
    state: PipelineState,
    actor: str,
    execution_id: str,
    detail: str = "",
    allow_run_end: bool,
    edit_body: Callable[[str], str] | None = None,
) -> PipelineState:
    """Shared body for ``transition_task`` and ``finish_running_task``."""
    target_state = state
    current = task_store().get_task(
        task_gid,
    )
    body = current.get("body")
    if not isinstance(body, str):
        raise InvalidTaskStateError("Task has no body.", gid=task_gid)
    sections = parse_sections(body)
    if sections is None or not is_controlled_notes(body):
        raise InvalidTaskStateError.unformatted_body(task_gid)
    current_state = _parse_current_pipeline_state(task_gid, sections, requested=state)
    _assert_transition_allowed(
        task_gid, current_state, state, allow_run_end=allow_run_end
    )

    gate_detail = detail
    if target_state == PipelineState.READY:
        parent = current.get("parent")
        is_subtask = isinstance(parent, dict) and bool(parent.get("gid"))
        violations = check_design_doc(sections, body=body, is_subtask=is_subtask)
        if violations:
            target_state = PipelineState.REVIEW
            listing = format_violations_comment(violations)
            gate_text = language().messages["control_plane.gate_violation"].format(
                listing=listing
            )
            gate_detail = (f"{detail}\n\n{gate_text}" if detail else gate_text).strip()

    if edit_body is not None:
        body = edit_body(body)
    updated_body = update_meta_field(body, "state", target_state.value)
    completed: bool | None
    if target_state in (PipelineState.DONE, PipelineState.CANCELLED):
        completed = True
    elif current_state in (PipelineState.DONE, PipelineState.CANCELLED):
        completed = False
    else:
        completed = None
    task_store().update_task(task_gid, body=updated_body, completed=completed)

    task_store().add_comment(
        task_gid,
        pipeline_status_comment(
            state=target_state, actor=actor, execution_id=execution_id, detail=gate_detail
        ),
    )

    if target_state in (PipelineState.DONE, PipelineState.CANCELLED):
        try:
            rollup_parent_of_task(task_gid)
        except Exception:
            _log.exception(
                "[tasksmith] rollup_parent_of_task failed after %s transition task=%s",
                target_state.value,
                task_gid,
            )
    return target_state


def transition_task(
    task_gid: str,
    *,
    state: PipelineState,
    actor: str,
    execution_id: str,
    detail: str = "",
) -> PipelineState:
    """Update the state line, completion and audit comment; state and completion are written in one ``update_task`` call (index tags are synced by the store implementation).

    When ``state=READY`` and ``check_design_doc`` reports violations, the task goes to
    REVIEW instead of READY. Return the state actually written.
    With ``state=DONE`` or ``state=CANCELLED``, ``completed=True`` is set.
    On a mid-way failure the rest is skipped and an exception is raised (picked up as
    drift by reconcile).
    """
    return _apply_task_transition(
        task_gid,
        state=state,
        actor=actor,
        execution_id=execution_id,
        detail=detail,
        allow_run_end=False,
    )


def finish_running_task(
    task_gid: str,
    *,
    state: PipelineState,
    actor: str,
    execution_id: str,
    detail: str = "",
    edit_body: Callable[[str], str] | None = None,
) -> PipelineState:
    """Like ``transition_task`` but also allows run-end transitions (RUNNING→DONE, DONE→BLOCKED).

    ``edit_body``, when given, is applied to the body just read, so its edits go out in the
    same ``update_task`` call as the state and completion.
    """
    return _apply_task_transition(
        task_gid,
        state=state,
        actor=actor,
        execution_id=execution_id,
        detail=detail,
        allow_run_end=True,
        edit_body=edit_body,
    )




def validate_subtask_row(row: Mapping[str, Any], idx: int) -> tuple[str, bool, str]:
    """Row check shared by the subtask reorder plan and parent due-date rollup. Return (gid, completed, due_str)."""
    gid = row.get("gid")
    if not isinstance(gid, str) or not gid:
        raise InvalidValueError(
            f"Row {idx} gid is empty or not a string: {gid!r}",
            hint="gid must be a non-empty string",
        )

    completed = row.get("completed")
    if not isinstance(completed, bool):
        raise InvalidValueError(
            f"gid={gid!r} completed is not a bool: {completed!r}",
            hint="completed must be true or false",
        )

    due_on = row.get("due_on")
    if due_on is not None and due_on != "" and not isinstance(due_on, str):
        raise InvalidValueError(
            f"gid={gid!r} due_on is invalid: {due_on!r}",
            hint="due_on must be a YYYY-MM-DD string or empty",
        )
    if isinstance(due_on, str) and due_on and not DATE_RE.match(due_on):
        raise InvalidValueError(
            f"gid={gid!r} due_on is not in YYYY-MM-DD format: {due_on!r}",
            hint="due_on must be a YYYY-MM-DD string or empty",
        )

    due_str = due_on if isinstance(due_on, str) and due_on else ""
    return gid, completed, due_str


def plan_parent_due(rows: Sequence[Mapping[str, Any]]) -> str | None:
    """Pure function deciding the parent due date from the direct subtasks' due_on / completed."""
    min_due: str | None = None
    for idx, row in enumerate(rows):
        _gid, completed, due_str = validate_subtask_row(row, idx)
        if not completed and due_str:
            if min_due is None or due_str < min_due:
                min_due = due_str
    return min_due


@dataclass(frozen=True)
class RollupResult:
    parent_gid: str
    before: str | None
    after: str | None
    changed: bool


def rollup_parent_due(parent_gid: str, *, dry_run: bool = False) -> RollupResult:
    """Aggregate the parent due_on from the direct subtasks' due dates."""
    parent = task_store().get_task(parent_gid)
    rows = parent.get("subtasks") or []
    before = parent.get("due_on")
    if before is not None and before != "" and not isinstance(before, str):
        before = None
    if before == "":
        before = None

    after = plan_parent_due(rows)
    changed = after is not None and after != before

    if changed and not dry_run:
        task_store().update_task(parent_gid, due_on=after)

    return RollupResult(
        parent_gid=parent_gid,
        before=before,
        after=after,
        changed=changed,
    )


def rollup_parent_of_task(task_gid: str, *, dry_run: bool = False) -> RollupResult | None:
    """Aggregate the due_on of the direct parent of task_gid. ``None`` when there is no parent."""
    task = task_store().get_task(task_gid)
    parent = task.get("parent")
    if not isinstance(parent, dict) or not parent.get("gid"):
        return None
    parent_gid = str(parent["gid"])
    return rollup_parent_due(parent_gid, dry_run=dry_run)
