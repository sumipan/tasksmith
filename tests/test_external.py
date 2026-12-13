"""External-owner probes and tick integration. Refs: issue #7536 AC1–AC9, #7895 AC1–AC4."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith.body import parse_meta_field, parse_sections, update_meta_field
from tasksmith.external import (
    BUILTIN_PROBES,
    ProbeResult,
    format_check_at,
    new_external_body,
    resolve_probe,
)
from tasksmith.language import language
from tasksmith.model import OwnerType, PipelineState
from tasksmith.reconcile import reconcile
from tasksmith.runtime import set_human_channel, set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import tick
from tasksmith.transition import transition_task

WORKTREE = Path(__file__).resolve().parents[1]
UTC = timezone.utc


@dataclass
class RecordingChannel:
    follow_ups: list[tuple[str, str]] = field(default_factory=list)
    announces: list[str] = field(default_factory=list)

    def ask(self, text: str) -> str:
        del text
        return "1"

    def follow_up(self, ref: str, text: str) -> None:
        self.follow_ups.append((ref, text))

    def announce(self, text: str) -> None:
        self.announces.append(text)

    def link(self, ref: str) -> str | None:
        del ref
        return None


@pytest.fixture
def external_env(tmp_path, monkeypatch):
    from tasksmith import LocalTaskStore

    store_root = tmp_path / "store"
    channel = RecordingChannel()
    store = LocalTaskStore(store_root)
    set_task_store(store)
    set_human_channel(channel)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
        )
    )
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    yield store, channel, tmp_path
    set_task_store(None)
    set_human_channel(None)
    set_settings(None)


def _past_external(
    *,
    check: str = "file_exists",
    check_every: int = 30,
    check_max: int = 5,
    check_at: datetime | None = None,
    params: dict[str, str] | None = None,
    report_to: str | None = None,
    window: str | None = None,
) -> str:
    at = check_at or datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    return new_external_body(
        objective="wait",
        check=check,
        check_at=at,
        check_every=check_every,
        check_max=check_max,
        check_window=window,
        params=params,
        report_to=report_to,
    )


def test_file_exists_probe_continues_then_done(external_env, tmp_path: Path) -> None:
    """Refs: #7536 AC1."""
    store, channel, _tmp = external_env
    target = tmp_path / "marker.txt"
    body = _past_external(
        check_every=30,
        report_to="r1",
        params={"path": str(target)},
    )
    gid = store.create_task("wait for file", body=body)
    t0 = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    tick(now=t0)
    task = store.get_task(gid)
    sections = parse_sections(task["body"])
    assert sections is not None
    assert parse_meta_field(sections, "state") == PipelineState.READY.value
    assert parse_meta_field(sections, "_checks") == "1"
    assert parse_meta_field(sections, "check_at") == format_check_at(
        t0 + timedelta(minutes=30)
    )
    assert channel.follow_ups == []

    target.write_text("ok", encoding="utf-8")
    tick(now=t0 + timedelta(minutes=30))
    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    assert parse_meta_field(sections, "state") == PipelineState.DONE.value
    assert len(channel.follow_ups) == 1
    assert channel.follow_ups[0][0] == "r1"


def test_check_max_blocks_and_announces_once(external_env) -> None:
    """Refs: #7536 AC2."""
    store, channel, _tmp = external_env
    missing = "/no/such/file-7536"
    body = _past_external(check_max=2, check_every=1, params={"path": missing})
    gid = store.create_task("exhaust waits", body=body)
    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    tick(now=now)
    tick(now=now + timedelta(minutes=2))

    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    assert parse_meta_field(sections, "state") == PipelineState.BLOCKED.value
    assert len(channel.announces) == 1


def test_outside_window_defers_to_next_window_start(external_env) -> None:
    """Refs: #7536 AC3."""
    store, _channel, _tmp = external_env
    body = _past_external(window="09:00-18:00")
    gid = store.create_task("windowed", body=body)
    now = datetime(2026, 11, 21, 20, 0, tzinfo=UTC)

    tick(now=now)

    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    assert parse_meta_field(sections, "check_at") == "2026-11-22T09:00"
    assert parse_meta_field(sections, "_checks") == "0"


def test_builtin_probe_wins_over_name_added_after_settings(tmp_path: Path) -> None:
    """Refs: #9951 AC3."""
    probes: dict[str, object] = {}

    def host_file_exists(_task: dict, _params: dict[str, str]) -> ProbeResult:
        return ProbeResult(status="speak", report="host override")

    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _name: True,
            probes=probes,
        )
    )
    probes["file_exists"] = host_file_exists
    try:
        resolved = resolve_probe("file_exists")
        assert resolved is not None
        assert resolved is BUILTIN_PROBES["file_exists"]
        assert resolved is not host_file_exists
    finally:
        set_settings(None)


