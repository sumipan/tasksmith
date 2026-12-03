"""Pending map concurrency. Refs: issue #8656 AC11."""

from __future__ import annotations

import json
import threading

import pytest

from tasksmith import pending
from tasksmith.settings import Settings, set_settings


@pytest.fixture
def pending_env(tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    set_settings(Settings(state_dir=state_dir, project_id=None, executor_exists=lambda _: True))
    yield
    set_settings(None)


def test_concurrent_register_keeps_all_entries(pending_env) -> None:
    """Refs: #8656 AC11."""
    del pending_env
    errors: list[BaseException] = []

    def worker(prefix: str) -> None:
        try:
            for i in range(50):
                pending.register(f"{prefix}-{i}", f"loop:{prefix}:{i}")
        except BaseException as exc:
            errors.append(exc)

    threads = [
        threading.Thread(target=worker, args=("a",)),
        threading.Thread(target=worker, args=("b",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
        assert not t.is_alive()

    assert not errors
    payload = json.loads(pending.pending_path().read_text(encoding="utf-8"))
    assert len(payload) == 100
