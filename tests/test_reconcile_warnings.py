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
