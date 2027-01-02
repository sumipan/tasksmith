import ast
import importlib.util
import re
from dataclasses import replace
from pathlib import Path

import pytest

from tasksmith.language import set_language, validate_pack
from tasksmith.language_en import EN
from tasksmith.model import HUMAN_DECISIONS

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


def test_pack_with_removed_keys_still_valid_and_installable() -> None:
    messages = {
        **EN.messages,
        "elaborate.audit_detail": "x",
        "judgment_replace.decided_plain": "x",
    }
    violations = {
        **EN.violations,
        "design.engine_error": "x",
        "design.json_missing": "x",
        "design_doc.content.executor_invalid": "x",
        "elaborate.acceptance_criteria": "x",
        "elaborate.deliverables": "x",
        "elaborate.executor_missing": "x",
        "elaborate.procedure": "x",
    }
    pack = replace(EN, messages=messages, violations=violations)
    assert validate_pack(pack) == []
    try:
        set_language(pack)
    finally:
        set_language(None)


def _wl(**kw):
    return replace(EN, word_lists={**EN.word_lists, **kw})


def test_empty_word_list_rejected() -> None:
    from tasksmith.errors import InvalidValueError
    from tasksmith.language import language

    pack = _wl(ac_vague=())
    expected = ["word_lists.ac_vague is empty; for example: 'works correctly', 'appropriately'"]
    assert validate_pack(pack) == expected
    with pytest.raises(InvalidValueError):
        set_language(pack)
    assert language() is EN


@pytest.mark.parametrize(
    ("pack", "prefix"),
    [
        (_wl(ac_vague=("ok", "")), "word_lists.ac_vague is empty; for example: "),
        (_wl(recommend="recommend"), "word_lists.recommend is empty; for example: "),
        (
            replace(EN, prompts={**EN.prompts, next(iter(EN.prompts)): ""}),
            f"prompts.{next(iter(EN.prompts))} is empty; for example: ",
        ),
        (
            replace(EN, messages={**EN.messages, next(iter(EN.messages)): ""}),
            f"messages.{next(iter(EN.messages))} is empty; for example: ",
        ),
        (
            replace(EN, violations={**EN.violations, next(iter(EN.violations)): ""}),
            f"violations.{next(iter(EN.violations))} is empty; for example: ",
        ),
    ],
)
def test_invalid_values_one_line(pack, prefix) -> None:
    from tasksmith.errors import InvalidValueError

    lines = validate_pack(pack)
    assert len(lines) == 1
    assert lines[0].startswith(prefix)
    assert len(lines[0]) > len(prefix)
    with pytest.raises(InvalidValueError):
        set_language(pack)


def test_valid_packs_accepted() -> None:
    assert validate_pack(EN) == []
    assert validate_pack(_wl(choice_label_lead=(" ",))) == []
    assert validate_pack(_wl(ac_vague=("vague",), colons=(":", "\uff1a"))) == []


def test_long_example_is_one_line() -> None:
    key = max(EN.prompts, key=lambda k: len(EN.prompts[k]))
    assert "\n" in EN.prompts[key] or len(EN.prompts[key]) > 60
    (line,) = validate_pack(replace(EN, prompts={**EN.prompts, key: ""}))
    example = line.split("for example: ", 1)[1]
    assert "\n" not in example
    assert example.endswith("...")


def test_prompt_decision_words_match_human_decisions():
    match = re.search(r'"decision": "([^"]+)"', EN.prompts["human_reply.prompt"])
    assert match is not None
    words = match.group(1).split("|")
    assert set(words) == set(HUMAN_DECISIONS)
    assert len(words) == len(HUMAN_DECISIONS)


def test_decisions_module_removed():
    assert importlib.util.find_spec("tasksmith._decisions") is None


def test_human_decisions_defined_only_in_model():
    import tasksmith
    import tasksmith.language_en as language_en
    import tasksmith.model as model

    root = Path(tasksmith.__file__).parent
    found = set()
    for path in root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, ast.AnnAssign):
                targets = [node.target]
            else:
                continue
            if any(isinstance(t, ast.Name) and t.id == "HUMAN_DECISIONS" for t in targets):
                found.add(path.name)
    assert found == {"model.py"}
    assert language_en.HUMAN_DECISIONS is model.HUMAN_DECISIONS


def test_pack_with_old_prompt_and_option_texts_is_valid_and_installable() -> None:
    old_prompt = EN.prompts["human_reply.prompt"].replace("Today: {today}\n", "")
    old_prompt = old_prompt.split("Reminder options", 1)[0] + "Objective:" + old_prompt.split("Objective:", 1)[1]
    assert "{today}" not in old_prompt and "{reminder_options}" not in old_prompt
    pack = replace(
        EN,
        messages={
            **EN.messages,
            "remind.option_a": "A: handle today",
            "remind.option_b": "B: defer to {b_date}",
            "remind.option_c": "C: defer to {c_date}",
            "remind.option_d": "D: withdraw",
        },
        prompts={**EN.prompts, "human_reply.prompt": old_prompt},
    )
    assert validate_pack(pack) == []
    try:
        set_language(pack)
    finally:
        set_language(None)
