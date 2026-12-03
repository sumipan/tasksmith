"""CLI with local root. Refs: issue #7528 AC6."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

from tasksmith.cli import main
from tasksmith.reconcile import ReconcileResult

WORKTREE = Path(__file__).resolve().parents[1]


def test_reconcile_json_with_root(tmp_path: Path) -> None:
    """Refs: #7528 AC6."""
    root = tmp_path / "cli-root"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    proc = subprocess.run(
        [sys.executable, "-m", "tasksmith", "--root", str(root), "reconcile", "--json"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    for key in ("ready", "waiting_human", "blocked", "drift"):
        assert key in payload
    assert payload.get("error") is None


def _failed_reconcile_result() -> ReconcileResult:
    diagnostic = "RuntimeError: store unavailable"
    return ReconcileResult(
        ready=[],
        waiting_human=[],
        blocked=[],
        drift=[],
        overdue=[],
        unmanaged=[],
        elapsed_seconds=0.0,
        error=diagnostic,
        warnings=[f"reconcile_failed: {diagnostic}"],
    )


def test_reconcile_json_failure_outputs_error_and_returns_one(tmp_path: Path, capsys) -> None:
    """Refs: #8110."""
    root = tmp_path / "cli-root"
    failed = _failed_reconcile_result()
    with patch("tasksmith.cli.reconcile", return_value=failed):
        code = main(["--root", str(root), "reconcile", "--json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"] == "RuntimeError: store unavailable"


def test_reconcile_text_failure_outputs_error_and_returns_one(tmp_path: Path, capsys) -> None:
    """Refs: #8110."""
    root = tmp_path / "cli-root"
    failed = _failed_reconcile_result()
    with patch("tasksmith.cli.reconcile", return_value=failed):
        code = main(["--root", str(root), "reconcile"])
    assert code == 1
    out = capsys.readouterr().out
    assert "error=RuntimeError: store unavailable" in out


def test_intake_and_tags_cli(tmp_path: Path) -> None:
    """Refs: #7778 AC6."""
    root = tmp_path / "cli-root"
    items = tmp_path / "items.json"
    tag = "t"
    items.write_text(
        json.dumps([{"text": "solo", "owner": "AI"}]),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake",
            "--items",
            str(items),
            "--project",
            "p",
            "--tag",
            tag,
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert proc.returncode == 0, proc.stderr
    created = json.loads(proc.stdout)["created"]
    assert len(created) == 1

    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(root)
    for gid in created:
        store.update_task(gid, completed=True)

    tags = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "tags",
            "--project",
            "p",
            "--finished-since",
            "2000-01-01",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert tags.returncode == 0, tags.stderr
    payload = json.loads(tags.stdout)
    assert any(row["tag"] == tag for row in payload)

    empty = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "tags",
            "--project",
            "p",
            "--finished-since",
            "2999-01-01",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert empty.returncode == 0, empty.stderr
    assert json.loads(empty.stdout) == []


def test_intake_seen_unseen_json(tmp_path: Path) -> None:
    """Refs: #7906 AC6."""
    root = tmp_path / "cli-root"
    ledger = root / ".tasks" / "state" / "intake-seen.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(
        json.dumps(
            {
                "source_id": "b",
                "outcome": "not_registered",
                "task_gid": None,
                "at": "2026-01-01T00:00:00+00:00",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake-seen",
            "--unseen",
            "a",
            "--unseen",
            "b",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == ["a"]


def test_update_sets_due_on_json(tmp_path: Path) -> None:
    """Refs: #8649 AC5."""
    root = tmp_path / "cli-root"
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "due task"}]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")

    intake = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake",
            "--items",
            str(items),
            "--project",
            "p",
            "--tag",
            "t",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]

    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(root)
    before_body = store.get_task(gid)["body"]

    update = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "update",
            gid,
            "--due",
            "2026-12-04",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert update.returncode == 0, update.stderr
    assert json.loads(update.stdout) == {"gid": gid, "due_on": "2026-12-04"}
    after = store.get_task(gid)
    assert after["due_on"] == "2026-12-04"
    assert after["body"] == before_body


def test_update_unknown_task_returns_one(tmp_path: Path) -> None:
    """Refs: #8649 AC6."""
    root = tmp_path / "cli-root"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "update",
            "missing-gid",
            "--due",
            "2026-12-04",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    assert proc.stderr.count("\n") == 1
    assert proc.stderr.strip() == "error: task not found: missing-gid"


def test_update_usage_errors_return_two(tmp_path: Path) -> None:
    """Refs: #8649 AC7."""
    root = tmp_path / "cli-root"
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "x"}]), encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    intake = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake",
            "--items",
            str(items),
            "--project",
            "p",
            "--tag",
            "t",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]

    cases = [
        ["update", gid, "--due", "12/4"],
        ["update", gid],
        ["update", "--due", "2026-12-04"],
    ]
    for argv_tail in cases:
        proc = subprocess.run(
            [sys.executable, "-m", "tasksmith", "--root", str(root), *argv_tail],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            cwd=WORKTREE,
        )
        assert proc.returncode == 2, proc.stderr
        assert proc.stderr.count("\n") == 1
        assert "Traceback" not in proc.stderr


def test_reconcile_json_reports_intake_due_on(tmp_path: Path) -> None:
    """Refs: #8649 AC8."""
    from datetime import date, timedelta

    root = tmp_path / "cli-root"
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    items = tmp_path / "items.json"
    items.write_text(
        json.dumps([{"text": "past due review", "due_on": yesterday}]),
        encoding="utf-8",
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    intake = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake",
            "--items",
            str(items),
            "--project",
            "p",
            "--tag",
            "t",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]

    rec = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "reconcile",
            "--project",
            "p",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert rec.returncode == 0, rec.stderr
    payload = json.loads(rec.stdout)
    review = {node["task_gid"]: node for node in payload["review"]}
    assert gid in review
    assert review[gid]["due_on"] == yesterday


def test_intake_seen_count_outputs(tmp_path: Path) -> None:
    """Refs: #7906 AC7."""
    root = tmp_path / "cli-root"
    ledger = root / ".tasks" / "state" / "intake-seen.jsonl"
    ledger.parent.mkdir(parents=True)
    rows = [
        json.dumps(
            {
                "source_id": sid,
                "outcome": "not_registered",
                "task_gid": None,
                "at": "2026-01-01T00:00:00+00:00",
            }
        )
        for sid in ("one", "two")
    ]
    ledger.write_text("\n".join(rows) + "\n", encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")

    plain = subprocess.run(
        [sys.executable, "-m", "tasksmith", "--root", str(root), "intake-seen"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert plain.returncode == 0, plain.stderr
    assert plain.stdout.strip() == "2"

    as_json = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "intake-seen",
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert as_json.returncode == 0, as_json.stderr
    assert json.loads(as_json.stdout) == {"count": 2}
