"""Convention: controlled bodies and check_at round-trip through store and parsers."""

from __future__ import annotations

from datetime import UTC, datetime

from tasksmith import LocalTaskStore
from tasksmith.body import (
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    section_items,
    serialize_sections,
)
from tasksmith.external import format_check_at, parse_check_at
from tasksmith.model import OwnerType, PipelineState
from tasksmith.settings import Settings, set_settings


def test_round_trip_controlled_body(tmp_path) -> None:
    """Refs #9831 AC3 — LocalTaskStore preserves meta, acceptance items, and body bytes."""
    draft = "```python\n## Objective\nprint('hi')\n```"
    body = build_controlled_notes(
        objective="Round-trip objective",
        draft=draft,
        owner=OwnerType.HUMAN,
        state=PipelineState.READY,
        flow="dag",
        executor="demo",
        acceptance=["first"],
    )
    store_a = LocalTaskStore(tmp_path)
    gid = store_a.create_task("Round-trip", body=body)

    store_b = LocalTaskStore(tmp_path)
    stored = store_b.get_task(gid)
    read_body = stored["body"]
    sections = parse_sections(read_body)
    assert sections is not None
    assert parse_meta_field(sections, "owner") == "HUMAN"
    assert parse_meta_field(sections, "state") == "READY"
    assert parse_meta_field(sections, "flow") == "dag"
    assert parse_meta_field(sections, "executor") == "demo"
    assert section_items(sections.get("acceptance")) == ["[ ] first"]
    assert serialize_sections(parse_sections(read_body) or {}) == read_body
    assert read_body == body


def test_round_trip_check_at(tmp_path) -> None:
    """Refs #9831 AC8 — Asia/Tokyo settings parse check_at without dropping UTC offset."""
    set_settings(
        Settings(
            state_dir=tmp_path / "state",
            project_id=None,
            executor_exists=lambda _name: True,
            timezone="Asia/Tokyo",
        )
    )
    try:
        src = datetime(2026, 11, 21, 20, 5, 42, tzinfo=UTC)
        text = format_check_at(src)
        parsed = parse_check_at(text)
        expected = datetime(2026, 11, 21, 20, 5, 0, tzinfo=UTC)
        assert parsed == expected
    finally:
        set_settings(None)
