"""Request side of ``tasksmith.human``: request_human, review requests, daily cap, digest."""
from __future__ import annotations

import dataclasses
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith import pending, runtime, settings as settings_mod
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    update_meta_field,
)
from tasksmith.file_channel import FileChannel
from tasksmith.human import (
    build_human_request_text,
    clear_review_request,
    post_review_digest,
    request_human,
    request_review,
    request_review_batch,
)
from tasksmith.language import language
from tasksmith.local import LocalTaskStore
from tasksmith.model import FlowType
from tasksmith.reconcile import ReconcileNode
from tasksmith.settings import Settings

TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
NOW = datetime(2030, 1, 15, 10, 0, 0, tzinfo=timezone.utc)


def msg(key: str) -> str:
    return language().messages[key]


class Env:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.store = LocalTaskStore(tmp_path / "store")
        self.channel = FileChannel(tmp_path / "channel")
        self.settings = Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda *_: True,
            request_channel_id="C-test",
            timezone="UTC",
        )
        runtime.set_task_store(self.store)
        runtime.set_human_channel(self.channel)
        settings_mod.set_settings(self.settings)

    def configure(self, **changes) -> None:
        self.settings = dataclasses.replace(self.settings, **changes)
        settings_mod.set_settings(self.settings)

    def task(self, name: str = "task", *, state: str, owner: str, **body_kwargs) -> str:
        kwargs = {"objective": "obj", "deliverables": "", "acceptance": ["a1"], "judgments": ""}
        kwargs.update(body_kwargs)
        body = build_controlled_notes(owner=owner, state=state, **kwargs)
        return str(self.store.create_task(name, body=body))

    def body(self, gid: str) -> str:
        return self.store.get_task(gid)["body"]

    def meta(self, gid: str, key: str) -> str | None:
        return parse_meta_field(parse_sections(self.body(gid)), key)

    def posted_text(self, ref: str) -> str:
        return Path(urllib.parse.urlparse(self.channel.link(ref)).path).read_text(encoding="utf-8")

    def request_files(self) -> list[Path]:
        return sorted((self.tmp_path / "channel" / "requests").glob("*.md"))

    @property
    def announcements(self) -> Path:
        return self.tmp_path / "channel" / "announcements.md"

    def review_node(self, gid: str, name: str = "task") -> ReconcileNode:
        return ReconcileNode(
            task_gid=gid,
            name=name,
            category="review",
            reason="",
            due_on=None,
            owner_type="AI",
            pipeline_state="REVIEW",
            permalink_url=None,
            flow_type=FlowType.DAG,
        )


@pytest.fixture(autouse=True)
def env(tmp_path):
    e = Env(tmp_path)
    try:
        yield e
    finally:
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        settings_mod.set_settings(None)


# --- request_human -------------------------------------------------------------


def test_request_human_moves_to_waiting_and_posts(env) -> None:
    gid = env.task("ask", state="READY", owner="HUMAN")
    result = request_human(gid)

    assert not result.dry_run
    assert env.meta(gid, "state") == "WAITING_HUMAN"
    assert env.meta(gid, "_request_id")
    assert env.meta(gid, "_waiting_since")
    ref = pending.find_by_loop_id(f"tasksmith:{gid}")
    assert ref is not None
    entry = pending.lookup(ref)
    assert entry is not None and entry.question_id == gid
    assert env.posted_text(ref) == result.request_text
    assert len(env.request_files()) == 1


def test_request_human_dry_run_changes_nothing(env) -> None:
    gid = env.task("ask", state="READY", owner="HUMAN")
    result = request_human(gid, dry_run=True)

    assert result.dry_run
    assert result.request_text
    assert env.meta(gid, "state") == "READY"
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is None
    assert env.request_files() == []


def test_request_human_text_follows_body_in_fixed_order(env) -> None:
    gid = env.task(
        "decide",
        state="READY",
        owner="HUMAN",
        objective="pick the plan",
        deliverables="a written decision",
        acceptance=["first item", "second item"],
        judgments="A: go fast\nB: go slow\nrecommend: A",
    )
    body = env.body(gid)
    result = request_human(gid)
    text = result.request_text

    assert text == build_human_request_text(task_name="decide", sections=parse_sections(body))
    parts = [
        "pick the plan",
        "a written decision",
        "first item",
        "second item",
        msg("human_request.heading_judgments"),
        msg("human_request.choices_prefix") + "A / B",
        msg("human_request.recommendation").format(label="A"),
    ]
    positions = [text.index(p) for p in parts]
    assert positions == sorted(positions)


