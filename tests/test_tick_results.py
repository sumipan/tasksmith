import json

import pytest

from tasksmith import cli, runtime
from tasksmith.body import new_controlled_notes, update_meta_field
from tasksmith.tick import (
    FinishNodeResult,
    FinishNodeStatus,
    RecoverResult,
    RecoverStatus,
    SectionAssignment,
    SectionOutcome,
    TickResult,
    TickStatus,
)

_CASES = [
    (lambda v: TickResult(status=v), "status", TickStatus.DRY_RUN),
    (lambda v: SectionAssignment("1", "n", v, None), "outcome", SectionOutcome.UNRESOLVED),
    (lambda v: FinishNodeResult(status=v, reason="r", task_gid="1"), "status", FinishNodeStatus.RUNNING),
    (lambda v: RecoverResult(status=v, task_gid="1", message="m"), "status", RecoverStatus.ERROR),
]


@pytest.mark.parametrize(("make", "attr", "member"), _CASES)
def test_result_coerces_valid_string_and_rejects_unknown(make, attr, member) -> None:
    assert getattr(make(member.value), attr) is member
    with pytest.raises(ValueError):
        make("bogus")


class _Store:
    def __init__(self, body: str) -> None:
        self.body = body

    def get_task(self, gid: str) -> dict:
        return {"gid": gid, "name": "t", "body": self.body}


def _run(capsys, body: str, argv: list[str]) -> tuple[int, str, str]:
    runtime.set_task_store(_Store(body))
    try:
        code = cli.main(argv)
    finally:
        runtime.set_task_store(None)
    out = capsys.readouterr()
    return code, out.out, out.err


def test_recover_reports_error_for_unformatted_body(capsys) -> None:
    code, out, err = _run(capsys, "plain text", ["recover", "7"])
    assert code == 1 and out == "" and err.strip()
    code, out, _ = _run(capsys, "plain text", ["recover", "7", "--json"])
    assert code == 1 and json.loads(out)["status"] == "error"


def test_finish_node_dry_run_prints_running(capsys, tmp_path) -> None:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "RUNNING")
    result = tmp_path / "result.txt"
    result.write_text("x", encoding="utf-8")
    argv = ["finish-node", "7", "--dry-run", "--result", str(result), "--meta-digest", "d"]
    code, out, _ = _run(capsys, body, argv)
    assert code == 0 and out.startswith("RUNNING: ")
    code, out, _ = _run(capsys, body, [*argv, "--json"])
    assert code == 0 and json.loads(out)["status"] == "RUNNING"
