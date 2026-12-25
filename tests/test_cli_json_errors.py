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
    assert f"sections file not found: {f}" in capsys.readouterr().err
