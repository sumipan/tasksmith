from __future__ import annotations

from datetime import date

import pytest
from jsonschema import Draft202012Validator

import tasksmith.human
import tasksmith.model
from tasksmith.human import collect_human_reply_violations
from tasksmith.language_en import EN
from tasksmith.model import HUMAN_DECISIONS, HUMAN_REPLY_KEYS
from tasksmith.schemas import get_schema

TODAY = date(2030, 1, 1)
CHOICES = ["A", "B"]

BAD_REPLIES = [
    {"decision": "maybe"},
    {"decision": "defer"},
    {"decision": "defer", "due_on": ""},
    {"decision": "replan", "due_on": "2999-12-31"},
    {"decision": "replan", "due_on": "2999-12-31", "cascade": "yes"},
]


def _validator() -> Draft202012Validator:
    return Draft202012Validator(get_schema("human-reply"))


def test_schema_is_valid():
    Draft202012Validator.check_schema(get_schema("human-reply"))


@pytest.mark.parametrize("example", get_schema("human-reply")["examples"])
def test_examples_pass_schema_and_check(example):
    assert list(_validator().iter_errors(example)) == []
    assert collect_human_reply_violations(example, choices=CHOICES, today=TODAY) == []


@pytest.mark.parametrize("reply", BAD_REPLIES)
def test_rejections(reply):
    assert not _validator().is_valid(reply)
    assert collect_human_reply_violations(reply, choices=CHOICES, today=TODAY)


def test_constant_parity():
    schema = get_schema("human-reply")
    assert list(schema["properties"]) == list(HUMAN_REPLY_KEYS)
    assert schema["properties"]["decision"]["enum"] == list(HUMAN_DECISIONS)
    assert tasksmith.human.HUMAN_DECISIONS is tasksmith.model.HUMAN_DECISIONS


def test_prompt_and_message_name_the_constants():
    prompt = EN.prompts["human_reply.prompt"]
    message = EN.violations["human_reply.decision_invalid"]
    for decision in HUMAN_DECISIONS:
        assert decision in prompt
        assert decision in message
    for key in HUMAN_REPLY_KEYS:
        assert f'"{key}"' in prompt
