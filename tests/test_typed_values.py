import json

import pytest

from tasksmith import runtime
from tasksmith.body import build_controlled_notes
from tasksmith.cli import result_to_dict
from tasksmith.external import BUILTIN_PROBES, ProbeResult, ProbeStatus
from tasksmith.model import FlowType, OwnerType, PipelineState
from tasksmith.reconcile import ReconcileCategory, ReconcileNode, reconcile
from tasksmith.settings import Settings, set_settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("done", ProbeStatus.DONE),
        ("continue", ProbeStatus.CONTINUE),
        ("speak", ProbeStatus.SPEAK),
        (" DONE ", ProbeStatus.DONE),
        (ProbeStatus.DONE, ProbeStatus.DONE),
        (ProbeStatus.CONTINUE, ProbeStatus.CONTINUE),
        (ProbeStatus.SPEAK, ProbeStatus.SPEAK),
    ],
)
def test_probe_result_accepts_valid_statuses(raw, expected) -> None:
    assert ProbeResult(status=raw).status is expected


@pytest.mark.parametrize("bad", ["finished", None])
def test_probe_result_rejects_invalid_status(bad) -> None:
    with pytest.raises(ValueError) as exc_info:
        ProbeResult(status=bad)
    msg = str(exc_info.value)
    for token in ("status", "done", "continue", "speak"):
        assert token in msg


def test_builtin_probes_return_probe_status(tmp_path) -> None:
    assert BUILTIN_PROBES["time"]({}, {}).status is ProbeStatus.DONE
    missing = tmp_path / "missing"
    assert BUILTIN_PROBES["file_exists"]({}, {"path": str(missing)}).status is ProbeStatus.CONTINUE
    missing.write_text("x", encoding="utf-8")
    assert BUILTIN_PROBES["file_exists"]({}, {"path": str(missing)}).status is ProbeStatus.DONE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(None, None), ("dag", FlowType.DAG), ("personal", FlowType.PERSONAL), ("other", FlowType.PERSONAL)],
)
def test_flow_type_parse(raw, expected) -> None:
    assert FlowType.parse(raw) is expected


def test_reconcile_node_coercion_and_validation() -> None:
    node = ReconcileNode(
        task_gid="1", name="t", category="ready", reason="r",
        due_on=None, owner_type="AI", pipeline_state="READY",
        permalink_url=None, flow_type="dag",
    )
    assert node.category is ReconcileCategory.READY
    assert node.flow_type is FlowType.DAG
    with pytest.raises(ValueError):
        ReconcileNode(
            task_gid="1", name="t", category="bogus", reason="r",
            due_on=None, owner_type="AI", pipeline_state="READY", permalink_url=None,
        )


class _FakeStore:
    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def list_tasks(self, _project_gid) -> list[dict]:
        return self._rows

    def ai_actor_names(self) -> frozenset[str]:
        return frozenset({"bot"})


def test_reconcile_populates_enums_and_serializes_as_strings(tmp_path) -> None:
    rows = [
        {"gid": "1", "name": "ai", "completed": False, "body": build_controlled_notes(
            objective="o", owner=OwnerType.AI, state=PipelineState.READY, flow="dag",
        )},
        {"gid": "2", "name": "hu", "completed": False, "body": build_controlled_notes(
            objective="o", owner=OwnerType.HUMAN, state=PipelineState.READY, flow="personal",
        )},
    ]
    set_settings(Settings(state_dir=tmp_path, project_id="p1", executor_exists=lambda _k, _n: False))
    runtime.set_task_store(_FakeStore(rows))
    try:
        result = reconcile(project_gid="p1")
    finally:
        runtime.set_task_store(None)
        set_settings(None)

    by_gid = {n.task_gid: n for n in result.ready}
    assert by_gid["1"].category is ReconcileCategory.READY and by_gid["1"].flow_type is FlowType.DAG
    assert by_gid["2"].category is ReconcileCategory.READY and by_gid["2"].flow_type is FlowType.PERSONAL

    data = json.loads(json.dumps(result_to_dict(result)))
    ready = {n["gid"]: n for n in data["ready"]}
    assert ready["1"]["category"] == "ready" and ready["1"]["flow_type"] == "dag"
    assert ready["2"]["category"] == "ready" and ready["2"]["flow_type"] == "personal"
