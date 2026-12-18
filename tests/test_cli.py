"""CLI with local root. Refs: issue #7528 AC6."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.cli import main
from tasksmith.fields import FIELDS
from tasksmith.file_channel import FileChannel
from tasksmith.language import LanguagePack
from tasksmith.language_en import EN
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.tags import parse_tags, set_tags

_WRITE_COMMANDS = frozenset(
    {
        "tick",
        "section",
        "adopt",
        "finish-node",
        "recover",
        "request-human",
        "record-human-reply",
        "intake",
        "add",
        "external",
        "update",
        "done",
        "cancel",
        "reopen",
        "approve",
        "comment",
    }
)
_READ_COMMANDS = frozenset(
    {"reconcile", "tags", "metrics", "intake-seen", "show", "list", "fields"}
)
_SERVER_COMMANDS = frozenset({"mcp"})
_DRY_RUN_WRITE_COMMANDS = _WRITE_COMMANDS

WORKTREE = Path(__file__).resolve().parents[1]


def _write_min_sections_file(tmp_path: Path) -> Path:
    spec = tmp_path / "sections.json"
    spec.write_text(
        json.dumps(
            {
                "version": 1,
                "sections": [
                    {"id": "inbox", "name": "Inbox", "default": True},
                    {"id": "health", "name": "Health", "keywords": ["gym"]},
                ],
            }
        ),
        encoding="utf-8",
    )
    return spec


def test_reconcile_json_with_root(tmp_path: Path) -> None:
    """Refs: #7528 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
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


def _patch_reconcile_keyerror_setup(tmp_path: Path, monkeypatch) -> Path:
    root = tmp_path / "cli-root"
    root.mkdir()
    state_dir = root / ".tasks" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    store = LocalTaskStore(root)
    ext_body = build_controlled_notes(
        objective="external",
        owner=OwnerType.EXTERNAL,
        state=PipelineState.READY,
        flow="dag",
    )
    store.create_task("ext", body=ext_body)
    messages = {k: v for k, v in EN.messages.items() if k != "reconcile.waiting_external"}
    pack = LanguagePack(
        headings=EN.headings,
        original_notes_heading=EN.original_notes_heading,
        meta_tip=EN.meta_tip,
        messages=messages,
        violations=EN.violations,
        word_lists=EN.word_lists,
        prompts=EN.prompts,
    )
    monkeypatch.setattr("tasksmith.reconcile.language", lambda: pack)
    return root


def test_tick_json_includes_counts_and_warnings(tmp_path: Path) -> None:
    """Refs: #8656 AC9."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(root, "--route", "noop:model", "tick", "--json")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload.get("counts"), dict)
    assert isinstance(payload.get("warnings"), list)


def test_cli_tick_max_accepts_zero_and_rejects_negative(tmp_path: Path) -> None:
    """Refs: #10149."""
    root = tmp_path / "cli-root"
    root.mkdir()
    ok = _run_cli(root, "--route", "noop:model", "tick", "--max", "0", "--json")
    assert ok.returncode == 0, ok.stderr
    bad = _run_cli(root, "tick", "--max", "-1")
    assert bad.returncode == 2


def test_intake_and_tags_cli(tmp_path: Path) -> None:
    """Refs: #7778 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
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
            "--json",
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
    for row in created:
        store.update_task(row["gid"], completed=True)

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
    root.mkdir()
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
    root.mkdir()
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
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]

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
    payload = json.loads(update.stdout)
    assert payload["due_on"] == "2026-12-04"
    assert payload["gid"] == gid
    after = store.get_task(gid)
    assert after["due_on"] == "2026-12-04"
    assert after["body"] == before_body


def test_update_usage_errors_return_two(tmp_path: Path) -> None:
    """Refs: #8649 AC7."""
    root = tmp_path / "cli-root"
    root.mkdir()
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
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]

    cases = [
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
        assert "Traceback" not in proc.stderr


def test_reconcile_json_reports_intake_due_on(tmp_path: Path) -> None:
    """Refs: #8649 AC8."""
    from datetime import date, timedelta

    root = tmp_path / "cli-root"
    root.mkdir()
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
            "--json",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]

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
    review = {node["gid"]: node for node in payload["review"]}
    assert gid in review
    assert review[gid]["due_on"] == yesterday


def test_intake_seen_count_outputs(tmp_path: Path) -> None:
    """Refs: #7906 AC7."""
    root = tmp_path / "cli-root"
    root.mkdir()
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


def _cli_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    return env


def _run_cli(root: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "tasksmith", "--root", str(root), *argv],
        capture_output=True,
        text=True,
        check=False,
        env=_cli_env(),
        cwd=WORKTREE,
    )


