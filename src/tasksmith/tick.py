"""Tick: advance READY nodes, finish-node, recover, metrics."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from enum import Enum
from functools import partial
from pathlib import Path
from typing import Any

from ghdag.io import QUEUE_FILE_RE
from ghdag.pipeline import read_result

from tasksmith._dates import format_offset_seconds, format_utc_date, parse_date, parse_timestamp
from tasksmith.body import (
    FORMAT_VERSION,
    is_controlled_notes,
    objective_text,
    parse_meta_field,
    parse_sections,
    replace_editable_sections,
    section_items,
    update_meta_field,
)
from tasksmith.errors import TasksmithError
from tasksmith.events import EventKind, EventSink, emit_event, execution_id, first_line, utc_now_iso
from tasksmith.execution import Executor, ExecutorKind, executor_kind, parse_executor
from tasksmith.external import (
    ExternalValueError,
    ProbeStatus,
    format_check_at,
    in_window,
    next_window_start,
    parse_check_at,
    parse_check_params,
    resolve_probe,
)
from tasksmith.gates import check_design_doc, format_violations_comment
from tasksmith.human import (
    RequestHumanResult,
    build_human_request_text,
    post_review_digest,
    remind_waiting_humans,
    request_human,
    request_review_batch,
    review_reasons,
)
from tasksmith.intake import parse_due_on
from tasksmith.language import language
from tasksmith.metrics import append_metrics, default_metrics_path
from tasksmith.model import FlowType, OwnerType, PipelineState
from tasksmith.reconcile import (
    SECTION_UNRESOLVED_KEY,
    ReconcileCategory,
    ReconcileNode,
    ReconcileResult,
    body_meta,
    flatten_incomplete_tasks,
    load_sections_config,
    reconcile,
    resolve_project_gid,
)
from tasksmith.runtime import NotConfiguredError, resolve_event_sink, task_store
from tasksmith.settings import local_tz as tz
from tasksmith.settings import parse_hhmm, settings
from tasksmith.store import TaskDataCorruptError, TaskNotFoundError, TaskStoreError
from tasksmith.transition import (
    InvalidTaskStateError,
    InvalidValueError,
    finish_running_task,
    parse_pipeline_status,
    transition_task,
)

__all__ = [
    "AdoptResult",
    "FinishNodeResult",
    "FinishNodeStatus",
    "RecoverResult",
    "RecoverStatus",
    "SectionAssignment",
    "SectionOutcome",
    "TickResult",
    "TickStatus",
    "adopt_completions",
    "aggregate_metrics",
    "assign_sections",
    "finish_node",
    "format_metrics_text",
    "recover",
    "section_counts",
    "tick",
    "append_metrics",
    "emit_event",
    "execution_id",
    "tz",
]

_log = logging.getLogger(__name__)

_NOTE_RE = re.compile(r"^NOTE:\s*(.+)$", re.M)
_AC_DONE_RE = re.compile(r"^AC_DONE:\s*([\d,\s]+)\s*$", re.M)
# Control metadata that finish_node compares before and after reflecting the result (detects rewrites by the executor)
_CONTROL_META_KEYS = (
    "format",
    "state",
    "owner",
    "executor",
    "depends_on",
    "inputs",
    "outputs",
    "flow",
    "section",
    "start_on",
    "location",
)


def _snapshot_control_meta(sections: dict[str, str]) -> dict[str, str | None]:
    return {key: parse_meta_field(sections, key) for key in _CONTROL_META_KEYS}


def _count_running_from_project(
    project_gid: str | None) -> int:
    """Count incomplete tasks whose body state=RUNNING."""
    pid = resolve_project_gid(project_gid)
    rows = task_store().list_tasks(pid)
    n = 0
    for task in flatten_incomplete_tasks(rows):
        body = task.get("body")
        notes_s = body if isinstance(body, str) else None
        state, _owner = body_meta(notes_s)
        if state == PipelineState.RUNNING.value:
            n += 1
    return n


def _control_meta_digest(sections: dict[str, str]) -> str:
    snap = _snapshot_control_meta(sections)
    payload = {k: v for k, v in snap.items() if k != "state"}
    raw = json.dumps(payload, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


_PERMISSION_HINT = (
    "Permission: {permission}. To let the run write its deliverables, pass a "
    "permission that allows writing with permission= (--permission on the CLI)."
)


def _executor_permission(ex: object) -> str | None:
    name = getattr(ex, "permission", None)
    return name if isinstance(name, str) and name else None


def _with_permission_hint(detail: str, permission: str | None) -> str:
    if permission is None:
        return detail
    return f"{detail}\n\n{_PERMISSION_HINT.format(permission=permission)}"


_BODY_HINT = "run 'tasksmith show <gid>' to check the body"
_RESULT_MISSING_HINT = "check the --result path; the file must exist before finish-node"


def _max_hint(option: str) -> str:
    return f"pass 0 or a positive integer to {option}"


def _result_unreadable_hint(result_path: Path) -> str:
    return f"check that the result file exists and this process can read it: {result_path}"


def _body_hint(gid: str) -> str:
    return _BODY_HINT.replace("<gid>", gid)


class _GenerationOverflowError(TasksmithError, RuntimeError):
    code = "INTERNAL"


def _next_generation(gid: str, ex: Executor) -> int:
    gen = 0
    while True:
        key = f"tasksmith:run:{gid}:{gen}"
        if not ex.used(key):
            return gen
        gen += 1
        if gen > 10_000:
            raise _GenerationOverflowError(
                f"idempotency generation overflow for {gid}",
                hint=(
                    "the executor holds more than 10000 runs for this task; "
                    f"inspect its idempotency keys tasksmith:run:{gid}:*"
                ),
            )


def _is_transient_store_error(exc: BaseException) -> bool:
    """True for store failures that may pass on a retry (I/O and store errors, not missing or corrupt data)."""
    if isinstance(exc, (TaskNotFoundError, TaskDataCorruptError)):
        return False
    return isinstance(exc, (OSError, TaskStoreError))


def _latest_used_generation(gid: str, ex: Executor) -> int | None:
    gen = 0
    latest: int | None = None
    while gen <= 10_000:
        key = f"tasksmith:run:{gid}:{gen}"
        if ex.used(key):
            latest = gen
            gen += 1
        else:
            break
    return latest


def _resolve_executor(
    sections: dict[str, str],
) -> tuple[tuple[str, str, ExecutorKind] | None, str | None]:
    """Return ((kind, name, ExecutorKind), None) or (None, error_reason)."""
    exec_raw = parse_meta_field(sections, "executor") or ""
    parsed = parse_executor(exec_raw)
    if not parsed:
        err = language().messages["executor.not_skill_format"].format(exec_raw=exec_raw)
        return None, err
    kind, name = parsed
    binding = executor_kind(kind)
    if binding is None:
        err = language().messages["executor.skill_missing"].format(skill_name=name)
        return None, err
    if not binding.exists(name):
        err = language().messages["executor.skill_missing"].format(skill_name=name)
        return None, err
    return (kind, name, binding), None


def _exc_reason(exc: BaseException) -> str:
    """First line of the exception text, or its type name when the text is empty."""
    text = str(exc)
    return text.splitlines()[0] if text else type(exc).__name__


def _unreadable_external_fields(
    sections: dict[str, str], now_dt: datetime
) -> list[tuple[str, str, str]]:
    """Return (field, raw_value, hint) for a check_at / check_window the probe cannot read."""
    found: list[tuple[str, str, str]] = []
    raw_at = parse_meta_field(sections, "check_at") or ""
    try:
        parse_check_at(raw_at)
    except ValueError as exc:
        found.append(("check_at", raw_at, _exc_hint(exc)))
    window = parse_meta_field(sections, "check_window")
    if window:
        try:
            in_window(now_dt, window)
        except ValueError as exc:
            found.append(("check_window", window, _exc_hint(exc)))
    return found


def _exc_hint(exc: BaseException) -> str:
    hint = exc.hint if isinstance(exc, ExternalValueError) else None
    return hint or _exc_reason(exc)


_UNREADABLE_REVIEW_SUFFIX = "; fix it in the task body, then run approve {gid}"


def _unreadable_external_line(
    gid: str, field_name: str, raw: str, hint: str, *, review: bool
) -> str:
    line = f"external gid={gid}: unreadable {field_name} '{raw}'; {hint}"
    if review:
        line += _UNREADABLE_REVIEW_SUFFIX.format(gid=gid)
    return line


def _report_unreadable_external_review(
    rows: Sequence[dict[str, Any]], *, now_dt: datetime, messages: list[str]
) -> None:
    for task in flatten_incomplete_tasks(list(rows)):
        body = task.get("body")
        if not isinstance(body, str) or not is_controlled_notes(body):
            continue
        sections = parse_sections(body)
        if sections is None:
            continue
        if parse_meta_field(sections, "state") != PipelineState.REVIEW.value:
            continue
        if parse_meta_field(sections, "owner") != OwnerType.EXTERNAL.value:
            continue
        if FlowType.parse(parse_meta_field(sections, "flow")) is not FlowType.DAG:
            continue
        gid = str(task.get("gid") or "")
        if not gid:
            continue
        for field_name, raw, hint in _unreadable_external_fields(sections, now_dt):
            messages.append(
                _unreadable_external_line(gid, field_name, raw, hint, review=True)
            )


def _sweep_incomplete_tasks(
    project_gid: str | None,
    *,
    dry_run: bool,
    now_dt: datetime,
    messages: list[str],
) -> None:
    pid = resolve_project_gid(project_gid)
    try:
        rows = task_store().list_tasks(pid)
    except Exception:
        _log.exception("[tasksmith] failed-job sweep: list_tasks failed")
        return
    _block_failed_running_ai_nodes(rows, dry_run=dry_run, messages=messages)
    _report_unreadable_external_review(rows, now_dt=now_dt, messages=messages)


def _job_status_unreadable(gid: str, exc: BaseException) -> str:
    return (
        f"failed_job gid={gid}: could not read job status ({_exc_reason(exc)}); "
        "the task stays RUNNING; check the executor queue and state directory, "
        "then run tick again"
    )


def _parent_completion_skip(gid: str) -> str | None:
    """None when the parent may be completed by its children; else "" (skip silently) or a report line."""
    task = task_store().get_task(gid)
    body = task.get("body")
    if task.get("completed") or not isinstance(body, str):
        return ""
    sections = parse_sections(body)
    if sections is None or parse_meta_field(sections, "state") != PipelineState.RUNNING.value:
        return ""
    parsed = parse_executor(parse_meta_field(sections, "executor") or "")
    binding = executor_kind(parsed[0]) if parsed else None
    if binding is None:
        return None
    try:
        generation = _latest_used_generation(gid, binding.executor)
    except RuntimeError as exc:
        return (
            f"completable_parent gid={gid}: could not read job status "
            f"({first_line(str(exc))}); the parent stays RUNNING"
        )
    return "" if generation is not None else None


def _block_failed_running_ai_nodes(
    rows: Sequence[dict[str, Any]],
    *,
    dry_run: bool,
    messages: list[str],
) -> None:
    for task in flatten_incomplete_tasks(list(rows)):
        body = task.get("body")
        if not isinstance(body, str) or not is_controlled_notes(body):
            continue
        sections = parse_sections(body)
        if sections is None:
            continue
        if parse_meta_field(sections, "state") != PipelineState.RUNNING.value:
            continue
        if parse_meta_field(sections, "owner") != OwnerType.AI.value:
            continue
        flow = parse_meta_field(sections, "flow")
        if FlowType.parse(flow) is not FlowType.DAG:
            continue
        gid = str(task.get("gid") or "")
        if not gid:
            continue
        # Route by kind only: a job already submitted must still surface its failure
        # even if the executor name has since stopped resolving via exists().
        parsed = parse_executor(parse_meta_field(sections, "executor") or "")
        if not parsed:
            continue
        kind, _name = parsed
        binding = executor_kind(kind)
        if binding is None:
            continue
        ex = binding.executor
        try:
            gen = _latest_used_generation(gid, ex)
        except RuntimeError as exc:
            messages.append(_job_status_unreadable(gid, exc))
            continue
        if gen is None:
            continue
        key = f"tasksmith:run:{gid}:{gen}"
        finish_retry = getattr(ex, "finish_retry", None)
        if callable(finish_retry):
            try:
                retry = finish_retry(key)
            except RuntimeError as exc:
                messages.append(_job_status_unreadable(gid, exc))
                continue
            if retry is not None:
                retry_path, retry_digest = retry
                if dry_run:
                    messages.append(f"dry-run finish_retry gid={gid}")
                    continue
                try:
                    retried = finish_node(
                        gid,
                        result_path=retry_path,
                        meta_digest=retry_digest,
                        permission=_executor_permission(ex),
                    )
                except Exception as exc:  # noqa: BLE001
                    messages.append(
                        f"finish_retry gid={gid} failed ({first_line(str(exc))})"
                    )
                    continue
                line = f"finish_retry gid={gid} → {retried.status.value}"
                if retried.failed:
                    line += f" ({first_line(retried.reason)})"
                messages.append(line)
                continue
        try:
            reason = ex.failure(key)
        except RuntimeError as exc:
            messages.append(_job_status_unreadable(gid, exc))
            continue
        if not reason:
            continue
        messages.append(f"failed_job gid={gid} → BLOCKED ({reason})")
        if dry_run:
            continue
        transition_task(
            gid,
            state=PipelineState.BLOCKED,
            actor="tasksmith-tick",
            execution_id=execution_id("tick-fail", gid),
            detail=_with_permission_hint(reason, _executor_permission(ex)),
        )


class TickStatus(str, Enum):
    ENQUEUED = "enqueued"
    REQUESTED_HUMAN = "requested_human"
    REMINDED = "reminded"
    NOOP = "noop"
    DRY_RUN = "dry_run"


@dataclass(frozen=True)
class TickResult:
    status: TickStatus
    task_gid: str | None = None
    name: str | None = None
    order_path: str | None = None
    idempotency_key: str | None = None
    order_preview: str | None = None
    message: str = ""
    request_text: str | None = None
    reminded_gids: tuple[str, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", TickStatus(self.status))
    warnings: tuple[str, ...] = ()


def _reconcile_counts(result: ReconcileResult) -> dict[str, int]:
    return {
        "ready": len(result.ready),
        "review": len(result.review),
        "waiting_human": len(result.waiting_human),
        "waiting_external": len(result.waiting_external),
        "blocked": len(result.blocked),
        "drift": len(result.drift),
        "overdue": len(result.overdue),
        "unmanaged": len(result.unmanaged),
        "completable_parents": len(result.completable_parents),
        "unsectioned": len(result.unsectioned),
        "section_unresolved": len(getattr(result, "section_unresolved", None) or []),
        "adoptable_completions": len(result.adoptable_completions),
        "adoptable_reopens": len(result.adoptable_reopens),
        "inverted_periods": len(getattr(result, "inverted_periods", None) or []),
    }


def _is_quiet_hours(now: datetime, quiet_hours: list[str]) -> bool:
    """Whether the current time is within quiet_hours (start, end), including midnight wrap."""
    if not quiet_hours or len(quiet_hours) != 2:
        return False
    sh, sm = parse_hhmm(quiet_hours[0])
    eh, em = parse_hhmm(quiet_hours[1])
    now_jst = now.astimezone(tz())
    now_min = now_jst.hour * 60 + now_jst.minute
    start_min = sh * 60 + sm
    end_min = eh * 60 + em
    if start_min <= end_min:
        return start_min <= now_min < end_min
    return now_min >= start_min or now_min < end_min


def _not_before_reached(
    task_gid: str, sections: dict[str, str], *, now_dt: datetime, messages: list[str]
) -> bool:
    raw = parse_meta_field(sections, "not_before")
    if not raw:
        return True
    try:
        not_before = parse_check_at(raw)
    except ValueError:
        messages.append(f"held gid={task_gid}: unreadable not_before {raw}")
        return False
    if not_before <= now_dt:
        return True
    return False


def _start_on_reached(
    task_gid: str, sections: dict[str, str], *, now_dt: datetime, messages: list[str]
) -> bool:
    raw = parse_meta_field(sections, "start_on")
    if not raw:
        return True
    try:
        start_on = parse_date(parse_due_on(raw))
    except ValueError:
        messages.append(f"held gid={task_gid}: unreadable start_on {raw}")
        return False
    return now_dt.astimezone(tz()).date() >= start_on


def _startable(node: ReconcileNode, *, now_dt: datetime, messages: list[str]) -> bool:
    body = node.body
    if not isinstance(body, str):
        return True
    sections = parse_sections(body)
    if sections is None:
        return True
    start_ok = True
    if node.owner_type == OwnerType.AI.value:
        start_ok = _start_on_reached(node.task_gid, sections, now_dt=now_dt, messages=messages)
    return _not_before_reached(node.task_gid, sections, now_dt=now_dt, messages=messages) and start_ok


def _held_format_invalid_message(task_gid: str) -> str:
    detail = language().violations["design_doc.format_invalid.detail"].format(current=FORMAT_VERSION)
    return f"held gid={task_gid}: [design_doc.format_invalid] {detail}"


def _design_doc_gate(
    node: ReconcileNode,
    *,
    dry_run: bool,
    messages: list[str],
    actor: str = "tasksmith-tick",
    now_dt: datetime | None = None,
) -> bool:
    """Return whether a READY node may proceed. On violations, move to REVIEW when not dry-run."""
    body = node.body
    if not isinstance(body, str):
        messages.append(_held_format_invalid_message(node.task_gid))
        return False
    sections = parse_sections(body)
    if sections is None:
        messages.append(_held_format_invalid_message(node.task_gid))
        return False
    is_subtask = node.parent_gid is not None
    violations = check_design_doc(sections, body=body, is_subtask=is_subtask)
    if not violations:
        return True
    listing = format_violations_comment(violations)
    detail = language().messages["control_plane.gate_violation"].format(listing=listing)
    if not dry_run:
        transition_task(
            node.task_gid,
            state=PipelineState.REVIEW,
            actor=actor,
            execution_id=execution_id("design-gate", node.task_gid),
            detail=detail,
        )
    messages.append(
        f"design_doc_gate: {node.task_gid} → REVIEW ({len(violations)} violations)"
    )
    if node.owner_type == OwnerType.EXTERNAL.value:
        for field_name, raw, hint in _unreadable_external_fields(
            sections, now_dt or datetime.now(tz())
        ):
            messages.append(
                _unreadable_external_line(
                    node.task_gid, field_name, raw, hint, review=True
                )
            )
    return False


def _ready_after_auto_ready(
    nodes: Sequence[ReconcileNode],
    *,
    dry_run: bool,
    now_dt: datetime,
    messages: list[str],
) -> list[ReconcileNode]:
    """Return nodes auto-approved in this tick that pass the READY gates, in input order."""
    passed: list[ReconcileNode] = []
    for node in nodes:
        body = node.body
        if not dry_run:
            fetched = task_store().get_task(node.task_gid).get("body")
            body = fetched if isinstance(fetched, str) else None
        ready_node = replace(
            node,
            pipeline_state=PipelineState.READY.value,
            category=ReconcileCategory.READY,
            body=body,
        )
        if not _design_doc_gate(
            ready_node, dry_run=dry_run, messages=messages, now_dt=now_dt
        ):
            continue
        if not _startable(ready_node, now_dt=now_dt, messages=messages):
            continue
        passed.append(ready_node)
    return passed


def _meta_int(sections: dict[str, str], key: str, *, default: int = 0) -> int:
    raw = parse_meta_field(sections, key)
    if raw is None or not str(raw).strip():
        return default
    try:
        return int(str(raw).strip())
    except ValueError:
        return default


def _external_check_in_quiet(body: str | None) -> bool:
    if not isinstance(body, str):
        return False
    sections = parse_sections(body)
    if sections is None:
        return False
    return parse_meta_field(sections, "check_in_quiet") == "yes"


def _notify_external(name: str, text: str, report_to: str | None, messages: list[str]) -> None:
    from tasksmith.runtime import human_channel

    try:
        ch = human_channel()
        if report_to:
            ch.follow_up(report_to, text)
        else:
            ch.announce(text)
    except Exception as exc:
        messages.append(f"external notify failed ({name}): {exc}")


def _task_state_is(gid: str, state: PipelineState) -> bool:
    """True when the stored body state equals ``state``; a failed read counts as no."""
    try:
        body = task_store().get_task(gid).get("body")
        sections = parse_sections(body) if isinstance(body, str) else None
        return sections is not None and parse_meta_field(sections, "state") == state.value
    except Exception:  # noqa: BLE001
        return False


def _run_external_probes(
    result: ReconcileResult,
    *,
    max_external: int,
    now_dt: datetime,
    dry_run: bool,
    in_quiet: bool,
    channel_available: bool,
    messages: list[str],
    counts: dict[str, int],
) -> None:
    waiting = [n for n in result.waiting_external if n.flow_type is FlowType.DAG]
    gated: list[ReconcileNode] = []
    for node in waiting:
        if not _design_doc_gate(node, dry_run=dry_run, messages=messages, now_dt=now_dt):
            continue
        gated.append(node)

    if in_quiet:
        waiting_count = len(gated)
        gated = [node for node in gated if _external_check_in_quiet(node.body)]
        if not gated:
            if waiting_count:
                messages.append(language().messages["tick.skip_external_quiet"])
            return
    if not dry_run and not channel_available:
        if gated:
            messages.append("skip external: human_channel not installed")
        return

    due: list[tuple[datetime, ReconcileNode]] = []
    for node in gated:
        body = node.body
        if not isinstance(body, str):
            task = task_store().get_task(node.task_gid)
            body = task.get("body") if isinstance(task.get("body"), str) else None
        if not isinstance(body, str):
            continue
        sections = parse_sections(body)
        if sections is None:
            continue
        raw_at = parse_meta_field(sections, "check_at")
        if not raw_at:
            continue
        try:
            check_at = parse_check_at(raw_at)
        except ValueError as exc:
            messages.append(
                _unreadable_external_line(
                    node.task_gid, "check_at", raw_at, _exc_hint(exc), review=False
                )
            )
            continue
        if check_at <= now_dt:
            due.append((check_at, node))

    due.sort(key=lambda item: item[0])
    selected = [node for _, node in due[:max_external]]
    texts = language().messages
    checked = 0

    for node in selected:
        if dry_run:
            messages.append(f"dry-run external: gid={node.task_gid}")
            continue

        task = task_store().get_task(node.task_gid)
        body = task.get("body")
        if not isinstance(body, str):
            continue
        sections = parse_sections(body)
        if sections is None:
            continue
        window = parse_meta_field(sections, "check_window")
        if window:
            try:
                if not in_window(now_dt, window):
                    next_at = next_window_start(now_dt, window)
                    body = update_meta_field(
                        body, "check_at", format_check_at(next_at), create=True
                    )
                    task_store().update_task(node.task_gid, body=body)
                    messages.append(
                        f"external gid={node.task_gid} deferred"
                    )
                    continue
            except ValueError as exc:
                messages.append(
                    _unreadable_external_line(
                        node.task_gid, "check_window", window, _exc_hint(exc), review=False
                    )
                )
                continue

        check_name = parse_meta_field(sections, "check") or ""
        probe = resolve_probe(check_name)
        params = parse_check_params(sections)
        check_every = _meta_int(sections, "check_every", default=60)
        check_max = _meta_int(sections, "check_max", default=5)
        checks = _meta_int(sections, "_checks", default=0)
        report_to = parse_meta_field(sections, "report_to")

        outcome = "deferred"
        # Probe phase: only errors here are failed checks.
        probe_error: Exception | None = None
        status: ProbeStatus | None = None
        report = ""
        msg = ""
        notify = False
        try:
            if probe is None:
                raise NotConfiguredError(
                    "probe not found",
                    hint=f"register a probe for check '{check_name}' in Settings.probes",
                )
            probe_result = probe(task, params)
            status = ProbeStatus.parse(probe_result.status)
            report = (probe_result.report or "").strip()
            msg = report or texts["external.done"].format(name=node.name)
            notify = bool(probe_result.notify)
        except Exception as exc:
            probe_error = exc

        # Store phase: a failed write is not a failed check.
        try:
            if probe_error is None and status is ProbeStatus.DONE:
                try:
                    transition_task(
                        node.task_gid,
                        state=PipelineState.DONE,
                        actor="tasksmith-tick",
                        execution_id=execution_id("external-done", node.task_gid),
                        detail=report or msg,
                    )
                except Exception:
                    if not _task_state_is(node.task_gid, PipelineState.DONE):
                        raise
                if notify:
                    _notify_external(node.name, msg, report_to, messages)
                outcome = "done"
            elif probe_error is None and status in (ProbeStatus.SPEAK, ProbeStatus.CONTINUE):
                assert status is not None
                if status is ProbeStatus.SPEAK and report:
                    _notify_external(node.name, report, report_to, messages)
                checks += 1
                body = update_meta_field(body, "_checks", str(checks), create=True)
                if checks >= check_max:
                    exhausted = texts["external.exhausted"].format(
                        name=node.name, count=checks
                    )
                    _notify_external(node.name, exhausted, report_to, messages)
                    task_store().update_task(node.task_gid, body=body)
                    transition_task(
                        node.task_gid,
                        state=PipelineState.BLOCKED,
                        actor="tasksmith-tick",
                        execution_id=execution_id("external-blocked", node.task_gid),
                        detail=exhausted,
                    )
                    outcome = "blocked"
                else:
                    next_at = now_dt + timedelta(minutes=check_every)
                    body = update_meta_field(
                        body, "check_at", format_check_at(next_at), create=True
                    )
                    task_store().update_task(node.task_gid, body=body)
                    outcome = status.value
            elif probe_error is not None:
                err_line = _exc_reason(probe_error)
                task_store().add_comment(
                    node.task_gid,
                    texts["external.probe_error"].format(error=err_line),
                )
                checks += 1
                body = update_meta_field(body, "_checks", str(checks), create=True)
                if checks >= check_max:
                    exhausted = texts["external.exhausted"].format(
                        name=node.name, count=checks
                    )
                    _notify_external(node.name, exhausted, report_to, messages)
                    task_store().update_task(node.task_gid, body=body)
                    transition_task(
                        node.task_gid,
                        state=PipelineState.BLOCKED,
                        actor="tasksmith-tick",
                        execution_id=execution_id("external-blocked", node.task_gid),
                        detail=exhausted,
                    )
                    outcome = "blocked"
                else:
                    next_at = now_dt + timedelta(minutes=check_every)
                    body = update_meta_field(
                        body, "check_at", format_check_at(next_at), create=True
                    )
                    task_store().update_task(node.task_gid, body=body)
                    outcome = "continue"
        except Exception as exc:
            messages.append(
                texts["tick.external_store_failed"].format(
                    gid=node.task_gid, error=first_line(str(exc))
                )
            )
            continue

        checked += 1
        messages.append(f"external gid={node.task_gid} {outcome}")

    if checked:
        counts["external_checked"] = counts.get("external_checked", 0) + checked


@dataclass(frozen=True)
class AdoptResult:
    adopted: list[str]  # GIDs moved to DONE (the target GIDs in dry-run)
    reopened: list[str]  # GIDs moved to REVIEW / READY (the target GIDs in dry-run)
    unregistered: list[str]  # GIDs whose pending was cleared
    errors: list[str]  # "gid: exception message" (one failure does not stop the others)
    dry_run: bool


def adopt_completions(
    result: ReconcileResult,
    *,
    max_adopt: int = 10,
    dry_run: bool = False,
) -> AdoptResult:
    """Adopt into the body state a completion / revert-to-incomplete a human made in the store (deterministic).

    adoptable_completions are processed first, adoptable_reopens with the remaining slots
    (max_adopt in total).
    """
    if max_adopt < 0:
        raise InvalidValueError("--max-adopt must be 0 or greater", hint=_max_hint("--max-adopt"))

    adopted: list[str] = []
    reopened: list[str] = []
    unregistered: list[str] = []
    errors: list[str] = []
    completions = result.adoptable_completions[:max_adopt]
    reopens = result.adoptable_reopens[: max_adopt - len(completions)]

    for node in completions:
        gid = node.task_gid
        if dry_run:
            adopted.append(gid)
            continue
        try:
            transition_task(
                gid,
                state=PipelineState.DONE,
                actor="tasksmith-adopt",
                execution_id=execution_id("adopt-done", gid),
                detail=language().messages["adopt.done_detail"],
            )
            adopted.append(gid)
        except Exception as exc:
            errors.append(f"{gid}: {exc}")

    for node in reopens:
        gid = node.task_gid
        if dry_run:
            reopened.append(gid)
            continue
        target = (
            PipelineState.REVIEW if node.flow_type is FlowType.DAG else PipelineState.READY
        )
        try:
            task = task_store().get_task(gid)
            body = task.get("body")
            if isinstance(body, str) and is_controlled_notes(body):
                secs = parse_sections(body)
                if secs and parse_meta_field(secs, "_review_requested"):
                    task_store().update_task(
                        gid,
                        body=update_meta_field(body, "_review_requested", ""),
                    )
            transition_task(
                gid,
                state=target,
                actor="tasksmith-adopt",
                execution_id=execution_id("adopt-reopen", gid),
                detail=language().messages["adopt.reopen_detail"],
            )
            reopened.append(gid)
        except Exception as exc:
            errors.append(f"{gid}: {exc}")

    return AdoptResult(
        adopted=adopted,
        reopened=reopened,
        unregistered=unregistered,
        errors=errors,
        dry_run=dry_run,
    )


class SectionOutcome(str, Enum):
    MOVED = "moved"
    ADOPTED = "adopted"
    CLASSIFIED = "classified"
    INHERITED = "inherited"
    UNRESOLVED = "unresolved"
    SKIPPED = "skipped"


SECTION_OUTCOMES: tuple[str, ...] = tuple(o.value for o in SectionOutcome)


@dataclass(frozen=True)
class SectionAssignment:
    task_gid: str
    name: str
    outcome: SectionOutcome
    section_id: str | None

    def __post_init__(self) -> None:
        object.__setattr__(self, "outcome", SectionOutcome(self.outcome))


def _decide_section(
    node: ReconcileNode,
    notes: str,
    *,
    config: Any,
    decided: dict[str, str | None],
) -> tuple[SectionOutcome, str | None, bool, bool]:
    """Decide (outcome, section_id, whether to write the body, whether to move) for one item (deterministic, no LLM)."""
    from tasksmith.sections import classify_section

    secs = parse_sections(notes) if notes else None
    body_section = parse_meta_field(secs, "section") if secs else None
    body_id = config.normalize_id(body_section) if body_section else None

    if node.parent_gid is not None:
        # a subtask does not belong to a section (sec. 9.5); only the body inherits the parent's id
        if body_id:
            return SectionOutcome.INHERITED, body_id, False, False
        parent_id = decided.get(node.parent_gid) if node.parent_gid in decided else None
        inherited = parent_id or (config.normalize_id(node.section_hint) if node.section_hint else None)
        if inherited:
            return SectionOutcome.INHERITED, inherited, True, False
        return SectionOutcome.UNRESOLVED, None, True, False

    if body_id:
        return SectionOutcome.MOVED, body_id, False, True
    hint_id = config.normalize_id(node.section_hint) if node.section_hint else None
    if hint_id:
        return SectionOutcome.ADOPTED, hint_id, True, False
    objective = objective_text(secs) if secs else ""
    classified = classify_section(node.name, objective, config=config)
    sec_def = config.by_id(classified) if classified else None
    if sec_def is not None and not sec_def.default:
        return SectionOutcome.CLASSIFIED, sec_def.id, True, True
    return SectionOutcome.UNRESOLVED, None, True, False


def assign_sections(
    result: ReconcileResult,
    *,
    config: Any,
    max_section: int,
    dry_run: bool,
    now: datetime | None = None,
    warnings: list[str] | None = None,
) -> list[SectionAssignment]:
    """Fill in the body section: of unsectioned tasks and move parents in the default lane into a lane.

    Order: adopt (non-default lane in the store) -> classify (parents in the default lane only)
    -> inherit (subtasks). The cap max_section counts the items for which a write (body update
    or move) was done. state, owner and flow are not changed. One exception is pushed to
    warnings and processing goes on.
    """
    if max_section < 0:
        raise InvalidValueError("--max-section must be 0 or greater", hint=_max_hint("--max-section"))
    if max_section == 0:
        return []
    now_iso = format_offset_seconds(now or datetime.now(tz()), tz())
    parents = [n for n in result.unsectioned if n.parent_gid is None]
    subs = [n for n in result.unsectioned if n.parent_gid is not None]
    unsectioned_parents = {n.task_gid for n in parents}
    decided: dict[str, str | None] = {}
    out: list[SectionAssignment] = []
    writes = 0

    for node in parents + subs:
        is_sub = node.parent_gid is not None
        if writes >= max_section or (
            is_sub and node.parent_gid in unsectioned_parents and node.parent_gid not in decided
        ):
            # cap reached, or the parent is unprocessed in this tick. The cap is not consumed
            if is_sub:
                out.append(SectionAssignment(node.task_gid, node.name, SectionOutcome.SKIPPED, None))
            continue
        try:
            if dry_run:
                notes = result.section_notes.get(node.task_gid, "")
            else:
                # re-fetch so that human edits made after reconcile are not overwritten
                task = task_store().get_task(node.task_gid)
                body = task.get("body")
                notes = body if isinstance(body, str) else ""
            outcome, section_id, write_body, move = _decide_section(
                node, notes, config=config, decided=decided
            )
            if not dry_run:
                if write_body:
                    if section_id:
                        new_notes = update_meta_field(notes, "section", section_id, create=True)
                    else:
                        new_notes = update_meta_field(
                            notes, SECTION_UNRESOLVED_KEY, now_iso, create=True
                        )
                    task_store().update_task(node.task_gid, body=new_notes)
                if move and section_id:
                    task_store().update_task(
                        node.task_gid, section_gid=config.by_id(section_id).gid
                    )
        except Exception:
            _log.exception("[tasksmith] assign_sections failed gid=%s", node.task_gid)
            if warnings is not None:
                warnings.append(f"assign_sections warning gid={node.task_gid}")
            continue
        if write_body or move:
            writes += 1
        if not is_sub:
            decided[node.task_gid] = section_id
        out.append(SectionAssignment(node.task_gid, node.name, outcome, section_id))
    return out


def section_counts(assignments: Sequence[SectionAssignment]) -> dict[str, int]:
    counts = {k: 0 for k in SECTION_OUTCOMES}
    for a in assignments:
        counts[a.outcome] = counts.get(a.outcome, 0) + 1
    return counts


def _notes_for_assign(result: ReconcileResult, node: ReconcileNode) -> str:
    if node.task_gid in result.section_notes:
        return result.section_notes[node.task_gid]
    return node.body if isinstance(node.body, str) else ""


def _assign_sections_step(
    result: ReconcileResult,
    *,
    max_section: int,
    dry_run: bool,
    now: datetime | None,
    counts: dict[str, int],
) -> tuple[ReconcileResult, list[str]]:
    """Assign lanes before the READY gate; refresh bodies on ``ready`` / ``adoptable_reopens``."""
    config = load_sections_config()
    if config is None:
        return result, ["assign_sections skipped: sections config missing"]
    messages: list[str] = []
    now_iso = format_offset_seconds(now or datetime.now(tz()), tz())
    assignments = assign_sections(
        result,
        config=config,
        max_section=max_section,
        dry_run=dry_run,
        now=now,
        warnings=messages,
    )
    by_outcome = section_counts(assignments)
    sectioned = sum(
        by_outcome[k]
        for k in (
            SectionOutcome.MOVED,
            SectionOutcome.ADOPTED,
            SectionOutcome.CLASSIFIED,
            SectionOutcome.INHERITED,
        )
    )
    counts["sectioned"] = sectioned
    if dry_run:
        for a in assignments:
            messages.append(
                f"dry-run section gid={a.task_gid} outcome={a.outcome.value}"
                f" section={a.section_id or '-'} name={a.name}"
            )
    messages.append(
        f"{'dry-run ' if dry_run else ''}assign_sections: sectioned={sectioned}"
        f" unresolved={by_outcome[SectionOutcome.UNRESOLVED]}"
        f" skipped={by_outcome[SectionOutcome.SKIPPED]}"
    )

    body_by_gid: dict[str, str] = {}
    for a in assignments:
        node = next(
            (n for n in result.unsectioned if n.task_gid == a.task_gid),
            None,
        )
        if node is None:
            continue
        notes = _notes_for_assign(result, node)
        if not notes and not dry_run:
            task = task_store().get_task(a.task_gid)
            body = task.get("body")
            notes = body if isinstance(body, str) else ""
        if a.section_id and notes:
            body_by_gid[a.task_gid] = update_meta_field(notes, "section", a.section_id, create=True)
        elif a.outcome is SectionOutcome.UNRESOLVED and notes:
            body_by_gid[a.task_gid] = update_meta_field(
                notes, SECTION_UNRESOLVED_KEY, now_iso, create=True
            )
        elif not dry_run:
            task = task_store().get_task(a.task_gid)
            body = task.get("body")
            notes = body if isinstance(body, str) else ""
            if isinstance(notes, str) and notes:
                body_by_gid[a.task_gid] = notes

    def _refresh(nodes: list[ReconcileNode]) -> list[ReconcileNode]:
        out: list[ReconcileNode] = []
        for n in nodes:
            if n.task_gid in body_by_gid:
                out.append(replace(n, body=body_by_gid[n.task_gid]))
            else:
                out.append(n)
        return out

    held_gids: set[str] = set()
    if max_section > 0:
        defer_gids = {n.task_gid for n in result.ready} | {
            n.task_gid for n in result.adoptable_reopens
        }
        unsectioned_parents = {n.task_gid for n in result.unsectioned if n.parent_gid is None}
        assign_by_gid = {a.task_gid: a for a in assignments}
        for gid in unsectioned_parents:
            if gid not in defer_gids:
                continue
            rec = assign_by_gid.get(gid)
            if rec is not None and rec.section_id:
                continue
            if rec is not None and rec.outcome is SectionOutcome.UNRESOLVED:
                continue
            held_gids.add(gid)
            messages.append(f"held gid={gid}: section not decided in this tick")

    ready = [n for n in _refresh(result.ready) if n.task_gid not in held_gids]
    adoptable_reopens = [
        n for n in _refresh(result.adoptable_reopens) if n.task_gid not in held_gids
    ]
    new_result = replace(result, ready=ready, adoptable_reopens=adoptable_reopens)
    return new_result, messages

def tick(
    project_gid: str | None = None,
    *,
    dry_run: bool = False,
    max_running: int = 1,
    max_human: int = 3,
    max_review: int = 1,
    max_rollup: int = 5,
    max_adopt: int = 10,
    max_section: int = 5,
    max_external: int = 3,
    metrics_path: Path | None = None,
    digest_state_path: Path | None = None,
    now: datetime | None = None,
    event_sink: EventSink | None = None,
    on_reconcile: Callable[[ReconcileResult], None] | None = None,
) -> TickResult:
    """Advance READY HUMAN / AI nodes and remind overdue WAITING_HUMAN nodes."""
    started = time.monotonic()
    def _emit(result: TickResult) -> TickResult:
        append_metrics(
            {
                "kind": "tasksmith_tick",
                "timestamp": utc_now_iso(),
                "status": result.status,
                "task_gid": result.task_gid,
                "elapsed_seconds": max(0.0, time.monotonic() - started),
                "message": result.message,
                "counts": result.counts,
                "warnings": list(result.warnings),
            },
            metrics_path=metrics_path,
        )
        return result

    try:
        body_result = _tick_body(
                project_gid,
                dry_run=dry_run,
                max_running=max_running,
                max_human=max_human,
                max_review=max_review,
                max_rollup=max_rollup,
                max_adopt=max_adopt,
                max_section=max_section,
                max_external=max_external,
                metrics_path=metrics_path,
                digest_state_path=digest_state_path,
                now=now,
                event_sink=event_sink,
                on_reconcile=on_reconcile,
            )
        if dry_run:
            return body_result
        return _emit(body_result)
    except Exception as exc:
        if not dry_run:
            append_metrics(
                {
                    "kind": "tasksmith_tick",
                    "timestamp": utc_now_iso(),
                    "status": "error",
                    "task_gid": None,
                    "elapsed_seconds": max(0.0, time.monotonic() - started),
                    "message": f"{type(exc).__name__}: {exc}",
                },
                metrics_path=metrics_path,
            )
        raise


def _tick_body(
    project_gid: str | None = None,
    *,
    dry_run: bool = False,
    max_running: int = 1,
    max_human: int = 3,
    max_review: int = 1,
    max_rollup: int = 5,
    max_adopt: int = 10,
    max_section: int = 5,
    max_external: int = 3,
    metrics_path: Path | None = None,
    digest_state_path: Path | None = None,
    now: datetime | None = None,
    event_sink: EventSink | None = None,
    on_reconcile: Callable[[ReconcileResult], None] | None = None,
) -> TickResult:
    """The tick body (called from the metrics wrapper)."""
    from tasksmith.runtime import human_channel_installed

    if max_running < 0:
        raise InvalidValueError("--max must be 0 or greater", hint=_max_hint("--max"))
    if max_human < 0:
        raise InvalidValueError("--max-human must be 0 or greater", hint=_max_hint("--max-human"))
    if max_review < 0:
        raise InvalidValueError("--max-review must be 0 or greater", hint=_max_hint("--max-review"))
    if max_rollup < 0:
        raise InvalidValueError("--max-rollup must be 0 or greater", hint=_max_hint("--max-rollup"))
    if max_adopt < 0:
        raise InvalidValueError("--max-adopt must be 0 or greater", hint=_max_hint("--max-adopt"))
    if max_section < 0:
        raise InvalidValueError("--max-section must be 0 or greater", hint=_max_hint("--max-section"))
    if max_external < 0:
        raise InvalidValueError("--max-external must be 0 or greater", hint=_max_hint("--max-external"))
    result = reconcile(project_gid)
    if on_reconcile is not None:
        try:
            on_reconcile(result)
        except Exception:
            _log.warning(
                "on_reconcile failed; fix the on_reconcile callback",
                exc_info=True,
            )

    counts = _reconcile_counts(result)
    warnings_t = tuple(result.warnings)
    st = settings()
    now_dt = now or datetime.now(tz())
    quiet_hours = list(st.quiet_hours) if st.quiet_hours else None
    in_quiet = _is_quiet_hours(now_dt, quiet_hours) if quiet_hours else False
    messages: list[str] = []
    messages.extend(result.warnings)

    # count personal nodes (state sync only, not a reminder target)
    personal_review = [n for n in result.review if n.flow_type is not FlowType.DAG]
    if personal_review:
        counts["personal"] = len(personal_review)

    # unsectioned: managed tasks with no section set / left in the default lane
    if result.unsectioned:
        counts["unsectioned"] = len(result.unsectioned)
        messages.append(language().messages["tick.unsectioned_count"].format(count=len(result.unsectioned)))

    if max_section > 0 and result.unsectioned:
        result, assign_msgs = _assign_sections_step(
            result,
            max_section=max_section,
            dry_run=dry_run,
            now=now_dt,
            counts=counts,
        )
        messages.extend(assign_msgs)

    # adopt nodes a human set back to completed / not completed in the store into state (parent completion is picked up on the next tick)
    adopt = adopt_completions(
        result, max_adopt=max_adopt, dry_run=dry_run
    )
    counts["adopted"] = len(adopt.adopted)
    counts["reopened"] = len(adopt.reopened)
    prefix = "dry-run " if dry_run else ""
    if adopt.adopted:
        messages.append(f"{prefix}adopted: {', '.join(adopt.adopted)}")
    if adopt.reopened:
        messages.append(f"{prefix}reopened: {', '.join(adopt.reopened)}")
    for err in adopt.errors:
        messages.append(f"adopt error: {err}")
    _sweep_incomplete_tasks(project_gid, dry_run=dry_run, now_dt=now_dt, messages=messages)
    channel_available = human_channel_installed()
    if not dry_run and not channel_available:
        if result.waiting_human:
            messages.append("skip remind: human_channel not installed")
        reminded: list[str] = []
    else:
        reminded = remind_waiting_humans(
            result.waiting_human,
            remind_after_hours=int(st.remind_after_hours),
            remind_max_count=int(st.remind_max_count),
            dry_run=dry_run,
            project_gid=project_gid,
            now=now_dt,
        )
    if reminded:
        messages.append(f"reminded: {', '.join(reminded)}")

    # move completable parents to DONE (dry-run only reports)
    completed_parents: list[str] = []
    for node in result.completable_parents:
        if dry_run:
            messages.append(f"dry-run completable_parent: gid={node.task_gid} name={node.name!r}")
            continue
        skip_reason = _parent_completion_skip(node.task_gid)
        if skip_reason is not None:
            if skip_reason:
                messages.append(skip_reason)
            continue
        finish_running_task(
            node.task_gid,
            state=PipelineState.DONE,
            actor="tasksmith-tick",
            execution_id=execution_id("parent-done", node.task_gid),
            detail=language().messages["tick.parent_done_detail"],
        )
        completed_parents.append(node.task_gid)
        messages.append(f"completed_parent gid={node.task_gid}")

    # check_design_doc before selecting READY. Violating nodes go to REVIEW.
    # use the body already fetched by reconcile.
    gated_ready: list[ReconcileNode] = []
    for node in result.ready:
        if not _design_doc_gate(node, dry_run=dry_run, messages=messages, now_dt=now_dt):
            continue
        if not _startable(node, now_dt=now_dt, messages=messages):
            continue
        gated_ready.append(node)

    _run_external_probes(
        result,
        max_external=max_external,
        now_dt=now_dt,
        dry_run=dry_run,
        in_quiet=in_quiet,
        channel_available=channel_available,
        messages=messages,
        counts=counts,
    )

    review_remaining = list(result.review)
    auto_ready_count = 0
    auto_ready_gids: set[str] = set()
    auto_ready_nodes: list[ReconcileNode] = []
    for node in review_remaining:
        if node.flow_type is not FlowType.DAG:
            continue
        if node.owner_type != OwnerType.AI.value:
            continue
        body = node.body
        if not isinstance(body, str):
            continue
        sections = parse_sections(body)
        if sections is None:
            continue
        if parse_meta_field(sections, "_review_requested"):
            continue
        stories = task_store().get_task_stories(node.task_gid)
        reasons = review_reasons(
            sections,
            body=body,
            stories=stories,
            is_subtask=node.parent_gid is not None,
        )
        if reasons:
            continue
        if dry_run:
            messages.append(f"dry-run auto_ready gid={node.task_gid}")
            auto_ready_gids.add(node.task_gid)
            auto_ready_nodes.append(node)
            auto_ready_count += 1
            continue
        actual = transition_task(
            node.task_gid,
            state=PipelineState.READY,
            actor="tasksmith-tick",
            execution_id=execution_id("auto-ready", node.task_gid),
            detail="auto_ready: REVIEW -> READY (no violations, no judgments)",
        )
        if actual == PipelineState.READY:
            messages.append(f"auto_ready gid={node.task_gid}")
            auto_ready_gids.add(node.task_gid)
            auto_ready_nodes.append(node)
            auto_ready_count += 1
    if auto_ready_count:
        counts["auto_ready"] = auto_ready_count
    if auto_ready_gids:
        review_remaining = [n for n in review_remaining if n.task_gid not in auto_ready_gids]
    gated_ready.extend(
        _ready_after_auto_ready(auto_ready_nodes, dry_run=dry_run, now_dt=now_dt, messages=messages)
    )

    review_after_elaborate = list(review_remaining)
    if in_quiet:
        if review_remaining or result.overdue:
            messages.append(language().messages["tick.skip_review_digest_quiet"])
    elif not dry_run and not channel_available:
        if review_remaining or result.overdue:
            messages.append("skip review/digest: human_channel not installed")
    else:
        messages.extend(
            request_review_batch(
                review_remaining,
                project_gid=project_gid,
                max_review=max_review,
                dry_run=dry_run,
                now=now,
                event_sink=event_sink,
            )
        )
        messages.extend(
            post_review_digest(
                review=review_after_elaborate,
                overdue=result.overdue,
                inverted_periods=getattr(result, "inverted_periods", None) or [],
                dry_run=dry_run,
                digest_state_path=digest_state_path,
                now=now,
            )
        )

    human_ready = [n for n in gated_ready if n.owner_type == OwnerType.HUMAN.value and n.flow_type is FlowType.DAG]
    counts["human_ready"] = len(human_ready)
    ai_ready = [n for n in gated_ready if n.owner_type == OwnerType.AI.value and n.flow_type is FlowType.DAG]

    human_result: RequestHumanResult | None = None
    waiting_count = len(result.waiting_human)
    if human_ready and waiting_count < max_human and not in_quiet:
        node = human_ready[0]
        channel_id = st.request_channel_id
        channel_ok = isinstance(channel_id, str) and bool(channel_id.strip())
        if not channel_ok:
            messages.append(language().messages["tick.skip_human_no_channel"])
        elif not channel_available:
            messages.append("skip human channel: human_channel not installed")
        elif dry_run:
            task = task_store().get_task(node.task_gid)
            secs = parse_sections(task.get("body") if isinstance(task.get("body"), str) else "")
            preview = (
                build_human_request_text(task_name=node.name, sections=secs or {})
                if secs
                else ""
            )
            human_result = RequestHumanResult(
                task_gid=node.task_gid,
                channel_id=channel_id if isinstance(channel_id, str) else None,
                thread_ts=None,
                request_text=preview,
                dry_run=True,
            )
            messages.append(f"dry-run human: gid={node.task_gid} name={node.name!r}")
        else:
            human_result = request_human(
                node.task_gid,
                project_gid=project_gid,
                dry_run=False,
                event_sink=event_sink,
            )
            messages.append(
                f"requested_human gid={human_result.task_gid} channel={human_result.channel_id} ts={human_result.thread_ts}"
            )
    elif human_ready and waiting_count >= max_human:
        messages.append(
            language().messages["tick.skip_human_cap"].format(
                waiting_count=waiting_count, max_human=max_human
            )
        )

    # AI path
    running = _count_running_from_project(project_gid)
    if ai_ready and running < max_running:
        node = ai_ready[0]
        task = task_store().get_task(node.task_gid)
        body = task.get("body")
        sections = parse_sections(body) if isinstance(body, str) else None
        order_preview = ""
        resolved: tuple[str, str, ExecutorKind] | None = None
        if sections:
            resolved, skill_err = _resolve_executor(sections)
            if skill_err:
                messages.append(f"ai_executor: {node.task_gid} → BLOCKED ({skill_err})")
                if not dry_run:
                    transition_task(
                        node.task_gid,
                        state=PipelineState.BLOCKED,
                        actor="tasksmith-tick",
                        execution_id=execution_id("tick", node.task_gid),
                        detail=skill_err,
                    )
                return TickResult(
                    status=TickStatus.NOOP,
                    task_gid=node.task_gid,
                    name=node.name,
                    reminded_gids=tuple(reminded),
                    counts=counts,
                    warnings=warnings_t,
                    message="\n".join(messages),
                )
            if resolved is not None:
                run_kind, run_name, _binding = resolved
                order_preview = _build_run_prompt(sections, kind=run_kind, name=run_name)
        if dry_run:
            messages.append(f"dry-run ai: gid={node.task_gid} name={node.name!r}")
            return TickResult(
                status=TickStatus.DRY_RUN,
                task_gid=node.task_gid,
                name=node.name,
                order_preview=order_preview,
                request_text=human_result.request_text if human_result else None,
                reminded_gids=tuple(reminded),
                counts=counts,
                warnings=warnings_t,
                message=(
                    "\n".join(messages)
                    + (f"\n--- order ---\n{order_preview}" if order_preview else "")
                    + (
                        f"\n--- human request ---\n{human_result.request_text}"
                        if human_result
                        else ""
                    )
                ).strip(),
            )

        if sections is None or resolved is None:
            messages.append(_held_format_invalid_message(node.task_gid))
            return TickResult(
                status=TickStatus.NOOP,
                task_gid=node.task_gid,
                name=node.name,
                reminded_gids=tuple(reminded),
                counts=counts,
                warnings=warnings_t,
                message="\n".join(messages),
            )
        run_kind, run_name, binding = resolved
        run_ex = binding.executor
        generation = _next_generation(node.task_gid, run_ex)
        meta_digest = _control_meta_digest(sections)
        idem_key = f"tasksmith:run:{node.task_gid}:{generation}"
        prompt = _build_run_prompt(sections, kind=run_kind, name=run_name)
        run_permission = _executor_permission(run_ex)
        running_detail = language().messages["tick.running_detail"].format(generation=generation)
        if run_permission is not None:
            running_detail = f"{running_detail}\npermission: {run_permission}"
        transition_task(
            node.task_gid,
            state=PipelineState.RUNNING,
            actor="tasksmith-tick",
            execution_id=execution_id("tick", node.task_gid),
            detail=running_detail,
        )
        blocked_unused_key_detail: str | None = None
        try:
            llm_uuid = run_ex.submit(
                node.task_gid,
                prompt,
                idempotency_key=idem_key,
                meta_digest=meta_digest,
            )
            if llm_uuid is None:
                if run_ex.used(idem_key):
                    messages.append(
                        language().messages["tick.skip_enqueue_key_in_use"].format(
                            task_gid=node.task_gid
                        )
                    )
                else:
                    blocked_unused_key_detail = (
                        "submit returned None but the idempotency key is not in use: "
                        f"{idem_key}"
                    )
        except Exception as exc:
            detail = (
                f"submit failed: {type(exc).__name__}: {(str(exc).splitlines() or [''])[0]}"
            )
            try:
                transition_task(
                    node.task_gid,
                    state=PipelineState.BLOCKED,
                    actor="tasksmith-tick",
                    execution_id=execution_id("tick", node.task_gid),
                    detail=detail,
                )
            except Exception:
                _log.exception(
                    "failed to block node %s after submit failure",
                    node.task_gid,
                )
                raise exc from None
            raise
        if blocked_unused_key_detail is not None:
            transition_task(
                node.task_gid,
                state=PipelineState.BLOCKED,
                actor="tasksmith-tick",
                execution_id=execution_id("tick", node.task_gid),
                detail=blocked_unused_key_detail,
            )
            messages.append(f"blocked gid={node.task_gid}: {blocked_unused_key_detail}")
            return TickResult(
                status=TickStatus.NOOP,
                task_gid=node.task_gid,
                name=node.name,
                order_path=None,
                idempotency_key=idem_key,
                order_preview=order_preview,
                request_text=human_result.request_text if human_result else None,
                reminded_gids=tuple(reminded),
                counts=counts,
                warnings=warnings_t,
                message="\n".join(messages),
            )
        if llm_uuid is None:
            return TickResult(
                status=TickStatus.NOOP,
                task_gid=node.task_gid,
                name=node.name,
                order_path=None,
                idempotency_key=idem_key,
                order_preview=order_preview,
                request_text=human_result.request_text if human_result else None,
                reminded_gids=tuple(reminded),
                counts=counts,
                warnings=warnings_t,
                message="\n".join(messages),
            )
        enqueued_msg = f"enqueued gid={node.task_gid} llm_uuid={llm_uuid} key={idem_key}"
        if run_permission is not None:
            enqueued_msg += f" permission={run_permission}"
        messages.append(enqueued_msg)
        return TickResult(
            status=TickStatus.ENQUEUED,
            task_gid=node.task_gid,
            name=node.name,
            order_path=None,
            idempotency_key=idem_key,
            order_preview=order_preview,
            request_text=human_result.request_text if human_result else None,
            reminded_gids=tuple(reminded),
            counts=counts,
            warnings=warnings_t,
            message="\n".join(messages),
        )
    elif ai_ready and running >= max_running:
        messages.append(
            language().messages["tick.skip_ai_cap"].format(running=running, max_running=max_running)
        )

    # parent due-date rollup: inspect up to the first max_rollup managed parents
    rolled_up_parents_count = 0
    if max_rollup > 0 and result.sortable_parent_gids:
        from tasksmith.transition import rollup_parent_due as _rollup_parent_due

        for parent_gid in result.sortable_parent_gids[:max_rollup]:
            try:
                rollup_result = _rollup_parent_due(parent_gid, dry_run=dry_run)
                if rollup_result.changed:
                    rolled_up_parents_count += 1
                    messages.append(
                        f"rolled_up_due gid={parent_gid} "
                        f"{rollup_result.before}->{rollup_result.after}"
                    )
            except Exception:
                _log.exception("[tasksmith] rollup_parent_due failed in tick parent=%s", parent_gid)
                messages.append(f"rollup_parent_due warning gid={parent_gid}")
    if rolled_up_parents_count:
        counts["rolled_up_parents"] = rolled_up_parents_count
    if human_result is not None:
        return TickResult(
            status=TickStatus.DRY_RUN if dry_run else TickStatus.REQUESTED_HUMAN,
            task_gid=human_result.task_gid,
            name=next((n.name for n in human_ready if n.task_gid == human_result.task_gid), None),
            request_text=human_result.request_text,
            reminded_gids=tuple(reminded),
            counts=counts,
            warnings=warnings_t,
            message="\n".join(messages) or f"requested_human gid={human_result.task_gid}",
        )
    if reminded:
        return TickResult(
            status=TickStatus.REMINDED,
            reminded_gids=tuple(reminded),
            counts=counts,
            warnings=warnings_t,
            message="\n".join(messages),
        )
    if messages:
        return TickResult(
            status=TickStatus.NOOP,
            reminded_gids=tuple(reminded),
            counts=counts,
            warnings=warnings_t,
            message="\n".join(messages),
        )
    return TickResult(
        status=TickStatus.NOOP,
        counts=counts,
        warnings=warnings_t,
        message=language().messages["tick.noop_no_ready"],
    )


def _read_run_body(result_path: Path) -> tuple[str, str | None]:
    match = QUEUE_FILE_RE.match(result_path.name)
    if match is None or match.group(3) != "result":
        try:
            return result_path.read_text(encoding="utf-8"), None
        except OSError as exc:
            raise InvalidValueError(
                language().messages["finish_node.result_unreadable"].format(error=exc),
                hint=_result_unreadable_hint(result_path),
            ) from exc

    uuid = match.group(4)
    jobs_dir = result_path.parent
    done_dir = jobs_dir / "done"
    task_result = read_result(done_dir, jobs_dir, uuid)
    if task_result is None:
        raise InvalidValueError(
            "LLM job completion marker missing",
            hint=f"wait until the LLM job finishes; its completion marker is written under {done_dir}",
        )

    if task_result.outcome != "success":
        return "", f"LLM job {task_result.outcome}: {task_result.done}"

    return task_result.body, None


def _parse_run_markers(text: str) -> tuple[PipelineState | None, list[str], list[int]]:
    mark = parse_pipeline_status(
        text or "", accept=(PipelineState.DONE, PipelineState.BLOCKED)
    )
    status = mark.state if mark is not None else None
    notes = [m.strip() for m in _NOTE_RE.findall(text or "") if m.strip()]
    ac_indices: list[int] = []
    for m in _AC_DONE_RE.finditer(text or ""):
        for part in m.group(1).split(","):
            part = part.strip()
            if part.isdigit():
                ac_indices.append(int(part))
    return status, notes, ac_indices


def _apply_ac_done(items: list[str], indices: list[int]) -> list[str]:
    wanted = set(indices)
    out: list[str] = []
    for i, line in enumerate(items, start=1):
        if i in wanted:
            if re.match(r"^\[ \]", line):
                line = "[x]" + line[3:]
            elif re.match(r"^\[x\]", line, re.I):
                pass
            else:
                line = f"[x] {line}"
        out.append(line)
    return out



def _build_run_prompt(sections: dict[str, str], *, kind: str, name: str) -> str:
    objective = objective_text(sections)
    deliverables = sections.get("deliverables") or ""
    procedure = sections.get("procedure") or ""
    draft = sections.get("draft") or ""
    acceptance = "\n".join(section_items(sections.get("acceptance") or ""))
    executor_line = (
        f"skill: {name}\n\n" if kind == "skill" else f"executor: {kind}:{name}\n\n"
    )
    parts = [
        "# tasksmith node\n\n",
        executor_line,
        language().prompts["run_prompt.heading_objective"],
        f"{objective}\n\n",
    ]
    if deliverables.strip():
        parts.extend([language().prompts["run_prompt.heading_deliverables"], f"{deliverables}\n\n"])
    if procedure.strip():
        parts.extend([language().prompts["run_prompt.heading_procedure"], f"{procedure}\n\n"])
    parts.extend(
        [
            language().prompts["run_prompt.heading_draft"],
            f"{draft}\n\n",
            language().prompts["run_prompt.heading_acceptance"],
            f"{acceptance}\n\n",
            language().prompts["run_prompt.heading_contract"],
            language().prompts["run_prompt.contract_intro"],
            language().prompts["run_prompt.contract_done"],
            language().prompts["run_prompt.contract_blocked"],
            language().prompts["run_prompt.contract_note"],
            language().prompts["run_prompt.contract_ac_done"],
            "\n",
            language().prompts["run_prompt.heading_forbidden"],
            language().prompts["run_prompt.forbidden_fields"],
            language().prompts["run_prompt.forbidden_outputs"],
        ]
    )
    return "".join(parts)


class FinishNodeStatus(str, Enum):
    """RUNNING is returned by a dry run, and when a store call failed for a reason that may pass; the task is left RUNNING."""

    DONE = "DONE"
    BLOCKED = "BLOCKED"
    REVIEW = "REVIEW"
    RUNNING = "RUNNING"


@dataclass(frozen=True)
class FinishNodeResult:
    status: FinishNodeStatus
    reason: str
    task_gid: str
    failed: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", FinishNodeStatus(self.status))


def finish_node(
    task_gid: str,
    *,
    result_path: Path,
    meta_digest: str,
    event_sink: EventSink | None = None,
    dry_run: bool = False,
    permission: str | None = None,
) -> FinishNodeResult:
    """Apply an LLM job result (DONE / BLOCKED / REVIEW).

    Pre-checks (missing task, not RUNNING, unreadable result) raise
    ``TaskStoreError`` / ``ValueError`` without mutating the task; a task that is
    not RUNNING raises ``InvalidTaskStateError``. After that, nothing in this
    function raises. When a store call fails for a reason that may pass (``OSError``,
    ``TaskStoreError`` except not-found / corrupt), nothing is written to ``BLOCKED``:
    the result is ``RUNNING`` with ``failed=True`` and the same result can be applied
    again; if the state was already saved and only the audit comment failed, the
    intended result is returned with the comment failure appended to the reason.
    """
    exec_id = execution_id("finish", task_gid)
    task_meta: dict[str, Any] = {}

    task = task_store().get_task(task_gid)
    task_meta.update(task)
    body = task.get("body")
    if not isinstance(body, str):
        raise InvalidValueError(
            "Task has no body", hint=_body_hint(task_gid), details={"gid": task_gid}
        )
    sections = parse_sections(body)
    if sections is None or not is_controlled_notes(body):
        raise InvalidValueError(
            "Body is not in the fixed format",
            hint=_body_hint(task_gid),
            details={"gid": task_gid},
        )
    state_now = parse_meta_field(sections, "state")
    if state_now != PipelineState.RUNNING.value:
        raise InvalidTaskStateError(
            f"task is not RUNNING (current: {state_now})", gid=task_gid
        )
    if not result_path.is_file():
        raise InvalidValueError(
            language().messages["finish_node.result_missing"].format(result_path=result_path),
            hint=_RESULT_MISSING_HINT,
        )

    if dry_run:
        try:
            result_path.read_text(encoding="utf-8")
        except OSError as exc:
            raise InvalidValueError(
                language().messages["finish_node.result_unreadable"].format(error=exc),
                hint=_result_unreadable_hint(result_path),
            ) from exc
        return FinishNodeResult(
            status=FinishNodeStatus.RUNNING,
            reason="dry-run: result not taken in",
            task_gid=task_gid,
        )

    stdout, llm_failure = _read_run_body(result_path)

    def _emit_finish(
        state: PipelineState,
        reason: str,
        *,
        executor_name: str | None = None,
        notes: Sequence[str] = (),
        ac_indices: Sequence[int] = (),
    ) -> None:
        if state == PipelineState.DONE:
            kind: EventKind = "node_done"
            outcome = "; ".join(notes[:3]) or language().messages["finish_node.none"]
            acs = ",".join(str(i) for i in ac_indices) or language().messages["finish_node.none"]
            summary = language().messages["events.finish_node.done_summary"].format(executor_name=executor_name, outcome=outcome, acs=acs)
        else:
            kind = "node_review" if state == PipelineState.REVIEW else "node_blocked"
            summary = language().messages["events.finish_node.stopped_summary"].format(state=state.value, reason=first_line(reason))
            if executor_name:
                summary += language().messages["events.finish_node.executor_suffix"].format(executor_name=executor_name)
        emit_event(
            resolve_event_sink(event_sink),
            kind,
            task_gid=task_gid,
            task_name=task_meta.get("name"),
            permalink_url=task_meta.get("permalink_url"),
            summary=summary,
            execution_id=exec_id,
            actor="tasksmith-finish-node",
        )

    intended: FinishNodeResult | None = None
    emit_intended: Callable[[], None] | None = None
    try:
        executor_name = parse_meta_field(sections, "executor")
        if llm_failure is not None:
            intended = FinishNodeResult(
                status=FinishNodeStatus.BLOCKED, reason=llm_failure, task_gid=task_gid, failed=True
            )
            emit_intended = partial(
                _emit_finish, PipelineState.BLOCKED, llm_failure, executor_name=executor_name
            )
            finish_running_task(
                task_gid,
                state=PipelineState.BLOCKED,
                actor="tasksmith-finish-node",
                execution_id=exec_id,
                detail=_with_permission_hint(llm_failure, permission),
            )
            emit_intended()
            return intended

        status, notes, ac_indices = _parse_run_markers(stdout)
        if status is None:
            reason = language().messages["finish_node.marker_missing"]
            intended = FinishNodeResult(
                status=FinishNodeStatus.BLOCKED, reason=reason, task_gid=task_gid, failed=True
            )
            emit_intended = partial(
                _emit_finish, PipelineState.BLOCKED, reason, executor_name=executor_name
            )
            finish_running_task(
                task_gid,
                state=PipelineState.BLOCKED,
                actor="tasksmith-finish-node",
                execution_id=exec_id,
                detail=_with_permission_hint(reason, permission),
            )
            emit_intended()
            return intended

        current_digest = _control_meta_digest(sections)
        meta_conflict = current_digest != meta_digest
        if meta_conflict:
            reason = "control metadata changed during run"
            intended = FinishNodeResult(
                status=FinishNodeStatus.REVIEW, reason=reason, task_gid=task_gid
            )
            emit_intended = partial(
                _emit_finish, PipelineState.REVIEW, reason, executor_name=executor_name
            )
            finish_running_task(
                task_gid,
                state=PipelineState.REVIEW,
                actor="tasksmith-finish-node",
                execution_id=exec_id,
                detail=reason,
            )
            emit_intended()
            return intended

        def _edit_body(current_body: str) -> str:
            current_sections = parse_sections(current_body)
            if current_sections is None:
                raise InvalidValueError(
                    "Re-fetched body is not in the fixed format",
                    hint=_body_hint(task_gid),
                    details={"gid": task_gid},
                )
            draft = current_sections.get("draft") or ""
            if notes:
                addition = "\n".join(notes)
                draft = f"{draft}\n{addition}".strip() if draft.strip() else addition
            acceptance_items = section_items(current_sections.get("acceptance") or "")
            if ac_indices:
                acceptance_items = _apply_ac_done(acceptance_items, ac_indices)
            if not (notes or ac_indices):
                return current_body
            return replace_editable_sections(
                current_body,
                draft=draft if notes else None,
                acceptance=acceptance_items if ac_indices else None,
            )

        target = status
        reason = (
            "LLM marker BLOCKED"
            if status is PipelineState.BLOCKED
            else f"finish-node → {target.value}"
        )
        intended = FinishNodeResult(
            status=FinishNodeStatus(target.value),
            reason=reason,
            task_gid=task_gid,
            failed=False,
        )
        emit_intended = partial(
            _emit_finish,
            target,
            reason,
            executor_name=executor_name,
            notes=notes,
            ac_indices=ac_indices,
        )
        finish_running_task(
            task_gid,
            state=target,
            actor="tasksmith-finish-node",
            execution_id=exec_id,
            detail=reason,
            edit_body=_edit_body,
        )
        emit_intended()
        return intended
    except Exception as exc:  # noqa: BLE001
        if _is_transient_store_error(exc):
            saved_state: str | None
            try:
                reread = task_store().get_task(task_gid).get("body")
                reread_sections = parse_sections(reread) if isinstance(reread, str) else None
                saved_state = (
                    parse_meta_field(reread_sections, "state") if reread_sections else None
                )
            except Exception:  # noqa: BLE001
                saved_state = None
            if (
                intended is not None
                and emit_intended is not None
                and saved_state == intended.status.value
            ):
                emit_intended()
                return FinishNodeResult(
                    status=intended.status,
                    reason=language().messages["finish_node.comment_failed"].format(
                        reason=intended.reason, error=exc
                    ),
                    task_gid=task_gid,
                    failed=intended.failed,
                )
            return FinishNodeResult(
                status=FinishNodeStatus.RUNNING,
                reason=language().messages["finish_node.store_retry"].format(error=exc),
                task_gid=task_gid,
                failed=True,
            )
        try:
            finish_running_task(
                task_gid,
                state=PipelineState.BLOCKED,
                actor="tasksmith-finish-node",
                execution_id=exec_id,
                detail=language().messages["finish_node.exception"].format(error=exc),
            )
        except Exception as inner:  # noqa: BLE001
            return FinishNodeResult(
                status=FinishNodeStatus.BLOCKED,
                reason=language().messages["finish_node.exception_transition_failed"].format(error=exc, inner=inner),
                task_gid=task_gid,
                failed=True,
            )
        exc_reason = language().messages["finish_node.exception"].format(error=exc)
        _emit_finish(PipelineState.BLOCKED, exc_reason)
        return FinishNodeResult(
            status=FinishNodeStatus.BLOCKED, reason=exc_reason, task_gid=task_gid, failed=True
        )


class RecoverStatus(str, Enum):
    RECOVERED = "recovered"
    ERROR = "error"


@dataclass(frozen=True)
class RecoverResult:
    status: RecoverStatus
    task_gid: str
    message: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", RecoverStatus(self.status))


def recover(
    task_gid: str,
    *,
    project_gid: str | None = None,
    dry_run: bool = False,
) -> RecoverResult:
    """BLOCKED -> READY. No transition from any other state."""
    task = task_store().get_task(
        task_gid
    )
    body = task.get("body")
    if not isinstance(body, str):
        return RecoverResult(
            status=RecoverStatus.ERROR, task_gid=task_gid, message=language().messages["recover.error_no_body"]
        )
    sections = parse_sections(body)
    if sections is None or not is_controlled_notes(body):
        return RecoverResult(
            status=RecoverStatus.ERROR,
            task_gid=task_gid,
            message=language().messages["recover.error_not_fixed_format"],
        )
    state = parse_meta_field(sections, "state")
    if state != PipelineState.BLOCKED.value:
        return RecoverResult(
            status=RecoverStatus.ERROR,
            task_gid=task_gid,
            message=language().messages["recover.error_not_blocked"].format(state=state),
        )
    if dry_run:
        return RecoverResult(
            status=RecoverStatus.RECOVERED,
            task_gid=task_gid,
            message=f"dry-run: would recover {task_gid} BLOCKED → READY",
        )
    transition_task(
        task_gid,
        state=PipelineState.READY,
        actor="tasksmith-recover",
        execution_id=execution_id("recover", task_gid),
        detail="recover: BLOCKED → READY",
    )
    return RecoverResult(
        status=RecoverStatus.RECOVERED,
        task_gid=task_gid,
        message=f"recovered: {task_gid} BLOCKED → READY",
    )


def _parse_metrics_timestamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    try:
        return parse_timestamp(text)
    except ValueError:
        return None


def _nearest_rank(values: list[float], pct: float) -> float | None:
    """Nearest-rank percentile (the ceil(pct/100*n)-th after sorting). None when empty."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(pct / 100.0 * len(ordered)))
    return ordered[rank - 1]


