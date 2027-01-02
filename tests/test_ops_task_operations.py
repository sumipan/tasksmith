import re
import pytest

from tasksmith import ops, runtime
from tasksmith.body import (
    build_controlled_notes,
    new_controlled_notes,
    parse_meta_field,
    parse_sections,
    parse_state,
    update_meta_field,
)
from tasksmith.external import BUILTIN_PROBES
from tasksmith.local import LocalTaskStore
from tasksmith.settings import Settings, set_settings


@pytest.fixture(autouse=True)
def _runtime(tmp_path, monkeypatch):
    monkeypatch.delenv("TASKSMITH_ROOT", raising=False)
    store = LocalTaskStore(tmp_path)
    runtime.set_task_store(store)
    set_settings(
        Settings(
            state_dir=tmp_path,
            project_id=None,
            executor_exists=lambda _: True,
            timezone="UTC",
        )
    )
    runtime.set_human_channel(None)
    try:
        yield store
    finally:
        runtime.set_task_store(None)
        set_settings(None)
        runtime.set_human_channel(None)


def _task(store, state: str | None = "READY", *, owner: str = "AI", name: str = "t", objective="o") -> str:
    body = new_controlled_notes(objective=objective)
    if state is not None:
        body = update_meta_field(body, "state", state)
    body = update_meta_field(body, "owner", owner)
    return str(store.create_task(name, body=body))


def _state(store, gid: str) -> str | None:
    return parse_state(store.get_task(gid)["body"])


# --- update / preview_update -------------------------------------------------


def test_preview_update_reports_changes_without_writing(_runtime) -> None:
    gid = _task(_runtime)
    before = _runtime.get_task(gid)
    result = ops.preview_update(gid, {"location": "office", "name": "renamed"})
    assert set(result["changed"]) == {"location", "name"}
    assert result["changed"]["location"] == {"before": None, "after": "office"}
    assert result["changed"]["name"] == {"before": "t", "after": "renamed"}
    assert _runtime.get_task(gid) == before


def test_update_writes_and_returns_same_changed_map(_runtime) -> None:
    gid = _task(_runtime)
    preview = ops.preview_update(gid, {"location": "office", "objective": "new"})
    result = ops.update(gid, {"location": "office", "objective": "new"})
    assert result["changed"] == preview["changed"]
    stored = ops.show(gid)
    assert stored["location"] == "office"
    assert stored["objective"].strip() == "new"
    assert stored["gid"] == gid


def test_update_unchanged_value_not_in_changed(_runtime) -> None:
    gid = _task(_runtime)
    assert ops.update(gid, {"name": "t"})["changed"] == {}


def test_update_add_and_remove_tags(_runtime) -> None:
    gid = _task(_runtime)
    ops.update(gid, {"tags": ["a", "b"]})
    result = ops.update(gid, {}, add_tags=["c", "a", " "], remove_tags=["b"])
    assert ops.show(gid)["tags"] == ["a", "c"]
    assert result["changed"]["tags"] == {"before": ["a", "b"], "after": ["a", "c"]}
    preview = ops.preview_update(gid, {}, remove_tags=["a"])
    assert preview["changed"]["tags"]["after"] == ["c"]
    assert ops.show(gid)["tags"] == ["a", "c"]


def test_update_without_changes_raises(_runtime) -> None:
    gid = _task(_runtime)
    with pytest.raises(ValueError, match="no changes"):
        ops.update(gid, {})
    with pytest.raises(ValueError, match="no changes"):
        ops.preview_update(gid, {})


def test_update_rejects_invalid_value_and_leaves_task(_runtime) -> None:
    gid = _task(_runtime)
    before = _runtime.get_task(gid)
    with pytest.raises(ValueError, match="executor"):
        ops.update(gid, {"executor": "bad"})
    assert _runtime.get_task(gid) == before


def test_update_task_without_body_raises(_runtime) -> None:
    gid = str(_runtime.create_task("plain"))
    with pytest.raises(ValueError, match="no body"):
        ops.update(gid, {"location": "x"})


# --- approve -----------------------------------------------------------------


def test_approve_moves_review_to_ready(_runtime) -> None:
    gid = _task(_runtime, "REVIEW", owner="HUMAN")
    result = ops.approve(gid, note="ok")
    assert result["state"] == "READY"
    assert _state(_runtime, gid) == "READY"


