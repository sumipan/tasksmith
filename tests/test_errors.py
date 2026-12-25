import ast
from pathlib import Path

import pytest

from tasksmith import TasksmithError
from tasksmith.asana.errors import AsanaAPIError, AsanaConfigError, AsanaError, AsanaRateLimitError
from tasksmith.external import ExternalValueError
from tasksmith.fields import FieldValueError
from tasksmith.execution import EngineFailed, EngineUnavailable, QuotaSetupError
from tasksmith.intake import IntakeInputError
from tasksmith.ops import ExternalInputError
from tasksmith.pending import PendingStateError
from tasksmith.runtime import NotConfiguredError, RemovedEnvError, RequestChannelNotConfiguredError
from tasksmith.settings import InvalidSettingsError
from tasksmith.store import TaskDataCorruptError, TaskNotFoundError, TaskStoreError
from tasksmith.transition import InvalidValueError

_TABLE = [(TaskStoreError, "STORE_ERROR", TasksmithError), (TaskNotFoundError, "NOT_FOUND", TaskStoreError),
          (AsanaError, "ASANA_ERROR", TaskStoreError), (AsanaConfigError, "ASANA_CONFIG", AsanaError),
          (AsanaAPIError, "ASANA_API", AsanaError), (AsanaRateLimitError, "ASANA_RATE_LIMIT", AsanaAPIError),
          (EngineUnavailable, "ENGINE_UNAVAILABLE", TasksmithError),
          (EngineFailed, "ENGINE_FAILED", TasksmithError), (QuotaSetupError, "QUOTA_SETUP", TasksmithError), (ExternalInputError, "CLI_USAGE", ValueError),
          (InvalidSettingsError, "INVALID_SETTINGS", ValueError),
          (IntakeInputError, "INVALID_VALUE", ValueError),
          (FieldValueError, "INVALID_VALUE", ValueError),
          (ExternalValueError, "INVALID_VALUE", ValueError),
          (InvalidValueError, "INVALID_VALUE", ValueError),
          (RemovedEnvError, "REMOVED_ENV", RuntimeError),
          (NotConfiguredError, "NOT_CONFIGURED", RuntimeError),
          (RequestChannelNotConfiguredError, "NOT_CONFIGURED", NotConfiguredError),
          (PendingStateError, "PENDING_STATE", TasksmithError),
          (TaskDataCorruptError, "STORE_CORRUPT", TaskStoreError)]


@pytest.mark.parametrize(("cls", "code", "parent"), _TABLE)
def test_code_and_parents(cls: type, code: str, parent: type) -> None:
    err = cls("boom")
    assert (err.code, err.message, err.hint, err.details) == (code, "boom", None, {})
    assert isinstance(err, TasksmithError) and isinstance(err, parent)


def test_request_channel_not_configured_is_value_and_runtime_error() -> None:
    err = RequestChannelNotConfiguredError("boom")
    assert isinstance(err, NotConfiguredError)
    assert isinstance(err, RuntimeError)
    assert isinstance(err, ValueError)


def test_invalid_task_state_error() -> None:
    from tasksmith.transition import InvalidTaskStateError

    err = InvalidTaskStateError("boom", gid="7")
    assert isinstance(err, TasksmithError) and isinstance(err, ValueError)
    assert (err.code, err.message, err.details) == ("INVALID_STATE", "boom", {"gid": "7"})
    assert err.hint is not None and "tasksmith show" in err.hint


def test_task_data_corrupt_is_value_error() -> None:
    assert issubclass(TaskDataCorruptError, ValueError)
    assert issubclass(TaskDataCorruptError, TasksmithError)


def test_asana_api_error_keeps_status_and_body() -> None:
    err = AsanaAPIError("x", status_code=500, body="b")
    assert (str(err), err.status_code, err.body) == ("x", 500, "b")


def test_ops_and_transition_have_no_plain_value_errors() -> None:
    root = Path(__file__).resolve().parent.parent / "src" / "tasksmith"
    bad = []
    for name in ("ops.py", "transition.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Raise, ast.Return)) and isinstance(node.exc if isinstance(node, ast.Raise) else node.value, ast.Call):
                call = node.exc if isinstance(node, ast.Raise) else node.value
                if isinstance(call.func, ast.Name) and call.func.id in ("ValueError", "RuntimeError"):
                    bad.append(f"{name}:{node.lineno}")
    assert bad == []


def test_list_tasks_hints(tmp_path) -> None:
    from tasksmith import ops, runtime
    from tasksmith.local import LocalTaskStore

    runtime.set_task_store(LocalTaskStore(tmp_path))
    try:
        with pytest.raises(InvalidValueError) as e1:
            ops.list_tasks(status="bogus")
        assert all(w in e1.value.hint for w in ("open", "done", "all"))
        with pytest.raises(InvalidValueError) as e2:
            ops.list_tasks(sort="bogus")
        assert "due" in e2.value.hint and "id" in e2.value.hint
    finally:
        runtime.set_task_store(None)


def test_transition_not_allowed_details(tmp_path) -> None:
    from tasksmith import runtime
    from tasksmith.body import new_controlled_notes, update_meta_field
    from tasksmith.local import LocalTaskStore
    from tasksmith.model import PipelineState
    from tasksmith.transition import InvalidTaskStateError, transition_task

    store = LocalTaskStore(tmp_path)
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "DONE")
    gid = str(store.create_task("t", body=body))
    runtime.set_task_store(store)
    try:
        with pytest.raises(InvalidTaskStateError) as exc:
            transition_task(gid, state=PipelineState.RUNNING, actor="a", execution_id="e")
    finally:
        runtime.set_task_store(None)
    assert exc.value.details == {"gid": gid}
    assert "tasksmith show" in exc.value.hint
    assert exc.value.message == f"task {gid}: transition DONE -> RUNNING is not allowed"


def test_validate_subtask_row_hint() -> None:
    from tasksmith.transition import validate_subtask_row

    with pytest.raises(InvalidValueError) as exc:
        validate_subtask_row({"gid": "1", "completed": True, "due_on": "2026/01/01"}, 0)
    assert "YYYY-MM-DD" in exc.value.hint
