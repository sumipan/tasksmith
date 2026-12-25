from dataclasses import replace

import pytest

from tasksmith.language import set_language, validate_pack
from tasksmith.language_en import EN

NEW = "reconcile.warning.ai_actor_unknown"
OLD = "reconcile.warning.secretary_token_missing"


def _pack(*, drop=(), add=None):
    messages = dict(EN.messages)
    for key in drop:
        del messages[key]
    messages.update(add or {})
    return replace(EN, messages=messages)


def test_en_has_new_key_only() -> None:
    assert EN.messages[NEW] == (
        "ai_actor_unknown: the task store returned no AI actor name; cannot detect drift"
    )
    assert OLD not in EN.messages


def test_old_key_instead_of_new_names_both() -> None:
    pack = _pack(drop=[NEW], add={OLD: "x"})
    lines = validate_pack(pack)
    assert len(lines) == 1
    assert NEW in lines[0] and OLD in lines[0]
    try:
        with pytest.raises(ValueError) as exc_info:
            set_language(pack)
        assert lines[0] in str(exc_info.value)
    finally:
        set_language(None)


def test_both_keys_is_valid() -> None:
    assert validate_pack(_pack(add={OLD: "x"})) == []


def test_neither_key() -> None:
    assert validate_pack(_pack(drop=[NEW])) == [f"missing messages.{NEW}"]


def test_extra_unused_prefix_key_is_ignored() -> None:
    assert validate_pack(_pack(add={"decompose.done_detail": "x"})) == []
