"""Contract tests for tasksmith._filelock and lock integration.

The polling interval belongs to ghdag.io.file_lock and is tested there.
"""

from __future__ import annotations

import signal
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from ghdag.core.exceptions import FileLockTimeoutError
from ghdag.io import file_lock as _io_file_lock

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


def test_timeout_zero_contention_raises_error(tmp_path: Path) -> None:
    lock_path = tmp_path / "contend.lock"

    def err(p: Path) -> TimeoutError:
        return TimeoutError(f"busy at {p}")

    with file_lock(lock_path, timeout=30.0, error=err):
        with pytest.raises(TimeoutError, match=f"busy at {lock_path}"):
            with file_lock(lock_path, timeout=0.0, error=err):
                pass


def test_contended_lock_times_out_with_caller_error(tmp_path: Path) -> None:
    lock_path = tmp_path / "retry.lock"
    with file_lock(lock_path, timeout=30.0, error=lambda p: RuntimeError(str(p))):
        with pytest.raises(TimeoutError, match=f"late at {lock_path}"):
            with file_lock(
                lock_path,
                timeout=0.05,
                error=lambda p: TimeoutError(f"late at {p}"),
            ):
                pass


def test_waiter_acquires_after_holder_releases(
    tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    lock_path = tmp_path / "wait.lock"
    about_to_lock = threading.Event()
    acquired: list[bool] = []
    failures: list[BaseException] = []

    def worker() -> None:
        about_to_lock.set()
        try:
            with file_lock(
                lock_path,
                timeout=10.0,
                error=lambda p: TimeoutError(f"late at {p}"),
            ):
                acquired.append(True)
        except BaseException as exc:  # noqa: BLE001
            failures.append(exc)

    thread = threading.Thread(target=worker)
    request.addfinalizer(lambda: thread.join(timeout=30.0))
    with file_lock(lock_path, timeout=30.0, error=lambda p: RuntimeError(str(p))):
        thread.start()
        assert about_to_lock.wait(timeout=10.0)
    thread.join(timeout=30.0)
    assert not thread.is_alive()
    assert failures == []
    assert acquired == [True]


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


def test_body_runtime_error_propagates_unchanged(tmp_path: Path) -> None:
    boom = RuntimeError("boom")
    with pytest.raises(RuntimeError) as info:
        with file_lock(
            tmp_path / "body.lock",
            timeout=0.0,
            error=lambda p: AssertionError(f"unexpected timeout at {p}"),
        ):
            raise boom
    assert info.value is boom


def test_body_lock_timeout_is_not_converted(tmp_path: Path) -> None:
    outer = tmp_path / "outer.lock"
    held = tmp_path / "held.lock"
    with _io_file_lock(held):
        with pytest.raises(FileLockTimeoutError):
            with file_lock(
                outer,
                timeout=0.0,
                error=lambda p: AssertionError(f"converted at {p}"),
            ):
                with _io_file_lock(held, timeout=0):
                    pass
    with file_lock(
        outer,
        timeout=0.0,
        error=lambda p: AssertionError(f"outer still held at {p}"),
    ):
        pass


def _patch_instant_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    real = _io_file_lock
    monkeypatch.setattr(
        filelock_mod, "_io_file_lock", lambda p, *, timeout: real(p, timeout=0)
    )


@contextmanager
def _hold(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _io_file_lock(lock_path):
        yield


def test_seen_lock_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen_path = tmp_path / "intake-seen.jsonl"
    lock_path = Path(f"{seen_path}.lock")
    _patch_instant_timeout(monkeypatch)
    with _hold(lock_path):
        with pytest.raises(TimeoutError, match=f"timed out waiting for intake lock at {lock_path}"):
            with seen_lock(seen_path):
                pass


def test_local_store_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = LocalTaskStore(tmp_path)
    _patch_instant_timeout(monkeypatch)
    with _hold(store._lock_path):
        with pytest.raises(TaskStoreError, match=f"timed out waiting for lock at {store._lock_path}"):
            store.create_task("blocked")


def test_file_channel_times_out_when_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = FileChannel(tmp_path)
    _patch_instant_timeout(monkeypatch)
    with _hold(channel._lock_path):
        with pytest.raises(
            TimeoutError,
            match=f"timed out waiting for channel lock at {channel._lock_path}",
        ):
            channel.ask("hello")


def test_follow_up_keeps_earlier_content_when_replace_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    channel = FileChannel(tmp_path)
    ref = channel.ask("first")
    request_path = channel._requests_dir / f"{ref}.md"

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr("ghdag.io.atomic.os.replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        channel.follow_up(ref, "second")
    assert request_path.read_text(encoding="utf-8") == "first"
    assert list(channel._requests_dir.glob("*.tmp")) == []
