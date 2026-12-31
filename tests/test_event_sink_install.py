"""An installed event sink receives events from the CLI without an event_sink keyword."""

import pytest

from tasksmith import cli, execution, runtime, settings
from tasksmith.body import new_controlled_notes, update_meta_field
from tasksmith.events import NullSink
from tasksmith.local import LocalTaskStore
from tasksmith.tick import finish_node


class Recorder:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(event)


@pytest.fixture(autouse=True)
def _reset(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)

    def reset():
        runtime.set_event_sink(None)
        runtime.set_task_store(None)
        runtime.set_human_channel(None)
        settings.set_settings(None)
        execution.set_thinker(None)
        execution.set_executor(None)

    reset()
    yield
    reset()


def _running_task(tmp_path):
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "RUNNING")
    gid = str(LocalTaskStore(tmp_path).create_task("t", body=body))
    result = tmp_path / "result.txt"
    result.write_text("done", encoding="utf-8")
    return gid, result


def _finish_argv(tmp_path, gid, result):
    return ["--root", str(tmp_path), "finish-node", gid, "--result", str(result), "--meta-digest", "wrong"]


def test_event_sink_default_is_none_and_install_returns_it():
    assert runtime.event_sink() is None
    rec = Recorder()
    runtime.set_event_sink(rec)
    assert runtime.event_sink() is rec
    runtime.set_event_sink(None)
    assert runtime.event_sink() is None


def test_resolve_event_sink_prefers_keyword():
    rec, other = Recorder(), Recorder()
    runtime.set_event_sink(rec)
    assert runtime.resolve_event_sink(other) is other
    assert runtime.resolve_event_sink(None) is rec
    null = NullSink()
    assert runtime.resolve_event_sink(null) is null


def _human_ready_task(tmp_path):
    body = new_controlled_notes(objective="o")
    body = update_meta_field(body, "state", "READY")
    body = update_meta_field(update_meta_field(body, "owner", "HUMAN"), "flow", "dag", create=True)
    return str(LocalTaskStore(tmp_path).create_task("ask", body=body))


def _tick_argv(tmp_path):
    return ["--root", str(tmp_path), "--route", "claude", "tick"]


def test_installed_sink_receives_tick_events(tmp_path, capsys):
    _human_ready_task(tmp_path)
    rec = Recorder()
    runtime.set_event_sink(rec)
    code = cli.main(_tick_argv(tmp_path))
    capsys.readouterr()
    assert code == 0
    assert [e.kind for e in rec.events] == ["human_requested"]


def test_no_sink_installed_tick_succeeds(tmp_path, capsys):
    _human_ready_task(tmp_path)
    assert cli.main(_tick_argv(tmp_path)) == 0
    capsys.readouterr()


def test_installed_sink_receives_finish_node_event(tmp_path):
    gid, result = _running_task(tmp_path)
    rec = Recorder()
    runtime.set_event_sink(rec)
    cli.main(_finish_argv(tmp_path, gid, result))
    assert len(rec.events) == 1
    assert rec.events[0].kind in ("node_done", "node_review", "node_blocked")


def test_keyword_sink_wins_over_installed(tmp_path):
    gid, result = _running_task(tmp_path)
    installed, keyword = Recorder(), Recorder()
    runtime.set_event_sink(installed)
    runtime.set_task_store(LocalTaskStore(tmp_path))
    settings.set_settings(settings.Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda _: True))
    finish_node(gid, result_path=result, meta_digest="wrong", event_sink=keyword)
    assert len(keyword.events) == 1
    assert installed.events == []


def test_no_sink_installed_leaves_finish_node_working(tmp_path, capsys):
    gid, result = _running_task(tmp_path)
    assert cli.main(_finish_argv(tmp_path, gid, result)) == 1
    assert f"gid={gid}" in capsys.readouterr().out
