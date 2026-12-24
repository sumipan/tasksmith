"""Design-doc gate checks for custom executor kinds."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tasksmith.body import build_controlled_notes, parse_sections
from tasksmith.execution import ExecutorKind
from tasksmith.gates import check_design_doc
from tasksmith.model import OwnerType
from tasksmith.settings import Settings, set_settings


@pytest.fixture
def demo_executor_kind(tmp_path):
    fake = SimpleNamespace(
        used=lambda _k: False,
        submit=lambda *_a, **_k: None,
        failure=lambda _k: None,
    )
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            executor_kinds={"demo": ExecutorKind(exists=lambda _: True, executor=fake)},
        )
    )
    try:
        yield
    finally:
        set_settings(None)


def test_custom_executor_kind_design_doc_gates(demo_executor_kind):
    body = build_controlled_notes(
        objective="Do the demo work",
        acceptance=[],
        deliverables="",
        owner=OwnerType.AI,
        flow="dag",
        executor="demo:worker",
    )
    sections = parse_sections(body)
    assert sections is not None
    sections["acceptance"] = ""
    sections["deliverables"] = ""
    violations = check_design_doc(sections, body=body)
    rule_ids = {v.rule_id for v in violations}
    assert "design_doc.ac_count" in rule_ids
    assert "design_doc.deliverable_no_location" in rule_ids