def test_approve_ready_is_unchanged(_runtime) -> None:
    gid = _task(_runtime, "READY")
    before = _runtime.get_task(gid)
    assert ops.approve(gid)["state"] == "READY"
    assert _runtime.get_task(gid) == before


@pytest.mark.parametrize("state", ["RUNNING", "DONE", "BLOCKED"])
def test_approve_refuses_other_states(_runtime, state) -> None:
    gid = _task(_runtime, state)
    with pytest.raises(ValueError, match="REVIEW"):
        ops.approve(gid)
    assert _state(_runtime, gid) == state


def test_approve_refuses_review_failing_design_gate(_runtime) -> None:
    gid = _task(_runtime, "REVIEW", owner="HUMAN", objective="")
    with pytest.raises(ValueError, match="design doc"):
        ops.approve(gid)
    assert _state(_runtime, gid) == "REVIEW"


# --- done / cancel / reopen --------------------------------------------------


@pytest.mark.parametrize("state", ["READY", "REVIEW", "WAITING_HUMAN", "BLOCKED"])
def test_done_moves_open_states_to_done(_runtime, state) -> None:
    gid = _task(_runtime, state)
    assert ops.done(gid, note="n")["state"] == "DONE"
    assert _state(_runtime, gid) == "DONE"


class _Spy:
    """Forwards to the real store and records ``update_task`` calls."""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.updates: list[tuple[str, dict]] = []

    def update_task(self, gid, **kwargs):
        self.updates.append((gid, kwargs))
        return self._inner.update_task(gid, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def test_done_on_completed_done_task_writes_nothing(_runtime) -> None:
    gid = _task(_runtime, "DONE")
    _runtime.update_task(gid, completed=True)
    spy = _Spy(_runtime)
    runtime.set_task_store(spy)
    assert ops.done(gid)["state"] == "DONE"
    assert spy.updates == []


def test_done_completes_a_done_task_that_is_not_completed_and_rolls_up(_runtime, monkeypatch) -> None:
    parent = _task(_runtime, "RUNNING", name="p")
    child = str(
        _runtime.create_subtask(
            parent, "c", body=update_meta_field(new_controlled_notes(objective="o"), "state", "DONE")
        )
    )
    rolled: list[str] = []
    monkeypatch.setattr(ops, "rollup_parent_of_task", lambda gid: rolled.append(gid))
    assert _runtime.get_task(child)["completed"] is False
    assert ops.done(child)["state"] == "DONE"
    assert _runtime.get_task(child)["completed"] is True
    assert rolled == [child]


def test_done_and_cancel_write_state_and_completion_in_one_call(_runtime) -> None:
    done_gid = _task(_runtime, "READY")
    cancel_gid = _task(_runtime, "READY")
    spy = _Spy(_runtime)
    runtime.set_task_store(spy)
    ops.done(done_gid)
    ops.cancel(cancel_gid)
    assert [(g, k.get("completed")) for g, k in spy.updates] == [(done_gid, True), (cancel_gid, True)]
    assert all("state: " in k["body"] for _, k in spy.updates)


def test_reopen_writes_state_and_completion_in_one_call(_runtime) -> None:
    gid = _task(_runtime, "READY")
    ops.done(gid)
    spy = _Spy(_runtime)
    runtime.set_task_store(spy)
    ops.reopen(gid)
    assert len(spy.updates) == 1
    kwargs = spy.updates[0][1]
    assert kwargs["completed"] is False and "body" in kwargs
    assert _runtime.get_task(gid)["completed"] is False


def test_done_refuses_running(_runtime) -> None:
    gid = _task(_runtime, "RUNNING")
    with pytest.raises(ValueError, match="RUNNING"):
        ops.done(gid)
    assert _state(_runtime, gid) == "RUNNING"


@pytest.mark.parametrize("state", ["READY", "REVIEW", "BLOCKED", "WAITING_HUMAN"])
def test_cancel_moves_to_cancelled(_runtime, state) -> None:
    gid = _task(_runtime, state)
    assert ops.cancel(gid, note=" why ")["state"] == "CANCELLED"


@pytest.mark.parametrize("state", ["DONE", "RUNNING", "CANCELLED"])
def test_cancel_refuses(_runtime, state) -> None:
    gid = _task(_runtime, state)
    with pytest.raises(ValueError, match="cannot cancel"):
        ops.cancel(gid)
    assert _state(_runtime, gid) == state


@pytest.mark.parametrize("state", ["DONE", "BLOCKED", "CANCELLED"])
def test_reopen_moves_to_ready(_runtime, state) -> None:
    gid = _task(_runtime, state)
    assert ops.reopen(gid)["state"] == "READY"
    assert _runtime.get_task(gid).get("completed") in (False, None)


@pytest.mark.parametrize("state", ["READY", "RUNNING", "REVIEW"])
def test_reopen_refuses_other_states(_runtime, state) -> None:
    gid = _task(_runtime, state)
    with pytest.raises(ValueError, match="cannot reopen"):
        ops.reopen(gid)


@pytest.mark.parametrize("op", [ops.done, ops.cancel, ops.reopen, ops.approve])
def test_transition_without_state_line_raises(_runtime, op) -> None:
    body = build_controlled_notes(objective="o")
    body = body.replace("- state: REVIEW\n", "")
    gid = str(_runtime.create_task("t", body=body))
    with pytest.raises(ValueError, match="no pipeline state"):
        op(gid)


# --- external_add ------------------------------------------------------------

_PROBE = next(iter(BUILTIN_PROBES))


def test_external_add_stores_probe_settings_tags_and_dependencies(_runtime) -> None:
    dep = _task(_runtime)
    result = ops.external_add(
        title="wait",
        check=_PROBE,
        at="2030-01-02T09:30",
        check_every=15,
        check_max=3,
        tags=["x", "y"],
        depends_on=[dep],
    )
    task = _runtime.get_task(result["gid"])
    sections = parse_sections(task["body"])
    assert parse_meta_field(sections, "check") == _PROBE
    assert parse_meta_field(sections, "check_every") == "15"
    assert parse_meta_field(sections, "check_max") == "3"
    assert "2030-01-02" in parse_meta_field(sections, "check_at")
    assert parse_meta_field(sections, "owner") == "EXTERNAL"
    shown = ops.show(result["gid"])
    assert shown["tags"] == ["x", "y"]
    assert shown["depends_on"] == [dep]
    assert task["name"] == "wait"


def test_external_add_in_minutes(_runtime) -> None:
    result = ops.external_add(title="w", check=_PROBE, in_minutes=5, params={"k": "v"}, report_to="r")
    sections = parse_sections(_runtime.get_task(result["gid"])["body"])
    assert parse_meta_field(sections, "check_at")
    assert "k" in parse_meta_field(sections, "check_params")
    assert parse_meta_field(sections, "report_to") == "r"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"at": "2030-01-02T09:30", "in_minutes": 5},
        {},
        {"at": "2030-01-02T09:30:15"},
        {"in_minutes": -1},
        {"in_minutes": 1, "check_max": 0},
        {"at": "not-a-time"},
    ],
)
def test_external_add_rejects_bad_input(_runtime, kwargs) -> None:
    with pytest.raises(ops.ExternalInputError):
        ops.external_add(title="w", check=_PROBE, **kwargs)
    assert _runtime.list_tasks() == []


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"at": "2030-01-01T10:00", "in_minutes": 5}, ["at", "in_minutes", "2026-01-31T09:00"]),
        ({}, ["at", "in_minutes", "2026-01-31T09:00"]),
        ({"at": "2030-01-01T10:00:30"}, ["YYYY-MM-DDTHH:MM", "2026-01-31T09:00"]),
        ({"in_minutes": -1}, ["in_minutes"]),
        ({"in_minutes": 1, "check_max": 0}, ["check_max"]),
        ({"in_minutes": 1, "check": "no-such-probe"}, ["registered probe", "time"]),
        ({"in_minutes": 1, "check_every": 0}, ["check_every", "check_window", "params"]),
    ],
)
def test_external_add_argument_errors_carry_hint(_runtime, kwargs, expected) -> None:
    kwargs = {"check": _PROBE, **kwargs}
    with pytest.raises(ops.ExternalInputError) as info:
        ops.external_add(title="w", **kwargs)
    exc = info.value
    assert exc.code == "CLI_USAGE"
    assert isinstance(exc.hint, str) and exc.hint
    for part in expected:
        assert part in exc.hint
    assert "--at" not in str(exc)
    assert "--in" not in str(exc)
    assert _runtime.list_tasks() == []


