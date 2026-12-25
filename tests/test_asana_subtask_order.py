"""Contracts of subtask ordering plans."""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from tasksmith.asana.errors import AsanaAPIError
from tasksmith.asana.subtasks import SubtaskMove, list_subtask_gids, plan_moves, plan_order


def _row(gid: str, completed: bool = False, due_on: str | None = None) -> dict[str, Any]:
    return {"gid": gid, "completed": completed, "due_on": due_on}


def test_plan_order_groups_and_sorts() -> None:
    rows = [
        _row("done", completed=True, due_on="2020-01-01"),
        _row("nodue1"),
        _row("late", due_on="2026-05-02"),
        _row("early", due_on="2026-05-01"),
        _row("nodue2"),
        _row("done2", completed=True),
    ]
    assert plan_order(rows) == ("early", "late", "nodue1", "nodue2", "done", "done2")


def test_plan_order_ties_keep_input_order() -> None:
    rows = [_row("b", due_on="2026-01-01"), _row("a", due_on="2026-01-01")]
    assert plan_order(rows) == ("b", "a")


@pytest.mark.parametrize(
    "rows",
    [
        [_row("a"), _row("a")],
        [{"gid": "a", "completed": "no", "due_on": None}],
    ],
)
def test_plan_order_rejects_bad_rows(rows: list[dict[str, Any]]) -> None:
    with pytest.raises(ValueError):
        plan_order(rows)


def _apply(current: list[str], moves: tuple[SubtaskMove, ...]) -> list[str]:
    work = list(current)
    for m in moves:
        work.remove(m.gid)
        if m.insert_before is not None:
            work.insert(work.index(m.insert_before), m.gid)
        else:
            assert m.insert_after is not None
            work.insert(work.index(m.insert_after) + 1, m.gid)
    return work


def _lcs(a: list[str], b: list[str]) -> int:
    table = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            table[i + 1][j + 1] = (
                table[i][j] + 1 if x == y else max(table[i][j + 1], table[i + 1][j])
            )
    return table[-1][-1]


def test_plan_moves_reaches_target_minimally_for_all_permutations() -> None:
    current = list("abcde")
    for perm in itertools.permutations(current):
        target = list(perm)
        moves = plan_moves(current, target)
        assert _apply(current, moves) == target
        assert len(moves) == len(target) - _lcs(current, target)


def test_plan_moves_identical_orders_need_no_moves() -> None:
    assert plan_moves(["a", "b"], ["a", "b"]) == ()


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (["a", "b"], ["a"]),
        (["a", "b"], ["a", "c"]),
        (["a", "a"], ["a", "a"]),
    ],
)
def test_plan_moves_rejects_inconsistent_input(current: list[str], target: list[str]) -> None:
    with pytest.raises(ValueError):
        plan_moves(current, target)


def test_list_subtask_gids_keeps_order_and_strips() -> None:
    rows = [{"gid": " 2 "}, {"gid": "1"}]
    assert list_subtask_gids(rows) == ("2", "1")


@pytest.mark.parametrize("row", [{"gid": "  "}, {"gid": ""}, {}])
def test_list_subtask_gids_rejects_empty_gid(row: dict[str, Any]) -> None:
    with pytest.raises(AsanaAPIError):
        list_subtask_gids([{"gid": "1"}, row])
