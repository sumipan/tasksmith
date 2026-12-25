import json

import pytest

from tasksmith import cli, runtime
from tasksmith.sections import (
    ALLOWED_KEYS,
    ALLOWED_TOP_LEVEL_KEYS,
    sections_config_from_mapping,
)


def _row(**extra):
    return {"id": "a", "gid": "1", "name": "A", "keywords": ["x"], **extra}


def _cfg(**top):
    return {
        "sections": [_row(), {"id": "d", "gid": "2", "name": "D", "default": True}],
        **top,
    }


def _rule_ids(raw):
    return [v.rule_id for v in sections_config_from_mapping(raw)[1]]


def test_valid_config_has_no_violations_and_default_version():
    cfg, violations = sections_config_from_mapping(_cfg())
    assert violations == []
    assert cfg is not None and cfg.version == 1


def test_version_must_be_int():
    assert _rule_ids(_cfg(version="2")) == ["sections.type_error"]
    assert _rule_ids(_cfg(version=True)) == ["sections.type_error"]


def test_unknown_top_level_key():
    key = "not_" + "".join(sorted(ALLOWED_TOP_LEVEL_KEYS))
    _, violations = sections_config_from_mapping(_cfg(**{key: 1}))
    assert [v.rule_id for v in violations] == ["sections.unknown_key"]
    assert key in violations[0].message


def test_keywords_and_patterns_type_errors():
    raw = {"sections": [_row(keywords="x"), _row(gid="3", patterns=3), {"id": "d", "default": True}]}
    assert _rule_ids(raw) == ["sections.type_error", "sections.type_error"]


@pytest.fixture
def reset_runtime():
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    yield
    runtime.set_task_store(None)
    runtime.set_human_channel(None)


def _run(tmp_path, content, capsys, *, json_out=False):
    f = tmp_path / "sections.json"
    f.write_text(json.dumps(content), encoding="utf-8")
    argv = ["--root", str(tmp_path), "section", "--sections-file", str(f), "--dry-run"]
    if json_out:
        argv.append("--json")
    code = cli.main(argv)
    return code, capsys.readouterr()


def test_cli_unknown_key_only(tmp_path, capsys, reset_runtime):
    code, out = _run(tmp_path, _cfg(projectgid="x"), capsys)
    assert code == 2
    assert "error[SECTIONS_UNKNOWN_KEY]" in out.err
    assert "Allowed:" in out.err
    for k in ALLOWED_TOP_LEVEL_KEYS | ALLOWED_KEYS:
        assert k in out.err


def test_cli_unknown_key_and_type_error(tmp_path, capsys, reset_runtime):
    code, out = _run(tmp_path, _cfg(projectgid="x", version="2"), capsys, json_out=True)
    assert code == 2
    assert "error[SECTIONS_INVALID]" in out.err
    err = json.loads(out.out)["error"]
    assert {v["rule_id"] for v in err["details"]["violations"]} == {
        "sections.unknown_key",
        "sections.type_error",
    }
    assert "Allowed:" in err["hint"]


def test_cli_type_errors_only(tmp_path, capsys, reset_runtime):
    raw = {"sections": [_row(keywords="x"), {"id": "d", "default": True}]}
    code, out = _run(tmp_path, raw, capsys)
    assert code == 2
    assert "error[SECTIONS_INVALID]" in out.err
    assert "Allowed:" not in out.err


def test_cli_missing_file_is_usage(tmp_path, capsys, reset_runtime):
    code = cli.main(
        ["--root", str(tmp_path), "section", "--sections-file", str(tmp_path / "no.json"), "--dry-run"]
    )
    assert code == 2
    assert "error[CLI_USAGE]" in capsys.readouterr().err


def test_default_must_be_bool_and_is_not_counted():
    raw = {"sections": [_row(), {"id": "d", "gid": "2", "name": "D", "default": "no"}]}
    cfg, violations = sections_config_from_mapping(raw)
    type_errors = [v for v in violations if v.rule_id == "sections.type_error"]
    assert len(type_errors) == 1
    assert type_errors[0].message.startswith("sections[1]")
    assert "default" in type_errors[0].message and "str" in type_errors[0].message
    assert cfg is not None and cfg.default_section() is None


def test_all_type_mismatches_collected_once_each():
    raw = {
        "project_gid": 5,
        "sections": [
            {"id": "a", "gid": 1, "name": ["A"], "keywords": ["x", 2]},
            {"id": "d", "default": True},
        ],
    }
    _, violations = sections_config_from_mapping(raw)
    msgs = [v.message for v in violations if v.rule_id == "sections.type_error"]
    assert len(msgs) == 4
    assert any(m.startswith("project_gid") for m in msgs)
    assert any("gid must be a string" in m for m in msgs)
    assert any("name must be a string" in m for m in msgs)
    assert any("list of strings" in m for m in msgs)


def test_cli_default_string_is_invalid(tmp_path, capsys, reset_runtime):
    raw = {"sections": [_row(), {"id": "d", "gid": "2", "default": "no"}]}
    code, out = _run(tmp_path, raw, capsys, json_out=True)
    assert code == 2
    assert "error[SECTIONS_INVALID]" in out.err
    vs = json.loads(out.out)["error"]["details"]["violations"]
    assert any(
        v["rule_id"] == "sections.type_error" and v["message"].startswith("sections[1]")
        for v in vs
    )
