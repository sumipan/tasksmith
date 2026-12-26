import json

import pytest

from tasksmith import cli, runtime


@pytest.fixture(autouse=True)
def reset_runtime():
    runtime.set_task_store(None)
    runtime.set_human_channel(None)
    yield
    runtime.set_task_store(None)
    runtime.set_human_channel(None)


def _hint_line(err: str) -> str:
    return next(line for line in err.splitlines() if "hint:" in line)


def test_intake_broken_items_json_reports_path_and_position(tmp_path, capsys):
    f = tmp_path / "items.json"
    f.write_text('{"a"', encoding="utf-8")
    code = cli.main(
        ["--root", str(tmp_path), "intake", "--items", str(f), "--tag", "x"]
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "error[CLI_USAGE]" in err
    assert str(f) in err
    assert "line 1 column" in err
    assert "JSON array" in _hint_line(err)


def test_sections_broken_json_reports_path_and_hint(tmp_path, capsys):
    f = tmp_path / "sections.json"
    f.write_text('{"a"', encoding="utf-8")
    code = cli.main(
        ["--root", str(tmp_path), "section", "--sections-file", str(f), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == 2
    assert "error[CLI_USAGE]" in err
    assert str(f) in err
    assert "line 1 column" in err
    assert "JSON object" in _hint_line(err)


def test_intake_missing_items_file_message_unchanged(tmp_path, capsys):
    f = tmp_path / "nope.json"
    code = cli.main(
        ["--root", str(tmp_path), "intake", "--items", str(f), "--tag", "x"]
    )
    assert code == 2
    assert f"items file not found: {f}" in capsys.readouterr().err


def test_sections_missing_file_message_unchanged(tmp_path, capsys):
    f = tmp_path / "nope.json"
    code = cli.main(
        ["--root", str(tmp_path), "section", "--sections-file", str(f), "--dry-run"]
    )
    assert code == 2
    err = capsys.readouterr().err
    assert f"sections file not found: {f}" in err
    assert "--sections-file" in err


def _intake(tmp_path, items, *extra):
    f = tmp_path / "items.json"
    f.write_text(json.dumps(items), encoding="utf-8")
    return cli.main(
        ["--root", str(tmp_path), "intake", "--items", str(f), "--tag", "x", *extra]
    )


def test_intake_failed_item_without_text_prints_failed_line(tmp_path, capsys):
    code = _intake(tmp_path, [{"name": "only a name"}])
    cap = capsys.readouterr()
    assert code == 1
    assert cap.out == "created=0 skipped=0 failed=1\n"
    lines = [ln for ln in cap.err.splitlines() if ln.startswith("failed:")]
    assert len(lines) == 1
    assert "(no text)" in lines[0]
    assert "text must be a string" in lines[0]


def test_intake_failed_item_line_has_text_and_reason(tmp_path, capsys):
    code = _intake(tmp_path, [{"text": "hello", "register": "yes"}])
    err = capsys.readouterr().err
    assert code == 1
    line = next(ln for ln in err.splitlines() if ln.startswith("failed:"))
    assert "hello" in line
    assert "register must be a boolean" in line


def test_intake_json_has_no_failed_lines_on_stderr(tmp_path, capsys):
    code = _intake(tmp_path, [{"name": "only a name"}], "--json")
    cap = capsys.readouterr()
    assert code == 1
    assert cap.err == ""
    payload = json.loads(cap.out)
    assert {"created", "skipped", "failed"} <= set(payload)
    assert payload["failed"][0]["error"] == "text must be a string"


def test_intake_non_utf8_items_file_is_usage_error(tmp_path, capsys):
    f = tmp_path / "items.json"
    f.write_bytes(b"\xff\xfe[]")
    code = cli.main(
        ["--root", str(tmp_path), "intake", "--items", str(f), "--tag", "x"]
    )
    err = capsys.readouterr().err
    assert code == 2
    assert err.startswith("error[CLI_USAGE]:")
    assert str(f) in err
    hint = _hint_line(err)
    assert "UTF-8" in hint
    assert "JSON array" in hint


def test_sections_non_utf8_file_is_usage_error(tmp_path, capsys):
    f = tmp_path / "sections.json"
    f.write_bytes(b"\xff\xfe[]")
    code = cli.main(
        ["--root", str(tmp_path), "section", "--sections-file", str(f), "--dry-run"]
    )
    err = capsys.readouterr().err
    assert code == 2
    assert err.startswith("error[CLI_USAGE]:")
    assert str(f) in err
    hint = _hint_line(err)
    assert "UTF-8" in hint
    assert "JSON object" in hint
