"""POSIX advisory file locks shared by intake, local store, and file channel."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import TypeVar

from ghdag.io import file_lock as _io_file_lock

__all__ = ["file_lock", "seen_lock"]

_E = TypeVar("_E", bound=BaseException)


@contextmanager
def file_lock(
    path: Path,
    *,
    timeout: float,
    error: Callable[[Path], _E],
) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        try:
            stack.enter_context(_io_file_lock(path, timeout=timeout))
        except TimeoutError:
            raise error(path) from None
        yield


def _lock_path(seen_path: Path) -> Path:
    return Path(f"{seen_path}.lock")


@contextmanager
def seen_lock(seen_path: Path) -> Iterator[None]:
    lock = _lock_path(seen_path)
    with file_lock(
        lock,
        timeout=30.0,
        error=lambda p: TimeoutError(f"timed out waiting for intake lock at {p}"),
    ):
        yield
