"""Request and result contracts of ``AsanaTaskStore`` at the HTTP boundary."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import pytest

from tasksmith.asana.errors import AsanaAPIError, AsanaConfigError
from tasksmith.asana.html import body_to_html
from tasksmith.asana.store import AsanaTaskStore
from tasksmith.body import build_controlled_notes
from tasksmith.model import OwnerType, PipelineState
from tasksmith.store import TaskNotFoundError
from tasksmith.tags import set_tags

Reply = dict | list | Exception


class FakeClient:
    """Records requests; replies come from a ``(method, path)`` table (lists are consumed in order)."""

    def __init__(self, role: str, replies: dict[tuple[str, str], Reply]) -> None:
        self.role = role
        self.replies = {k: list(v) if isinstance(v, list) else v for k, v in replies.items()}
        self.calls: list[tuple[str, str, str | None, dict | None]] = []

    def request_json(
        self, method: str, path: str, *, query: str | None = None, body: dict | None = None
    ) -> dict:
        self.calls.append((method, path, query, body))
        if self.role == "reader" and method != "GET":
            raise AsanaConfigError("reader rejects non-GET")
        reply = self.replies.get((method, path))
        if isinstance(reply, list):
            reply = reply.pop(0) if reply else None
        if reply is None:
            raise AssertionError(f"no reply for {method} {path}")
        if isinstance(reply, Exception):
            raise reply
        return reply

    def to(self, method: str, path: str) -> list[dict | None]:
        return [c[3] for c in self.calls if c[0] == method and c[1] == path]


class Harness:
    def __init__(self, replies: dict[tuple[str, str], Reply], **kw: Any) -> None:
        self.clients = {r: FakeClient(r, replies) for r in ("writer", "reader")}
        self.factory_calls: list[tuple[str, str]] = []
        kw.setdefault("writer_token", "wtok")
        kw.setdefault("project_gid", "proj")
        kw.setdefault("workspace_gid", "ws")
        self.store = AsanaTaskStore(client_factory=self._factory, **kw)

    def _factory(self, token: str, role: str) -> FakeClient:
        self.factory_calls.append((token, role))
        return self.clients[role]

    @property
    def writer(self) -> FakeClient:
        return self.clients["writer"]

    @property
    def reader(self) -> FakeClient:
        return self.clients["reader"]


def _controlled(**kw: Any) -> str:
    return build_controlled_notes(objective="do it", **kw)


def _row(gid: str, **kw: Any) -> dict:
    return {"gid": gid, "name": f"task {gid}", **kw}


def test_list_tasks_follows_pages_and_converts_rows() -> None:
    body = _controlled()
    subs = [_row("30"), _row("4"), "junk"]
    page1 = {
        "data": [
            _row(
                "10",
                due_on="2030-01-02",
                completed=True,
                completed_at="2030-01-03T00:00:00Z",
                html_notes=body_to_html(body),
                notes="stale",
                memberships=[
                    {"section": {"gid": "other"}, "project": {"gid": "elsewhere"}},
                    {"section": {"gid": "sec"}, "project": {"gid": "proj"}},
                ],
                subtasks=subs,
            ),
            _row("11", parent={"gid": "10", "name": "task 10"}),
        ],
        "next_page": {"offset": "OFF1"},
    }
    page2 = {"data": [_row("12", notes="plain notes", completed=False, completed_at="x")]}
    h = Harness({("GET", "/projects/proj/tasks"): [page1, page2]})

    tasks = h.store.list_tasks()

    queries = [parse_qs(c[2] or "") for c in h.reader.calls]
    assert len(queries) == 2
    assert "offset" not in queries[0]
    assert queries[1]["offset"] == ["OFF1"]
    assert [t["gid"] for t in tasks] == ["10", "12"]
    first, second = tasks
    assert (first["section_gid"], first["due_on"], first["parent"]) == ("sec", "2030-01-02", None)
    assert first["body"] == body
    assert first["completed_at"] == "2030-01-03T00:00:00Z"
    assert [s["gid"] for s in first["subtasks"]] == ["4", "30"]
    assert all(s["parent"] == {"gid": "10"} for s in first["subtasks"])
    assert (second["body"], second["completed_at"], second["section_gid"]) == ("plain notes", None, None)


@pytest.mark.parametrize("kind", ["plain", "controlled"])
@pytest.mark.parametrize("op", ["create_task", "create_subtask"])
def test_create_sends_notes_or_html_notes_by_body_kind(op: str, kind: str) -> None:
    path = "/tasks" if op == "create_task" else "/tasks/par/subtasks"
    body = "just text" if kind == "plain" else _controlled()
    h = Harness({("POST", path): {"data": {"gid": "new1"}}, ("GET", "/tasks/par/subtasks"): {"data": []}})

    if op == "create_task":
        gid = h.store.create_task("n", body=body)
    else:
        gid = h.store.create_subtask("par", "n", body=body)

    assert gid == "new1"
    (sent,) = h.writer.to("POST", path)
    assert sent is not None
    if kind == "plain":
        assert sent["notes"] == body and "html_notes" not in sent
    else:
        assert sent["html_notes"] == body_to_html(body) and "notes" not in sent
    assert (sent.get("projects") == ["proj"]) == (op == "create_task")


def test_create_task_with_section_adds_task_to_section() -> None:
    h = Harness({("POST", "/tasks"): {"data": {"gid": "n1"}}, ("POST", "/sections/sec/addTask"): {"data": {}}})
    h.store.create_task("n", section_gid="sec", due_on="2030-01-02")
    assert h.writer.to("POST", "/sections/sec/addTask") == [{"task": "n1"}]
    assert h.writer.to("POST", "/tasks")[0]["due_on"] == "2030-01-02"  # type: ignore[index]


def test_update_task_sends_only_given_fields_and_section_move() -> None:
    h = Harness({
        ("PUT", "/tasks/t1"): {"data": {}},
        ("GET", "/tasks/t1"): {"data": {}},
        ("POST", "/sections/sec/addTask"): {"data": {}},
    })
    h.store.update_task("t1", name="new", completed=True, section_gid="sec", body="text")
    assert h.writer.to("PUT", "/tasks/t1") == [{"name": "new", "completed": True, "notes": "text"}]
    assert h.writer.to("POST", "/sections/sec/addTask") == [{"task": "t1"}]


def test_update_task_without_fields_sends_nothing() -> None:
    h = Harness({})
    h.store.update_task("t1")
    assert h.writer.calls == []


def _tag_names() -> list[str]:
    return [f"state:{s.value}" for s in PipelineState] + [f"owner:{o.value}" for o in OwnerType]


def _tag_replies(current: list[dict], user_lists: list[dict] | None = None) -> dict:
    task = {"data": {"tags": current}}
    return {
        ("POST", "/tasks"): {"data": {"gid": "t1"}},
        ("GET", "/tasks/t1"): [task, task],
        ("GET", "/workspaces/ws/tags"): user_lists
        or [{"data": [{"gid": f"g-{n}", "name": n} for n in _tag_names()]}],
        ("POST", "/tags"): {"data": {"gid": "g-new", "name": "beta"}},
        ("POST", "/tasks/t1/addTag"): {"data": {}},
        ("POST", "/tasks/t1/removeTag"): {"data": {}},
    }


def test_controlled_body_syncs_index_tags() -> None:
    body = _controlled(state=PipelineState.REVIEW, owner=OwnerType.AI)
    stale = f"state:{PipelineState.DONE.value}"
    h = Harness(_tag_replies([{"gid": "old", "name": stale}]))
    h.store.create_task("n", body=body)
    assert h.writer.to("POST", "/tasks/t1/removeTag") == [{"tag": "old"}]
    assert sorted(b["tag"] for b in h.writer.to("POST", "/tasks/t1/addTag")) == sorted(
        [f"g-state:{PipelineState.REVIEW.value}", f"g-owner:{OwnerType.AI.value}"]
    )


def test_controlled_body_syncs_user_tags_and_creates_missing_ones() -> None:
    body = set_tags(_controlled(), ["alpha", "beta"])
    index = [f"state:{PipelineState.REVIEW.value}", f"owner:{OwnerType.AI.value}"]
    current = [{"gid": f"g-{n}", "name": n} for n in index] + [{"gid": "u-old", "name": "old"}]
    lists = [{"data": [{"gid": "u-alpha", "name": "alpha"}]}] * 2
    h = Harness(_tag_replies(current, lists))
    h.store.create_task("n", body=body)
    assert h.writer.to("POST", "/tasks/t1/removeTag") == [{"tag": "u-old"}]
    assert h.writer.to("POST", "/tags") == [{"name": "beta", "workspace": "ws"}]
    assert sorted(b["tag"] for b in h.writer.to("POST", "/tasks/t1/addTag")) == ["g-new", "u-alpha"]


def test_plain_body_sends_no_tag_requests() -> None:
    h = Harness(_tag_replies([]))
    h.store.create_task("n", body="plain")
    assert [c[:2] for c in h.writer.calls] == [("POST", "/tasks")]


def test_tag_sync_failure_is_logged_not_raised(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness({("POST", "/tasks"): {"data": {"gid": "t1"}}})
    with caplog.at_level(logging.ERROR):
        assert h.store.create_task("n", body=_controlled()) == "t1"
    assert "tag sync failed" in caplog.text


def test_get_task_stories_normalizes_rows() -> None:
    rows = [
        {"gid": "s1", "type": "comment", "text": "hi", "created_at": "t", "created_by": {"name": "Ann"}},
        "junk",
        {"gid": "s2"},
    ]
    h = Harness({("GET", "/tasks/t1/stories"): {"data": rows}})
    assert h.store.get_task_stories("t1") == [
        {"gid": "s1", "type": "comment", "text": "hi", "created_at": "t", "created_by": {"name": "Ann"}},
        {"gid": "s2", "type": None, "text": "", "created_at": None, "created_by": {"name": None}},
    ]


@pytest.mark.parametrize(
    ("method", "path", "call"),
    [
        ("GET", "/tasks/t1", lambda s: s.get_task("t1")),
        ("GET", "/tasks/t1/stories", lambda s: s.get_task_stories("t1")),
        ("POST", "/tasks/t1/stories", lambda s: s.add_comment("t1", "x")),
        ("PUT", "/tasks/t1", lambda s: s.update_task("t1", name="x")),
    ],
)
def test_http_404_becomes_task_not_found(
    method: str, path: str, call: Callable[[AsanaTaskStore], object]
) -> None:
    h = Harness({(method, path): AsanaAPIError("gone", status_code=404)})
    with pytest.raises(TaskNotFoundError):
        call(h.store)


def test_other_api_errors_propagate() -> None:
    h = Harness({("GET", "/tasks/t1"): AsanaAPIError("boom", status_code=500)})
    with pytest.raises(AsanaAPIError):
        h.store.get_task("t1")


@pytest.mark.parametrize(
    ("role", "replies", "call"),
    [
        ("reader", {("GET", "/tasks/t1"): {"data": {"gid": "t1"}}}, lambda s: s.get_task("t1")),
        ("reader", {("GET", "/projects/proj/tasks"): {"data": []}}, lambda s: s.list_tasks()),
        ("reader", {("GET", "/tasks/t1/stories"): {"data": []}}, lambda s: s.get_task_stories("t1")),
        ("writer", {("POST", "/tasks"): {"data": {"gid": "n"}}}, lambda s: s.create_task("n")),
        (
            "writer",
            {("POST", "/tasks/p/subtasks"): {"data": {"gid": "n"}}, ("GET", "/tasks/p/subtasks"): {"data": []}},
            lambda s: s.create_subtask("p", "n"),
        ),
        ("writer", {("PUT", "/tasks/t1"): {"data": {}}}, lambda s: s.update_task("t1", name="x")),
        ("writer", {("POST", "/tasks/t1/stories"): {"data": {}}}, lambda s: s.add_comment("t1", "x")),
    ],
)
def test_operation_uses_only_its_client_role(
    role: str, replies: dict, call: Callable[[AsanaTaskStore], object]
) -> None:
    h = Harness(replies, reader_token="rtok")
    call(h.store)
    other = "writer" if role == "reader" else "reader"
    assert h.clients[role].calls
    assert h.clients[other].calls == []
    assert {r for _, r in h.factory_calls} == {role}


def test_reader_token_defaults_to_writer_token() -> None:
    h = Harness({("GET", "/tasks/t1"): {"data": {}}})
    h.store.get_task("t1")
    assert h.factory_calls == [("wtok", "reader")]
    h = Harness({("GET", "/tasks/t1"): {"data": {}}}, reader_token="rtok")
    h.store.get_task("t1")
    assert h.factory_calls == [("rtok", "reader")]


@pytest.mark.parametrize("kw", [{"writer_token": ""}, {"project_gid": ""}])
def test_empty_required_settings_raise_config_error(kw: dict) -> None:
    with pytest.raises(AsanaConfigError):
        Harness({}, **kw)


def test_ai_actor_lookup_failure_sets_error_and_retries() -> None:
    h = Harness(
        {("GET", "/users/me"): [AsanaAPIError("Asana API error: HTTP 401"), {"data": {"name": "bot"}}]}
    )
    assert h.store.ai_actor_names() == frozenset()
    assert h.store.ai_actor_error is not None
    assert "AsanaAPIError" in h.store.ai_actor_error
    assert "wtok" not in h.store.ai_actor_error
    assert h.store.ai_actor_names() == frozenset({"bot"})
    assert h.store.ai_actor_error is None
    assert len(h.writer.to("GET", "/users/me")) == 2
