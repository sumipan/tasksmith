"""Runtime wiring for the task store port and human channel."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from tasksmith.store import TaskStore

if TYPE_CHECKING:
    from tasksmith.human import HumanChannel

__all__ = [
    "human_channel",
    "human_channel_installed",
    "reject_root_env",
    "set_human_channel",
    "set_task_store",
    "task_store",
]

_override: TaskStore | None = None
_human_channel_override: HumanChannel | None = None


def reject_root_env() -> None:
    """Raise RuntimeError when the removed TASKSMITH_ROOT variable is set."""
    if os.environ.get("TASKSMITH_ROOT", "").strip():
        raise RuntimeError(
            "TASKSMITH_ROOT is no longer supported; pass --root DIR on the CLI "
            "or call tasksmith.runtime.set_task_store(...) / set_human_channel(...) in library code"
        )


def set_task_store(store: TaskStore | None) -> None:
    global _override
    _override = store


def task_store() -> TaskStore:
    if _override is not None:
        return _override
    reject_root_env()
    raise RuntimeError(
        "tasksmith TaskStore is not set; call tasksmith.runtime.set_task_store(...)"
    )


def human_channel() -> HumanChannel:
    if _human_channel_override is not None:
        return _human_channel_override
    reject_root_env()
    raise RuntimeError(
        "human channel is not installed; call set_human_channel()"
    )


def set_human_channel(channel: HumanChannel | None) -> None:
    global _human_channel_override
    _human_channel_override = channel


def human_channel_installed() -> bool:
    return _human_channel_override is not None
