"""Task storage port (protocol) and shared exceptions."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from tasksmith.errors import TasksmithError

__all__ = [
    "TaskDataCorruptError",
    "TaskNotFoundError",
    "TaskStore",
    "TaskStoreError",
    "gid_sort_key",
    "reject_removed_store_kwargs",
]


def gid_sort_key(gid: str, *, non_numeric_last: bool = False) -> tuple[int, str]:
    """Return a sort key for a task gid.

    Default order: by integer value, with non-numeric gids (anything ``int()``
    rejects) sorting as if their value were 0, ordered by text.
    With ``non_numeric_last=True``: all-digit gids first by integer value, then
    every other gid (negative, blank, non-numeric) by text.
    """
    if non_numeric_last:
        return (0, f"{int(gid):020d}") if gid.isdigit() else (1, gid)
    try:
        return (int(gid), gid)
    except ValueError:
        return (0, gid)


class TaskStoreError(TasksmithError):
    """Base error for task store operations."""

    code = "STORE_ERROR"


class TaskDataCorruptError(TaskStoreError, ValueError):
    """Raised when a stored task file or its comment file exists but is not valid JSON."""

    code = "STORE_CORRUPT"


class TaskNotFoundError(TaskStoreError):
    """Raised when a task identifier does not exist."""

    code = "NOT_FOUND"


@runtime_checkable
class TaskStore(Protocol):
    """Port for task records and history.

    Task dictionaries returned by ``get_task`` and ``list_tasks`` use:

    - ``gid`` (``str``)
    - ``name`` (``str``)
    - ``completed`` (``bool``)
    - ``due_on`` (``str | None``)
    - ``body`` (``str``; empty string when unset). Plain text whose content the
      protocol does not interpret; callers write Markdown. Any conversion to a
      storage-specific format (such as HTML) happens inside each implementation.
    - ``permalink_url`` (``str``)
    - ``parent`` (``{"gid": str} | None``)
    - ``section_gid`` (``str | None``)
    - ``completed_at`` (``str | None``): ISO 8601 UTC when completed; ``None`` if incomplete
    - ``subtasks`` (``list[dict]``): direct children only, sorted by numeric ``gid``.
      Each child uses the same keys except ``subtasks`` is omitted on children.

    Story dictionaries use ``gid``, ``type`` (``comment`` or ``system``), ``text``,
    ``created_at``, and ``created_by`` (``{"name": ...}``).
    """

    def get_task(self, task_gid: str) -> dict:
        """Return one task by id.

        Raises ``TaskNotFoundError`` when the id does not exist.
        """

    def list_tasks(self, project_gid: str | None = None) -> list[dict]:
        """Return top-level tasks (children appear only under ``subtasks``, not here).

        When ``project_gid`` is ``None``, scope depends on the implementation:
        remote stores typically use their configured default project; local file
        storage returns every top-level task. Includes completed tasks; each row
        exposes ``completed_at`` when completed.
        """

    def get_task_stories(self, task_gid: str) -> list[dict]:
        """Return comment and system stories in append order.

        Raises ``TaskNotFoundError`` when the task id does not exist. Drift
        detection in reconcile looks at ``type == "system"`` lines whose text
        matches description/name change phrases.
        """

    def create_task(
        self,
        name: str,
        *,
        project_gid: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
    ) -> str:
        """Create a top-level task and return its id.

        The owner of the new task is the ``owner:`` line in the control
        metadata of ``body``; a store that needs it (for example to set an
        assignee) reads it from there.
        """

    def create_subtask(
        self,
        parent_gid: str,
        name: str,
        *,
        project_gid: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
    ) -> str:
        """Create a child task and return its id.

        The owner of the new task is the ``owner:`` line in the control
        metadata of ``body``; a store that needs it (for example to set an
        assignee) reads it from there. Raises ``TaskNotFoundError`` when
        ``parent_gid`` is missing.
        """

    def update_task(
        self,
        task_gid: str,
        *,
        name: str | None = None,
        due_on: str | None = None,
        section_gid: str | None = None,
        body: str | None = None,
        completed: bool | None = None,
    ) -> None:
        """Patch fields that are not ``None``.

        Omitted fields must remain unchanged. Setting ``completed=True`` should
        populate ``completed_at``. Parent due-date roll-up in the core expects
        child tasks to expose boolean ``completed`` and string ``gid``.
        Raises ``TaskNotFoundError`` when the task id does not exist.
        """

    def add_comment(self, task_gid: str, text: str) -> None:
        """Append a comment story.

        Raises ``TaskNotFoundError`` when the task id does not exist.
        """

    def ai_actor_names(self) -> frozenset[str]:
        """Names treated as automation when reading story authors."""


def reject_removed_store_kwargs(method_name: str, removed: dict[str, object]) -> None:
    if "assign_owner" in removed:
        raise TypeError(
            f"{method_name}() no longer accepts 'assign_owner'; "
            "the owner is the 'owner:' line in the control metadata of body"
        )
    if removed:
        name = next(iter(removed))
        raise TypeError(f"{method_name}() got an unexpected keyword argument '{name}'")
