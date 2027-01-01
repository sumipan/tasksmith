import re
from tasksmith import runtime
from tasksmith.language import language
from tasksmith.reconcile import reconcile
from tasksmith.settings import Settings, set_settings


class _Store:
    def __init__(self, names: frozenset[str]) -> None:
        self._names = names

    def list_tasks(self, _project_gid) -> list[dict]:
        return []

    def ai_actor_names(self) -> frozenset[str]:
        return self._names


def _warnings(tmp_path, names: frozenset[str]) -> list[str]:
    set_settings(Settings(state_dir=tmp_path, project_id="p1", executor_exists=lambda _k, _n: False))
    runtime.set_task_store(_Store(names))
    try:
        return list(reconcile(project_gid="p1").warnings)
    finally:
        runtime.set_task_store(None)
        set_settings(None)


def test_warns_when_no_ai_actor(tmp_path) -> None:
    text = language().messages["reconcile.warning.ai_actor_unknown"]
    assert text in _warnings(tmp_path, frozenset())


def test_no_warning_with_ai_actor(tmp_path) -> None:
    text = language().messages["reconcile.warning.ai_actor_unknown"]
    assert text not in _warnings(tmp_path, frozenset({"bot"}))


def _unreadable(tmp_path, **kw):
    from tasksmith.body import new_controlled_notes, update_meta_field
    from tasksmith.local import LocalTaskStore

    store = LocalTaskStore(tmp_path)
    dep = str(store.create_task("dep", body=new_controlled_notes(objective="o")))
    ids = {}
    for name, line in (("owner", "- owner: HUMNA"), ("state", "- state: REDAY")):
        body = update_meta_field(new_controlled_notes(objective="o"), "state", "READY")
        body = update_meta_field(body, "owner", "AI")
        body = update_meta_field(body, "depends_on", dep, create=True)
        body = re.sub(rf"^- {name}: .*$", line, body, flags=re.M)
        ids[name] = str(store.create_task(name, body=body, due_on="2000-01-01"))
    set_settings(Settings(state_dir=tmp_path, project_id=None, executor_exists=lambda _k, _n: True))
    runtime.set_task_store(store)
    return ids


def test_unreadable_owner_and_state_are_unmanaged_with_warning_despite_pending_dependency(tmp_path) -> None:
    ids = _unreadable(tmp_path)
    try:
        result = reconcile()
    finally:
        runtime.set_task_store(None)
        set_settings(None)
    unmanaged = {n.task_gid: n.reason for n in result.unmanaged}
    assert set(unmanaged) == set(ids.values())
    assert "'HUMNA'" in unmanaged[ids["owner"]] and "AI, HUMAN, EXTERNAL" in unmanaged[ids["owner"]]
    assert "'REDAY'" in unmanaged[ids["state"]]
    assert {n.task_gid for n in result.overdue} >= set(ids.values())
    by_gid = {w.split(":")[0]: w for w in result.warnings if w.startswith("task ")}
    assert f"tasksmith update {ids['owner']} --set owner=HUMAN" in by_gid[f"task {ids['owner']}"]
    assert "correct the '- state:' line" in by_gid[f"task {ids['state']}"]


def test_tick_reports_the_same_warnings(tmp_path) -> None:
    from tasksmith.tick import tick

    ids = _unreadable(tmp_path)
    try:
        expected = reconcile().warnings
        res = tick(dry_run=True)
    finally:
        runtime.set_task_store(None)
        set_settings(None)
    task_lines = [w for w in expected if w.startswith("task ")]
    assert ids and len(task_lines) == len(ids)
    for line in task_lines:
        assert line in res.warnings
        assert line in res.message.splitlines()


def test_tick_json_reports_the_same_warnings(tmp_path, capsys) -> None:
    import json

    from tasksmith import cli

    ids = _unreadable(tmp_path)
    try:
        expected = [w for w in reconcile().warnings if w.startswith("task ")]
    finally:
        runtime.set_task_store(None)
        set_settings(None)
    code = cli.main(["--root", str(tmp_path), "--route", "claude", "tick", "--dry-run", "--json"])
    out = capsys.readouterr().out
    assert code == 0
    payload = json.loads(out)
    assert ids and len(expected) == len(ids)
    for line in expected:
        assert line in payload["warnings"]


class _FailedStore(_Store):
    ai_actor_error = "AsanaAPIError: Asana API error: HTTP 401"


def test_cause_line_when_actor_error_set(tmp_path) -> None:
    set_settings(Settings(state_dir=tmp_path, project_id="p1", executor_exists=lambda _k, _n: False))
    runtime.set_task_store(_FailedStore(frozenset()))
    try:
        result = reconcile(project_gid="p1")
    finally:
        runtime.set_task_store(None)
        set_settings(None)
    text = language().messages["reconcile.warning.ai_actor_unknown"]
    assert text in result.warnings
    causes = [w for w in result.warnings if "HTTP 401" in w and "writer_token" in w]
    assert len(causes) == 1


def test_no_cause_line_without_attribute(tmp_path) -> None:
    warnings = _warnings(tmp_path, frozenset())
    assert not [w for w in warnings if "writer_token" in w]