def test_external_add_dry_run_creates_nothing(_runtime) -> None:
    result = ops.external_add(title="w", check=_PROBE, in_minutes=1, dry_run=True)
    assert result["dry_run"] is True
    assert _runtime.list_tasks() == []


# --- list_tasks / show / comment ---------------------------------------------


def test_list_tasks_filters_status_owner_tag(_runtime) -> None:
    open_ai = _task(_runtime, "READY", owner="AI", name="a")
    open_human = _task(_runtime, "READY", owner="HUMAN", name="b")
    done = _task(_runtime, "READY", owner="AI", name="c")
    _runtime.update_task(done, completed=True)
    ops.update(open_ai, {"tags": ["t1"]})

    def gids(**kw):
        return {r["gid"] for r in ops.list_tasks(**kw)}

    assert gids() == {open_ai, open_human}
    assert gids(status="open") == {open_ai, open_human}
    assert gids(status="done") == {done}
    assert gids(status="all") == {open_ai, open_human, done}
    assert gids(owner="HUMAN") == {open_human}
    assert gids(status="all", owner="AI") == {open_ai, done}
    assert gids(tag="t1") == {open_ai}


def test_list_tasks_owner_external(_runtime) -> None:
    ai = _task(_runtime, name="ai")
    ext = ops.external_add(title="wait", check=_PROBE, in_minutes=5)["gid"]
    assert [r["gid"] for r in ops.list_tasks(owner="EXTERNAL")] == [ext]
    assert ai not in {r["gid"] for r in ops.list_tasks(owner="EXTERNAL")}