def _snapshot_root(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    out: dict[str, bytes] = {}
    for path in root.rglob("*"):
        if path.is_file():
            out[str(path.relative_to(root))] = path.read_bytes()
    return out


def _argparse_command_choices() -> set[str]:
    proc = subprocess.run(
        [sys.executable, "-m", "tasksmith", "not-a-command"],
        capture_output=True,
        text=True,
        check=False,
        env=_cli_env(),
        cwd=WORKTREE,
    )
    match = re.search(r"choose from (.+)\)", proc.stderr)
    assert match, proc.stderr
    return {
        part.strip().strip("'").strip('"') for part in match.group(1).split(",")
    }


def _seed_dry_run_fixtures(root: Path) -> dict[str, str]:
    from tasksmith import pending as loops_pending
    from tasksmith.body import parse_sections
    from tasksmith.execution import set_executor
    from tasksmith.file_channel import FileChannel
    from tasksmith.local import LocalTaskStore
    from tasksmith.runtime import set_human_channel, set_task_store
    from tasksmith.settings import Settings, set_settings

    class _StubExecutor:
        def used(self, key: str) -> bool:
            return False

        def submit(self, *_a, **_k) -> str:
            return "job-1"

        def failure(self, key: str) -> str | None:
            return None

    store = LocalTaskStore(root)
    state_dir = root / ".tasks" / "state"
    set_task_store(store)
    set_human_channel(FileChannel(root / ".tasks"))
    set_settings(
        Settings(
            state_dir=state_dir,
            project_id=None,
            executor_exists=lambda _n: True,
            request_channel_id="C1",
            timezone="UTC",
        )
    )
    set_executor(_StubExecutor())

    blocked = build_controlled_notes(
        objective="blocked",
        owner=OwnerType.AI,
        state=PipelineState.BLOCKED,
        flow="dag",
    )
    blocked_gid = store.create_task("blocked", body=blocked, project_gid="p")

    running = build_controlled_notes(
        objective="running",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
    )
    running_gid = store.create_task("running", body=running, project_gid="p")

    human_ready = build_controlled_notes(
        objective="need human",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
    )
    human_gid = store.create_task("human", body=human_ready, project_gid="p")

    waiting = build_controlled_notes(
        objective="waiting",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
    )
    waiting_gid = store.create_task("waiting", body=waiting, project_gid="p")
    ref = "C1:1234.5678"
    loops_pending.register(ref, f"tasksmith:{waiting_gid}")
    loops_pending.set_question(ref, waiting_gid)

    review = build_controlled_notes(
        objective="review",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
    )
    review_gid = store.create_task("review", body=review, project_gid="p")

    result_path = root / "result.txt"
    result_path.write_text("ok\nPIPELINE_STATUS: DONE\n", encoding="utf-8")
    sections = parse_sections(store.get_task(running_gid)["body"])
    digest = "0000000000000000"
    if sections:
        from tasksmith.tick import _control_meta_digest

        digest = _control_meta_digest(sections)

    set_task_store(None)
    set_settings(None)
    set_executor(None)
    set_human_channel(None)

    return {
        "blocked_gid": blocked_gid,
        "running_gid": running_gid,
        "human_gid": human_gid,
        "waiting_gid": waiting_gid,
        "waiting_ref": ref,
        "review_gid": review_gid,
        "digest": digest,
        "result_path": str(result_path),
    }


def test_dry_run_leaves_root_unchanged_for_every_write_command(tmp_path: Path) -> None:
    """Refs: #8655 AC1."""
    root = tmp_path / "cli-root"
    root.mkdir()
    ids = _seed_dry_run_fixtures(root)
    before = _snapshot_root(root)

    sec = _write_min_sections_file(tmp_path)
    cases: list[tuple[list[str], int]] = [
        (["--route", "skill:demo", "tick", "--dry-run"], 0),
        (["section", "--sections-file", str(sec), "--project", "p", "--dry-run"], 0),
        (["adopt", "--project", "p", "--dry-run"], 0),
        (
            [
                "finish-node",
                ids["running_gid"],
                "--result",
                ids["result_path"],
                "--meta-digest",
                ids["digest"],
                "--dry-run",
            ],
            0,
        ),
        (["recover", ids["blocked_gid"], "--dry-run"], 0),
        (["request-human", ids["human_gid"], "--dry-run"], 0),
        (
            [
                "--route",
                "skill:demo",
                "record-human-reply",
                ids["waiting_gid"],
                "--message",
                "ok",
                "--ref",
                ids["waiting_ref"],
                "--dry-run",
            ],
            0,
        ),
        (
            [
                "intake",
                "--items",
                str(tmp_path / "one.json"),
                "--project",
                "p",
                "--tag",
                "t",
                "--dry-run",
            ],
            0,
        ),
        (["add", "--name", "solo", "--tag", "t", "--dry-run"], 0),
        (
            [
                "external",
                "add",
                "--title",
                "ext",
                "--check",
                "time",
                "--in",
                "5",
                "--dry-run",
            ],
            0,
        ),
        (["update", ids["review_gid"], "--due", "2030-01-01", "--dry-run"], 0),
        (["done", ids["human_gid"], "--dry-run"], 0),
        (["cancel", ids["review_gid"], "--dry-run"], 0),
        (["reopen", ids["blocked_gid"], "--dry-run"], 0),
        (["approve", ids["review_gid"], "--dry-run"], 0),
        (["comment", ids["review_gid"], "--text", "x", "--dry-run"], 0),
    ]
    (tmp_path / "one.json").write_text(
        json.dumps(
            [
                {"text": "solo", "owner": "AI"},
                {"text": "seen", "source_id": "src-1"},
                {"text": "", "source_id": "src-2"},
                {"text": "skip", "register": False, "source_id": "src-3"},
            ]
        ),
        encoding="utf-8",
    )

    for argv, code in cases:
        proc = _run_cli(root, *argv)
        assert proc.returncode == code, proc.stderr
        assert _snapshot_root(root) == before, argv

    all_cmds = _argparse_command_choices()
    classified = _WRITE_COMMANDS | _READ_COMMANDS | _SERVER_COMMANDS
    assert all_cmds == classified
    assert _DRY_RUN_WRITE_COMMANDS <= _WRITE_COMMANDS


def test_finish_node_rejects_non_running_task_and_missing_result(tmp_path: Path) -> None:
    """Refs: #8655 AC2."""
    root = tmp_path / "cli-root"
    root.mkdir()
    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(root)
    for state in (PipelineState.REVIEW, PipelineState.READY, PipelineState.DONE):
        body = build_controlled_notes(
            objective="x",
            owner=OwnerType.AI,
            state=state,
            flow="dag",
            executor="skill:demo",
        )
        gid = store.create_task(f"task-{state.value}", body=body)
        before = store.get_task(gid)["body"]
        proc = _run_cli(
            root,
            "finish-node",
            gid,
            "--result",
            str(tmp_path / "r.txt"),
            "--meta-digest",
            "abc",
        )
        assert proc.returncode == 1
        assert proc.stdout == ""
        assert "Traceback" not in proc.stderr
        assert store.get_task(gid)["body"] == before

    running = build_controlled_notes(
        objective="run",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
        executor="skill:demo",
    )
    running_gid = store.create_task("running", body=running)
    before_run = store.get_task(running_gid)["body"]
    proc2 = _run_cli(
        root,
        "finish-node",
        running_gid,
        "--result",
        str(tmp_path / "missing.txt"),
        "--meta-digest",
        "abc",
    )
    assert proc2.returncode == 1
    after_run = store.get_task(running_gid)["body"]
    assert after_run == before_run
    assert parse_meta_field(parse_sections(after_run) or {}, "state") == PipelineState.RUNNING.value


def test_request_human_rejects_task_already_waiting(tmp_path: Path) -> None:
    """Refs: #8655 AC3."""
    root = tmp_path / "cli-root"
    root.mkdir()
    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="w",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
    )
    gid = store.create_task("wait", body=body)
    requests_dir = root / ".tasks" / "requests"
    before_req = _snapshot_root(requests_dir) if requests_dir.exists() else {}

    proc = _run_cli(root, "request-human", gid)
    assert proc.returncode == 1
    assert proc.stdout == ""
    after_req = _snapshot_root(requests_dir) if requests_dir.exists() else {}
    assert after_req == before_req


