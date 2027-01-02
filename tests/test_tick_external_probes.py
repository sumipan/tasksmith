"""External-probe step of ``tick`` and ``adopt_completions`` against real store and channel."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith import runtime
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.external import ProbeResult, ProbeStatus, new_external_body
from tasksmith.file_channel import FileChannel
from tasksmith.local import LocalTaskStore
from tasksmith.model import OwnerType, PipelineState
from tasksmith.reconcile import reconcile
from tasksmith.settings import Settings, set_settings
from tasksmith.tick import adopt_completions, tick

PROJECT = "p1"
NOW = datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc)
PAST = NOW - timedelta(hours=2)


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.store = LocalTaskStore(tmp_path / "store")
        self.channel_root = tmp_path / "channel"
        self.channel = FileChannel(self.channel_root)
        self.metrics = tmp_path / "metrics.jsonl"
        self.calls: list[str] = []
        self.behaviour: dict[str, object] = {}

    def probe(self, task, params):  # noqa: ANN001
        name = task["name"]
        self.calls.append(name)
        action = self.behaviour.get(name, ProbeResult(ProbeStatus.CONTINUE))
        if isinstance(action, Exception):
            raise action
        return action

    def install(self, **settings_kw) -> None:  # noqa: ANN003
        set_settings(
            Settings(
                state_dir=self.tmp / "state",
                project_id=PROJECT,
                executor_exists=lambda _n: True,
                timezone="UTC",
                probes={"fake": self.probe},
                **settings_kw,
            )
        )

    def external(self, name: str, **kw) -> str:  # noqa: ANN003
        kw.setdefault("check", "fake")
        kw.setdefault("check_at", PAST)
        body = new_external_body(objective=f"Wait for {name}", **kw)
        return self.store.create_task(name, project_gid=PROJECT, body=body)

    def tick(self, now: datetime = NOW, **kw):  # noqa: ANN003, ANN201
        kw.setdefault("project_gid", PROJECT)
        return tick(now=now, metrics_path=self.metrics, **kw)

    def sections(self, gid: str) -> dict[str, str]:
        secs = parse_sections(self.store.get_task(gid)["body"])
        assert secs is not None
        return secs

    def meta(self, gid: str, key: str) -> str | None:
        return parse_meta_field(self.sections(gid), key)

    def state(self, gid: str) -> str | None:
        return self.meta(gid, "state")

    def channel_files(self) -> dict[str, str]:
        if not self.channel_root.exists():
            return {}
        return {
            str(p.relative_to(self.channel_root)): p.read_text()
            for p in sorted(self.channel_root.rglob("*.md"))
        }

    def announcements(self) -> str:
        return self.channel_files().get("announcements.md", "")

    def snapshot(self) -> dict[str, str]:
        files = {}
        for root in (self.store.__dict__.get("_root", self.tmp / "store"), self.channel_root):
            for p in sorted(Path(root).rglob("*")):
                if p.is_file() and p.name != "channel.lock" and not p.name.endswith(".lock"):
                    files[str(p)] = p.read_text()
        return files


@pytest.fixture
def env(tmp_path: Path):
    e = Env(tmp_path)
    runtime.set_task_store(e.store)
    runtime.set_human_channel(e.channel)
    e.install()
    try:
        yield e
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        set_settings(None)


def _dag_body(state: PipelineState, *, flow: str = "dag") -> str:
    text = build_controlled_notes(
        objective="Write the weekly report",
        acceptance=["report.md lists every merged change"],
        deliverables="- `docs/report.md`",
        owner=OwnerType.AI,
        state=state,
        flow="dag",
        executor="skill:writer",
    )
    # write the flow line raw, so a malformed value can be tested
    return text.replace("- flow: dag", f"- flow: {flow}")


# 1. due selection and limit


def test_only_oldest_due_node_probed_with_limit(env: Env) -> None:
    newer = env.external("newer", check_at=NOW - timedelta(hours=1))
    older = env.external("older", check_at=NOW - timedelta(hours=5))
    future = env.external("future", check_at=NOW + timedelta(hours=1))
    result = env.tick(max_external=1)
    assert env.calls == ["older"]
    assert result.counts["external_checked"] == 1
    assert env.meta(older, "_checks") == "1"
    assert env.meta(newer, "_checks") == "0"
    assert env.meta(future, "_checks") == "0"


def test_all_due_probed_when_limit_allows(env: Env) -> None:
    env.external("a", check_at=NOW - timedelta(hours=3))
    env.external("b", check_at=NOW - timedelta(hours=1))
    env.external("c", check_at=NOW + timedelta(hours=1))
    result = env.tick(max_external=5)
    assert env.calls == ["a", "b"]
    assert result.counts["external_checked"] == 2


def test_no_channel_skips_probes(env: Env) -> None:
    gid = env.external("a")
    runtime.set_human_channel(None)
    env.tick()
    assert env.calls == []
    assert env.meta(gid, "_checks") == "0"


# 2. DONE


def test_done_with_notify_announces(env: Env) -> None:
    env.behaviour["a"] = ProbeResult(ProbeStatus.DONE, report="deploy finished", notify=True)
    gid = env.external("a")
    env.tick()
    assert env.state(gid) == PipelineState.DONE.value
    assert env.store.get_task(gid)["completed"] is True
    assert "deploy finished" in env.announcements()


def test_done_with_notify_follows_up_report_to(env: Env) -> None:
    ref = env.channel.ask("original request")
    env.behaviour["a"] = ProbeResult(ProbeStatus.DONE, report="all good", notify=True)
    gid = env.external("a", report_to=ref)
    env.tick()
    assert env.state(gid) == PipelineState.DONE.value
    files = env.channel_files()
    assert "all good" in files[f"requests/{ref}.md"]
    assert "announcements.md" not in files


def test_done_without_notify_leaves_channel_empty(env: Env) -> None:
    env.behaviour["a"] = ProbeResult(ProbeStatus.DONE, report="quiet", notify=False)
    gid = env.external("a")
    env.tick()
    assert env.state(gid) == PipelineState.DONE.value
    assert env.channel_files() == {}


# 3. CONTINUE / SPEAK


def test_continue_reschedules(env: Env) -> None:
    gid = env.external("a", check_every=30, check_max=5)
    env.tick()
    assert env.meta(gid, "_checks") == "1"
    assert env.meta(gid, "check_at") == "2026-01-10T12:30"
    assert env.state(gid) == PipelineState.READY.value
    assert env.channel_files() == {}


def test_continue_at_check_max_blocks_and_notifies(env: Env) -> None:
    gid = env.external("a", check_max=1)
    env.tick()
    assert env.state(gid) == PipelineState.BLOCKED.value
    assert env.meta(gid, "_checks") == "1"
    assert env.announcements().strip()


def test_speak_with_report_notifies_and_counts(env: Env) -> None:
    env.behaviour["a"] = ProbeResult(ProbeStatus.SPEAK, report="halfway there")
    gid = env.external("a", check_every=10)
    env.tick()
    assert "halfway there" in env.announcements()
    assert env.meta(gid, "_checks") == "1"
    assert env.meta(gid, "check_at") == "2026-01-10T12:10"


def test_speak_without_report_is_silent(env: Env) -> None:
    env.behaviour["a"] = ProbeResult(ProbeStatus.SPEAK)
    gid = env.external("a")
    env.tick()
    assert env.channel_files() == {}
    assert env.meta(gid, "_checks") == "1"


# 4. raising probe


def test_raising_probe_comments_and_next_node_still_probed(env: Env) -> None:
    env.behaviour["bad"] = RuntimeError("boom\nsecond line")
    bad = env.external("bad", check_at=NOW - timedelta(hours=3))
    good = env.external("good", check_at=NOW - timedelta(hours=1))
    result = env.tick()
    assert env.calls == ["bad", "good"]
    assert result.counts["external_checked"] == 2
    assert env.meta(bad, "_checks") == "1"
    assert env.meta(good, "_checks") == "1"
    comments = [s["text"] for s in env.store.get_task_stories(bad) if "boom" in s["text"]]
    assert comments and "second line" not in comments[0]


def test_raising_probe_at_check_max_blocks(env: Env) -> None:
    env.behaviour["bad"] = ValueError("nope")
    gid = env.external("bad", check_max=1)
    env.tick()
    assert env.state(gid) == PipelineState.BLOCKED.value
    assert env.announcements().strip()


# 5. unknown probe name


def test_unknown_probe_name_is_rejected_by_design_gate(env: Env) -> None:
    # The design-doc gate runs before probing and already rejects an unresolvable
    # check name: the node moves to REVIEW and no probe runs, so the in-loop
    # "probe not found" path is not reachable through tick.
    gid = env.external("a", check="no_such_probe")
    env.tick()
    assert env.calls == []
    assert env.state(gid) == PipelineState.REVIEW.value
    assert env.meta(gid, "_checks") == "0"


def test_probe_unresolvable_at_probe_time_comments_and_counts(env: Env) -> None:
    # The design-doc gate checks the reconcile snapshot, while the probe loop
    # re-reads the body from the store. Rewriting `check` after reconcile reaches
    # the in-loop "probe not found" branch.
    gid = env.external("a")

    def rewrite(_result) -> None:  # noqa: ANN001
        body = env.store.get_task(gid)["body"]
        env.store.update_task(gid, body=update_meta_field(body, "check", "no_such_probe"))

    env.tick(on_reconcile=rewrite)
    assert env.calls == []
    assert env.meta(gid, "_checks") == "1"
    comments = [s["text"] for s in env.store.get_task_stories(gid) if "probe not found" in s["text"]]
    assert comments


def test_builtin_time_probe_resolves(env: Env) -> None:
    gid = env.external("a", check="time", params={"at": "2020-01-01T00:00"})
    env.tick()
    assert env.state(gid) in {PipelineState.DONE.value, PipelineState.READY.value}
    assert env.calls == []


# 6. quiet hours and check_window


def test_quiet_hours_wrapping_range_skips_probes(env: Env) -> None:
    env.install(quiet_hours=("22:00", "06:00"))
    gid = env.external("a")
    for hour in (23, 5):
        env.tick(now=datetime(2026, 1, 10, hour, 0, tzinfo=timezone.utc))
    assert env.calls == []
    assert env.meta(gid, "_checks") == "0"


def test_quiet_hours_check_in_quiet_still_probed(env: Env) -> None:
    env.install(quiet_hours=("22:00", "06:00"))
    env.external("skipme")
    env.external("allowed", check_in_quiet=True)
    env.tick(now=datetime(2026, 1, 10, 23, 0, tzinfo=timezone.utc))
    assert env.calls == ["allowed"]


def test_quiet_hours_non_wrapping_range(env: Env) -> None:
    env.install(quiet_hours=("09:00", "17:00"))
    env.external("a")
    env.tick(now=datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc))
    assert env.calls == []
    env.tick(now=datetime(2026, 1, 10, 18, 0, tzinfo=timezone.utc))
    assert env.calls == ["a"]


def test_check_window_outside_defers_to_next_start(env: Env) -> None:
    gid = env.external("a", check_window="14:00-16:00")
    result = env.tick()
    assert env.calls == []
    assert env.meta(gid, "check_at") == "2026-01-10T14:00"
    assert env.meta(gid, "_checks") == "0"
    assert "external_checked" not in result.counts


def test_check_window_inside_probes(env: Env) -> None:
    env.external("a", check_window="11:00-13:00")
    env.tick()
    assert env.calls == ["a"]


# 7. adoption


def _complete(env: Env, gid: str, done: bool) -> None:
    env.store.update_task(gid, completed=done)


def test_adopt_completed_ready_and_review_become_done(env: Env) -> None:
    ready = env.store.create_task("r", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    review = env.store.create_task("v", project_gid=PROJECT, body=_dag_body(PipelineState.REVIEW))
    _complete(env, ready, True)
    _complete(env, review, True)
    out = adopt_completions(reconcile(PROJECT))
    assert sorted(out.adopted) == sorted([ready, review])
    assert out.errors == []
    assert env.state(ready) == PipelineState.DONE.value
    assert env.state(review) == PipelineState.DONE.value


def test_adopt_respects_max_adopt(env: Env) -> None:
    gids = [
        env.store.create_task(f"t{i}", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
        for i in range(3)
    ]
    for g in gids:
        _complete(env, g, True)
    out = adopt_completions(reconcile(PROJECT), max_adopt=2)
    assert len(out.adopted) == 2
    assert [env.state(g) for g in gids].count(PipelineState.DONE.value) == 2


def test_adopt_negative_max_raises(env: Env) -> None:
    with pytest.raises(ValueError):
        adopt_completions(reconcile(PROJECT), max_adopt=-1)


def test_adopt_reopen_dag_goes_to_review_and_clears_flag(env: Env) -> None:
    from tasksmith.body import update_meta_field

    body = update_meta_field(_dag_body(PipelineState.DONE), "_review_requested", "yes", create=True)
    gid = env.store.create_task("d", project_gid=PROJECT, body=body)
    _complete(env, gid, True)
    _complete(env, gid, False)
    out = adopt_completions(reconcile(PROJECT))
    assert out.reopened == [gid]
    assert env.state(gid) == PipelineState.REVIEW.value
    assert not env.meta(gid, "_review_requested")


def test_adopt_reopen_non_dag_goes_to_ready(env: Env) -> None:
    gid = env.store.create_task(
        "d", project_gid=PROJECT, body=_dag_body(PipelineState.DONE, flow="flat")
    )
    _complete(env, gid, False)
    out = adopt_completions(reconcile(PROJECT))
    assert out.reopened == [gid]
    assert env.state(gid) == PipelineState.READY.value


def test_tick_adopts_via_on_reconcile(env: Env) -> None:
    gid = env.store.create_task("r", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    _complete(env, gid, True)
    seen = []
    env.tick(on_reconcile=seen.append)
    assert seen
    assert env.state(gid) == PipelineState.DONE.value


# 8. dry run


def test_tick_dry_run_writes_nothing(env: Env) -> None:
    env.external("a")
    done = env.store.create_task("r", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    _complete(env, done, True)
    before = env.snapshot()
    result = env.tick(dry_run=True)
    assert env.calls == []
    assert env.snapshot() == before
    assert env.channel_files() == {}
    assert not env.metrics.exists()
    assert "dry-run external" in result.message


def test_adopt_dry_run_returns_gids_without_writing(env: Env) -> None:
    ready = env.store.create_task("r", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    reopened = env.store.create_task("d", project_gid=PROJECT, body=_dag_body(PipelineState.DONE))
    _complete(env, ready, True)
    _complete(env, reopened, False)
    before = env.snapshot()
    out = adopt_completions(reconcile(PROJECT), dry_run=True)
    assert out.dry_run is True
    assert out.adopted == [ready]
    assert out.reopened == [reopened]
    assert env.snapshot() == before
    assert env.channel_files() == {}


# notification failure, malformed scheduling meta, argument validation


def test_notify_failure_does_not_stop_done_transition(env: Env) -> None:
    env.behaviour["a"] = ProbeResult(ProbeStatus.DONE, report="finished", notify=True)
    gid = env.external("a", report_to="missing-request")
    result = env.tick()
    assert env.state(gid) == PipelineState.DONE.value
    assert env.channel_files() == {}
    assert "external notify failed" in result.message


def _set_field(env: Env, gid: str, key: str, value: str) -> None:
    body = update_meta_field(env.store.get_task(gid)["body"], key, value, create=True)
    env.store.update_task(gid, body=body)


def test_node_with_unparseable_check_at_is_not_probed(env: Env) -> None:
    gid = env.external("a")
    _set_field(env, gid, "check_at", "not-a-date")
    for _ in range(2):
        result = env.tick()
        assert env.calls == []
        assert env.meta(gid, "_checks") == "0"
        for text in (gid, "check_at", "'not-a-date'", "YYYY-MM-DDTHH:MM"):
            assert text in result.message
    assert env.state(gid) == PipelineState.REVIEW.value


def test_node_with_unreadable_check_window_is_reported_every_tick(env: Env) -> None:
    gid = env.external("a")
    _set_field(env, gid, "check_window", "25:00-xx")
    for _ in range(2):
        result = env.tick()
        assert env.calls == []
        assert gid in result.message
        assert "check_window" in result.message
        assert "HH:MM-HH:MM" in result.message


def test_unreadable_external_does_not_stop_other_probes(env: Env) -> None:
    bad = env.external("bad")
    _set_field(env, bad, "check_at", "not-a-date")
    env.external("good")
    result = env.tick()
    assert env.calls == ["good"]
    assert bad in result.message


def test_fixed_field_and_approve_reports_nothing(env: Env) -> None:
    from tasksmith.ops import approve

    gid = env.external("a")
    _set_field(env, gid, "check_at", "not-a-date")
    env.tick()
    assert env.state(gid) == PipelineState.REVIEW.value
    _set_field(env, gid, "check_at", "2026-01-10T09:00")
    approve(gid)
    result = env.tick()
    assert "unreadable" not in result.message
    assert env.calls == ["a"]


def test_check_window_unreadable_after_gate_is_reported_without_probe(env: Env) -> None:
    gid = env.external("a")

    class Wrapper:
        def __init__(self, inner) -> None:  # noqa: ANN001
            self._inner = inner
            self._gets = 0

        def __getattr__(self, name: str):  # noqa: ANN204
            return getattr(self._inner, name)

        def get_task(self, task_gid: str, *a, **k):  # noqa: ANN002, ANN003, ANN201
            task = self._inner.get_task(task_gid, *a, **k)
            if task_gid == gid:
                self._gets += 1
                if self._gets == 1:
                    task = dict(task)
                    task["body"] = update_meta_field(
                        task["body"], "check_window", "25:00-xx", create=True
                    )
            return task

    runtime.set_task_store(Wrapper(env.store))
    result = env.tick()
    assert env.calls == []
    assert f"external gid={gid}: unreadable check_window '25:00-xx'" in result.message
    assert env.meta(gid, "_checks") == "0"


def test_dry_run_with_window_and_quiet_writes_nothing(env: Env) -> None:
    env.install(quiet_hours=("22:00", "06:00"))
    env.external("a")
    env.external("b", check_in_quiet=True)
    before = env.snapshot()
    env.tick(now=datetime(2026, 1, 10, 23, 0, tzinfo=timezone.utc), dry_run=True)
    assert env.calls == []
    assert env.snapshot() == before
    assert not env.metrics.exists()


@pytest.mark.parametrize(
    "option",
    ["max_running", "max_human", "max_review", "max_rollup", "max_adopt", "max_section", "max_external"],
)
def test_negative_limits_are_rejected(env: Env, option: str) -> None:
    env.external("a")
    with pytest.raises(ValueError):
        env.tick(**{option: -1})
    assert env.calls == []


def test_tick_reports_adoption_and_completes_parent(env: Env) -> None:
    from tasksmith import execution

    class _NoJobs:
        def used(self, key: str) -> bool:
            return False

        def submit(self, *a: object, **k: object) -> None:
            return None

        def failure(self, key: str) -> None:
            return None

    execution.set_executor(_NoJobs())  # type: ignore[arg-type]
    parent = env.store.create_task("p", project_gid=PROJECT, body=_dag_body(PipelineState.RUNNING))
    child = env.store.create_subtask(
        parent, "c", project_gid=PROJECT, body=_dag_body(PipelineState.READY)
    )
    _complete(env, child, True)
    first = env.tick()
    assert env.state(child) == PipelineState.DONE.value
    assert f"adopted: {child}" in first.message
    env.tick()
    assert env.state(parent) == PipelineState.DONE.value


def test_adopt_collects_errors_and_continues(env: Env) -> None:
    gone = env.store.create_task("g", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    gone_reopen = env.store.create_task("o", project_gid=PROJECT, body=_dag_body(PipelineState.DONE))
    kept = env.store.create_task("k", project_gid=PROJECT, body=_dag_body(PipelineState.READY))
    for gid in (gone, kept):
        _complete(env, gid, True)
    _complete(env, gone_reopen, False)
    result = reconcile(PROJECT)
    for gid in (gone, gone_reopen):
        env.store._task_path(gid).unlink()  # noqa: SLF001 - simulate a task deleted after reconcile
    out = adopt_completions(result)
    assert out.adopted == [kept]
    assert out.reopened == []
    assert sorted(e.split(":")[0] for e in out.errors) == sorted([gone, gone_reopen])
    assert env.state(kept) == PipelineState.DONE.value


def test_dry_run_without_channel_still_reports_external(env: Env) -> None:
    env.external("a")
    runtime.set_human_channel(None)
    result = env.tick(dry_run=True)
    assert "dry-run external" in result.message
    assert env.calls == []



def test_tick_reports_reopen(env: Env) -> None:
    gid = env.store.create_task("d", project_gid=PROJECT, body=_dag_body(PipelineState.DONE))
    _complete(env, gid, False)
    result = env.tick()
    assert f"reopened: {gid}" in result.message
    assert env.state(gid) == PipelineState.REVIEW.value


def test_quiet_hours_hold_review_digest_for_personal_review(env: Env) -> None:
    env.install(quiet_hours=("22:00", "06:00"))
    env.store.create_task(
        "v", project_gid=PROJECT, body=_dag_body(PipelineState.REVIEW, flow="flat")
    )
    result = env.tick(now=datetime(2026, 1, 10, 23, 0, tzinfo=timezone.utc))
    assert result.counts.get("personal") == 1
    assert env.channel_files() == {}


class _FailStateWriteOnce:
    """Forwards to the real store; the first ``update_task`` that writes ``state: DONE`` raises."""

    def __init__(self, inner) -> None:  # noqa: ANN001
        self._inner = inner
        self.raised = False

    def __getattr__(self, name: str):  # noqa: ANN204
        return getattr(self._inner, name)

    def update_task(self, gid: str, **kwargs):  # noqa: ANN003, ANN201
        body = kwargs.get("body")
        if not self.raised and isinstance(body, str) and "state: DONE" in body:
            self.raised = True
            raise OSError("disk hiccup")
        return self._inner.update_task(gid, **kwargs)


def test_store_failure_after_probe_done_is_not_a_failed_check(env: Env) -> None:
    first = env.external("a")
    second = env.external("b")
    env.behaviour["a"] = ProbeResult(ProbeStatus.DONE, report="all finished", notify=True)
    runtime.set_task_store(_FailStateWriteOnce(env.store))  # type: ignore[arg-type]

    result = env.tick()

    assert env.calls == ["a", "b"]
    assert f"external gid={first}: store write failed" in result.message
    assert env.meta(first, "_checks") in (None, "0")
    assert "External probe error" not in " ".join(
        s["text"] for s in env.store.get_task_stories(first)
    )
    assert env.state(first) != PipelineState.DONE.value
    assert env.announcements().count("all finished") == 0
    assert f"external gid={second} continue" in result.message

    env.tick()

    assert env.state(first) == PipelineState.DONE.value
    assert env.announcements().count("all finished") == 1


def test_raising_probe_is_still_commented_and_counted(env: Env) -> None:
    gid = env.external("a")
    env.behaviour["a"] = RuntimeError("boom")

    env.tick()

    assert env.meta(gid, "_checks") == "1"
    assert any("boom" in s["text"] for s in env.store.get_task_stories(gid))
