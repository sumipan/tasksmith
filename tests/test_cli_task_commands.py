"""CLI task commands: output, exit code and the effect on the task store."""

import json

import pytest

from tasksmith import cli, execution, runtime, settings


@pytest.fixture(autouse=True)
def clean_globals(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)

    def reset():
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        settings.set_settings(None)
        execution.set_thinker(None)
        execution.set_executor(None)

    reset()
    yield
    reset()


def run(tmp_path, capsys, *argv):
    code = cli.main(["--root", str(tmp_path), *argv])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def run_json(tmp_path, capsys, *argv):
    code, out, err = run(tmp_path, capsys, *argv, "--json")
    assert code == 0, err
    return json.loads(out)


def add(tmp_path, capsys, name, *extra, tag="t"):
    payload = run_json(tmp_path, capsys, "add", "--name", name, "--tag", tag, *extra)
    return payload["created"][0]["gid"]


def show(tmp_path, capsys, gid):
    return run_json(tmp_path, capsys, "show", gid)


def all_tasks(tmp_path, capsys):
    return run_json(tmp_path, capsys, "list", "--status", "all")


# --- write commands -------------------------------------------------------


def test_add_creates_review_task_and_prints_result_payload(tmp_path, capsys):
    payload = run_json(
        tmp_path, capsys, "add", "--name", "write docs", "--tag", "docs", "--due", "2030-01-02"
    )
    assert set(payload) >= {"created", "skipped", "failed"}
    created = payload["created"][0]
    assert created["name"] == "write docs"
    assert created["state"] == "REVIEW"
    task = show(tmp_path, capsys, created["gid"])
    assert task["name"] == "write docs"
    assert task["tags"] == ["docs"]
    assert task["due_on"] == "2030-01-02"


def test_add_text_output_reports_gid(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys, "add", "--name", "plain", "--tag", "t")
    assert code == 0
    gid = all_tasks(tmp_path, capsys)[0]["gid"]
    assert gid in out


def test_add_dry_run_writes_nothing(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys, "add", "--name", "ghost", "--tag", "t", "--dry-run")
    assert code == 0
    assert "ghost" in out
    assert all_tasks(tmp_path, capsys) == []


def test_add_rejects_dedicated_field_in_set(tmp_path, capsys):
    code, _, err = run(tmp_path, capsys, "add", "--name", "x", "--tag", "t", "--set", "name=y")
    assert code == 2
    assert "error[CLI_USAGE]" in err


def test_update_set_applies_change(tmp_path, capsys):
    gid = add(tmp_path, capsys, "before")
    data = run_json(tmp_path, capsys, "update", gid, "--set", "name=after")
    assert data["gid"] == gid
    assert data["name"] == "after"
    assert show(tmp_path, capsys, gid)["name"] == "after"


def test_add_human_task_with_flow_dag(tmp_path, capsys):
    gid = add(tmp_path, capsys, "human step", "--set", "owner=HUMAN", "--set", "flow=dag")
    task = show(tmp_path, capsys, gid)
    assert task["owner"] == "HUMAN"
    assert task["flow"] == "dag"


def test_update_set_flow_changes_human_task(tmp_path, capsys):
    gid = add(tmp_path, capsys, "human step", "--set", "owner=HUMAN")
    assert show(tmp_path, capsys, gid)["flow"] == "personal"
    run_json(tmp_path, capsys, "update", gid, "--set", "flow=dag")
    assert show(tmp_path, capsys, gid)["flow"] == "dag"


def test_update_tags_and_due(tmp_path, capsys):
    gid = add(tmp_path, capsys, "tagged")
    code, _, _ = run(
        tmp_path, capsys, "update", gid, "--add-tag", "extra", "--remove-tag", "t", "--due", "2031-05-06"
    )
    assert code == 0
    task = show(tmp_path, capsys, gid)
    assert task["tags"] == ["extra"]
    assert task["due_on"] == "2031-05-06"


def test_update_dry_run_leaves_store_unchanged(tmp_path, capsys):
    gid = add(tmp_path, capsys, "keep")
    payload = run_json(tmp_path, capsys, "update", gid, "--set", "name=changed", "--dry-run")
    assert payload["dry_run"] is True
    assert payload["gid"] == gid
    assert show(tmp_path, capsys, gid)["name"] == "keep"
    code, out, _ = run(tmp_path, capsys, "update", gid, "--set", "name=changed", "--dry-run")
    assert code == 0 and gid in out
    assert show(tmp_path, capsys, gid)["name"] == "keep"