def test_record_human_reply_rejects_ref_of_another_task(tmp_path: Path) -> None:
    """Refs: #8655 AC4."""
    root = tmp_path / "cli-root"
    root.mkdir()
    from tasksmith import pending as loops_pending
    from tasksmith.local import LocalTaskStore
    from tasksmith.settings import Settings, set_settings

    state_dir = root / ".tasks" / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    set_settings(
        Settings(state_dir=state_dir, project_id=None, executor_exists=lambda _: True)
    )
    store = LocalTaskStore(root)
    body_a = build_controlled_notes(
        objective="a",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
    )
    body_b = build_controlled_notes(
        objective="b",
        owner=OwnerType.HUMAN,
        state=PipelineState.WAITING_HUMAN,
        flow="dag",
    )
    gid_a = store.create_task("a", body=body_a)
    gid_b = store.create_task("b", body=body_b)
    ref_b = "C9:99.00"
    try:
        loops_pending.register(ref_b, f"tasksmith:{gid_b}")
        loops_pending.set_question(ref_b, gid_b)
    finally:
        set_settings(None)

    proc = _run_cli(
        root,
        "--route",
        "skill:demo",
        "record-human-reply",
        gid_a,
        "--message",
        "ok",
        "--ref",
        ref_b,
    )
    assert proc.returncode == 1
    assert ref_b not in proc.stderr
    pending_data = json.loads((state_dir / "pending.json").read_text(encoding="utf-8"))
    assert ref_b in pending_data


def test_missing_root_exits_two(tmp_path: Path) -> None:
    """Refs: #8655 AC5."""
    missing = tmp_path / "no-such-root"
    for cmd in ("reconcile", "tags", "intake"):
        if cmd == "intake":
            items = tmp_path / "items.json"
            items.write_text("[]", encoding="utf-8")
            proc = _run_cli(missing, cmd, "--items", str(items), "--tag", "t")
        else:
            proc = _run_cli(missing, cmd)
        assert proc.returncode == 2
        assert not missing.exists()

    empty = tmp_path / "empty-root"
    empty.mkdir()
    ok = _run_cli(empty, "reconcile", "--json")
    assert ok.returncode == 0


def test_external_add_rejects_invalid_options(tmp_path: Path) -> None:
    """Refs: #8655 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
    cases = [
        ["external", "add", "--title", "x", "--check", "nosuch", "--in", "5"],
        ["external", "add", "--title", "x", "--check", "time", "--every", "0", "--in", "5"],
        ["external", "add", "--title", "x", "--check", "time", "--in", "-1"],
        ["external", "add", "--title", "x", "--check", "time", "--in", "5", "--window", "x"],
    ]
    for argv in cases:
        proc = _run_cli(root, *argv)
        assert proc.returncode == 2, proc.stderr
        assert proc.stdout.strip() == ""


def test_intake_rejects_bad_file_and_counts_bad_items_as_failed(tmp_path: Path) -> None:
    """Refs: #8655 AC7."""
    root = tmp_path / "cli-root"
    root.mkdir()
    missing = _run_cli(
        root,
        "intake",
        "--items",
        str(tmp_path / "nope.json"),
        "--project",
        "p",
        "--tag",
        "t",
    )
    assert missing.returncode == 2

    bad_obj = tmp_path / "obj.json"
    bad_obj.write_text("{}", encoding="utf-8")
    proc_obj = _run_cli(root, "intake", "--items", str(bad_obj), "--project", "p", "--tag", "t")
    assert proc_obj.returncode == 2

    mixed = tmp_path / "mixed.json"
    mixed.write_text(
        json.dumps(
            [
                {"txt": "a"},
                {"text": "b", "register": "no"},
                "c",
                {"text": "d"},
            ]
        ),
        encoding="utf-8",
    )
    proc = _run_cli(root, "intake", "--items", str(mixed), "--project", "p", "--tag", "t", "--json")
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert len(payload["created"]) == 1
    assert len(payload["failed"]) == 3
    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(root)
    created = store.get_task(payload["created"][0]["gid"])
    assert created["name"] == "d"


