"""Runtime wiring for the task store port and human channel."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from tasksmith.errors import TasksmithError
from tasksmith.events import EventSink
from tasksmith.store import TaskStore

if TYPE_CHECKING:
    from tasksmith.human import HumanChannel

__all__ = [
    "NotConfiguredError",
    "RequestChannelNotConfiguredError",
    "RemovedEnvError",
    "human_channel",
    "event_sink",
    "human_channel_installed",
    "reject_root_env",
    "resolve_event_sink",
    "set_event_sink",
    "set_human_channel",
    "set_task_store",
    "task_store",
]



class RemovedEnvError(TasksmithError, RuntimeError):
    code = "REMOVED_ENV"


class NotConfiguredError(TasksmithError, RuntimeError):
    code = "NOT_CONFIGURED"


class RequestChannelNotConfiguredError(NotConfiguredError, ValueError):
    """No request channel id is set; still a ValueError for older callers."""


_override: TaskStore | None = None
_human_channel_override: HumanChannel | None = None
_event_sink_override: EventSink | None = None


def reject_root_env() -> None:
    """Raise RemovedEnvError when the removed TASKSMITH_ROOT variable is set."""
    if os.environ.get("TASKSMITH_ROOT", "").strip():
        raise RemovedEnvError(
            "TASKSMITH_ROOT is no longer supported; pass --root DIR on the CLI "
            "or call tasksmith.runtime.set_task_store(...) / set_human_channel(...) in library code",
            hint=(
                "unset TASKSMITH_ROOT and pass --root DIR (library code: call "
                "tasksmith.runtime.set_task_store(...) / set_human_channel(...))"
            ),
        )


def set_task_store(store: TaskStore | None) -> None:
    global _override
    _override = store


def task_store() -> TaskStore:
    if _override is not None:
        return _override
    reject_root_env()
    raise NotConfiguredError(
        "tasksmith TaskStore is not set; call tasksmith.runtime.set_task_store(...)",
        hint="call tasksmith.runtime.set_task_store(...) before using the task store",
    )


def human_channel() -> HumanChannel:
    if _human_channel_override is not None:
        return _human_channel_override
    reject_root_env()
    raise NotConfiguredError(
        "human channel is not installed; call set_human_channel()",
        hint="call tasksmith.runtime.set_human_channel(...) before using the human channel",
    )


def set_human_channel(channel: HumanChannel | None) -> None:
    global _human_channel_override
    _human_channel_override = channel


def human_channel_installed() -> bool:
    return _human_channel_override is not None


def set_event_sink(sink: EventSink | None) -> None:
    """Install the event sink used when no `event_sink=` keyword is given; None removes it."""
    global _event_sink_override
    _event_sink_override = sink


def event_sink() -> EventSink | None:
    """Return the installed event sink, or None when none is installed."""
    return _event_sink_override


def resolve_event_sink(sink: EventSink | None) -> EventSink | None:
    """Return `sink` when given, otherwise the installed sink."""
    if sink is not None:
        return sink
    return event_sink()
