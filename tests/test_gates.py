from __future__ import annotations

from tasksmith.body import build_controlled_notes, parse_sections
from tasksmith.execution import ExecutorKind
from tasksmith.gates import check_design_doc
from tasksmith.model import OwnerType
from tasksmith.settings import Settings, set_settings


def test_custom_executor_kind_design_doc_gates(tmp_path):
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            executor_kinds={"demo": ExecutorKind(exists=lambda _: True, executor=object())},
        )
    )
    try:
        body = build_controlled_notes(
            objective="Do the demo work",
            acceptance=[],
            deliverables="",
            owner=OwnerType.AI,
            flow="dag",
            executor="demo:worker",
        )
        sections = parse_sections(body)
        assert sections
        sections["acceptance"] = sections["deliverables"] = ""
        ids = {v.rule_id for v in check_design_doc(sections, body=body)}
        assert "design_doc.ac_count" in ids and "design_doc.deliverable_no_location" in ids
    finally:
        set_settings(None)