def test_update_rejects_invalid_changes_without_writing(tmp_path: Path) -> None:
    """Refs: #8650 AC5."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "base"}]), encoding="utf-8")
    intake = _run_cli(
        root,
        "intake",
        "--items",
        str(items),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]
    store = LocalTaskStore(root)
    before = store.get_task(gid)
    cases: list[tuple[list[str], int]] = [
        (["update", gid, "--set", "owner=NOBODY"], 1),
        (["update", gid, "--set", "state=DONE"], 1),
        (["update", gid, "--set", "nosuch=1"], 1),
        (["update", gid, "--set", "depends_on=missing"], 1),
        (["update", gid, "--due", "12/4"], 2),
    ]
    for argv, code in cases:
        proc = _run_cli(root, *argv)
        assert proc.returncode == code, proc.stderr
        after = store.get_task(gid)
        assert after["name"] == before["name"]
        assert after["due_on"] == before["due_on"]
        assert after["body"] == before["body"]


def test_list_sorts_by_due_and_filters(tmp_path: Path) -> None:
    """Refs: #8650 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    for name, due in [
        ("late", "2026-12-10"),
        ("early", "2026-12-05"),
        ("nodue", None),
    ]:
        body = build_controlled_notes(
            objective=name,
            owner=OwnerType.HUMAN,
            state=PipelineState.REVIEW,
            flow="personal",
        )
        store.create_task(name, project_gid="p", body=body, due_on=due)
    proc = _run_cli(root, "list", "--project", "p", "--sort", "due", "--json")
    assert proc.returncode == 0, proc.stderr
    gids = [row["gid"] for row in json.loads(proc.stdout)]
    names = [store.get_task(g)["name"] for g in gids]
    assert names.index("early") < names.index("late") < names.index("nodue")
    filtered = _run_cli(root, "list", "--project", "p", "--due-before", "2026-12-08", "--json")
    assert filtered.returncode == 0
    only = json.loads(filtered.stdout)
    assert len(only) == 1
    assert store.get_task(only[0]["gid"])["name"] == "early"

    gids_by_name = {store.get_task(g)["name"]: g for g in gids}
    store.update_task(
        gids_by_name["late"],
        body=set_tags(
            update_meta_field(
                update_meta_field(store.get_task(gids_by_name["late"])["body"], "owner", "AI"),
                "flow",
                "dag",
            ),
            ["t"],
        ),
    )
    store.update_task(gids_by_name["nodue"], completed=True)

    def _names(*argv: str) -> list[str]:
        proc = _run_cli(root, "list", "--project", "p", "--json", *argv)
        assert proc.returncode == 0, proc.stderr
        return [row["name"] for row in json.loads(proc.stdout)]

    assert _names("--owner", "AI") == ["late"]
    assert _names("--tag", "t") == ["late"]
    assert _names("--status", "done") == ["nodue"]


def test_list_overdue_json_returns_past_due_only(tmp_path: Path) -> None:
    """Refs: #8928 AC5."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="x",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="personal",
    )
    today = date.today()
    past = (today - timedelta(days=10)).isoformat()
    future = (today + timedelta(days=10)).isoformat()
    past_gid = store.create_task("past", body=body, due_on=past)
    store.create_task("future", body=body, due_on=future)

    proc = _run_cli(
        root,
        "--timezone",
        "UTC",
        "list",
        "--overdue",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    assert rows[0]["gid"] == past_gid
    assert 9 <= rows[0]["days_overdue"] <= 11


def test_list_overdue_with_status_done_is_invalid_value(tmp_path: Path) -> None:
    """Refs: #8928 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(
        root,
        "--timezone",
        "UTC",
        "list",
        "--overdue",
        "--status",
        "done",
        "--json",
    )
    assert proc.returncode == 1, proc.stderr
    _assert_error_stderr(proc, "INVALID_VALUE")


