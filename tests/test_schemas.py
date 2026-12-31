from __future__ import annotations

import copy
import json
from datetime import date

import pytest
from jsonschema import Draft202012Validator

from tasksmith import cli, mcp
from tasksmith.human import collect_human_reply_violations
from tasksmith.intake import _KNOWN_ITEM_KEYS, register_items
from tasksmith.local import LocalTaskStore
from tasksmith.schemas import SCHEMA_NAMES, get_schema
from tasksmith.sections import ALLOWED_KEYS, ALLOWED_TOP_LEVEL_KEYS, sections_config_from_mapping
from tasksmith.settings import SETTINGS_FILE_KEYS, InvalidSettingsError, Settings, set_settings, settings_from_mapping


@pytest.fixture
def installed(tmp_path):
    set_settings(
        Settings(
            state_dir=tmp_path / ".tasks" / "state",
            project_id=None,
            executor_exists=lambda _: True,
        )
    )
    yield tmp_path
    set_settings(None)


def _validator(name):
    return Draft202012Validator(get_schema(name))


def _register(items, tmp_path):
    return register_items(
        items,
        project_id=None,
        tags=["x"],
        store=LocalTaskStore(tmp_path),
        seen_path=tmp_path / "seen.jsonl",
        dry_run=True,
    )


def test_schema_list(capsys):
    assert cli.main(["schema", "list"]) == 0
    assert capsys.readouterr().out.split() == list(SCHEMA_NAMES)
    assert cli.main(["schema", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed == list(SCHEMA_NAMES)
    assert "human-reply" in listed
    assert {"intake-items", "sections", "settings"} <= set(listed)


@pytest.mark.parametrize("name", SCHEMA_NAMES)
def test_schema_show(name, capsys):
    assert cli.main(["schema", "show", name]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == get_schema(name)
    Draft202012Validator.check_schema(printed)
    assert cli.main(["schema", "show", name, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == printed


def test_unknown_schema(capsys):
    assert cli.main(["schema", "show", "nope", "--json"]) == 1
    err = json.loads(capsys.readouterr().out)["error"]
    assert err["code"] == "INVALID_VALUE"
    assert "intake-items" in err["hint"] and "sections" in err["hint"] and "settings" in err["hint"]


def test_help_lists_schema(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "schema" in capsys.readouterr().out


def test_examples_valid(installed, tmp_path):
    for name in SCHEMA_NAMES:
        examples = get_schema(name)["examples"]
        assert examples
        for example in examples:
            assert list(_validator(name).iter_errors(example)) == []
            if name == "sections":
                _, violations = sections_config_from_mapping(example)
                assert violations == []
            elif name == "human-reply":
                assert collect_human_reply_violations(example, choices=["A", "B"], today=date(2030, 1, 1)) == []
            elif name == "settings":
                settings_from_mapping(example, executor_exists=lambda _: True, base_dir=tmp_path)
            else:
                assert _register(example, installed).failed == []


def _sec(**kw):
    base = {"id": "a", "gid": "1", "name": "A", "keywords": ["k"]}
    base.update(kw)
    return base


_DEFAULT = {"id": "d", "gid": "2", "name": "D", "default": True}

BAD_SECTIONS = [
    {"version": 1},
    {"version": "1", "sections": [_sec(), _DEFAULT]},
    {"extra": 1, "sections": [_sec(), _DEFAULT]},
    {"sections": [_sec(extra=1), _DEFAULT]},
    {"sections": [_sec(), _DEFAULT, dict(_DEFAULT, gid="3")]},
    {"sections": [_sec(keywords=[]), _DEFAULT]},
    {"sections": [{"id": "a", "gid": "1", "name": "A"}, _DEFAULT]},
]


@pytest.mark.parametrize("raw", BAD_SECTIONS)
def test_sections_rejections(raw):
    _, violations = sections_config_from_mapping(copy.deepcopy(raw))
    assert violations
    assert not _validator("sections").is_valid(raw)


BAD_ITEMS = [
    [{"name": "no text"}],
    [{"text": 1}],
    [{"text": "a", "nope": 1}],
    [{"text": "a", "register": "yes"}],
]


@pytest.mark.parametrize("items", BAD_ITEMS)
def test_intake_rejections(items, installed):
    assert _register(copy.deepcopy(items), installed).failed
    assert not _validator("intake-items").is_valid(items)


BAD_SETTINGS = [
    {"state_dir": "s", "remind_after_hours": "24"},
    {"state_dir": "s", "timezon": "UTC"},
    {"state_dir": "s", "project_id": 1},
    {"state_dir": "s", "quiet_hours": ["25:00", "08:00"]},
    {"state_dir": "s", "digest_at": "9am"},
    {"state_dir": "s", "review_daily_cap": True},
    {"state_dir": ""},
]


@pytest.mark.parametrize("raw", BAD_SETTINGS)
def test_settings_rejections(raw):
    with pytest.raises(InvalidSettingsError) as info:
        settings_from_mapping(copy.deepcopy(raw), executor_exists=lambda _: True)
    assert info.value.code == "INVALID_SETTINGS"
    assert not _validator("settings").is_valid(raw)


def test_key_parity():
    props = get_schema("settings")
    assert list(props["properties"]) == list(SETTINGS_FILE_KEYS)
    assert props["additionalProperties"] is False
    sections = get_schema("sections")
    assert set(sections["properties"]) == ALLOWED_TOP_LEVEL_KEYS
    assert set(sections["properties"]["sections"]["items"]["properties"]) == ALLOWED_KEYS
    intake = get_schema("intake-items")
    assert set(intake["items"]["properties"]) == _KNOWN_ITEM_KEYS
    create = next(t for t in mcp._tool_definitions() if t["name"] == "tasksmith_create")
    item = create["inputSchema"]["properties"]["items"]["items"]
    assert set(item["properties"]) == _KNOWN_ITEM_KEYS - {"name"}
    assert item["additionalProperties"] is False
