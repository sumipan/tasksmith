"""Unified field round-trip. Refs: issue #8650 AC1."""

from __future__ import annotations

import pytest

from tasksmith import LocalTaskStore
from tasksmith.body import build_controlled_notes
from tasksmith.fields import FIELDS, apply, read, validate
from tasksmith.intake import register_items
from tasksmith.model import OwnerType, PipelineState
from tasksmith.ops import show, update
from tasksmith.runtime import set_task_store
from tasksmith.settings import Settings, set_settings
from tasksmith.tags import set_tags

_CREATE_KEYS = {f.name for f in FIELDS if f.on_create and f.name != "parent"}
_UPDATE_KEYS = {f.name for f in FIELDS if f.on_update}

SAMPLE_CREATE = {
    "name": "field-task",
    "due_on": "2026-12-15",
    "section": "sec-1",
    "owner": OwnerType.AI.value,
    "executor": "skill:demo",
    "depends_on": [],
    "start_on": "2026-12-01",
    "not_before": "2026-12-01T09:00:00+00:00",
    "location": "office",
    "tags": ["field-tag"],
    "objective": "obj",
    "deliverables": ["d1"],
    "procedure": "proc",
    "acceptance": ["ac1"],
    "judgments": "j",
    "references": "refs",
}

SAMPLE_UPDATE = {
    "name": "field-task-2",
    "due_on": "2026-12-20",
    "section": "sec-2",
    "owner": OwnerType.HUMAN.value,
    "executor": "skill:other",
    "depends_on": [],
    "start_on": "2026-12-05",
    "not_before": "2026-12-05T10:00:00+00:00",
    "location": "home",
    "objective": "obj2",
    "deliverables": ["d2"],
    "procedure": "proc2",
    "acceptance": ["ac2"],
    "judgments": "j2",
    "references": "refs2",
}


def test_every_field_roundtrips_through_update_and_intake(tmp_path) -> None:
    """Refs: #8650 AC1."""
    assert set(SAMPLE_CREATE) == _CREATE_KEYS
    assert set(SAMPLE_UPDATE) == _UPDATE_KEYS - {"tags"}
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
        )
    )
    anchor = store.create_task(
        "anchor",
        project_gid="p",
        body=set_tags(
            build_controlled_notes(objective="a", state=PipelineState.REVIEW),
            ["t"],
        ),
    )
    create_item = {"text": SAMPLE_CREATE["name"], **SAMPLE_CREATE}
    create_item.pop("name")
    create_item["depends_on"] = [anchor]
    result = register_items(
        [create_item],
        project_id="p",
        tags=["t"],
        store=store,
    )
    assert result.failed == []
    gid = result.created[0]
    created_view = show(gid)
    for key in _CREATE_KEYS:
        if key == "depends_on":
            assert created_view[key] == [anchor]
        elif key == "tags":
            assert "field-tag" in created_view[key]
        elif key == "name":
            assert created_view[key] == SAMPLE_CREATE["name"]
        else:
            assert created_view[key] == SAMPLE_CREATE[key]

    update_changes = dict(SAMPLE_UPDATE)
    update_changes["depends_on"] = [anchor]
    updated = update(gid, update_changes)
    for key in _UPDATE_KEYS:
        if key == "depends_on":
            assert updated[key] == [anchor]
        elif key == "tags":
            assert "field-tag" in updated[key]
        else:
            assert updated[key] == SAMPLE_UPDATE[key]


def test_location_empty_string_removes_meta_line(tmp_path) -> None:
    """Refs: #9636 AC2."""
    store = LocalTaskStore(tmp_path)
    body = build_controlled_notes(objective="o", location="office")
    assert "- location: office" in body
    normalized = validate({"location": ""}, for_create=False, store=store)
    updated_body, _ = apply(body, normalized)
    assert "- location:" not in updated_body
    assert read({"body": updated_body})["location"] is None


def test_location_rejects_newline(tmp_path) -> None:
    """Refs: #9636 AC3."""
    store = LocalTaskStore(tmp_path)
    with pytest.raises(ValueError, match="invalid location"):
        validate({"location": "office\nhome"}, for_create=False, store=store)


def test_not_before_update_normalizes_to_timezone_aware_iso(tmp_path) -> None:
    """Refs: #9772 AC6."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            timezone="Asia/Tokyo",
            executor_exists=lambda _name: True,
        )
    )
    gid = store.create_task(
        "nb",
        body=build_controlled_notes(
            objective="o",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor="skill:demo",
        ),
    )
    view = update(gid, {"not_before": "2026-12-13T08:30"})
    assert view["not_before"] == "2026-12-13T08:30:00+09:00"


def test_not_before_update_rejects_unreadable_value(tmp_path) -> None:
    """Refs: #9772 AC7."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
        )
    )
    body = build_controlled_notes(
        objective="o",
        owner=OwnerType.AI,
        state=PipelineState.READY,
        flow="dag",
        executor="skill:demo",
    )
    gid = store.create_task("nb", body=body)
    before = store.get_task(gid)["body"]
    with pytest.raises(ValueError, match="invalid not_before"):
        update(gid, {"not_before": "tomorrow"})
    assert store.get_task(gid)["body"] == before


def test_not_before_empty_string_removes_meta_line(tmp_path) -> None:
    """Refs: #9772 AC8."""
    store = LocalTaskStore(tmp_path)
    set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
        )
    )
    body = build_controlled_notes(objective="o")
    body_from_field = apply(
        body,
        validate({"not_before": "2026-12-01T09:00:00+00:00"}, for_create=False, store=store),
    )[0]
    gid = store.create_task("nb", body=body_from_field)
    view = update(gid, {"not_before": ""})
    assert view["not_before"] is None
    assert "- not_before:" not in store.get_task(gid)["body"]