def test_request_text_without_acceptance_uses_placeholder(env) -> None:
    sections = {"objective": "obj", "acceptance": ""}
    text = build_human_request_text(task_name="noac", sections=sections)
    assert msg("human_request.no_acceptance") in text


# --- request_review ------------------------------------------------------------


def test_request_review_marks_and_posts_once(env) -> None:
    gid = env.task("rev", state="REVIEW", owner="AI")
    first = request_review(gid, now=NOW)

    assert not first.skipped
    assert env.meta(gid, "_review_requested") == NOW.strftime(TS_FORMAT)
    assert env.meta(gid, "state") == "REVIEW"
    ref = pending.find_by_loop_id(f"tasksmith:{gid}")
    assert ref is not None
    assert env.posted_text(ref) == first.request_text

    second = request_review(gid, now=NOW)
    assert second.skipped
    assert second.skip_reason == msg("request_review.skip.already_requested")
    assert len(env.request_files()) == 1


def test_request_review_skips_non_review_node(env) -> None:
    gid = env.task("rdy", state="READY", owner="AI")
    result = request_review(gid, now=NOW)

    assert result.skipped
    assert result.skip_reason == msg("request_review.skip.not_review").format(state="READY")
    assert env.request_files() == []
    assert env.meta(gid, "_review_requested") is None


def test_request_review_dry_run_changes_nothing(env) -> None:
    gid = env.task("rev", state="REVIEW", owner="AI")
    result = request_review(gid, dry_run=True, now=NOW)

    assert result.dry_run and not result.skipped
    assert env.meta(gid, "_review_requested") is None
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is None
    assert env.request_files() == []


# --- request_review_batch ------------------------------------------------------


def test_batch_respects_daily_cap(env) -> None:
    env.configure(review_daily_cap=2)
    gids = [env.task(f"r{i}", state="REVIEW", owner="AI") for i in range(3)]
    nodes = [env.review_node(g, f"r{i}") for i, g in enumerate(gids)]

    messages = request_review_batch(nodes, project_gid=None, max_review=10, dry_run=False, now=NOW)

    assert sum(m.startswith("requested_review") for m in messages) == 2
    assert [env.meta(g, "_review_requested") is not None for g in gids] == [True, True, False]
    assert msg("request_review.batch.skip_remaining").format(task_gid=gids[2]) in messages
    assert len(env.request_files()) == 2

    again = request_review_batch(nodes, project_gid=None, max_review=10, dry_run=False, now=NOW)
    assert again == [
        msg("request_review.batch.skip_cap").format(daily_cap=2, already_today=2)
    ]
    assert len(env.request_files()) == 2


def test_batch_respects_max_review_below_cap(env) -> None:
    env.configure(review_daily_cap=5)
    gids = [env.task(f"r{i}", state="REVIEW", owner="AI") for i in range(3)]
    nodes = [env.review_node(g) for g in gids]

    messages = request_review_batch(nodes, project_gid=None, max_review=1, dry_run=False, now=NOW)

    assert sum(m.startswith("requested_review") for m in messages) == 1
    assert len(env.request_files()) == 1


def test_batch_ignores_personal_flow_and_skip_gids(env) -> None:
    gid_skip = env.task("skipped", state="REVIEW", owner="AI")
    gid_personal = env.task("personal", state="REVIEW", owner="AI")
    personal = dataclasses.replace(env.review_node(gid_personal), flow_type=FlowType.PERSONAL)
    nodes = [env.review_node(gid_skip), personal]

    messages = request_review_batch(
        nodes, project_gid=None, max_review=10, dry_run=False, now=NOW, skip_gids={gid_skip}
    )

    assert messages == []
    assert env.request_files() == []


def test_batch_rejects_negative_max_review(env) -> None:
    with pytest.raises(ValueError):
        request_review_batch([], project_gid=None, max_review=-1, dry_run=False, now=NOW)


