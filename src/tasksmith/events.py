"""Tasksmith action events: types and safe emit."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol

from tasksmith._dates import format_utc_compact, format_utc_z
from tasksmith.errors import InvalidValueError

__all__ = [
    "EVENT_KINDS",
    "EventKind",
    "EventSink",
    "NullSink",
    "TasksmithEvent",
    "emit_event",
    "execution_id",
    "first_line",
    "safe_emit",
    "utc_now_iso",
]

_log = logging.getLogger(__name__)

EventKind = Literal[
    "node_done",
    "node_blocked",
    "node_review",
    "human_requested",
    "review_requested",
    "human_reply",
]

EVENT_KINDS: tuple[str, ...] = (
    "node_done",
    "node_blocked",
    "node_review",
    "human_requested",
    "review_requested",
    "human_reply",
)


@dataclass(frozen=True)
class TasksmithEvent:
    kind: EventKind
    task_gid: str
    task_name: str  # "" when unavailable
    permalink_url: str  # "" when unavailable
    summary: str  # facts in 1-3 lines (second half of the per-kind template)
    execution_id: str  # execution_id created once per call
    actor: str  # same value as the actor passed to transition_task
    ts: str  # ISO8601 (UTC)

    def __post_init__(self) -> None:
        if self.kind not in EVENT_KINDS:
            raise InvalidValueError(
                f"unknown event kind {self.kind!r}",
                hint=f"use one of: {', '.join(EVENT_KINDS)}",
                details={"field": "kind", "value": self.kind},
            )


class EventSink(Protocol):
    """Receive structured tasksmith action events from the core."""

    def emit(self, event: TasksmithEvent) -> None:
        """Record one event.

        Implementations should not raise; the core uses ``safe_emit`` which
        logs and swallows exceptions when a sink is provided.
        """


class NullSink:
    """A sink that does nothing."""

    def emit(self, event: TasksmithEvent) -> None:
        return None


def utc_now_iso(now: datetime | None = None) -> str:
    return format_utc_z(now or datetime.now(timezone.utc))


def first_line(text: str | None) -> str:
    """First non-empty line (``""`` if none)."""
    for line in (text or "").splitlines():
        s = line.strip()
        if s:
            return s
    return ""


def safe_emit(sink: EventSink | None, event: TasksmithEvent) -> None:
    """Do nothing when sink is None. Log emit exceptions with logging.warning and swallow them."""
    if sink is None:
        return
    try:
        sink.emit(event)
    except Exception as exc:  # noqa: BLE001 - an emit failure must not stop the main flow
        _log.warning(
            "[tasksmith] event emit failed kind=%s gid=%s: %s: %s; fix the EventSink implementation",
            event.kind,
            event.task_gid,
            type(exc).__name__,
            exc,
        )


def execution_id(prefix: str, gid: str) -> str:
    return f"{prefix}-{gid}-{format_utc_compact(datetime.now(timezone.utc))}"


def emit_event(
    sink: EventSink | None,
    kind: EventKind,
    *,
    task_gid: str,
    task_name: Any,
    permalink_url: Any,
    summary: str,
    execution_id: str,
    actor: str,
) -> None:
    """Send an action event to the sink (no-op when sink is None; emit failures are swallowed)."""
    if sink is None:
        return
    safe_emit(
        sink,
        TasksmithEvent(
            kind=kind,
            task_gid=task_gid,
            task_name=task_name if isinstance(task_name, str) else "",
            permalink_url=permalink_url if isinstance(permalink_url, str) else "",
            summary=summary,
            execution_id=execution_id,
            actor=actor,
            ts=utc_now_iso(),
        ),
    )
