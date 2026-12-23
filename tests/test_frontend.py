import json

from tasksmith import TasksmithError, cli, runtime
from tasksmith.asana.errors import AsanaAPIError
from tasksmith.frontend import error_from_exception
from tasksmith.ops import ExternalInputError
from tasksmith.store import TaskNotFoundError


def _map(exc: Exception, command: str = "show") -> tuple:
    err = error_from_exception(exc, command=command, gid="7")
    return err.code, err.message, err.hint, err.details


def test_maps_by_exception() -> None:
    assert _map(TasksmithError("m", hint="h", details={"k": 1})) == ("INTERNAL", "m", "h", {"k": 1})
    assert _map(TaskNotFoundError("7")) == ("NOT_FOUND", "task not found: 7", "run 'tasksmith list' to find task ids", {"gid": "7"})
    assert _map(ExternalInputError("bad"), "external-add")[2] == "run 'tasksmith external-add --help'"
    assert (_map(ValueError("v"), "done")[0], _map(KeyError("k"))[0]) == ("INVALID_STATE", "INTERNAL")


class _FailingStore:
    def __getattr__(self, name: str):
        raise AsanaAPIError("server down", status_code=500, body="b")


def test_cli_reports_asana_api_error(capsys) -> None:
    runtime.set_task_store(_FailingStore())
    try:
        assert cli.main(["show", "7", "--json"]) == 1
    finally:
        runtime.set_task_store(None)
    out = capsys.readouterr()
    assert "error[ASANA_API]: server down" in out.err and json.loads(out.out)["error"]["code"] == "ASANA_API"