@pytest.mark.parametrize("spec", ["name", "tags=a,b"])
def test_update_rejects_bad_set(tmp_path, capsys, spec):
    gid = add(tmp_path, capsys, "x")
    code, _, err = run(tmp_path, capsys, "update", gid, "--set", spec)
    assert code == 2
    assert "error[CLI_USAGE]" in err
    assert show(tmp_path, capsys, gid)["tags"] == ["t"]


def test_update_without_change_is_usage_error(tmp_path, capsys):
    gid = add(tmp_path, capsys, "x")
    code, _, err = run(tmp_path, capsys, "update", gid)
    assert code == 2
    assert "error[CLI_USAGE]" in err


def test_approve_moves_task_to_ready(tmp_path, capsys):
    gid = add(tmp_path, capsys, "approve me")
    data = run_json(tmp_path, capsys, "approve", gid, "--note", "fine")
    assert data["gid"] == gid
    assert data["state"] == "READY"
    assert show(tmp_path, capsys, gid)["state"] == "READY"


def test_done_marks_task_done_and_completed(tmp_path, capsys):
    gid = add(tmp_path, capsys, "finish me")
    data = run_json(tmp_path, capsys, "done", gid)
    assert data["state"] == "DONE"
    assert data["completed"] is True
    assert show(tmp_path, capsys, gid)["state"] == "DONE"
    assert [t["gid"] for t in run_json(tmp_path, capsys, "list")] == []


def test_cancel_marks_task_cancelled(tmp_path, capsys):
    gid = add(tmp_path, capsys, "drop me")
    data = run_json(tmp_path, capsys, "cancel", gid)
    assert data["state"] == "CANCELLED"
    assert show(tmp_path, capsys, gid)["state"] == "CANCELLED"


def test_state_commands_text_output(tmp_path, capsys):
    gid = add(tmp_path, capsys, "text")
    code, out, _ = run(tmp_path, capsys, "approve", gid)
    assert code == 0 and out.split() == [gid, "READY"]


@pytest.mark.parametrize("command", ["done", "cancel", "approve"])
def test_state_commands_dry_run_leave_store_unchanged(tmp_path, capsys, command):
    gid = add(tmp_path, capsys, "dry")
    payload = run_json(tmp_path, capsys, command, gid, "--dry-run")
    assert payload == {"dry_run": True, "gid": gid, "command": command}
    code, out, _ = run(tmp_path, capsys, command, gid, "--dry-run")
    assert code == 0 and gid in out
    assert show(tmp_path, capsys, gid)["state"] == "REVIEW"


def test_reopen_returns_done_task_to_open(tmp_path, capsys):
    gid = add(tmp_path, capsys, "again")
    run_json(tmp_path, capsys, "done", gid)
    data = run_json(tmp_path, capsys, "reopen", gid)
    assert data["state"] != "DONE"
    assert data["completed"] is False


def test_comment_adds_story(tmp_path, capsys):
    gid = add(tmp_path, capsys, "talk")
    assert run_json(tmp_path, capsys, "comment", gid, "--text", "hello there") == {"gid": gid}
    texts = [h["text"] for h in run_json(tmp_path, capsys, "show", gid, "--history", "20")["history"]]
    assert any("hello there" in t for t in texts)


def test_comment_text_output_is_silent(tmp_path, capsys):
    gid = add(tmp_path, capsys, "talk")
    assert run(tmp_path, capsys, "comment", gid, "--text", "hi") == (0, "", "")


def test_comment_dry_run_adds_nothing(tmp_path, capsys):
    gid = add(tmp_path, capsys, "talk")
    payload = run_json(tmp_path, capsys, "comment", gid, "--text", "secret", "--dry-run")
    assert payload == {"dry_run": True, "gid": gid}
    code, out, _ = run(tmp_path, capsys, "comment", gid, "--text", "secret", "--dry-run")
    assert code == 0 and gid in out
    texts = [h["text"] for h in run_json(tmp_path, capsys, "show", gid, "--history", "20")["history"]]
    assert not any("secret" in t for t in texts)


# --- show / list ----------------------------------------------------------


def test_show_text_and_json(tmp_path, capsys):
    gid = add(tmp_path, capsys, "look")
    code, out, _ = run(tmp_path, capsys, "show", gid)
    assert code == 0
    assert gid in out and "REVIEW" in out and "look" in out
    data = show(tmp_path, capsys, gid)
    assert data["gid"] == gid and data["state"] == "REVIEW"


