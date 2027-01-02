"""Shared helpers: check windows, UTC timestamps, task state."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tasksmith.body import (
    FORMAT_VERSION,
    build_controlled_notes,
    parse_meta_field,
    parse_sections,
    parse_state,
    section_items,
    serialize_sections,
    update_meta_field,
)
from tasksmith.events import utc_now_iso
from tasksmith.external import external_violations, in_window, next_window_start
from tasksmith.intake import mark_seen, seen_ids
from tasksmith.language import SECTION_IDS
from tasksmith.settings import Settings, set_settings


@pytest.fixture(autouse=True)
def _utc_settings():
    set_settings(Settings(state_dir=Path("."), project_id=None, executor_exists=lambda _: True, timezone="UTC"))
    yield
    set_settings(None)


def _at(h: int, m: int) -> datetime:
    return datetime(2026, 1, 10, h, m, tzinfo=timezone.utc)


@pytest.mark.parametrize("window", ["7:5x-09:00", "25:99-09:00", "07:00 - 09:00", "07:00", "07:00-08:00-09:00"])
def test_malformed_window_raises(window: str) -> None:
    with pytest.raises(ValueError, match="invalid check_window"):
        in_window(_at(8, 0), window)
    with pytest.raises(ValueError, match="invalid check_window"):
        next_window_start(_at(8, 0), window)
    body = update_meta_field(build_controlled_notes(objective="x"), "check_window", window, create=True)
    rules = [v.rule_id for v in external_violations(parse_sections(body))]
    assert "design_doc.external_meta_invalid" in rules


@pytest.mark.parametrize(("now", "window", "inside", "next_start"), [
    (_at(8, 0), "07:00-09:00", True, datetime(2026, 1, 11, 7, 0, tzinfo=timezone.utc)),
    (_at(6, 0), " 07:00-09:00 ", False, _at(7, 0)),
    (_at(23, 30), "22:00-02:00", True, datetime(2026, 1, 11, 22, 0, tzinfo=timezone.utc)),
    (_at(3, 0), "22:00-02:00", False, _at(22, 0)),
])
def test_valid_window(now: datetime, window: str, inside: bool, next_start: datetime) -> None:
    assert in_window(now, window) is inside
    assert next_window_start(now, window) == next_start


def test_utc_now_iso_format() -> None:
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", utc_now_iso())


def test_intake_ledger_reads_z_and_offset(tmp_path: Path) -> None:
    path = tmp_path / "intake-seen.jsonl"
    old = {"source_id": "old", "outcome": "not_registered", "task_gid": None, "at": "2026-01-01T00:00:00+00:00"}
    path.write_text(json.dumps(old) + "\n", encoding="utf-8")
    mark_seen(["new"], path=path)
    assert json.loads(path.read_text().splitlines()[-1])["at"].endswith("Z")
    assert seen_ids(path) == {"old", "new"}


def test_parse_state() -> None:
    assert parse_state(build_controlled_notes(objective="x", state="READY")) == "READY"
    assert parse_state("plain notes without sections") is None
    assert parse_state("") is None and parse_state(None) is None


def test_round_trip_body_sections_and_meta() -> None:
    texts = {
        "objective": "obj text",
        "deliverables": "- d1\n- d2",
        "procedure": "proc text",
        "judgments": "judg text",
        "draft": "draft text",
        "references": "ctx text",
    }
    meta = {
        "state": "READY",
        "owner": "HUMAN",
        "flow": "dag",
        "location": "loc-y",
        "executor": "skill:exec-z",
        "inputs": "in-a",
        "outputs": "out-b",
    }
    body = build_controlled_notes(
        objective=texts["objective"],
        deliverables=texts["deliverables"],
        procedure=texts["procedure"],
        acceptance=["a1", "a2"],
        judgments=texts["judgments"],
        draft=texts["draft"],
        context=texts["references"],
        **meta,
    )
    sections = parse_sections(body)
    assert sections is not None
    assert tuple(sections) == SECTION_IDS
    for key, value in texts.items():
        assert sections[key] == value
    assert section_items(sections["acceptance"]) == ["[ ] a1", "[ ] a2"]
    assert parse_meta_field(sections, "format") == FORMAT_VERSION
    for key, value in meta.items():
        assert parse_meta_field(sections, key) == value
    assert serialize_sections(sections) == body


def test_utc_now_iso_converts_given_time_to_utc() -> None:
    given = datetime(2030, 1, 15, 19, 0, tzinfo=timezone(timedelta(hours=9)))
    assert utc_now_iso(given) == "2030-01-15T10:00:00Z"


_TRICKY_DRAFTS = [
    ("a\n```python\ncode", "a\n```python\ncode\n```"),
    ("a\n````\ncode", "a\n````\ncode\n````"),
    ("```foo``` is the name", "```foo``` is the name"),
    ("  ```\nindented", "  ```\nindented\n```"),
    ("a\n## References\nb", "a\n\\## References\nb"),
]


@pytest.mark.parametrize(("draft", "expected"), _TRICKY_DRAFTS)
def test_round_trip_tricky_draft_keeps_sections(draft: str, expected: str) -> None:
    base = parse_sections(build_controlled_notes(objective="o", state="READY"))
    assert base is not None
    sections = dict(base)
    sections["draft"] = draft
    body = serialize_sections(sections)
    back = parse_sections(body)
    assert back is not None
    assert list(back) == list(SECTION_IDS)
    assert back["draft"] == expected
    assert parse_meta_field(back, "state") == "READY"
    assert parse_meta_field(back, "owner") == parse_meta_field(base, "owner")
    for sid in SECTION_IDS:
        if sid != "draft":
            assert back[sid] == base[sid]
    assert serialize_sections(back) == body


def test_round_trip_fence_and_heading_edits() -> None:
    base = parse_sections(build_controlled_notes(objective="o", state="READY"))
    assert base is not None
    base["draft"] = "\n\nx\n```\ncode\n\n"
    assert parse_sections(serialize_sections(base))["draft"] == "x\n```\ncode\n```"
    base["draft"] = "x\n## References\ny"
    assert parse_sections(serialize_sections(base))["draft"] == "x\n\\## References\ny"
    base["draft"] = "```\n## References\n```"
    assert parse_sections(serialize_sections(base))["draft"] == base["draft"]


def test_round_trip_crlf_section_text() -> None:
    base = parse_sections(build_controlled_notes(objective="o", state="READY"))
    assert base is not None
    base["draft"] = "a\r\nb"
    assert parse_sections(serialize_sections(base))["draft"] == "a\nb"


def test_serialize_sections_rejects_unreadable_body(monkeypatch) -> None:
    from tasksmith import body as body_mod
    from tasksmith.errors import InvalidValueError

    base = parse_sections(build_controlled_notes(objective="o", state="READY"))
    assert base is not None
    real = body_mod.parse_sections

    def changed(body):
        out = real(body)
        out["draft"] = "changed"
        return out

    monkeypatch.setattr(body_mod, "parse_sections", changed)
    with pytest.raises(InvalidValueError) as exc:
        serialize_sections(base)
    assert exc.value.hint
