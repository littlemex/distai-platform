"""Interleaving: every round runs every implementation once, and the order
rotates so that over len(impls) rounds each implementation takes each
position exactly once."""

from collections import Counter

import pytest

from conftest import load

schedule = load("schedule")

IMPLS = ["cublas", "triton", "tlx", "fa4", "sdpa"]


def positions(orders):
    return Counter((impl, pos) for order in orders for pos, impl in enumerate(order))


@pytest.mark.parametrize("n", [1, 2, 3, 5])
def test_each_round_is_a_permutation(n):
    impls = IMPLS[:n]
    orders = [list(o) for o in schedule.schedule(impls, 2 * n + 1)]
    assert len(orders) == 2 * n + 1
    for order in orders:
        assert sorted(order) == sorted(impls)


@pytest.mark.parametrize("n", [2, 3, 4, 5])
@pytest.mark.parametrize("cycles", [1, 3])
def test_each_impl_takes_each_position_equally_often(n, cycles):
    impls = IMPLS[:n]
    orders = [list(o) for o in schedule.schedule(impls, cycles * n)]
    counts = positions(orders)
    for impl in impls:
        for pos in range(n):
            assert counts[(impl, pos)] == cycles, f"{impl} at position {pos}: {counts[(impl, pos)]} != {cycles}"


def test_every_window_of_len_impls_rounds_is_balanced():
    impls = IMPLS[:4]
    orders = [list(o) for o in schedule.schedule(impls, 15)]
    for start in range(len(orders) - len(impls) + 1):
        counts = positions(orders[start:start + len(impls)])
        assert set(counts.values()) == {1}, f"rounds {start}..{start + len(impls) - 1} are not balanced"


def test_order_changes_between_rounds():
    orders = [list(o) for o in schedule.schedule(IMPLS[:3], 3)]
    assert orders[0] != orders[1] != orders[2]


def test_positions_agree_with_schedule():
    table = schedule.positions(IMPLS[:3], 6)
    for name, pos in table.items():
        assert [o.index(name) for o in schedule.schedule(IMPLS[:3], 6)] == pos


def test_input_is_not_mutated():
    impls = list(IMPLS[:3])
    schedule.schedule(impls, 6)
    assert impls == IMPLS[:3]


@pytest.mark.parametrize("rounds", [0, -1])
def test_rounds_must_be_positive(rounds):
    with pytest.raises(ValueError):
        schedule.schedule(IMPLS[:2], rounds)
