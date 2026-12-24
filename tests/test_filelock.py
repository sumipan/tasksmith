"""Contract tests for tasksmith._filelock and lock integration."""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

import tasksmith._filelock as filelock_mod
from tasksmith._filelock import file_lock
from tasksmith.file_channel import FileChannel
from tasksmith.intake import seen_lock
from tasksmith.local import LocalTaskStore
from tasksmith.store import TaskStoreError

_HOLD_SCRIPT = """
import signal
import sys
from pathlib import Path
from tasksmith._filelock import file_lock

path = Path(sys.argv[1])
with file_lock(
    path,
    timeout=3600.0,
    error=lambda p: TimeoutError(f"child lock timeout at {p}"),
):
    print("ready", flush=True)
    signal.pause()
"""


def test_killed_holder_releases_kernel_lock(tmp_path: Path) -> None:
    lock_path = tmp_path / "hold.lock"
    proc = subprocess.Popen(
        [sys.executable, "-c", _HOLD_SCRIPT, str(lock_path)],
        stdout=subprocess.PIPE,
        text=True,
    )
    line = proc.stdout.readline()
    assert line.strip() == "ready"
    proc.kill()
    assert proc.wait() == -signal.SIGKILL
    with file_lock(
        lock_path,
        timeout=0.0,
        error=lambda p: AssertionError(f"expected immediate acquire at {p}"),
    ):
        pass


def test_timeout_zero_contention_raises_without_sleep(tmp_path: Path) -> None:
    lock_path = tmp_path / "contend.lock"
    sleeps: list[float] = []

    def err(p: Path) -> TimeoutError:
        return TimeoutError(f"busy at {p}")

    with file_lock(lock_path, timeout=30.0, error=err):
        with pytest.raises(TimeoutError, match="busy at"):
            with file_lock(
                lock_path,
                timeout=0.0,
                error=err,
                sleep=lambda _interval: sleeps.append(_interval),
            ):
                pass
    assert sleeps == []


def test_contended_lock_retries_then_raises(tmp_path: Path) -> None:
    lock_path = tmp_path / "retry.lock"
    sleeps: list[float] = []
    times = iter([0.0, 5.0, 11.0])

    def clock() -> float:
        return next(times)

    captured: list[BaseException] = []

    def worker() -> None:
        try:
            with file_lock(
                lock_path,
                timeout=10.0,
                poll_interval=0.25,
                error=lambda p: TimeoutError(f"late at {p}"),
                clock=clock,
                sleep=lambda interval: sleeps.append(interval),
            ):
                pass
        except TimeoutError as exc:
            captured.append(exc)

    with file_lock(lock_path, timeout=30.0, error=lambda p: RuntimeError(str(p))):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()

    assert len(captured) == 1
    assert "late at" in str(captured[0])
    assert sleeps == [0.25]


def test_stale_lock_file_does_not_block(tmp_path: Path) -> None:
    lock_path = tmp_path / "stale.lock"
    lock_path.write_bytes(b"leftover\n")
    with file_lock(
        lock_path,
        timeout=0.0,
        error=lambda p: AssertionError(f"stale file blocked acquire at {p}"),
    ):
        pass
    assert lock_path.is_file()


def _patch_instant_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    times = iter([0.0, 100.0])

    def clock() -> float:
        return next(times, 100.0)

    monkeypatch.setattr(filelock_mod, "_clock", clock)
    monkeypatch.setattr(filelock_mod, "_sleep", lambda _interval: None)


@contextmanager
def _fcntl_hold(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def test_seen_lock_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_path = tmp_path / "intake-seen.jsonl"
    lock_path = Path(f"{seen_path}.lock")
    _patch_instant_timeout(monkeypatch)
    with _fcntl_hold(lock_path):
        with pytest.raises(TimeoutError, match=f"timed out waiting for intake lock at {lock_path}"):
            with seen_lock(seen_path):
                pass


def test_local_store_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalTaskStore(tmp_path)
    _patch_instant_timeout(monkeypatch)
    with _fcntl_hold(store._lock_path):
        with pytest.raises(TaskStoreError, match=f"timed out waiting for lock at {store._lock_path}"):
            store.create_task("blocked")


def test_file_channel_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = FileChannel(tmp_path)
    _patch_instant_timeout(monkeypatch)
    with _fcntl_hold(channel._lock_path):
        with pytest.raises(
            TimeoutError,
            match=f"timed out waiting for channel lock at {channel._lock_path}",
        ):
            channel.ask("hello")