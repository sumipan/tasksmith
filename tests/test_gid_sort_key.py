from tasksmith.store import gid_sort_key

GIDS = ["10", "9", "abc", "-1", "2"]


def test_default_order_sorts_non_numeric_as_zero() -> None:
    assert sorted(GIDS, key=gid_sort_key) == ["-1", "abc", "2", "9", "10"]


def test_non_numeric_last_order() -> None:
    ordered = sorted(GIDS, key=lambda g: gid_sort_key(g, non_numeric_last=True))
    assert ordered == ["2", "9", "10", "-1", "abc"]
