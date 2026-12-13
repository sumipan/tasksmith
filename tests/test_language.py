"""Language pack installation (Issue #7526)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tasksmith.language import language, set_language, validate_pack
from tasksmith.language_en import EN


def test_language_defaults_to_en_and_resets_after_custom_pack() -> None:
    """AC5: default EN; custom pack replaces it; None restores EN."""
    set_language(None)
    assert language() is EN

    other = replace(EN, meta_tip="custom tip")
    set_language(other)
    assert language() is other

    set_language(None)
    assert language() is EN


def test_validate_pack_reports_missing_key_and_unknown_placeholder() -> None:
    """Refs: #8675 AC1."""
    missing_key = "digest.title"
    trimmed_messages = {
        key: value for key, value in EN.messages.items() if key != missing_key
    }
    pack_missing = replace(EN, messages=trimmed_messages)
    missing_lines = validate_pack(pack_missing)
    assert len(missing_lines) == 1
    assert missing_key in missing_lines[0]

    bad_messages = dict(EN.messages)
    bad_messages["drift.notes_changed_by_non_ai"] = (
        bad_messages["drift.notes_changed_by_non_ai"].replace("{name}", "{who}")
    )
    pack_placeholder = replace(EN, messages=bad_messages)
    placeholder_lines = validate_pack(pack_placeholder)
    assert len(placeholder_lines) == 1
    line = placeholder_lines[0]
    assert "drift.notes_changed_by_non_ai" in line
    assert "who" in line
    assert "name" in line

    assert validate_pack(EN) == []


def test_set_language_accepts_pack_with_key_absent_from_en() -> None:
    """Refs: #9833 AC2 — host packs may carry keys not present in the built-in EN pack."""
    set_language(None)
    extra_key = "host.retired_message"
    assert extra_key not in EN.messages

    extended_messages = dict(EN.messages)
    extended_messages[extra_key] = "retired host-only string"
    extended = replace(EN, messages=extended_messages)

    set_language(extended)
    assert language() is extended

    set_language(None)
    assert language() is EN


def test_set_language_rejects_invalid_pack_and_keeps_previous() -> None:
    """Refs: #8675 AC2."""
    set_language(None)
    assert language() is EN

    custom = replace(EN, meta_tip="custom tip retained")
    set_language(custom)
    assert language() is custom

    missing_key = "digest.title"
    invalid = replace(
        EN,
        messages={k: v for k, v in EN.messages.items() if k != missing_key},
    )
    with pytest.raises(ValueError, match=missing_key):
        set_language(invalid)
    assert language() is custom


def test_en_pack_has_no_key_placeholder_strings() -> None:
    """Built-in EN strings are translated; no ``(<key>)`` message placeholders remain."""

    def bad(mapping: dict[str, str]) -> list[str]:
        return [key for key, value in mapping.items() if value == f"({key})"]

    assert not bad(dict(EN.messages))
    assert not bad(dict(EN.violations))
    assert not bad(dict(EN.prompts))
