from __future__ import annotations

import pytest

from tasksmith._dates import DATE_PATTERN, DATE_RE
from tasksmith.schemas import get_schema


def _patterns(node: object) -> list[str]:
    found: list[str] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "pattern":
                found.append(value)
            else:
                found.extend(_patterns(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_patterns(item))
    return found


def test_matches_iso_date() -> None:
    assert DATE_RE.match("2026-01-02")


@pytest.mark.parametrize("value", ["2026-1-2", "2026-01-02T00:00", ""])
def test_rejects_non_dates(value: str) -> None:
    assert not DATE_RE.match(value)


def test_schema_patterns_are_date_pattern() -> None:
    for name in ("intake-items", "human-reply"):
        patterns = _patterns(get_schema(name))
        assert patterns
        assert all(p == DATE_PATTERN == r"^\d{4}-\d{2}-\d{2}$" for p in patterns)