def test_each_command_help_lists_only_its_own_arguments() -> None:
    """Refs: #8658 AC1."""
    env = _cli_env()
    # Options owned by exactly the listed commands; must not leak into others.
    owned = {
        "--title": {"external add"},
        "--items": {"intake"},
        "--name": {"add"},
        "--message": {"record-human-reply"},
        "--sections-file": {"tick", "section"},
        "--check-max": {"external add"},
        "--meta-digest": {"finish-node"},
        "--text": {"comment"},
        "--days": {"metrics"},
    }
    commands = [
        "reconcile", "tick", "section", "adopt", "finish-node", "recover",
        "request-human", "record-human-reply", "metrics", "intake", "add", "intake-seen",
        "tags", "external add", "show", "list", "update", "done", "cancel",
        "reopen", "approve", "comment", "fields",
    ]
    for cmd in commands:
        proc = subprocess.run(
            [sys.executable, "-m", "tasksmith", *cmd.split(), "--help"],
            capture_output=True,
            text=True,
            check=False,
            env=env,
            cwd=WORKTREE,
        )
        assert proc.returncode == 0, (cmd, proc.stderr)
        tokens = set(re.findall(r"--[a-z][a-z-]*", proc.stdout))
        for opt, owners in owned.items():
            if cmd in owners:
                assert opt in tokens, (cmd, opt)
            else:
                assert opt not in tokens, (cmd, opt)
    add_help = subprocess.run(
        [sys.executable, "-m", "tasksmith", "external", "add", "--help"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    add_tokens = set(re.findall(r"--[a-z][a-z-]*", add_help.stdout))
    assert {"--check", "--at", "--check-max"} <= add_tokens
    assert not {"--items", "--max-section", "--max"} & add_tokens


def test_foreign_or_extra_arguments_exit_two(tmp_path: Path) -> None:
    """Refs: #8658 AC2."""
    root = tmp_path / "cli-root"
    root.mkdir()
    sec = _write_min_sections_file(tmp_path)
    cases = [
        ["reconcile", "extra"],
        ["tags", "--title", "x"],
        ["section", "--sections-file", str(sec), "--max", "5"],
        [
            "external",
            "add",
            "--max",
            "5",
            "--title",
            "x",
            "--check",
            "time",
            "--in",
            "5",
        ],
    ]
    for argv in cases:
        proc = _run_cli(root, *argv)
        assert proc.returncode == 2, proc.stderr
        assert proc.stdout.strip() == ""


def test_usage_errors_exit_two_for_every_command(tmp_path: Path) -> None:
    """Refs: #8658 AC3."""
    root = tmp_path / "cli-root"
    root.mkdir()
    cases = [
        ["metrics", "--days", "0"],
        ["finish-node", "1"],
        ["record-human-reply", "1", "--ref", "r"],
        ["recover"],
        ["update", "1", "--due", "2026-13-40"],
    ]
    for argv in cases:
        proc = _run_cli(root, *argv)
        assert proc.returncode == 2, proc.stderr


def test_external_add_at_without_offset_uses_timezone_flag(tmp_path: Path) -> None:
    """Refs: #8658 AC4."""
    from tasksmith.external import parse_check_at

    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(
        root,
        "--timezone",
        "Asia/Tokyo",
        "external",
        "add",
        "--title",
        "x",
        "--check",
        "time",
        "--at",
        "2026-12-04T10:00",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    gid = json.loads(proc.stdout)["gid"]
    task_body = LocalTaskStore(root).get_task(gid)["body"]
    secs = parse_sections(task_body)
    raw = parse_meta_field(secs, "check_at") if secs else None
    assert raw is not None
    from tasksmith.settings import Settings, set_settings

    state_dir = root / ".tasks" / "state"
    set_settings(
        Settings(
            state_dir=state_dir,
            project_id=None,
            executor_exists=lambda _n: True,
            timezone="Asia/Tokyo",
        )
    )
    from datetime import timezone as dt_timezone

    try:
        parsed = parse_check_at(raw)
    finally:
        set_settings(None)
    assert (
        parsed.astimezone(dt_timezone.utc).isoformat() == "2026-12-04T01:00:00+00:00"
    )


def test_external_add_at_with_seconds_exits_two(tmp_path: Path) -> None:
    """Refs: #8658 AC5."""
    root = tmp_path / "cli-root"
    root.mkdir()
    before = _snapshot_root(root)
    proc = _run_cli(
        root,
        "external",
        "add",
        "--title",
        "x",
        "--check",
        "time",
        "--at",
        "2026-12-04T10:00:30",
    )
    assert proc.returncode == 2
    assert _snapshot_root(root) == before


def test_unknown_timezone_exits_two(tmp_path: Path) -> None:
    """Refs: #8658 AC6."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(root, "--timezone", "Nowhere/City", "reconcile")
    assert proc.returncode == 2


def test_timezone_and_sections_file_without_root_exit_two(tmp_path: Path) -> None:
    """Refs: #8658 AC7."""
    from tasksmith import LocalTaskStore
    from tasksmith.execution import set_executor
    from tasksmith.runtime import set_human_channel, set_task_store
    from tasksmith.settings import Settings, set_settings

    store_root = tmp_path / "hosted"
    store_root.mkdir()
    set_task_store(LocalTaskStore(store_root))
    set_human_channel(FileChannel(store_root / ".tasks"))
    set_settings(
        Settings(
            state_dir=store_root / ".tasks" / "state",
            project_id=None,
            executor_exists=lambda _n: True,
        )
    )
    set_executor(None)
    sec = _write_min_sections_file(tmp_path)
    try:
        code_tz = main(["--timezone", "Asia/Tokyo", "reconcile"])
        assert code_tz == 2
        assert main(["--timezone", "UTC", "reconcile"]) == 2
        code_sec = main(["section", "--sections-file", str(sec)])
        assert code_sec == 2
        # Host Settings without sections keep the previous skip (exit 0).
        assert main(["section"]) == 0
    finally:
        set_task_store(None)
        set_settings(None)


def test_external_add_and_comment_json_print_gid_only(tmp_path: Path) -> None:
    """Refs: #8658 AC9."""
    root = tmp_path / "cli-root"
    root.mkdir()
    ext = _run_cli(
        root,
        "external",
        "add",
        "--title",
        "x",
        "--check",
        "time",
        "--in",
        "5",
        "--json",
    )
    assert ext.returncode == 0, ext.stderr
    payload = json.loads(ext.stdout)
    assert set(payload) == {"gid"}
    gid = payload["gid"]
    assert LocalTaskStore(root).get_task(gid) is not None

    body = build_controlled_notes(
        objective="c",
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
    )
    task_gid = LocalTaskStore(root).create_task("comment-me", body=body)
    com = _run_cli(root, "comment", task_gid, "--text", "hi", "--json")
    assert com.returncode == 0, com.stderr
    assert json.loads(com.stdout) == {"gid": task_gid}


def test_intake_text_summary_without_json(tmp_path: Path) -> None:
    """Refs: #8658 AC10."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "two.json"
    items.write_text(
        json.dumps([{"text": "a", "owner": "AI"}, {"text": "b", "owner": "AI"}]),
        encoding="utf-8",
    )
    proc = _run_cli(root, "intake", "--items", str(items), "--tag", "t")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "created=2 skipped=0 failed=0"


def test_section_requires_sections_file(tmp_path: Path) -> None:
    """Refs: #8658 AC11."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(root, "section")
    assert proc.returncode == 2


def test_section_assigns_with_sections_file(tmp_path: Path) -> None:
    """Refs: #8658 AC12."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="Go to the gym",
        owner=OwnerType.HUMAN,
        state=PipelineState.RUNNING,
        flow="personal",
    )
    store.create_task("gym visit", body=body, project_gid="p")
    sec = _write_min_sections_file(tmp_path)
    proc = _run_cli(
        root,
        "section",
        "--sections-file",
        str(sec),
        "--project",
        "p",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert any(a.get("section_id") == "health" for a in payload["assignments"])


def test_show_missing_json_emits_not_found_error(tmp_path: Path) -> None:
    """Refs: #8874 AC1."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(root, "show", "99", "--json")
    assert proc.returncode == 1, proc.stderr
    payload = json.loads(proc.stdout)
    err = payload["error"]
    assert err["code"] == "NOT_FOUND"
    assert err["hint"]
    assert err["details"]["gid"] == "99"


def test_update_json_errors_classify_value_and_field(tmp_path: Path) -> None:
    """Refs: #8874 AC2."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "x"}]), encoding="utf-8")
    intake = _run_cli(
        root,
        "intake",
        "--items",
        str(items),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]

    bad_value = _run_cli(root, "update", gid, "--set", "due_on=12/4", "--json")
    assert bad_value.returncode == 1, bad_value.stderr
    assert json.loads(bad_value.stdout)["error"]["code"] == "INVALID_VALUE"

    bad_field = _run_cli(root, "update", gid, "--set", "nosuch=1", "--json")
    assert bad_field.returncode == 1, bad_field.stderr
    field_err = json.loads(bad_field.stdout)["error"]
    assert field_err["code"] == "UNKNOWN_FIELD"
    assert field_err["details"]["fields"] == ["nosuch"]
    hint = field_err["hint"]
    for field in FIELDS:
        if field.on_update:
            assert field.name in hint


def test_done_running_task_json_emits_invalid_state(tmp_path: Path) -> None:
    """Refs: #8874 AC3."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="running",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
    )
    gid = store.create_task("run", body=body)
    proc = _run_cli(root, "done", gid, "--json")
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout)["error"]["code"] == "INVALID_STATE"


def test_approve_dry_run_does_not_write(tmp_path: Path) -> None:
    """Refs: #10143 AC4."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="review",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
    )
    gid = store.create_task("review", body=body)
    stories_before = len(store.get_task_stories(gid))
    proc = _run_cli(root, "approve", gid, "--dry-run", "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {
        "dry_run": True,
        "gid": gid,
        "command": "approve",
    }
    secs = parse_sections(store.get_task(gid)["body"])
    assert secs is not None
    assert parse_meta_field(secs, "state") == PipelineState.REVIEW.value
    assert len(store.get_task_stories(gid)) == stories_before


def test_approve_done_task_json_emits_invalid_state(tmp_path: Path) -> None:
    """Refs: #10143 AC5."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="done task",
        owner=OwnerType.HUMAN,
        state=PipelineState.DONE,
        flow="personal",
    )
    gid = store.create_task("done", body=body)
    proc = _run_cli(root, "approve", gid, "--json")
    assert proc.returncode == 1, proc.stderr
    assert json.loads(proc.stdout)["error"]["code"] == "INVALID_STATE"


