"""Rules of ``classify_section`` and counts of ``evaluate_classification``."""

from __future__ import annotations

import pytest

from tasksmith.sections import SectionsConfig, classify_section, evaluate_classification, sections_config_from_mapping


@pytest.fixture
def config() -> SectionsConfig:
    cfg, violations = sections_config_from_mapping(
        {
            "version": 1,
            "project_gid": "p1",
            "sections": [
                {"id": "inbox", "gid": "g-inbox", "name": "Inbox", "default": True, "keywords": ["inbox"]},
                {"id": "docs", "gid": "g-docs", "name": "Documentation", "keywords": ["docs"]},
                {"id": "bugs", "gid": "g-bugs", "name": "Bug Fixes", "patterns": ["\\bfix(es)?\\b"]},
            ],
        }
    )
    assert violations == []
    assert cfg is not None
    return cfg


def test_keyword_match_in_name_or_objective_is_case_insensitive(config) -> None:
    assert classify_section("Update DOCS", "", config=config) == "docs"
    assert classify_section("Task", "refresh the Docs site", config=config) == "docs"


def test_pattern_match(config) -> None:
    assert classify_section("Fixes for login", "", config=config) == "bugs"


def test_no_match_is_none(config) -> None:
    assert classify_section("Plan offsite", "book a venue", config=config) is None


def test_two_matching_lanes_is_none(config) -> None:
    assert classify_section("fix docs", "", config=config) is None


def test_default_lane_keywords_are_ignored(config) -> None:
    assert classify_section("check inbox", "", config=config) is None


def test_explicit_by_name_or_id(config) -> None:
    assert classify_section("x", "", explicit="Bug Fixes", config=config) == "bugs"
    assert classify_section("x", "", explicit="docs", config=config) == "docs"


def test_unknown_explicit_is_none_even_when_keywords_match(config) -> None:
    assert classify_section("update docs", "", explicit="nope", config=config) is None


def test_parent_section_is_normalized(config) -> None:
    assert classify_section("update docs", "", parent_section="Bug Fixes", config=config) == "bugs"


def test_unknown_parent_section_falls_back_to_keywords(config) -> None:
    assert classify_section("update docs", "", parent_section="nope", config=config) == "docs"


def test_evaluate_classification_counts(config) -> None:
    tasks = [
        {"name": "update docs", "body": "", "current_section_gid": "g-docs"},
        {"name": "fix crash", "body": "", "current_section_gid": "g-docs"},
        {"name": "plan offsite", "body": "", "current_section_gid": "g-docs"},
        {"name": "update docs", "body": "", "current_section_gid": "g-inbox"},
    ]

    result = evaluate_classification(tasks, config=config)

    assert result["total"] == 3
    assert result["wrong"] == 1
    assert result["by_section"] == {"Documentation": {"matched": 1, "mismatched": 1, "no_match": 1}}
    assert result["error_rate"] == round(1 / 3, 4)
