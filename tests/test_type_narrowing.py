"""Runtime checks for isinstance-narrowed paths (mypy fixes)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from tasksmith.asana import tags as asana_tags
from tasksmith.body import build_controlled_notes, parse_sections
from tasksmith.fields import apply
from tasksmith.intake import register_items
from tasksmith.local import LocalTaskStore


def test_intake_item_without_tags(tmp_path: Path) -> None:
    store = LocalTaskStore(tmp_path)
    result = register_items(
        [{"text": "hello"}],
        project_id=None,
        tags=["batch"],
        store=store,
        dry_run=True,
    )
    assert result.created == ["hello"]


def test_intake_invalid_source_id(tmp_path: Path) -> None:
    store = LocalTaskStore(tmp_path)
    result = register_items(
        [{"text": "x", "source_id": 99}],
        project_id=None,
        tags=["batch"],
        store=store,
        use_seen=True,
        dry_run=True,
    )
    assert result.failed and result.failed[0]["error"] == "invalid source_id"


def test_apply_acceptance_and_deliverables() -> None:
    body = build_controlled_notes(objective="obj")
    updated, _ = apply(
        body,
        {
            "acceptance": "done when green",
            "deliverables": ["report.md"],
        },
    )
    sections = parse_sections(updated)
    assert sections is not None
    assert "done when green" in (sections.get("acceptance") or "")
    assert "report.md" in (sections.get("deliverables") or "")


def test_sync_index_tags_missing_tags_key() -> None:
    body = build_controlled_notes(objective="obj", state="READY")
    cache = {name: f"gid-{i}" for i, name in enumerate(asana_tags._INDEX_NAMES)}
    with patch.object(asana_tags.api, "get_task", return_value={"gid": "1"}):
        with patch.object(asana_tags.api, "add_tag_to_task") as add_tag:
            actions = asana_tags.sync_index_tags(
                "1",
                body,
                workspace_gid="ws",
                client=object(),
                index_cache=cache,
            )
    assert isinstance(actions, list)
    assert add_tag.called