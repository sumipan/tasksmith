"""Contract tests for TaskStore implementations. See Issue #7328."""

from __future__ import annotations

from typing import Any, Literal
from unittest.mock import MagicMock

import pytest

from tasksmith import LocalTaskStore, TaskStore
from tasksmith.asana import AsanaTaskStore
from tasksmith.asana.errors import AsanaAPIError
from tasksmith.store import TaskNotFoundError

StoreKind = Literal["local", "asana"]


class _AsanaMemory:
    """In-memory Asana API backed by ``request_json``."""

    def __init__(self, *, project_gid: str = "proj") -> None:
        self.project_gid = project_gid
        self._counter = 0
        self.tasks: dict[str, dict[str, Any]] = {}
        self.stories: dict[str, list[dict[str, Any]]] = {}

    def _next_gid(self) -> str:
        self._counter += 1
        return str(self._counter)

    def _memberships(self) -> list[dict[str, Any]]:
        return [{"project": {"gid": self.project_gid}, "section": {"gid": "s1"}}]

    def _task_payload(self, gid: str, *, include_subtasks: bool) -> dict[str, Any]:
        task = self.tasks[gid]
        out = {
            "gid": gid,
            "name": task.get("name", ""),
            "completed": bool(task.get("completed")),
            "completed_at": task.get("completed_at"),
            "memberships": list(task.get("memberships") or self._memberships()),
            "notes": task.get("notes", ""),
            "parent": task.get("parent"),
        }
        if include_subtasks and task.get("subtasks"):
            out["subtasks"] = [dict(s) for s in task["subtasks"]]
        return out

    def request_json(
        self,
        method: str,
        path: str,
        *,
        query: str | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body = body if body is not None else {}
        if method == "POST" and path == "/tasks":
            gid = self._next_gid()
            record = {
                "gid": gid,
                "name": body.get("name", ""),
                "completed": False,
                "completed_at": None,
                "memberships": self._memberships(),
                "notes": body.get("notes", ""),
                "html_notes": body.get("html_notes"),
                "parent": None,
                "subtasks": [],
            }
            self.tasks[gid] = record
            return {"data": {"gid": gid}}

        if method == "POST" and path.endswith("/subtasks"):
            parent_gid = path.split("/")[2]
            if parent_gid not in self.tasks:
                raise AsanaAPIError("missing parent", status_code=404)
            gid = self._next_gid()
            record = {
                "gid": gid,
                "name": body.get("name", ""),
                "completed": False,
                "completed_at": None,
                "memberships": self._memberships(),
                "notes": body.get("notes", ""),
                "parent": {"gid": parent_gid},
                "subtasks": [],
            }
            self.tasks[gid] = record
            stub = {
                "gid": gid,
                "name": record["name"],
                "completed": False,
                "memberships": self._memberships(),
            }
            self.tasks[parent_gid].setdefault("subtasks", []).append(stub)
            return {"data": {"gid": gid}}

        if method == "GET" and path.startswith("/tasks/") and not path.endswith("/stories"):
            gid = path.rsplit("/", 1)[-1]
            if gid not in self.tasks:
                raise AsanaAPIError("missing", status_code=404)
            return {"data": self._task_payload(gid, include_subtasks=True)}

        if method == "GET" and path.startswith("/projects/") and path.endswith("/tasks"):
            del query
            rows = [
                self._task_payload(gid, include_subtasks=True) for gid in sorted(self.tasks)
            ]
            return {"data": rows, "next_page": None}

        if method == "GET" and path.endswith("/stories"):
            gid = path.split("/")[2]
            if gid not in self.tasks:
                raise AsanaAPIError("missing", status_code=404)
            return {"data": list(self.stories.get(gid, []))}

        if method == "POST" and path.endswith("/stories"):
            gid = path.split("/")[2]
            if gid not in self.tasks:
                raise AsanaAPIError("missing", status_code=404)
            story = {
                "gid": self._next_gid(),
                "type": "comment",
                "text": body.get("text", ""),
                "created_at": "t",
                "created_by": {"name": "actor"},
            }
            self.stories.setdefault(gid, []).append(story)
            return {"data": story}

        if method == "PUT" and path.startswith("/tasks/"):
            gid = path.rsplit("/", 1)[-1]
            if gid not in self.tasks:
                raise AsanaAPIError("missing", status_code=404)
            task = self.tasks[gid]
            if body.get("name") is not None:
                task["name"] = body["name"]
            if body.get("notes") is not None:
                task["notes"] = body["notes"]
            if body.get("completed") is True:
                task["completed"] = True
                task["completed_at"] = "2026-01-01T12:00:00.000Z"
            elif body.get("completed") is False:
                task["completed"] = False
                task["completed_at"] = None
            return {"data": self._task_payload(gid, include_subtasks=False)}

        raise AssertionError((method, path, query, body))


@pytest.fixture(params=["local", "asana"])
def task_store(request: pytest.FixtureRequest, tmp_path: Any) -> TaskStore:
    if request.param == "local":
        return LocalTaskStore(tmp_path)

    memory = _AsanaMemory()
    client = MagicMock()
    client.request_json.side_effect = memory.request_json

    def factory(_token: str, _role: str) -> MagicMock:
        return client

    return AsanaTaskStore(
        writer_token="w",
        reader_token="r",
        project_gid="proj",
        workspace_gid="ws",
        client_factory=factory,
    )


def test_local_store_satisfies_the_protocol(tmp_path: Any) -> None:
    """AC7: LocalTaskStore is a runtime TaskStore."""
    store = LocalTaskStore(tmp_path)
    assert isinstance(store, TaskStore)


def test_asana_store_satisfies_runtime_protocol() -> None:
    """Issue #8119: AsanaTaskStore satisfies the TaskStore protocol."""
    fake = MagicMock()

    def factory(_token: str, _role: str) -> MagicMock:
        return fake

    store = AsanaTaskStore(
        writer_token="w",
        project_gid="p",
        client_factory=factory,
    )
    assert isinstance(store, TaskStore)


def test_list_omits_children_but_parents_carry_subtasks(task_store: TaskStore) -> None:
    """Issue #8684: list_tasks drops child rows; children appear under parents only."""
    parent = task_store.create_task("P", project_gid="proj")
    task_store.create_subtask(parent, "C", project_gid="proj")

    listed = task_store.list_tasks("proj")
    assert len(listed) == 1
    assert listed[0]["gid"] == parent
    children = listed[0]["subtasks"]
    assert len(children) == 1
    assert children[0]["name"] == "C"
    assert "subtasks" not in children[0]


@pytest.mark.parametrize(
    "operation",
    [
        "get_task",
        "get_task_stories",
        "update_task",
        "add_comment",
    ],
)
def test_missing_task_raises_not_found(
    task_store: TaskStore, operation: str
) -> None:
    """Issue #8684: missing tasks raise TaskNotFoundError on every read/write path."""
    missing = "999999"
    with pytest.raises(TaskNotFoundError) as ei:
        if operation == "get_task":
            task_store.get_task(missing)
        elif operation == "get_task_stories":
            task_store.get_task_stories(missing)
        elif operation == "update_task":
            task_store.update_task(missing, completed=True)
        else:
            task_store.add_comment(missing, "nope")
    assert ei.value.args[0] == missing


def test_update_leaves_omitted_fields_unchanged(task_store: TaskStore) -> None:
    """Issue #8684: partial update_task does not clear unmentioned fields."""
    gid = task_store.create_task("A", project_gid="proj", body="body-a")
    task_store.update_task(gid, name="A2")
    task = task_store.get_task(gid)
    assert task["name"] == "A2"
    assert task["body"] == "body-a"


def test_completing_task_sets_completed_at(task_store: TaskStore) -> None:
    """Issue #8684: completed=True exposes a non-null completed_at."""
    gid = task_store.create_task("T", project_gid="proj")
    assert task_store.get_task(gid)["completed_at"] is None

    task_store.update_task(gid, completed=True)
    completed_at = task_store.get_task(gid)["completed_at"]
    assert completed_at is not None