# --- clear_review_request ------------------------------------------------------


def test_clear_review_request_removes_mark_and_pending(env) -> None:
    gid = env.task("rev", state="REVIEW", owner="AI")
    request_review(gid, now=NOW)
    assert env.meta(gid, "_review_requested")
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is not None

    clear_review_request(gid)

    assert env.meta(gid, "_review_requested") is None
    assert pending.find_by_loop_id(f"tasksmith:{gid}") is None


# --- post_review_digest --------------------------------------------------------


def test_digest_waits_for_digest_at_and_posts_once_per_day(env) -> None:
    env.configure(digest_at="09:00")
    gid = env.task("rev", state="REVIEW", owner="AI")
    review = [env.review_node(gid)]
    state_file = env.tmp_path / "digest.json"

    def run(now: datetime) -> list[str]:
        return post_review_digest(review=review, overdue=[], digest_state_path=state_file, now=now)

    day = datetime(2030, 1, 15, tzinfo=timezone.utc)
    early = run(day.replace(hour=8, minute=59))
    assert early == [msg("digest.skip_before").format(digest_at="09:00")]
    assert not env.announcements.exists()
    assert not state_file.exists()

    assert run(day.replace(hour=9, minute=1)) == ["digest posted"]
    posted = env.announcements.read_text(encoding="utf-8")
    assert posted
    assert state_file.exists()

    assert run(day.replace(hour=10)) == ["skip digest: already posted today"]
    assert env.announcements.read_text(encoding="utf-8") == posted

    next_day = run(day.replace(day=16, hour=10))
    assert next_day == ["digest posted"]


def test_digest_without_candidates_posts_nothing(env) -> None:
    messages = post_review_digest(
        review=[], overdue=[], digest_state_path=env.tmp_path / "digest.json", now=NOW
    )
    assert messages == []
    assert not env.announcements.exists()


def test_digest_dry_run_posts_nothing(env) -> None:
    gid = env.task("rev", state="REVIEW", owner="AI")
    state_file = env.tmp_path / "digest.json"
    messages = post_review_digest(
        review=[env.review_node(gid)], overdue=[], dry_run=True, digest_state_path=state_file, now=NOW
    )
    assert messages == ["dry-run digest posted"]
    assert not env.announcements.exists()
    assert not state_file.exists()


def test_digest_without_channel_id_is_skipped(env) -> None:
    env.configure(request_channel_id=None)
    gid = env.task("rev", state="REVIEW", owner="AI")
    messages = post_review_digest(
        review=[env.review_node(gid)], overdue=[], digest_state_path=env.tmp_path / "digest.json", now=NOW
    )
    assert messages == [msg("digest.skip_no_channel")]
    assert not env.announcements.exists()


def test_digest_lists_stale_reviews_and_inverted_periods(env) -> None:
    gid = env.task("waiting review", state="REVIEW", owner="AI")
    requested = NOW - timedelta(days=3)
    env.store.update_task(
        gid, body=update_meta_field(env.body(gid), "_review_requested", requested.strftime(TS_FORMAT), create=True)
    )
    inv_body = update_meta_field(
        build_controlled_notes(objective="o", owner="AI", state="READY"),
        "start_on",
        "2030-02-10",
        create=True,
    )
    inv_gid = str(env.store.create_task("backwards", body=inv_body))
    inverted = dataclasses.replace(
        env.review_node(inv_gid, "backwards"),
        category="ready",
        pipeline_state="READY",
        due_on="2030-02-01",
        body=inv_body,
    )

    result = post_review_digest(
        review=[env.review_node(gid, "waiting review")],
        overdue=[],
        inverted_periods=[inverted],
        digest_state_path=env.tmp_path / "digest.json",
        now=NOW,
    )

    assert result == ["digest posted"]
    text = env.announcements.read_text(encoding="utf-8")
    line = next(ln for ln in text.splitlines() if "waiting review" in ln)
    assert line.endswith(msg("digest.stale_suffix").format(stale=3))
    assert msg("digest.max_stale").format(max_stale=3) in text
    assert msg("digest.inverted_heading") in text
    assert msg("digest.inverted_item").format(name="backwards", start_s="2030-02-10", due_s="2030-02-01") in text