def test_list_tasks_sorts_by_due_or_id(_runtime) -> None:
    late = _task(_runtime, name="late")
    early = _task(_runtime, name="early")
    nodue = _task(_runtime, name="nodue")
    ops.update(late, {"due_on": "2031-01-01"})
    ops.update(early, {"due_on": "2030-01-01"})
    assert [r["gid"] for r in ops.list_tasks()] == [early, late, nodue]
    assert [r["gid"] for r in ops.list_tasks(sort="id")] == sorted([late, early, nodue], key=int)


def test_list_tasks_due_before_and_overdue(_runtime) -> None:
    old = _task(_runtime, name="old")
    new = _task(_runtime, name="new")
    ops.update(old, {"due_on": "2000-01-01"})
    ops.update(new, {"due_on": "2999-01-01"})
    assert [r["gid"] for r in ops.list_tasks(overdue=True)] == [old]
    assert ops.list_tasks(overdue=True)[0]["days_overdue"] > 0
    assert [r["gid"] for r in ops.list_tasks(due_before="2500-01-01")] == [old]


def test_list_tasks_rejects_invalid_arguments(_runtime) -> None:
    with pytest.raises(ValueError, match="status"):
        ops.list_tasks(status="bogus")
    with pytest.raises(ValueError, match="sort"):
        ops.list_tasks(sort="bogus")
    with pytest.raises(ValueError, match="overdue"):
        ops.list_tasks(overdue=True, status="all")


def test_comment_appears_in_show_history_and_rejects_bad_text(_runtime) -> None:
    gid = _task(_runtime)
    ops.comment(gid, "  hello  ")
    assert ops.show(gid)["history"][-1]["text"] == "hello"
    with pytest.raises(ValueError):
        ops.comment(gid, "   ")
    with pytest.raises(ValueError, match="PIPELINE_STATUS"):
        ops.comment(gid, "x\nPIPELINE_STATUS: DONE")


def _raw_task(store, line: str, *, name: str, due_on: str | None = None, depends_on: str | None = None) -> str:
    body = update_meta_field(new_controlled_notes(objective="o"), "state", "READY")
    body = update_meta_field(body, "owner", "AI")
    key = line.split(":")[0].removeprefix("- ")
    body = re.sub(rf"^- {key}: .*$", line, body, flags=re.M)
    if depends_on:
        body = update_meta_field(body, "depends_on", depends_on, create=True)
    kwargs = {"due_on": due_on} if due_on else {}
    return str(store.create_task(name, body=body, **kwargs))


def test_list_rows_report_problem_only_for_bad_owner_or_state(_runtime) -> None:
    good = _task(_runtime)
    bad_owner = _raw_task(_runtime, "- owner: HUMNA", name="bo")
    bad_state = _raw_task(_runtime, "- state: REDAY", name="bs")
    rows = {r["gid"]: r for r in ops.list_tasks()}
    assert rows[good]["problem"] is None
    assert "invalid owner: 'HUMNA'" in rows[bad_owner]["problem"]
    assert "invalid state: 'REDAY'" in rows[bad_state]["problem"]