def test_settings_probe_speak_keeps_ready(external_env) -> None:
    """Refs: #7536 AC4."""
    store, channel, tmp = external_env

    def ping(_task: dict, _params: dict[str, str]) -> ProbeResult:
        return ProbeResult(status="speak", report="still waiting")

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            probes={"ping": ping},
        )
    )
    body = _past_external(check="ping")
    gid = store.create_task("ping wait", body=body)
    tick(now=datetime(2026, 11, 21, 12, 0, tzinfo=UTC))

    sections = parse_sections(store.get_task(gid)["body"])
    assert sections is not None
    assert parse_meta_field(sections, "state") == PipelineState.READY.value
    assert parse_meta_field(sections, "_checks") == "1"
    assert channel.announces == ["still waiting"]


def test_dependent_ai_node_ready_after_external_done(external_env) -> None:
    """Refs: #7536 AC5."""
    from tasksmith.body import build_controlled_notes

    store, channel, _tmp = external_env
    set_human_channel(channel)
    t_check = datetime(2026, 11, 21, 11, 0, tzinfo=UTC)
    body_a = _past_external(check="time", check_at=t_check, params={"text": "done"})
    gid_a = store.create_task("external gate", body=body_a)
    body_b = build_controlled_notes(
        objective="AI after external",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
        deliverables="- out.txt",
        acceptance=["Result in out.txt"],
    )
    body_b = update_meta_field(body_b, "depends_on", gid_a, create=True)
    gid_b = store.create_task("ai child", body=body_b)

    before = reconcile()
    assert all(n.task_gid != gid_b for n in before.ready)
    assert any(n.task_gid == gid_a for n in before.waiting_external)

    tick(now=t_check)
    after = reconcile()
    assert any(n.task_gid == gid_b for n in after.ready)


def test_unknown_check_goes_to_review(external_env) -> None:
    """Refs: #7536 AC6."""
    store, _channel, _tmp = external_env
    body = _past_external(check="nope")
    body = update_meta_field(body, "state", PipelineState.REVIEW.value)
    gid = store.create_task("bad check", body=body)

    actual = transition_task(
        gid,
        state=PipelineState.READY,
        actor="test",
        execution_id="test-7536-ac6",
    )
    assert actual == PipelineState.REVIEW
    sections = parse_sections(store.get_task(gid)["body"])
    assert parse_meta_field(sections, "state") == PipelineState.REVIEW.value
    stories = store.get_task_stories(gid)
    joined = "\n".join(str(s.get("text") or "") for s in stories)
    assert "design_doc.external_check_unknown" in joined


def test_cli_external_add_sets_depends_on_and_tags(tmp_path: Path) -> None:
    """Refs: #8650 AC8."""
    from tasksmith import LocalTaskStore
    from tasksmith.ops import show
    from tasksmith.runtime import set_task_store
    from tasksmith.settings import Settings, set_settings

    root = tmp_path / "cli-root"
    root.mkdir()
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            timezone="UTC",
        )
    )
    store = LocalTaskStore(root)
    dep = store.create_task(
        "dep",
        project_gid="p",
        body=new_external_body(
            objective="dep",
            check="time",
            check_at=datetime.now(UTC),
        ),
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
            "external",
            "add",
            "--title",
            "ext",
            "--check",
            "time",
            "--in",
            "60",
            "--depends-on",
            dep,
            "--tag",
            "ext-tag",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert proc.returncode == 0, proc.stderr
    gid = proc.stdout.strip()
    set_task_store(store)
    view = show(gid)
    assert view["depends_on"] == [dep]
    assert "ext-tag" in view["tags"]


def test_cli_external_add_then_tick_done(external_env, tmp_path: Path) -> None:
    """Refs: #7536 AC7."""
    root = tmp_path / "cli-root"
    root.mkdir()
    env = os.environ.copy()
    env["PYTHONPATH"] = str(WORKTREE / "src")
    add = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "external",
            "add",
            "--title",
            "t",
            "--check",
            "time",
            "--in",
            "0",
            "--param",
            "text=hello",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert add.returncode == 0, add.stderr
    gid = add.stdout.strip()

    run_tick = subprocess.run(
        [
            sys.executable,
            "-m",
            "tasksmith",
            "--root",
            str(root),
            "--route",
            "codex",
            "tick",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
        cwd=WORKTREE,
    )
    assert run_tick.returncode == 0, run_tick.stderr

    store = __import__("tasksmith", fromlist=["LocalTaskStore"]).LocalTaskStore(root)
    sections = parse_sections(store.get_task(gid)["body"])
    assert parse_meta_field(sections, "state") == PipelineState.DONE.value
    announcements = (root / ".tasks" / "announcements.md").read_text(encoding="utf-8")
    assert "hello" in announcements


def test_probe_exception_counts_and_comments(external_env) -> None:
    """Refs: #7536 AC8."""
    store, _channel, tmp = external_env

    def boom(_task: dict, _params: dict[str, str]) -> ProbeResult:
        raise RuntimeError("boom")

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            probes={"boom": boom},
        )
    )
    body = _past_external(check="boom")
    gid = store.create_task("probe fails", body=body)

    tick(now=datetime(2026, 11, 21, 12, 0, tzinfo=UTC))

    sections = parse_sections(store.get_task(gid)["body"])
    assert parse_meta_field(sections, "state") == PipelineState.READY.value
    assert parse_meta_field(sections, "_checks") == "1"
    stories = store.get_task_stories(gid)
    assert any("boom" in str(s.get("text") or "") for s in stories)