def test_text_errors_use_code_prefix_and_hint_line(tmp_path: Path) -> None:
    """Refs: #8874 AC4."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(root, "show", "99")
    assert proc.returncode == 1, proc.stderr
    assert proc.stdout == ""
    lines = proc.stderr.splitlines()
    assert lines[0].startswith("error[NOT_FOUND]: ")
    assert lines[1].startswith("  hint: ")


def test_argparse_error_is_cli_usage_exit_two() -> None:
    """Refs: #8874 AC5."""
    proc = subprocess.run(
        [sys.executable, "-m", "tasksmith", "list", "--bogus"],
        capture_output=True,
        text=True,
        check=False,
        env=_cli_env(),
        cwd=WORKTREE,
    )
    assert proc.returncode == 2, proc.stderr
    assert proc.stderr.splitlines()[0].startswith("error[CLI_USAGE]: ")
    assert any(line.startswith("  hint: ") for line in proc.stderr.splitlines())


def test_fields_json_lists_every_field() -> None:
    """Refs: #8874 AC6."""
    proc = subprocess.run(
        [sys.executable, "-m", "tasksmith", "fields", "--json"],
        capture_output=True,
        text=True,
        check=False,
        env=_cli_env(),
        cwd=WORKTREE,
    )
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout)
    assert [row["name"] for row in rows] == [f.name for f in FIELDS]
    by_name = {row["name"]: row for row in rows}
    for field in FIELDS:
        row = by_name[field.name]
        assert row["kind"] == field.kind
        assert row["on_create"] is field.on_create
        assert row["on_update"] is field.on_update
        assert row["description"]
        if field.kind == "choice":
            assert row["choices"]


