import tasksmith._filelock
import tasksmith.body
import tasksmith.intake
import tasksmith.ops
from tasksmith.body import parse_state, task_state


def test_seen_lock_is_reexported_from_intake():
    assert tasksmith.intake.seen_lock is tasksmith._filelock.seen_lock
    assert "seen_lock" in tasksmith.intake.__all__
    assert "seen_lock" in tasksmith._filelock.__all__


def test_task_state_is_reexported_from_ops():
    assert tasksmith.ops.task_state is tasksmith.body.task_state
    assert "task_state" in tasksmith.ops.__all__
    assert "task_state" in tasksmith.body.__all__


def test_task_state_without_body_is_none():
    assert task_state({"body": None}) is None
    assert task_state({"body": None}) == parse_state(None)
