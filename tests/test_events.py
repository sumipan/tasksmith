import typing

import pytest

from tasksmith.errors import InvalidValueError
from tasksmith.events import EVENT_KINDS, EventKind, TasksmithEvent


def _event(kind: str) -> TasksmithEvent:
    return TasksmithEvent(
        kind=kind,  # type: ignore[arg-type]
        task_gid="1", task_name="t", permalink_url="", summary="s",
        execution_id="e", actor="a", ts="2026-01-01T00:00:00Z",
    )


def test_event_kinds_match_literal() -> None:
    assert EVENT_KINDS == typing.get_args(EventKind)


@pytest.mark.parametrize("kind", EVENT_KINDS)
def test_every_kind_accepted(kind: str) -> None:
    assert _event(kind).kind == kind


def test_unknown_kind_refused_with_hint() -> None:
    with pytest.raises(InvalidValueError) as ei:
        _event("nope")
    assert ei.value.hint and all(k in ei.value.hint for k in EVENT_KINDS)
