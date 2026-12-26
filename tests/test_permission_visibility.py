"""Permission default, ``--permission`` flag and permission lines in task comments."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

import pytest
from ghdag.llm import PERMISSIONS
from ghdag.pipeline import build_permission_flags

from tasksmith import cli, execution, runtime, settings
from tasksmith.body import build_controlled_notes, parse_meta_field, parse_sections
from tasksmith.execution import GhdagExecutor, set_executor
from tasksmith.file_channel import FileChannel
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import FinishNodeStatus, finish_node, tick

PROJECT = "p1"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clean_globals(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)

    def reset():
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        settings.set_settings(None)
        execution.set_thinker(None)
        execution.set_executor(None)

    reset()
    yield
    reset()


def _body() -> str:
    return build_controlled_notes(
        objective="Write the weekly report",
        draft="initial draft",
        acceptance=["first criterion", "second criterion", "third criterion"],
        deliverables="- `docs/report.md`",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:writer",
    )


def _state(store: LocalTaskStore, gid: str) -> str | None:
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    return parse_meta_field(sections, "state")


def _comments(store: LocalTaskStore, gid: str) -> str:
    return "\n".join(str(s.get("text", "")) for s in store.get_task_stories(gid))


class _PlainExecutor:
    """Custom executor without a ``permission`` attribute."""

    def __init__(self) -> None:
        self.keys: set[str] = set()
        self.failed: dict[str, str] = {}

    def used(self, idempotency_key: str) -> bool:
        return idempotency_key in self.keys

    def submit(self, task_id, prompt, *, idempotency_key, meta_digest):
        self.keys.add(idempotency_key)
        return "uuid-1"

    def failure(self, idempotency_key):
        return self.failed.get(idempotency_key)


class _World:
    def __init__(self, tmp_path: Path, executor) -> None:
        self.root = tmp_path
        self.store = LocalTaskStore(tmp_path / "store")
        runtime.set_task_store(self.store)
        runtime.set_human_channel(FileChannel(tmp_path / "channel"))
        (tmp_path / "q" / "done").mkdir(parents=True)
        set_executor(executor)
        set_settings(
            Settings(
                state_dir=tmp_path / "state",
                project_id=PROJECT,
                executor_exists=lambda _n: True,
                timezone="UTC",
                request_channel_id="c",
            )
        )
        self.gid = self.store.create_task("write report", project_gid=PROJECT, body=_body())

    def tick(self):
        return tick(
            project_gid=PROJECT,
            now=NOW,
            max_running=5,
            max_section=0,
            metrics_path=self.root / "metrics.jsonl",
            digest_state_path=self.root / "digest.json",
        )

    def comments(self) -> str:
        return _comments(self.store, self.gid)


def _ghdag(tmp_path: Path, **kw) -> GhdagExecutor:
    return GhdagExecutor(
        queue_dir=tmp_path / "q",
        state_dir=tmp_path / "qstate",
        route=[("claude", "m")],
        finish_template="true ${meta_digest}",
        **kw,
    )


def _llm_command(tmp_path: Path) -> str:
    texts = [p.read_text(encoding="utf-8") for p in (tmp_path / "q").glob("*claude-order*.md")]
    return "\n".join(texts) or "\n".join(
        p.read_text(encoding="utf-8") for p in (tmp_path / "q").iterdir() if p.is_file()
    )


# --- RUNNING comment ---------------------------------------------------------------------


def test_running_comment_and_message_show_permission(tmp_path):
    w = _World(tmp_path, _ghdag(tmp_path))
    result = w.tick()
    assert "permission: readonly_observe" in w.comments()
    assert result.message.endswith("permission=readonly_observe") or (
        "permission=readonly_observe" in result.message
    )
    assert re.search(r"enqueued gid=\S+ llm_uuid=(\S+)", result.message)


def test_custom_executor_has_no_permission_text(tmp_path):
    ex = _PlainExecutor()
    w = _World(tmp_path, ex)
    result = w.tick()
    assert "permission" not in result.message
    assert "permission" not in w.comments()
    ex.failed.update({k: "LLM job failed" for k in ex.keys})
    w.tick()
    assert _state(w.store, w.gid) == PipelineState.BLOCKED.value
    assert "--permission" not in w.comments()


# --- BLOCKED comments --------------------------------------------------------------------


def test_failed_job_blocked_comment_has_permission_hint(tmp_path):
    w = _World(tmp_path, _ghdag(tmp_path))
    result = w.tick()
    llm_uuid = re.search(r"llm_uuid=(\S+)", result.message).group(1)
    (tmp_path / "q" / "done" / llm_uuid).write_text("1\n", encoding="utf-8")
    w.tick()
    assert _state(w.store, w.gid) == PipelineState.BLOCKED.value
    text = w.comments()
    assert "Permission: readonly_observe." in text
    assert "--permission" in text


def _running_with_result(tmp_path, result_text):
    w = _World(tmp_path, _ghdag(tmp_path))
    w.tick()
    sections = parse_sections(w.store.get_task(w.gid)["body"])
    from tasksmith.tick import _control_meta_digest

    digest = _control_meta_digest(sections)
    path = tmp_path / "result.md"
    path.write_text(result_text, encoding="utf-8")
    return w, path, digest


def test_finish_node_marker_missing_hint(tmp_path):
    w, path, digest = _running_with_result(tmp_path, "no marker here\n")
    res = finish_node(w.gid, result_path=path, meta_digest=digest, permission="readonly_observe")
    assert res.status == FinishNodeStatus.BLOCKED
    assert "readonly_observe" in w.comments()
    assert "--permission" in w.comments()


def test_finish_node_without_permission_has_no_hint(tmp_path):
    w, path, digest = _running_with_result(tmp_path, "no marker here\n")
    res = finish_node(w.gid, result_path=path, meta_digest=digest)
    assert res.status == FinishNodeStatus.BLOCKED
    assert "--permission" not in w.comments()


def test_finish_node_cli_flag_marker_missing(tmp_path, capsys):
    w, path, digest = _running_with_result(tmp_path, "no marker here\n")
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    settings.set_settings(None)
    set_executor(None)
    code = cli.main(
        [
            "--root", str(tmp_path / "store"), "--permission", "readonly_observe",
            "finish-node", w.gid, "--result", str(path), "--meta-digest", digest,
        ]
    )
    capsys.readouterr()
    assert code == 1
    assert "--permission" in w.comments()


# --- executor and CLI --------------------------------------------------------------------


def test_finish_template_carries_permission_name(tmp_path, capsys):
    store_root = tmp_path / "root"
    store_root.mkdir()
    cli._install_root(
        store_root, routes=[("claude", "m")], queue_dir=None, timezone="UTC",
        sections=None, permission="readonly_observe",
    )
    ex = execution.executor()
    assert ex.permission == "readonly_observe"
    assert "--permission ${permission} finish-node" in ex._finish_template


@pytest.mark.parametrize(
    ("argv", "expected"),
    (
        (["--permission", "dangerous_full_access"], "dangerous_full_access"),
        ([], "readonly_observe"),
    ),
)
def test_cli_permission_reaches_llm_job(tmp_path, capsys, argv, expected):
    root = tmp_path / "root"
    store = LocalTaskStore(root)
    (root / "jobs" / "done").mkdir(parents=True)
    store.create_task("write report", project_gid=PROJECT, body=_body())
    code = cli.main(["--root", str(root), "--route", "claude", *argv, "tick"])
    out = capsys.readouterr()
    assert code == 0, out.err
    assert f"permission={expected}" in out.out
    flags = " ".join(build_permission_flags("claude", PERMISSIONS[expected]))
    orders = "\n".join(p.read_text(encoding="utf-8") for p in (root / "jobs").glob("*") if p.is_file())
    assert flags in orders
    other = "dangerous_full_access" if expected == "readonly_observe" else "readonly_observe"
    assert " ".join(build_permission_flags("claude", PERMISSIONS[other])) not in orders


def test_cli_rejects_unknown_permission(tmp_path, capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--root", str(tmp_path), "--route", "claude", "--permission", "zz", "tick"])
    assert ei.value.code == 2
    err = capsys.readouterr().err
    assert "error[CLI_USAGE]" in err
    for name in PERMISSIONS:
        assert name in err


def test_help_lists_permission(capsys):
    with pytest.raises(SystemExit) as ei:
        cli.main(["--help"])
    assert ei.value.code == 0
    out = capsys.readouterr().out
    assert "--permission" in out
    assert "readonly_observe" in out