def _numeric_field(rows: list[dict[str, Any]], key: str) -> list[float]:
    out: list[float] = []
    for row in rows:
        v = row.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append(float(v))
    return out


def aggregate_metrics(
    metrics_path: Path | None = None,
    *,
    days: int = 7,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Aggregate the tasksmith metrics JSONL (deterministic)."""
    path = metrics_path if metrics_path is not None else default_metrics_path()
    clock = now or datetime.now(timezone.utc)
    if clock.tzinfo is None:
        clock = clock.replace(tzinfo=timezone.utc)
    cutoff = clock - timedelta(days=days)

    tick_rows: list[dict[str, Any]] = []
    human_rows: list[dict[str, Any]] = []
    template_rows: list[dict[str, Any]] = []
    skipped_lines: Counter[str] = Counter()

    if path.exists():
        with path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped_lines["invalid_json"] += 1
                    continue
                if not isinstance(record, dict):
                    skipped_lines["not_object"] += 1
                    continue
                ts = _parse_metrics_timestamp(record.get("timestamp"))
                if ts is None:
                    skipped_lines["no_timestamp"] += 1
                    continue
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                if ts < cutoff:
                    continue
                kind = record.get("kind")
                if kind == "tasksmith_tick":
                    tick_rows.append(record)
                elif kind == "tasksmith_human_reply":
                    human_rows.append(record)
                elif kind == "tasksmith_template_tick":
                    template_rows.append(record)

    if skipped_lines:
        total_skipped = sum(skipped_lines.values())
        parts = ", ".join(f"{reason}={count}" for reason, count in sorted(skipped_lines.items()))
        _log.warning("skipped %s metrics lines in %s (%s)", total_skipped, path, parts)

    tick_rows.sort(
        key=lambda r: _parse_metrics_timestamp(r.get("timestamp")) or datetime.min.replace(tzinfo=timezone.utc)
    )
    tick_gaps: list[dict[str, Any]] = []
    for prev, cur in zip(tick_rows, tick_rows[1:]):
        t0 = _parse_metrics_timestamp(prev.get("timestamp"))
        t1 = _parse_metrics_timestamp(cur.get("timestamp"))
        if t0 is None or t1 is None:
            continue
        gap_min = (t1 - t0).total_seconds() / 60.0
        if gap_min >= 15:
            tick_gaps.append(
                {
                    "start": prev.get("timestamp"),
                    "end": cur.get("timestamp"),
                    "gap_minutes": int(gap_min) if gap_min == int(gap_min) else round(gap_min, 1),
                }
            )

    tick_status: dict[str, int] = defaultdict(int)
    for row in tick_rows:
        status = row.get("status")
        if isinstance(status, str):
            tick_status[status] += 1

    human_decisions: dict[str, int] = defaultdict(int)
    unclear = 0
    violations_nonempty = 0
    for row in human_rows:
        decision = row.get("decision")
        if isinstance(decision, str):
            human_decisions[decision] += 1
            if decision == "unclear":
                unclear += 1
        violations = row.get("violations")
        if isinstance(violations, list) and violations:
            violations_nonempty += 1

    human_count = len(human_rows)
    unclear_rate = (unclear / human_count) if human_count else 0.0
    violations_rate = (violations_nonempty / human_count) if human_count else 0.0

    bad_fields: Counter[str] = Counter()
    review_daily: dict[str, int] = {}
    for row in tick_rows:
        ts = _parse_metrics_timestamp(row.get("timestamp"))
        if ts is None:
            continue
        day = format_utc_date(ts)
        counts_raw = row.get("counts")
        counts = counts_raw if isinstance(counts_raw, dict) else {}
        review = counts.get("review", 0)
        try:
            review_n = int(review)
        except (TypeError, ValueError):
            review_n = 0
            if review is not None:
                bad_fields["counts.review"] += 1
        prev_review = review_daily.get(day)
        if prev_review is None or review_n > prev_review:
            review_daily[day] = review_n

    created_total = 0
    error_total = 0
    for row in template_rows:
        try:
            created_total += int(row.get("created_count") or 0)
        except (TypeError, ValueError):
            bad_fields["created_count"] += 1
        try:
            error_total += int(row.get("error_count") or 0)
        except (TypeError, ValueError):
            bad_fields["error_count"] += 1

    if bad_fields:
        _log.warning(
            "non-numeric metrics values in %s (%s); fix or remove these values, they count as 0",
            path,
            ", ".join(f"{name}={n}" for name, n in sorted(bad_fields.items())),
        )

    tick_elapsed = _numeric_field(tick_rows, "elapsed_seconds")

    return {
        "period_days": days,
        "tick_count": len(tick_rows),
        "tick_elapsed_p50": _nearest_rank(tick_elapsed, 50),
        "tick_elapsed_p95": _nearest_rank(tick_elapsed, 95),
        "tick_gaps": tick_gaps,
        "tick_status": dict(tick_status),
        "human_reply_count": human_count,
        "human_reply_decisions": dict(human_decisions),
        "unclear_rate": unclear_rate,
        "violations_rate": violations_rate,
        "review_daily_max": dict(sorted(review_daily.items())),
        "template_tick": {
            "count": len(template_rows),
            "created_total": created_total,
            "error_total": error_total,
        },
    }


def format_metrics_text(summary: dict[str, Any]) -> str:
    """Human-readable output of aggregate_metrics."""
    lines = [
        f"period_days: {summary['period_days']}",
        f"tick_count: {summary['tick_count']}",
        "tick_status:",
    ]
    for status, n in sorted(summary.get("tick_status", {}).items()):
        lines.append(f"  {status}: {n}")
    lines.append(
        language().messages["metrics.tick_elapsed"].format(p50=summary.get('tick_elapsed_p50'), p95=summary.get('tick_elapsed_p95'))
    )
    lines.append("tick_gaps:")
    gaps = summary.get("tick_gaps") or []
    if not gaps:
        lines.append("  (none)")
    else:
        for g in gaps:
            lines.append(
                f"  {g.get('start')} → {g.get('end')} ({g.get('gap_minutes')} min)"
            )
    lines.append(f"human_reply_count: {summary['human_reply_count']}")
    lines.append("human_reply_decisions:")
    for decision, n in sorted(summary.get("human_reply_decisions", {}).items()):
        lines.append(f"  {decision}: {n}")
    lines.append(f"unclear_rate: {summary['unclear_rate']}")
    lines.append(f"violations_rate: {summary['violations_rate']}")
    lines.append("review_daily_max:")
    review = summary.get("review_daily_max") or {}
    if not review:
        lines.append("  (none)")
    else:
        for day, n in review.items():
            lines.append(f"  {day}: {n}")
    tt = summary.get("template_tick") or {}
    lines.append(
        "template_tick: "
        f"count={tt.get('count', 0)} created_total={tt.get('created_total', 0)} "
        f"error_total={tt.get('error_total', 0)}"
    )
    return "\n".join(lines)


