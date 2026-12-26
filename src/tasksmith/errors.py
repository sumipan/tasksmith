"""Common base class for tasksmith exceptions."""

from __future__ import annotations

__all__ = ["InvalidValueError", "TasksmithError"]


class TasksmithError(Exception):
    """Base error with a machine-readable ``code`` and optional ``hint`` / ``details``."""

    code: str = "INTERNAL"

    def __init__(
        self,
        message: str = "",
        *,
        hint: str | None = None,
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.details = details if details is not None else {}


class InvalidValueError(TasksmithError, ValueError):
    """A value passed to an operation is not valid."""

    code = "INVALID_VALUE"
