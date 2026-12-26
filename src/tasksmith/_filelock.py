"""POSIX advisory file locks shared by intake, local store, and file channel."""

from __future__ import annotations

import fcntl
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TypeVar

__all__ = ["file_lock", "seen_lock"]

_clock = time.monotonic
_sleep = time.sleep

_E = TypeVar("_E", bound=BaseException)


@contextmanager
def file_lock(
    path: Path,
    *,
    timeout: float,
    error: Callable[[Path], _E],
    poll_interval: float = 0.01,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> Iterator[None]:
    clock_fn = _clock if clock is None else clock
    sleep_fn = _sleep if sleep is None else sleep

    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = clock_fn() + timeout
    fd = -1
    while True:
        fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            os.close(fd)
            fd = -1
            if timeout == 0.0 or clock_fn() >= deadline:
                raise error(path)
            sleep_fn(poll_interval)
        except OSError:
            os.close(fd)
            fd = -1
            raise
    try:
        yield
    finally:
        if fd >= 0:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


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