def test_list_status_filter(tmp_path, capsys):
    open_gid = add(tmp_path, capsys, "open one")
    done_gid = add(tmp_path, capsys, "done one")
    run_json(tmp_path, capsys, "done", done_gid)
    gids = lambda *a: [t["gid"] for t in run_json(tmp_path, capsys, "list", *a)]  # noqa: E731
    assert gids() == [open_gid]
    assert gids("--status", "open") == [open_gid]
    assert gids("--status", "done") == [done_gid]
    assert sorted(gids("--status", "all")) == sorted([open_gid, done_gid])


def test_list_tag_filter(tmp_path, capsys):
    a = add(tmp_path, capsys, "a", tag="red")
    add(tmp_path, capsys, "b", tag="blue")
    assert [t["gid"] for t in run_json(tmp_path, capsys, "list", "--tag", "red")] == [a]


def test_list_sort_orders(tmp_path, capsys):
    late = add(tmp_path, capsys, "late", "--due", "2032-01-01")
    early = add(tmp_path, capsys, "early", "--due", "2030-01-01")
    by_due = [t["gid"] for t in run_json(tmp_path, capsys, "list", "--sort", "due")]
    by_id = [t["gid"] for t in run_json(tmp_path, capsys, "list", "--sort", "id")]
    assert by_due == [early, late]
    assert by_id == sorted([late, early], key=int)


def test_list_text_output_one_line_per_task(tmp_path, capsys):
    gid = add(tmp_path, capsys, "line")
    code, out, _ = run(tmp_path, capsys, "list")
    assert code == 0
    lines = out.strip().splitlines()
    assert len(lines) == 1 and lines[0].startswith(gid)


# --- tags / fields --------------------------------------------------------


def test_tags_text_and_json(tmp_path, capsys):
    add(tmp_path, capsys, "one", tag="alpha")
    done = add(tmp_path, capsys, "two", tag="alpha")
    add(tmp_path, capsys, "three", tag="beta")
    run_json(tmp_path, capsys, "done", done)
    code, out, _ = run(tmp_path, capsys, "tags")
    assert code == 0
    by_tag = {line.split()[0]: line for line in out.strip().splitlines()}
    assert set(by_tag) == {"alpha", "beta"}
    assert "open=1" in by_tag["alpha"] and "done=1" in by_tag["alpha"]
    groups = {g["tag"]: g for g in run_json(tmp_path, capsys, "tags")}
    assert len(groups["alpha"]["open"]) == 1 and len(groups["alpha"]["done"]) == 1
    assert len(groups["beta"]["open"]) == 1


def test_fields_text_and_json(tmp_path, capsys):
    rows = run_json(tmp_path, capsys, "fields")
    names = [r["name"] for r in rows]
    assert {"name", "due_on", "tags"} <= set(names)
    assert set(rows[0]) >= {"name", "kind", "choices", "on_create", "on_update", "description"}
    code, out, _ = run(tmp_path, capsys, "fields")
    assert code == 0
    assert [line.split()[0] for line in out.strip().splitlines()] == names


# --- errors ---------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [["show"], ["done"], ["approve"], ["cancel"], ["update", "--set", "name=x"]],
)
def test_unknown_task_id_is_not_found(tmp_path, capsys, argv):
    full = [argv[0], "999", *argv[1:]]
    code, _, err = run(tmp_path, capsys, *full)
    assert code == 1
    assert "error[NOT_FOUND]" in err


def test_unknown_task_id_json_error_object(tmp_path, capsys):
    code, out, _ = run(tmp_path, capsys, "show", "999", "--json")
    assert code == 1
    error = json.loads(out)["error"]
    assert set(error) == {"code", "message", "hint", "details"}
    assert error["code"] == "NOT_FOUND"


def test_missing_setup_is_usage_error(capsys):
    code = cli.main(["list"])
    err = capsys.readouterr().err
    assert code == 2
    assert "error[CLI_USAGE]" in err


def test_fields_with_and_without_root_match_field_rows(tmp_path, capsys):
    from tasksmith.frontend import field_rows

    for root_args in ([], ["--root", str(tmp_path)]):
        settings.set_settings(None)
        assert cli.main([*root_args, "fields", "--json"]) == 0
        expected = field_rows()
        names = [r["name"] for r in expected]
        assert json.loads(capsys.readouterr().out) == expected
        settings.set_settings(None)
        assert cli.main([*root_args, "fields"]) == 0
        out = capsys.readouterr().out
        assert [line.split()[0] for line in out.strip().splitlines()] == names