def test_reconcile_json_rows_use_gid(tmp_path: Path) -> None:
    """Refs: #8874 AC7."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    body = build_controlled_notes(
        objective="ready",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
    )
    store.create_task("t", body=body, project_gid="p")
    proc = _run_cli(root, "reconcile", "--project", "p", "--json")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    for section in ("ready", "review", "waiting_human", "blocked", "drift"):
        for node in payload.get(section, []):
            assert "gid" in node
            assert "task_gid" not in node


def test_show_acceptance_skips_placeholder(tmp_path: Path) -> None:
    """Refs: #8874 AC8."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "no ac"}]), encoding="utf-8")
    intake = _run_cli(
        root,
        "intake",
        "--items",
        str(items),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert intake.returncode == 0, intake.stderr
    gid_empty = json.loads(intake.stdout)["created"][0]["gid"]
    show_empty = _run_cli(root, "show", gid_empty, "--json")
    assert show_empty.returncode == 0, show_empty.stderr
    assert json.loads(show_empty.stdout)["acceptance"] == []

    items2 = tmp_path / "items2.json"
    items2.write_text(
        json.dumps([{"text": "two ac", "acceptance": ["first", "second"]}]),
        encoding="utf-8",
    )
    intake2 = _run_cli(
        root,
        "intake",
        "--items",
        str(items2),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert intake2.returncode == 0, intake2.stderr
    gid_two = json.loads(intake2.stdout)["created"][0]["gid"]
    show_two = _run_cli(root, "show", gid_two, "--json")
    assert json.loads(show_two.stdout)["acceptance"] == ["first", "second"]


def _assert_error_stderr(proc: subprocess.CompletedProcess[str], code: str) -> None:
    assert "Traceback" not in proc.stderr
    assert proc.stderr.splitlines()[0].startswith(f"error[{code}]: ")


def test_mcp_command_requires_root_and_serves_over_stdio(tmp_path: Path) -> None:
    """Refs: #8875 AC8."""
    env = _cli_env()
    no_root = subprocess.run(
        [sys.executable, "-m", "tasksmith", "mcp"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert no_root.returncode == 2
    assert no_root.stderr.splitlines()[0].startswith("error[CLI_USAGE]:")

    root = tmp_path / "mcp-root"
    root.mkdir()
    stdin_payload = (
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2024-11-05"},
            },
            ensure_ascii=False,
        )
        + "\n"
        + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, ensure_ascii=False)
        + "\n"
    )
    with_root = subprocess.run(
        [sys.executable, "-m", "tasksmith", "--root", str(root), "mcp"],
        input=stdin_payload,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert with_root.returncode == 0, with_root.stderr
    out_lines = [ln for ln in with_root.stdout.splitlines() if ln.strip()]
    assert len(out_lines) == 2
    init = json.loads(out_lines[0])
    assert init["result"]["protocolVersion"] == "2025-06-18"
    listed = json.loads(out_lines[1])
    assert "tools" in listed["result"]


def test_errors_never_print_traceback(tmp_path: Path, capsys, monkeypatch) -> None:
    """Refs: #8874 AC9."""
    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    review_body = build_controlled_notes(
        objective="x",
        owner=OwnerType.AI,
        state=PipelineState.REVIEW,
        flow="dag",
    )
    review_gid = store.create_task("review", body=review_body)
    running_body = build_controlled_notes(
        objective="run",
        owner=OwnerType.AI,
        state=PipelineState.RUNNING,
        flow="dag",
    )
    running_gid = store.create_task("running", body=running_body)

    _assert_error_stderr(_run_cli(root, "show", "missing", "--json"), "NOT_FOUND")
    _assert_error_stderr(
        _run_cli(root, "update", review_gid, "--set", "owner=NOBODY", "--json"),
        "INVALID_VALUE",
    )
    _assert_error_stderr(
        _run_cli(root, "update", review_gid, "--set", "nosuch=1", "--json"),
        "UNKNOWN_FIELD",
    )
    _assert_error_stderr(_run_cli(root, "done", running_gid, "--json"), "INVALID_STATE")

    usage = subprocess.run(
        [sys.executable, "-m", "tasksmith", "list", "--bogus"],
        capture_output=True,
        text=True,
        check=False,
        env=_cli_env(),
        cwd=WORKTREE,
    )
    assert usage.returncode == 2
    _assert_error_stderr(usage, "CLI_USAGE")

    internal_base = tmp_path / "internal"
    internal_base.mkdir()
    internal_root = _patch_reconcile_keyerror_setup(internal_base, monkeypatch)
    code = main(["--root", str(internal_root), "reconcile"])
    captured = capsys.readouterr()
    assert code == 1
    assert "Traceback" not in captured.err
    assert captured.err.splitlines()[0].startswith("error[INTERNAL]: ")


def test_intake_json_created_rows(tmp_path: Path) -> None:
    """Refs: #8911 AC4."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "one item"}]), encoding="utf-8")
    proc = _run_cli(
        root,
        "intake",
        "--items",
        str(items),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    row = payload["created"][0]
    assert row["gid"]
    assert row["name"] == "one item"
    assert row["state"] == "REVIEW"
    assert row["permalink_url"]
    assert payload["note"] == (
        "New tasks start in REVIEW; an AI task with no design violations and no judgments "
        "moves to READY on the next tick, anything else waits for a human."
    )

    dry_items = tmp_path / "dry.json"
    dry_items.write_text(json.dumps([{"text": "preview"}]), encoding="utf-8")
    dry = _run_cli(
        root,
        "intake",
        "--items",
        str(dry_items),
        "--project",
        "p",
        "--tag",
        "t",
        "--dry-run",
        "--json",
    )
    assert dry.returncode == 0, dry.stderr
    dry_payload = json.loads(dry.stdout)
    dry_row = dry_payload["created"][0]
    assert dry_row == {
        "gid": None,
        "name": "preview",
        "state": "REVIEW",
        "permalink_url": None,
    }
    assert dry_payload["dry_run"] is True


def test_list_executor_option(tmp_path: Path) -> None:
    """Refs: #8911 AC8."""
    from tasksmith.body import build_controlled_notes, update_meta_field
    from tasksmith.local import LocalTaskStore
    from tasksmith.model import OwnerType, PipelineState

    root = tmp_path / "cli-root"
    root.mkdir()
    store = LocalTaskStore(root)
    base = build_controlled_notes(
        objective="x",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
    )
    for name, executor in [
        ("a", "persona:alice"),
        ("b", "persona:bob"),
        ("c", "skill:demo"),
    ]:
        body = update_meta_field(base, "executor", executor)
        store.create_task(name, body=body)
    proc = _run_cli(
        root,
        "list",
        "--executor",
        "persona:alice",
        "--status",
        "all",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    rows = json.loads(proc.stdout)
    assert len(rows) == 1
    assert rows[0]["executor"] == "persona:alice"


def test_add_json_creates_review_task_with_fields(tmp_path: Path) -> None:
    """Refs: #10285 AC1."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(
        root,
        "add",
        "--name",
        "Call Mori",
        "--set",
        "owner=HUMAN",
        "--due",
        "2026-12-20",
        "--tag",
        "t1",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["created"][0]["state"] == "REVIEW"
    store = LocalTaskStore(root)
    tasks = store.list_tasks(None)
    assert len(tasks) == 1
    task = tasks[0]
    sections = parse_sections(task["body"])
    assert sections is not None
    assert parse_meta_field(sections, "owner") == OwnerType.HUMAN.value
    assert task["due_on"] == "2026-12-20"
    assert "t1" in parse_tags(task["body"])


def test_add_duplicate_returns_existing_gid_without_write(tmp_path: Path) -> None:
    """Refs: #10285 AC2."""
    root = tmp_path / "cli-root"
    root.mkdir()
    first = _run_cli(root, "add", "--name", "Dup", "--tag", "t1", "--project", "p")
    assert first.returncode == 0, first.stderr
    first_gid = first.stdout.strip().split("gid=", 1)[1].split()[0]
    second = _run_cli(root, "add", "--name", "Dup", "--tag", "t1", "--project", "p")
    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == f"duplicate gid={first_gid}"
    store = LocalTaskStore(root)
    assert len(store.list_tasks("p")) == 1


def test_add_requires_nonempty_name_without_write(tmp_path: Path) -> None:
    """Refs: #10285 AC3."""
    root = tmp_path / "cli-root"
    root.mkdir()
    missing = _run_cli(root, "add", "--tag", "t1")
    assert missing.returncode == 2, missing.stderr
    _assert_error_stderr(missing, "CLI_USAGE")

    blank = _run_cli(root, "add", "--name", "   ", "--tag", "t1")
    assert blank.returncode == 2, blank.stderr
    _assert_error_stderr(blank, "CLI_USAGE")
    store = LocalTaskStore(root)
    assert store.list_tasks(None) == []


def test_add_unknown_field_matches_update_error_code(tmp_path: Path) -> None:
    """Refs: #10285 AC4."""
    root = tmp_path / "cli-root"
    root.mkdir()
    items = tmp_path / "items.json"
    items.write_text(json.dumps([{"text": "x"}]), encoding="utf-8")
    intake = _run_cli(
        root,
        "intake",
        "--items",
        str(items),
        "--project",
        "p",
        "--tag",
        "t",
        "--json",
    )
    assert intake.returncode == 0, intake.stderr
    gid = json.loads(intake.stdout)["created"][0]["gid"]

    add_bad = _run_cli(
        root,
        "add",
        "--name",
        "nope",
        "--tag",
        "t",
        "--set",
        "nosuch=1",
        "--json",
    )
    assert add_bad.returncode == 1, add_bad.stderr
    add_err = json.loads(add_bad.stdout)["error"]
    assert add_err["code"] == "UNKNOWN_FIELD"
    assert add_err["details"]["fields"] == ["nosuch"]

    update_bad = _run_cli(root, "update", gid, "--set", "nosuch=1", "--json")
    assert update_bad.returncode == 1, update_bad.stderr
    update_err = json.loads(update_bad.stdout)["error"]
    assert update_err["code"] == "UNKNOWN_FIELD"
    assert update_err["details"]["fields"] == ["nosuch"]


def test_add_dry_run_reports_without_writing(tmp_path: Path) -> None:
    """Refs: #10285 AC5."""
    root = tmp_path / "cli-root"
    root.mkdir()
    proc = _run_cli(
        root,
        "add",
        "--name",
        "Preview",
        "--tag",
        "t1",
        "--dry-run",
        "--json",
    )
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["dry_run"] is True
    assert payload["created"][0]["gid"] is None
    store = LocalTaskStore(root)
    assert len(store.list_tasks(None)) == 0
