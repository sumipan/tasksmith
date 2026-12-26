from dataclasses import replace

import pytest

from tasksmith.language import set_language, validate_pack
from tasksmith.language_en import EN

NEW = "reconcile.warning.ai_actor_unknown"
OLD_KEY = "reconcile.warning.secretary_token_missing"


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
    assert OLD_KEY not in EN.messages


def test_old_key_alone_is_plain_missing() -> None:
    pack = _pack(drop=[NEW], add={OLD_KEY: "x"})
    assert validate_pack(pack) == [f"missing messages.{NEW}"]
    try:
        with pytest.raises(ValueError) as exc_info:
            set_language(pack)
        assert f"missing messages.{NEW}" in str(exc_info.value)
    finally:
        set_language(None)


def test_both_keys_is_valid() -> None:
    assert validate_pack(_pack(add={OLD_KEY: "x"})) == []


def test_neither_key() -> None:
    assert validate_pack(_pack(drop=[NEW])) == [f"missing messages.{NEW}"]


def test_extra_unused_prefix_key_is_ignored() -> None:
    assert validate_pack(_pack(add={"decompose.done_detail": "x"})) == []
