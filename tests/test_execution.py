"""Ghdag executor and thinker integration."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from ghdag.io.done import mark_done
from ghdag.pipeline import TaskQueue

from tasksmith.execution import (
    EngineFailed,
    GhdagExecutor,
    GhdagThinker,
    parse_executor,
)


def _completing_task_queue(
    *,
    queue_dir: Path,
    state_dir: Path,
    on_enqueued: Callable[[Path, Path, list[str]], None],
) -> TaskQueue:
    """TaskQueue that writes done markers and results right after enqueue."""

    class _CompletingQueue(TaskQueue):
        def enqueue(self, *args, **kwargs):
            records_json = super().enqueue(*args, **kwargs)
            done_dir = Path(self._queue_dir) / "done"
            done_dir.mkdir(parents=True, exist_ok=True)
            on_enqueued(done_dir, Path(self._queue_dir), records_json)
            return records_json

    return _CompletingQueue(
        state_dir=state_dir,
        exec_jsonl_path=queue_dir / "exec.jsonl",
        queue_dir=str(queue_dir),
    )


def _thinker(
    queue_dir: Path,
    state_dir: Path,
    queue: TaskQueue,
) -> GhdagThinker:
    thinker = GhdagThinker(
        queue_dir=queue_dir,
        state_dir=state_dir,
        routes={
            "light": [("claude", "sonnet")],
            "heavy": [("claude", "opus")],
        },
    )
    thinker._queue = queue
    return thinker


def _write_result_and_done(
    done_dir: Path,
    _queue_dir: Path,
    records_json: list[str],
    *,
    result_text: str,
    done_status: str | int,
) -> None:
    record = json.loads(records_json[0])
    Path(record["result_path"]).write_text(result_text, encoding="utf-8")
    mark_done(done_dir, record["uuid"], done_status)


@pytest.mark.parametrize("route", [(("claude", "sonnet"),)])
def test_ghdag_executor_enqueue_idempotent(tmp_path, route) -> None:
    """Refs: #7527 AC8."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"
    ex = GhdagExecutor(
        queue_dir=queue,
        state_dir=state,
        route=list(route),
        finish_template="echo done",
    )
    uid = ex.submit("t1", "prompt", idempotency_key="k1", meta_digest="d1")
    assert isinstance(uid, str)
    lines = (queue / "exec.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    first = json.loads(lines[0])
    second = json.loads(lines[1])
    assert second.get("depends") == [first["uuid"]]

    assert ex.submit("t1", "prompt", idempotency_key="k1", meta_digest="d1") is None
    assert len((queue / "exec.jsonl").read_text(encoding="utf-8").strip().splitlines()) == 2


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("agent:alice", ("agent", "alice")),
        (" skill:demo ", ("skill", "demo")),
        ("alice", None),
        ("Agent:x", None),
        ("agent:", None),
        ("agent:a b", None),
        ("persona:alice", ("persona", "alice")),
        ("", None),
        ("SKILL:demo", None),
    ],
)
def test_parse_executor_kind_and_name(raw: str, expected: tuple[str, str] | None) -> None:
    """Refs: #8413 AC1."""
    assert parse_executor(raw) == expected


def test_parse_executor_kind_and_name_unicode() -> None:
    """Refs: #8413 AC4 — non-ASCII name in agent kind."""
    name = "\u540d\u524d"
    assert parse_executor(f"agent:{name}") == ("agent", name)


def test_ghdag_thinker_ask_returns_body_without_reply_block(tmp_path) -> None:
    """Refs: #9707 AC1."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"

    def on_enqueued(done_dir: Path, queue_dir: Path, records_json: list[str]) -> None:
        _write_result_and_done(
            done_dir,
            queue_dir,
            records_json,
            result_text="answer\n\n```ghdag\nstatus: ok\n```\n",
            done_status=0,
        )

    t = _thinker(
        queue,
        state,
        _completing_task_queue(
            queue_dir=queue, state_dir=state, on_enqueued=on_enqueued
        ),
    )
    assert t.ask("prompt", weight="light", timeout=0) == "answer"


def test_ghdag_thinker_ask_raises_when_job_exits_nonzero(tmp_path) -> None:
    """Refs: #9707 AC2."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"

    def on_enqueued(done_dir: Path, queue_dir: Path, records_json: list[str]) -> None:
        _write_result_and_done(
            done_dir,
            queue_dir,
            records_json,
            result_text="boom",
            done_status=2,
        )

    t = _thinker(
        queue,
        state,
        _completing_task_queue(
            queue_dir=queue, state_dir=state, on_enqueued=on_enqueued
        ),
    )
    with pytest.raises(EngineFailed, match=r"failed_exit: 2"):
        t.ask("prompt", weight="light", timeout=0)


def test_ghdag_thinker_ask_raises_when_reply_block_is_only_content(tmp_path) -> None:
    """Refs: #9707 AC3."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"

    def on_enqueued(done_dir: Path, queue_dir: Path, records_json: list[str]) -> None:
        _write_result_and_done(
            done_dir,
            queue_dir,
            records_json,
            result_text="```ghdag\nstatus: ok\n```\n",
            done_status=0,
        )

    t = _thinker(
        queue,
        state,
        _completing_task_queue(
            queue_dir=queue, state_dir=state, on_enqueued=on_enqueued
        ),
    )
    with pytest.raises(EngineFailed, match=r"empty result body:"):
        t.ask("prompt", weight="light", timeout=0)


def test_ghdag_executor_failure_reports_llm_exit_before_finish(tmp_path) -> None:
    """Refs: #9707 AC4."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"
    done_dir = queue / "done"
    done_dir.mkdir()
    ex = GhdagExecutor(
        queue_dir=queue,
        state_dir=state,
        route=[("claude", "sonnet")],
        finish_template="echo done",
    )
    ex.submit("t1", "prompt", idempotency_key="k1", meta_digest="d1")
    llm_uuid, finish_uuid = [
        json.loads(line)["uuid"]
        for line in (queue / "exec.jsonl").read_text(encoding="utf-8").strip().splitlines()
    ]
    mark_done(done_dir, llm_uuid, 2)
    assert ex.failure("k1") == "llm: 2"
    assert not (done_dir / finish_uuid).exists()


def test_ghdag_executor_failure_skips_incomplete_llm_for_finish_exit(tmp_path) -> None:
    """Refs: #9707 AC5."""
    queue = tmp_path / "queue"
    queue.mkdir()
    state = tmp_path / "state"
    done_dir = queue / "done"
    done_dir.mkdir()
    ex = GhdagExecutor(
        queue_dir=queue,
        state_dir=state,
        route=[("claude", "sonnet")],
        finish_template="echo done",
    )
    ex.submit("t1", "prompt", idempotency_key="k1", meta_digest="d1")
    llm_uuid, finish_uuid = [
        json.loads(line)["uuid"]
        for line in (queue / "exec.jsonl").read_text(encoding="utf-8").strip().splitlines()
    ]
    mark_done(done_dir, finish_uuid, 1)
    assert not (done_dir / llm_uuid).exists()
    assert ex.failure("k1") == "finish: 1"