def test_quiet_hours_skips_external(external_env) -> None:
    """Refs: #7536 AC9."""
    store, _channel, tmp = external_env
    body = _past_external()
    gid = store.create_task("quiet skip", body=body)
    before = store.get_task(gid)["body"]

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            quiet_hours=("22:00", "07:00"),
        )
    )
    tick(now=datetime(2026, 11, 21, 23, 0, tzinfo=UTC))

    assert store.get_task(gid)["body"] == before



def test_missing_check_at_is_meta_invalid(external_env) -> None:
    """A waiting node without check_at is flagged (tick would never pick it up)."""
    from tasksmith.external import external_violations

    body = _past_external(check="time")
    assert external_violations(parse_sections(body)) == []
    stripped = "\n".join(
        line for line in body.splitlines() if not line.startswith("- check_at:")
    )
    sections = parse_sections(stripped)
    assert sections is not None
    assert parse_meta_field(sections, "check_at") is None
    rules = [v.rule_id for v in external_violations(sections)]
    assert rules == ["design_doc.external_meta_invalid"]


def test_probe_done_notify_false_completes_without_human_notification(
    external_env,
) -> None:
    """Refs: #7895 AC1."""
    store, channel, tmp = external_env
    title = "silent signal"

    def silent_done(_task: dict, _params: dict[str, str]) -> ProbeResult:
        return ProbeResult("done", "", notify=False)

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            probes={"silent_done": silent_done},
        )
    )
    body = _past_external(check="silent_done")
    gid = store.create_task(title, body=body)
    tick(now=datetime(2026, 11, 21, 12, 0, tzinfo=UTC))

    sections = parse_sections(store.get_task(gid)["body"])
    assert parse_meta_field(sections, "state") == PipelineState.DONE.value
    assert channel.follow_ups == []
    assert channel.announces == []
    expected = language().messages["external.done"].format(name=title)
    stories = store.get_task_stories(gid)
    joined = "\n".join(str(s.get("text") or "") for s in stories)
    assert expected in joined


def test_probe_done_defaults_to_notification(external_env) -> None:
    """Refs: #7895 AC2."""
    store, channel, tmp = external_env

    def say_x(_task: dict, _params: dict[str, str]) -> ProbeResult:
        return ProbeResult("done", "x")

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            probes={"say_x": say_x},
        )
    )
    body = _past_external(check="say_x")
    gid = store.create_task("announce x", body=body)
    tick(now=datetime(2026, 11, 21, 12, 0, tzinfo=UTC))

    assert parse_meta_field(parse_sections(store.get_task(gid)["body"]), "state") == (
        PipelineState.DONE.value
    )
    assert channel.announces == ["x"]
    assert channel.follow_ups == []


def test_quiet_hours_runs_only_opted_in_external_probe(external_env) -> None:
    """Refs: #7895 AC3."""
    store, channel, tmp = external_env
    calls: list[str] = []

    def mark_done(_task: dict, params: dict[str, str]) -> ProbeResult:
        calls.append(params.get("who", ""))
        return ProbeResult("done", notify=False)

    set_settings(
        Settings(
            state_dir=tmp / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            request_channel_id="local",
            timezone="UTC",
            quiet_hours=("22:00", "07:00"),
            probes={"mark_done": mark_done},
        )
    )
    when = datetime(2026, 11, 21, 23, 0, tzinfo=UTC)
    body_default = _past_external(check="mark_done", check_at=when, params={"who": "default"})
    body_quiet = new_external_body(
        objective="quiet ok",
        check="mark_done",
        check_at=when,
        check_every=60,
        check_max=5,
        params={"who": "quiet"},
        check_in_quiet=True,
    )
    gid_default = store.create_task("default quiet", body=body_default)
    gid_quiet = store.create_task("opt in", body=body_quiet)
    before_default = store.get_task(gid_default)["body"]
    before_quiet = store.get_task(gid_quiet)["body"]

    tick(now=when)

    assert calls == ["quiet"]
    assert store.get_task(gid_default)["body"] == before_default
    assert parse_meta_field(parse_sections(store.get_task(gid_quiet)["body"]), "state") == (
        PipelineState.DONE.value
    )
    assert store.get_task(gid_quiet)["body"] != before_quiet
    assert channel.announces == []
    assert channel.follow_ups == []


def test_new_external_body_writes_check_in_quiet_only_when_enabled(external_env) -> None:
    """Refs: #7895 AC4."""
    del external_env
    when = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    omitted = new_external_body(objective="o", check="time", check_at=when)
    enabled = new_external_body(
        objective="o", check="time", check_at=when, check_in_quiet=True
    )
    assert parse_meta_field(parse_sections(omitted), "check_in_quiet") is None
    assert parse_meta_field(parse_sections(enabled), "check_in_quiet") == "yes"
