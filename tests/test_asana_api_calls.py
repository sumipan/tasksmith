"""Request and reply-shape contracts of the public ``tasksmith.asana.api`` functions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs

import pytest

from tasksmith.asana import api
from tasksmith.asana.errors import AsanaAPIError


class FakeClient:
    """Records requests and replies from a ``(method, path)`` table."""

    def __init__(self, replies: dict[tuple[str, str], Any]) -> None:
        self.replies = {k: list(v) if isinstance(v, list) else v for k, v in replies.items()}
        self.calls: list[tuple[str, str, str | None, dict | None]] = []

    def request_json(
        self, method: str, path: str, *, query: str | None = None, body: dict | None = None
    ) -> dict:
        self.calls.append((method, path, query, body))
        reply = self.replies.get((method, path))
        if reply is None:
            raise AssertionError(f"no reply for {method} {path}")
        return reply


Call = Callable[[FakeClient], Any]

_PAGE_QUERY = {"opt_fields": ["f"], "limit": ["100"], "completed_since": ["1970-01-01T00:00:00Z"]}

_REQUESTS = [
    pytest.param(
        lambda c: api.get_task("t1", opt_fields="a,b", client=c),
        ("GET", "/tasks/t1", {"opt_fields": ["a,b"]}, None),
        {"data": {"gid": "t1"}},
        {"gid": "t1"},
        id="get_task",
    ),
    pytest.param(
        lambda c: api.list_project_tasks("p1", opt_fields="f", offset="OFF", client=c),
        ("GET", "/projects/p1/tasks", {**_PAGE_QUERY, "offset": ["OFF"]}, None),
        {"data": [{"gid": "1"}, "junk"], "next_page": {"offset": "NEXT"}},
        ([{"gid": "1"}], "NEXT"),
        id="list_project_tasks",
    ),
    pytest.param(
        lambda c: api.list_project_tasks("p1", opt_fields="f", client=c),
        ("GET", "/projects/p1/tasks", _PAGE_QUERY, None),
        {"data": [], "next_page": None},
        ([], None),
        id="list_project_tasks_last_page",
    ),
    pytest.param(
        lambda c: api.create_task(
            "n", project_gid="p1", due_on="2030-01-02", notes="plain", html_notes="<b>x</b>", client=c
        ),
        ("POST", "/tasks", None,
         {"name": "n", "projects": ["p1"], "due_on": "2030-01-02", "html_notes": "<b>x</b>"}),
        {"data": {"gid": "new"}},
        "new",
        id="create_task_html_wins_over_notes",
    ),
    pytest.param(
        lambda c: api.create_subtask(
            "par", "n", due_on=None, notes="plain", html_notes=None, client=c
        ),
        ("POST", "/tasks/par/subtasks", None, {"name": "n", "notes": "plain"}),
        {"data": {"gid": "sub"}},
        "sub",
        id="create_subtask",
    ),
    pytest.param(
        lambda c: api.update_task(
            "t1", name="n", due_on="2030-01-02", notes="x", html_notes=None, completed=False, client=c
        ),
        ("PUT", "/tasks/t1", None,
         {"name": "n", "due_on": "2030-01-02", "notes": "x", "completed": False}),
        {"data": {}},
        None,
        id="update_task",
    ),
    pytest.param(
        lambda c: api.add_task_to_section("s1", "t1", client=c),
        ("POST", "/sections/s1/addTask", None, {"task": "t1"}),
        {"data": {}},
        None,
        id="add_task_to_section",
    ),
    pytest.param(
        lambda c: api.get_task_stories("t1", client=c),
        ("GET", "/tasks/t1/stories", {"opt_fields": ["gid,type,text,created_at,created_by.name"]}, None),
        {"data": [{"gid": "s"}]},
        [{"gid": "s"}],
        id="get_task_stories",
    ),
    pytest.param(
        lambda c: api.add_comment("t1", "hello", client=c),
        ("POST", "/tasks/t1/stories", None, {"text": "hello"}),
        {"data": {}},
        None,
        id="add_comment",
    ),
    pytest.param(
        lambda c: api.list_workspace_tags("w1", client=c),
        ("GET", "/workspaces/w1/tags", {"opt_fields": ["gid,name"]}, None),
        {"data": [{"gid": "g", "name": "n"}]},
        [{"gid": "g", "name": "n"}],
        id="list_workspace_tags",
    ),
    pytest.param(
        lambda c: api.create_tag("w1", name="x", client=c),
        ("POST", "/tags", None, {"name": "x", "workspace": "w1"}),
        {"data": {"gid": "tg", "name": "x"}},
        {"gid": "tg", "name": "x"},
        id="create_tag",
    ),
    pytest.param(
        lambda c: api.add_tag_to_task("t1", tag_gid="tg", client=c),
        ("POST", "/tasks/t1/addTag", None, {"tag": "tg"}),
        {"data": {}},
        None,
        id="add_tag_to_task",
    ),
    pytest.param(
        lambda c: api.remove_tag_from_task("t1", tag_gid="tg", client=c),
        ("POST", "/tasks/t1/removeTag", None, {"tag": "tg"}),
        {"data": {}},
        None,
        id="remove_tag_from_task",
    ),
    pytest.param(
        lambda c: api.get_subtasks("par", opt_fields="gid,name", client=c),
        ("GET", "/tasks/par/subtasks", {"opt_fields": ["gid,name"]}, None),
        {"data": [{"gid": "a"}]},
        [{"gid": "a"}],
        id="get_subtasks",
    ),
    pytest.param(
        lambda c: api.project_workspace_gid("p1", client=c),
        ("GET", "/projects/p1", {"opt_fields": ["workspace.gid"]}, None),
        {"data": {"workspace": {"gid": "w9"}}},
        "w9",
        id="project_workspace_gid",
    ),
    pytest.param(
        lambda c: api.writer_display_name(client=c),
        ("GET", "/users/me", None, None),
        {"data": {"name": "  Bot  "}},
        "Bot",
        id="writer_display_name_strips",
    ),
]


@pytest.mark.parametrize(("call", "expected", "reply", "result"), _REQUESTS)
def test_function_sends_expected_request_and_returns_result(
    call: Call, expected: tuple, reply: dict, result: Any
) -> None:
    method, path, query, body = expected
    client = FakeClient({(method, path): reply})
    assert call(client) == result
    assert len(client.calls) == 1
    got_method, got_path, got_query, got_body = client.calls[0]
    assert (got_method, got_path, got_body) == (method, path, body)
    assert parse_qs(got_query or "") == (query or {})


_BAD_SHAPES = [
    pytest.param(lambda c: api.get_task("t", opt_fields="x", client=c),
                 ("GET", "/tasks/t"), {"data": []}, id="get_task_data_not_dict"),
    pytest.param(lambda c: api.list_project_tasks("p", opt_fields="x", client=c),
                 ("GET", "/projects/p/tasks"), {"data": {}}, id="list_project_tasks_data_not_list"),
    pytest.param(lambda c: api.create_task("n", project_gid="p", due_on=None, notes=None,
                                           html_notes=None, client=c),
                 ("POST", "/tasks"), {"data": []}, id="create_task_data_not_dict"),
    pytest.param(lambda c: api.create_task("n", project_gid="p", due_on=None, notes=None,
                                           html_notes=None, client=c),
                 ("POST", "/tasks"), {"data": {}}, id="create_task_no_gid"),
    pytest.param(lambda c: api.create_subtask("p", "n", due_on=None, notes=None,
                                              html_notes=None, client=c),
                 ("POST", "/tasks/p/subtasks"), {"data": "x"}, id="create_subtask_data_not_dict"),
    pytest.param(lambda c: api.create_subtask("p", "n", due_on=None, notes=None,
                                              html_notes=None, client=c),
                 ("POST", "/tasks/p/subtasks"), {"data": {"gid": " "}}, id="create_subtask_blank_gid"),
    pytest.param(lambda c: api.create_tag("w", name="x", client=c),
                 ("POST", "/tags"), {"data": None}, id="create_tag_data_not_dict"),
    pytest.param(lambda c: api.create_tag("w", name="x", client=c),
                 ("POST", "/tags"), {"data": {"name": "x"}}, id="create_tag_no_gid"),
    pytest.param(lambda c: api.get_subtasks("p", opt_fields="x", client=c),
                 ("GET", "/tasks/p/subtasks"), {"data": {}}, id="get_subtasks_data_not_list"),
    pytest.param(lambda c: api.project_workspace_gid("p", client=c),
                 ("GET", "/projects/p"), {"data": []}, id="project_workspace_gid_data_not_dict"),
    pytest.param(lambda c: api.project_workspace_gid("p", client=c),
                 ("GET", "/projects/p"), {"data": {}}, id="project_workspace_gid_no_workspace"),
    pytest.param(lambda c: api.project_workspace_gid("p", client=c),
                 ("GET", "/projects/p"), {"data": {"workspace": {}}}, id="project_workspace_gid_no_gid"),
    pytest.param(lambda c: api.create_project("n", like_project_gid="r", client=c),
                 ("GET", "/projects/r"), {"data": []}, id="create_project_reference_not_dict"),
    pytest.param(lambda c: api.create_project("n", like_project_gid="r", client=c),
                 ("GET", "/projects/r"), {"data": {}}, id="create_project_no_workspace"),
    pytest.param(lambda c: api.create_project("n", like_project_gid="r", client=c),
                 ("GET", "/projects/r"), {"data": {"workspace": {}}}, id="create_project_no_workspace_gid"),
]


@pytest.mark.parametrize(("call", "key", "reply"), _BAD_SHAPES)
def test_wrong_shaped_reply_raises_api_error(call: Call, key: tuple, reply: dict) -> None:
    with pytest.raises(AsanaAPIError):
        call(FakeClient({key: reply}))


def test_create_project_reply_without_gid_raises() -> None:
    client = FakeClient(
        {("GET", "/projects/r"): {"data": {"workspace": {"gid": "w"}}},
         ("POST", "/projects"): {"data": {"name": "n"}}}
    )
    with pytest.raises(AsanaAPIError):
        api.create_project("n", like_project_gid="r", client=client)


def test_create_project_copies_workspace_and_team_from_reference() -> None:
    client = FakeClient(
        {("GET", "/projects/r"): {"data": {"workspace": {"gid": "w"}, "team": {"gid": "tm"}}},
         ("POST", "/projects"): {"data": {"gid": "np", "name": "Named"}}}
    )
    assert api.create_project("n", like_project_gid="r", client=client) == {
        "gid": "np",
        "name": "Named",
    }
    assert client.calls[1] == ("POST", "/projects", None,
                               {"name": "n", "workspace": "w", "team": "tm"})


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda c: api.get_task_stories("t", client=c), id="get_task_stories"),
        pytest.param(lambda c: api.list_workspace_tags("w", client=c), id="list_workspace_tags"),
    ],
)
def test_lenient_readers_return_empty_list_for_non_list_data(call: Call) -> None:
    client = FakeClient({("GET", "/tasks/t/stories"): {"data": "x"},
                         ("GET", "/workspaces/w/tags"): {"data": {}}})
    assert call(client) == []


@pytest.mark.parametrize("reply", [{"data": {"name": "   "}}, {"data": {}}, {"data": None}])
def test_writer_display_name_is_none_without_a_usable_name(reply: dict) -> None:
    assert api.writer_display_name(client=FakeClient({("GET", "/users/me"): reply})) is None
