"""Value checks in the body writers, control_problem and heading escape."""

import pytest

from tasksmith.body import (
    build_controlled_notes,
    control_problem,
    parse_sections,
    serialize_sections,
    set_start_on,
    update_meta_field,
)
from tasksmith.errors import InvalidValueError
from tasksmith.gates import check_design_doc
from tasksmith.language import SECTION_IDS
from tasksmith.model import PipelineState
from tasksmith.settings import Settings, set_settings


def _body() -> str:
    return build_controlled_notes(objective="x")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"owner": "HUMNA"},
        {"state": "REDAY"},
        {"flow": "flat"},
        {"executor": "not an executor"},
    ],
)
def test_builder_refuses_bad_values(kwargs):
    with pytest.raises(InvalidValueError):
        build_controlled_notes(objective="x", **kwargs)


def test_hint_lists_usable_values():
    with pytest.raises(InvalidValueError) as err:
        build_controlled_notes(objective="x", owner="HUMNA")
    assert "AI, HUMAN, EXTERNAL" in err.value.hint


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("state", "REDAY"),
        ("owner", "HUMNA"),
        ("start_on", "tomorrow"),
        ("start_on", "2026-02-30"),
        ("not_before", "garbage"),
    ],
)
def test_update_refuses_bad_values(key, value):
    with pytest.raises(InvalidValueError):
        update_meta_field(_body(), key, value, create=True)


def test_set_start_on_checks_and_removes():
    with pytest.raises(InvalidValueError):
        set_start_on(_body(), "2026-02-30")
    body = set_start_on(_body(), "2026-02-28")
    assert "start_on: 2026-02-28" in body
    assert "start_on" not in set_start_on(body, None)


def test_accepted_values():
    body = build_controlled_notes(
        objective="x", state=PipelineState.DONE, owner="EXTERNAL"
    )
    assert "- state: DONE" in body
    assert build_controlled_notes(objective="x", state="DONE")
    assert "my_key: anything" in update_meta_field(_body(), "my_key", "anything", create=True)
    assert update_meta_field(_body(), "executor", "")


def test_repair_one_key_at_a_time():
    bad_state = _body().replace("- state: REVIEW", "- state: REDAY")
    assert "owner: HUMAN" in update_meta_field(bad_state, "owner", "HUMAN")
    bad_owner = _body().replace("- owner: AI", "- owner: HUMNA")
    assert "state: READY" in update_meta_field(bad_owner, "state", "READY")


def test_control_problem():
    assert control_problem(parse_sections(_body())) is None
    bad = _body().replace("- owner: AI", "- owner: HUMNA")
    text = control_problem(parse_sections(bad))
    assert text is not None
    assert "owner" in text and "HUMNA" in text and "AI, HUMAN, EXTERNAL" in text


def test_heading_line_is_escaped_and_stable():
    body = build_controlled_notes(objective="a\n## References\nb", procedure="## Objective")
    sections = parse_sections(body)
    assert sections is not None and tuple(sections) == SECTION_IDS
    assert "## References" in sections["objective"]
    assert serialize_sections(sections) == body
    assert parse_sections(serialize_sections(sections)) == sections


def test_fenced_heading_is_left_alone():
    body = build_controlled_notes(objective="x", procedure="```\n## References\n```")
    sections = parse_sections(body)
    assert sections is not None
    assert sections["procedure"] == "```\n## References\n```"


def test_open_decisions_in_objective_is_not_a_judgment(tmp_path):
    from tasksmith.language import language

    heading = language().headings["judgments"]
    body = build_controlled_notes(objective=f"a\n## {heading}\nb")
    sections = parse_sections(body)
    set_settings(Settings(state_dir=tmp_path / "state", project_id=None, executor_exists=lambda *_: True, timezone="UTC"))
    try:
        violations = check_design_doc(sections, body=body, is_subtask=False)
    finally:
        set_settings(None)
    assert all(v.rule_id != "design_doc.judgment_in_objective" for v in violations)


@pytest.mark.parametrize(
    "value", ["2026-02-30T09:00", "2026-01-31T25:99"]
)
def test_not_before_rejects_what_parse_check_at_rejects(value):
    with pytest.raises(InvalidValueError):
        update_meta_field(_body(), "not_before", value, create=True)


@pytest.mark.parametrize(
    "value", ["2026-01-31T09:00:00.500000+00:00", "2026-01-31T09:00+0900"]
)
def test_not_before_accepts_what_parse_check_at_accepts(value):
    from tasksmith.external import parse_check_at

    parse_check_at(value)
    update_meta_field(_body(), "not_before", value, create=True)
