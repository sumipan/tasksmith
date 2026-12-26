import inspect

import tasksmith._filelock
import tasksmith.body
import tasksmith.events
import tasksmith.human
import tasksmith.intake
import tasksmith.metrics
import tasksmith.ops
import tasksmith.pending
import tasksmith.settings
import tasksmith.tick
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


def test_tick_helpers_are_reexported():
    assert tasksmith.tick.execution_id is tasksmith.events.execution_id
    assert tasksmith.tick.emit_event is tasksmith.events.emit_event
    assert tasksmith.tick.append_metrics is tasksmith.metrics.append_metrics
    assert tasksmith.tick.tz is tasksmith.settings.local_tz
    for name in ("execution_id", "emit_event", "append_metrics", "tz"):
        assert name in tasksmith.tick.__all__
    assert "execution_id" in tasksmith.events.__all__
    assert "emit_event" in tasksmith.events.__all__
    assert "append_metrics" in tasksmith.metrics.__all__


def test_clear_review_request_is_reexported_from_human():
    assert tasksmith.human.clear_review_request is tasksmith.pending.clear_review_request
    assert "clear_review_request" in tasksmith.human.__all__
    assert "clear_review_request" in tasksmith.pending.__all__


def test_lower_layers_do_not_import_higher_ones():
    assert not any(v is tasksmith.tick for v in vars(tasksmith.human).values())
    assert "tasksmith.tick" not in inspect.getsource(tasksmith.human)
    assert "tasksmith.human" not in inspect.getsource(tasksmith.ops)
