"""finish-node with ghdag-shaped result files. Refs: #9809."""

from __future__ import annotations

from pathlib import Path

import pytest
from ghdag.io.done import mark_done

from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections
from tasksmith.cli import main
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.tick import _control_meta_digest

_JOB_UUID = "550e8400-e29b-41d4-a716-446655440000"


@pytest.fixture
def finish_node_jobs(tmp_path, monkeypatch):
    root = tmp_path / "store"
    store = LocalTaskStore(root)
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    return store, jobs, root


def _ghdag_result_path(jobs: Path) -> Path:
    return jobs / f"20260101000000-claude-result-{_JOB_UUID}.md"


def _running_ai_task(store: LocalTaskStore) -> tuple[str, str]:
    body = build_controlled_notes(
        objective="Run node",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
    )
    gid = store.create_task("ai-node", body=body)
    sections = parse_sections(body)
    assert sections is not None
    return gid, _control_meta_digest(sections)


def test_finish_node_without_completion_marker_keeps_task_running(
    finish_node_jobs,
) -> None:
    """Refs: #9809 AC1."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    result_path = _ghdag_result_path(jobs)
    result_path.write_text("PIPELINE_STATUS: DONE\n", encoding="utf-8")

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    assert code == 1
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.RUNNING.value


def test_finish_node_applies_done_result_with_reply_block(finish_node_jobs) -> None:
    """Refs: #9809 AC2."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    done_dir = jobs / "done"
    done_dir.mkdir()
    result_path = _ghdag_result_path(jobs)
    result_path.write_text(
        "work\nPIPELINE_STATUS: DONE\n\n```ghdag\nstatus: ok\n```\n",
        encoding="utf-8",
    )
    mark_done(done_dir, _JOB_UUID, 0)

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    assert code == 0
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.DONE.value


def test_finish_node_reports_timeout_as_blocked_failure(
    finish_node_jobs, capsys
) -> None:
    """Refs: #9809 AC3."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    done_dir = jobs / "done"
    done_dir.mkdir()
    result_path = _ghdag_result_path(jobs)
    result_path.write_text("PIPELINE_STATUS: DONE\n", encoding="utf-8")
    mark_done(done_dir, _JOB_UUID, "TIMEOUT")

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    captured = capsys.readouterr()
    assert code == 1
    assert "TIMEOUT" in captured.out
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.BLOCKED.value


def test_finish_node_blocks_when_pipeline_marker_missing(finish_node_jobs) -> None:
    """Refs: #9809 AC4."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    done_dir = jobs / "done"
    done_dir.mkdir()
    result_path = _ghdag_result_path(jobs)
    result_path.write_text("no status line here\n", encoding="utf-8")
    mark_done(done_dir, _JOB_UUID, 0)

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    assert code == 1
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.BLOCKED.value


def test_finish_node_honors_blocked_marker_with_successful_job(finish_node_jobs) -> None:
    """Refs: #9809 AC5."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    done_dir = jobs / "done"
    done_dir.mkdir()
    result_path = _ghdag_result_path(jobs)
    result_path.write_text("stopped\nPIPELINE_STATUS: BLOCKED\n", encoding="utf-8")
    mark_done(done_dir, _JOB_UUID, 0)

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    assert code == 0
    after = parse_sections(store.get_task(gid)["body"])
    assert after is not None
    assert parse_meta_field(after, "state") == PipelineState.BLOCKED.value


def test_finish_node_exits_nonzero_when_task_write_fails(
    finish_node_jobs, monkeypatch
) -> None:
    """Refs: #9809 AC6."""
    store, jobs, root = finish_node_jobs
    gid, digest = _running_ai_task(store)
    done_dir = jobs / "done"
    done_dir.mkdir()
    result_path = _ghdag_result_path(jobs)
    result_path.write_text(
        "NOTE: extra detail\nPIPELINE_STATUS: DONE\n",
        encoding="utf-8",
    )
    mark_done(done_dir, _JOB_UUID, 0)

    original_update = LocalTaskStore.update_task

    def _boom(self, task_gid: str, **kwargs):  # type: ignore[no-untyped-def]
        if task_gid == gid and "body" in kwargs:
            raise OSError("disk full")
        return original_update(self, task_gid, **kwargs)

    monkeypatch.setattr(LocalTaskStore, "update_task", _boom)

    code = main(
        [
            "--root",
            str(root),
            "finish-node",
            gid,
            "--result",
            str(result_path),
            "--meta-digest",
            digest,
        ]
    )

    assert code == 1
