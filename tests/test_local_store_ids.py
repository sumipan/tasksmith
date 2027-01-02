"""`LocalTaskStore` accepts only ids it issued; path-like ids never touch the file system."""

import json

import pytest

from tasksmith import LocalTaskStore
from tasksmith.store import TaskNotFoundError


@pytest.fixture
def store(tmp_path):
    return LocalTaskStore(tmp_path / "store")


@pytest.fixture
def outside(tmp_path):
    path = tmp_path / "outside.json"
    path.write_text(json.dumps({"name": "secret", "gid": "outside"}), encoding="utf-8")
    return path


def _calls(store, gid):
    return [
        lambda: store.get_task(gid),
        lambda: store.get_task_stories(gid),
        lambda: store.update_task(gid, name="x"),
        lambda: store.add_comment(gid, "x"),
        lambda: store.create_subtask(gid, "x"),
    ]


def _files(tmp_path):
    return sorted(p for p in tmp_path.rglob("*") if p.is_file())


@pytest.mark.parametrize("kind", ["relative", "absolute"])
def test_path_ids_are_not_found_and_touch_nothing(store, outside, tmp_path, kind):
    store.create_task("seed")
    gid = "../../../outside" if kind == "relative" else str(tmp_path / "outside")
    if kind == "relative":
        assert (store._tasks_dir / f"{gid}.json").resolve() == outside.resolve()
    before_bytes = outside.read_bytes()
    before_files = _files(tmp_path)
    for call in _calls(store, gid):
        with pytest.raises(TaskNotFoundError):
            call()
    assert outside.read_bytes() == before_bytes
    assert _files(tmp_path) == before_files


def test_issued_ids_keep_working_in_every_method(store):
    parent = store.create_task("parent")
    child = store.create_subtask(parent, "child")
    for gid in (parent, child):
        assert store.get_task(gid)["gid"] == gid
        store.update_task(gid, name="renamed")
        assert store.get_task(gid)["name"] == "renamed"
        store.add_comment(gid, "hello")
        assert [s["text"] for s in store.get_task_stories(gid)] == ["hello"]
        grandchild = store.create_subtask(gid, "sub")
        assert store.get_task(grandchild)["gid"] == grandchild


@pytest.mark.parametrize("gid", ["01", "0", "-1", "", "\u0661\u0662"])
def test_non_issued_id_forms_are_not_found(store, gid):
    store.create_task("seed")
    for call in _calls(store, gid):
        with pytest.raises(TaskNotFoundError):
            call()
