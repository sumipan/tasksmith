"""Design-document gates (Issue #7526)."""

from __future__ import annotations

from tasksmith.body import build_controlled_notes, parse_sections, update_meta_field
from tasksmith.execution import ExecutorKind
from tasksmith.gates import check_design_doc
from tasksmith.language_en import EN
from tasksmith.model import OwnerType, PipelineState
from tasksmith.sections import sections_config_from_mapping
from tasksmith.settings import Settings, set_settings


def _acceptance_sections_config():
    cfg, violations = sections_config_from_mapping(
        {
            "version": 1,
            "sections": [
                {"id": "inbox", "name": "Inbox", "default": True},
                {"id": "docs", "name": "Docs", "keywords": ["manual"]},
            ],
        }
    )
    assert cfg is not None and not violations
    return cfg


def test_check_design_doc_reports_acceptance_count_violation(tmp_path) -> None:
    """AC3: empty acceptance section yields design_doc.ac_count with language-pack message."""
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: False,
                sections=_acceptance_sections_config(),
            )
        )
        body = build_controlled_notes(
            objective="Ship it",
            owner=OwnerType.HUMAN,
            state=PipelineState.READY,
            flow="dag",
            acceptance=["a"],
        )
        body = update_meta_field(body, "section", "docs", create=True)
        sections = parse_sections(body)
        assert sections is not None
        sections["acceptance"] = ""
        violations = check_design_doc(sections)
        ac = [v for v in violations if v.rule_id == "design_doc.ac_count"]
        assert len(ac) == 1
        expected = EN.violations["design_doc.ac_count.detail"].format(min=1, max=7, count=0)
        assert ac[0].message == expected
    finally:
        set_settings(None)


def test_check_design_doc_passes_for_concrete_acceptance_with_location(tmp_path) -> None:
    """AC4: concrete acceptance with a file path passes ac_count, vague_word, and format checks."""
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: False,
                sections=_acceptance_sections_config(),
            )
        )
        body = build_controlled_notes(
            objective="Ship it",
            owner=OwnerType.HUMAN,
            state=PipelineState.READY,
            flow="dag",
            acceptance=["The report is saved at docs/report.md"],
        )
        body = update_meta_field(body, "section", "docs", create=True)
        sections = parse_sections(body)
        assert sections is not None
        violations = check_design_doc(sections, body=body)
        forbidden = {"design_doc.ac_count", "design_doc.ac_vague_word", "design_doc.format_invalid"}
        assert forbidden.isdisjoint({v.rule_id for v in violations})
    finally:
        set_settings(None)


def test_check_design_doc_reports_section_missing_for_human_parent(tmp_path) -> None:
    """Refs: #9832 AC1."""
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: False,
                sections=_acceptance_sections_config(),
            )
        )
        body = build_controlled_notes(
            objective="Parent task",
            owner=OwnerType.HUMAN,
            state=PipelineState.READY,
            flow="dag",
            acceptance=["Save output to docs/out.md"],
        )
        sections = parse_sections(body)
        assert sections is not None
        ids = {v.rule_id for v in check_design_doc(sections, body=body)}
        assert "design_doc.section_missing" in ids
    finally:
        set_settings(None)


def test_check_design_doc_ignores_missing_section_for_ai_nodes(tmp_path) -> None:
    """Refs: #9832 AC1b."""
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: True,
                sections=_acceptance_sections_config(),
            )
        )
        base = dict(
            objective="AI work",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor="skill:demo",
            acceptance=["Save output to docs/out.md"],
            deliverables="- docs/out.md",
        )
        for extra in ({}, {"section": "inbox"}):
            body = build_controlled_notes(**base)
            if extra:
                body = update_meta_field(body, "section", extra["section"], create=True)
            sections = parse_sections(body)
            assert sections is not None
            section_rules = {
                v.rule_id
                for v in check_design_doc(sections, body=body)
                if v.rule_id.startswith("design_doc.section_")
            }
            assert section_rules == set()
    finally:
        set_settings(None)


def test_executor_not_found_for_bad_form_unknown_kind_or_missing_name(tmp_path) -> None:
    """Refs: #8413 AC2."""
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda name: name == "alice",
                executor_kinds={
                    "agent": ExecutorKind(exists=lambda n: n == "alice", executor=object())  # type: ignore[arg-type]
                },
            )
        )
        base = dict(
            objective="Work",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            acceptance=["Save output to docs/out.md"],
            deliverables="- docs/out.md",
        )
        cases = [
            ("agent:bob", True),
            ("other:alice", True),
            ("alice", True),
            ("Agent:x", True),
        ]
        for executor, expect_violation in cases:
            body = build_controlled_notes(**base, executor=executor)
            sections = parse_sections(body)
            assert sections is not None
            vios = [
                v for v in check_design_doc(sections, body=body) if v.rule_id == "design_doc.executor_not_found"
            ]
            assert bool(vios) is expect_violation, executor
    finally:
        set_settings(None)


def test_relaxed_kind_skips_acceptance_and_deliverable_checks(tmp_path) -> None:
    """Refs: #8413 AC3."""
    noop = object()  # type: ignore[arg-type]
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda name: name == "demo",
                executor_kinds={
                    "agent": ExecutorKind(
                        exists=lambda n: n == "alice",
                        executor=noop,
                        relaxed_design_doc=True,
                    )
                },
            )
        )
        relaxed_body = build_controlled_notes(
            objective="Chat task",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor="agent:alice",
            acceptance=[],
            deliverables="",
        )
        skill_body = build_controlled_notes(
            objective="Strict task",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor="skill:demo",
            acceptance=["Ship it"],
            deliverables="",
        )
        relaxed_sections = parse_sections(relaxed_body)
        skill_sections = parse_sections(skill_body)
        assert relaxed_sections is not None and skill_sections is not None
        relaxed_sections["acceptance"] = ""
        skill_sections["acceptance"] = ""
        relaxed_ids = {v.rule_id for v in check_design_doc(relaxed_sections, body=relaxed_body)}
        skill_ids = {v.rule_id for v in check_design_doc(skill_sections, body=skill_body)}
        assert "design_doc.ac_count" not in relaxed_ids
        assert "design_doc.deliverable_no_location" not in relaxed_ids
        assert "design_doc.ac_count" in skill_ids
        assert "design_doc.deliverable_no_location" in skill_ids
    finally:
        set_settings(None)


def test_executor_name_passed_verbatim_to_exists(tmp_path) -> None:
    """Refs: #8413 AC4."""
    seen: list[str] = []
    try:
        set_settings(
            Settings(
                state_dir=tmp_path,
                project_id=None,
                executor_exists=lambda _n: False,
                executor_kinds={
                    "agent": ExecutorKind(
                        exists=lambda n: (seen.append(n) or True),
                        executor=object(),  # type: ignore[arg-type]
                    )
                },
            )
        )
        name = "\u540d\u524d"
        body = build_controlled_notes(
            objective="Localized name",
            owner=OwnerType.AI,
            state=PipelineState.READY,
            flow="dag",
            executor=f"agent:{name}",
            acceptance=["Save output to docs/out.md"],
            deliverables="- docs/out.md",
        )
        sections = parse_sections(body)
        assert sections is not None
        vios = check_design_doc(sections, body=body)
        assert seen == [name]
        assert not {v.rule_id for v in vios} & {
            "design_doc.executor_not_found",
            "design_doc.ac_count",
        }
    finally:
        set_settings(None)
