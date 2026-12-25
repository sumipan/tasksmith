import pytest

from tasksmith import TasksmithError
from tasksmith.asana.errors import AsanaAPIError, AsanaConfigError, AsanaError, AsanaRateLimitError
from tasksmith.external import ExternalValueError
from tasksmith.fields import FieldValueError
from tasksmith.execution import EngineFailed, EngineUnavailable, QuotaSetupError
from tasksmith.intake import IntakeInputError
from tasksmith.ops import ExternalInputError
from tasksmith.pending import PendingStateError
from tasksmith.runtime import NotConfiguredError, RemovedEnvError
from tasksmith.settings import InvalidSettingsError
from tasksmith.store import TaskDataCorruptError, TaskNotFoundError, TaskStoreError

_TABLE = [(TaskStoreError, "STORE_ERROR", TasksmithError), (TaskNotFoundError, "NOT_FOUND", TaskStoreError),
          (AsanaError, "ASANA_ERROR", TaskStoreError), (AsanaConfigError, "ASANA_CONFIG", AsanaError),
          (AsanaAPIError, "ASANA_API", AsanaError), (AsanaRateLimitError, "ASANA_RATE_LIMIT", AsanaAPIError),
          (EngineUnavailable, "ENGINE_UNAVAILABLE", TasksmithError),
          (EngineFailed, "ENGINE_FAILED", TasksmithError), (QuotaSetupError, "QUOTA_SETUP", TasksmithError), (ExternalInputError, "CLI_USAGE", ValueError),
          (InvalidSettingsError, "INVALID_SETTINGS", ValueError),
          (IntakeInputError, "INVALID_VALUE", ValueError),
          (FieldValueError, "INVALID_VALUE", ValueError),
          (ExternalValueError, "INVALID_VALUE", ValueError),
          (RemovedEnvError, "REMOVED_ENV", RuntimeError),
          (NotConfiguredError, "NOT_CONFIGURED", RuntimeError),
          (PendingStateError, "PENDING_STATE", TasksmithError),
          (TaskDataCorruptError, "STORE_CORRUPT", TaskStoreError)]


@pytest.mark.parametrize(("cls", "code", "parent"), _TABLE)
def test_code_and_parents(cls: type, code: str, parent: type) -> None:
    err = cls("boom")
    assert (err.code, err.message, err.hint, err.details) == (code, "boom", None, {})
    assert isinstance(err, TasksmithError) and isinstance(err, parent)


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
