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


# -- predecessors / is_balanced / order_record (RFC #169 sections 4, 6) --

def test_predecessors_first_position_has_none():
    table = schedule.predecessors(IMPLS[:3], 3)
    for name, preds in table.items():
        orders = [list(o) for o in schedule.schedule(IMPLS[:3], 3)]
        for order, pred in zip(orders, preds):
            pos = order.index(name)
            assert pred == (order[pos - 1] if pos > 0 else None)


def test_rotate_by_one_is_balanced_for_two_implementations_on_an_even_round_count():
    assert schedule.is_balanced(IMPLS[:2], 6) is True


def test_rotate_by_one_is_not_balanced_for_two_implementations_on_an_odd_round_count():
    # Review finding 5: the previous version of is_balanced returned True
    # unconditionally for two implementations ("there is only one
    # possible predecessor"), so it never noticed that an odd round count
    # splits the two orderings unevenly (15 rounds: 8 versus 7).
    assert schedule.is_balanced(IMPLS[:2], 1) is False
    assert schedule.is_balanced(IMPLS[:2], 15) is False


def test_is_balanced_counts_every_ordered_pair_not_only_incoming_ones():
    # b follows a once, a never follows b -- unbalanced, even though each
    # implementation individually saw only one distinct predecessor (the
    # previous per-name check could not fail on that by itself).
    assert schedule.is_balanced(["a", "b"], 1) is False


def test_rotate_by_one_is_not_balanced_for_three_or_more():
    # RFC #169 section 6, F8: with rotate-by-one, a given implementation is
    # always preceded by the same one implementation, never by the others.
    assert schedule.is_balanced(IMPLS[:3], 9) is False
    assert schedule.is_balanced(IMPLS[:5], 15) is False


def test_is_balanced_trivial_for_zero_or_one_implementation():
    assert schedule.is_balanced([], 3) is True
    assert schedule.is_balanced(IMPLS[:1], 3) is True


def test_order_record_shape():
    rec = schedule.order_record(IMPLS[:3], 6)
    assert rec["design"] == "rotate-one"
    assert rec["seed"] is None and rec["sets"] is None
    assert rec["balanced"] is False
    assert rec["positions"] == schedule.positions(IMPLS[:3], 6)
    assert rec["predecessors"] == schedule.predecessors(IMPLS[:3], 6)


def test_order_record_honors_design_and_seed_arguments():
    rec = schedule.order_record(IMPLS[:2], 4, design="carry-over-balanced", seed=42, sets=2)
    assert rec["design"] == "carry-over-balanced"
    assert rec["seed"] == 42
    assert rec["sets"] == 2
