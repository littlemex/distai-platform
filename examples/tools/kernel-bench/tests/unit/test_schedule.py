"""Interleaving: every round runs every implementation once (RFC #169
section 6's carry-over-balanced Williams design). Over one balanced set
(``schedule.set_size(n)`` rounds) each implementation takes each position
equally often, and every ordered pair of distinct implementations occurs
as a consecutive (predecessor, follower) pair the same number of times."""

from collections import Counter

import pytest

from conftest import load

schedule = load("schedule")

IMPLS = ["cublas", "triton", "tlx", "fa4", "sdpa", "cutlass"]


def positions(orders):
    return Counter((impl, pos) for order in orders for pos, impl in enumerate(order))


@pytest.mark.parametrize("n", [1, 2, 3, 5, 6])
def test_each_round_is_a_permutation(n):
    impls = IMPLS[:n]
    orders = [list(o) for o in schedule.schedule(impls, 2 * n + 1)]
    assert len(orders) == 2 * n + 1
    for order in orders:
        assert sorted(order) == sorted(impls)


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
@pytest.mark.parametrize("cycles", [1, 3])
def test_each_impl_takes_each_position_equally_often(n, cycles):
    impls = IMPLS[:n]
    orders = [list(o) for o in schedule.schedule(impls, cycles * n)]
    counts = positions(orders)
    for impl in impls:
        for pos in range(n):
            assert counts[(impl, pos)] == cycles, f"{impl} at position {pos}: {counts[(impl, pos)]} != {cycles}"


def test_every_set_is_position_balanced():
    # Position balance (every implementation at every position equally
    # often) holds over one whole balanced set, not over every sliding
    # window of len(impls) rounds -- that stronger property was specific
    # to the plain rotation this design replaced (RFC #169 section 6, F8).
    # For an odd n the set (size 2n: the Williams square plus a
    # row-reversed copy) is already position-balanced after just the
    # first n rows -- the second half exists for carry-over (pair)
    # balance, not position balance -- so each (impl, position) pair
    # occurs ``size // n`` times over the whole set, not necessarily 1.
    for n in range(2, 7):
        impls = IMPLS[:n]
        size = schedule.set_size(n)
        orders = [list(o) for o in schedule.schedule(impls, size)]
        counts = positions(orders)
        expected = size // n
        assert set(counts.values()) == {expected}, (
            f"n={n}: one set of {size} rounds is not evenly position-balanced"
        )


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


def test_two_implementations_are_balanced_on_a_whole_number_of_sets():
    # n=2's Williams square is a plain rotation (the only 2-row Latin
    # square there is), so a whole set (set_size(2) == 2) is balanced.
    assert schedule.is_balanced(IMPLS[:2], 6) is True


def test_two_implementations_are_not_balanced_on_a_partial_set():
    # Review finding 5: the previous version of is_balanced returned True
    # unconditionally for two implementations ("there is only one
    # possible predecessor"), so it never noticed that a round count that
    # is not a whole number of sets splits the two orderings unevenly (15
    # rounds: 8 versus 7).
    assert schedule.is_balanced(IMPLS[:2], 1) is False
    assert schedule.is_balanced(IMPLS[:2], 15) is False


def test_is_balanced_counts_every_ordered_pair_not_only_incoming_ones():
    # b follows a once, a never follows b -- unbalanced, even though each
    # implementation individually saw only one distinct predecessor (the
    # previous per-name check could not fail on that by itself).
    assert schedule.is_balanced(["a", "b"], 1) is False


@pytest.mark.parametrize("n", [2, 3, 4, 5, 6])
def test_a_whole_balanced_set_is_balanced_for_any_number_of_implementations(n):
    # RFC #169 section 6: the carry-over-balanced design (unlike the plain
    # rotation it replaced, F8) is balanced over exactly one of its own
    # sets, for any n -- schedule.set_size(n) rounds, even or odd.
    assert schedule.is_balanced(IMPLS[:n], schedule.set_size(n)) is True


@pytest.mark.parametrize("n", [3, 4, 5, 6])
def test_a_partial_set_is_not_balanced_for_three_or_more(n):
    size = schedule.set_size(n)
    assert schedule.is_balanced(IMPLS[:n], size - 1) is False


def test_is_balanced_trivial_for_zero_or_one_implementation():
    assert schedule.is_balanced([], 3) is True
    assert schedule.is_balanced(IMPLS[:1], 3) is True


def test_order_record_shape():
    rec = schedule.order_record(IMPLS[:3], 6)
    assert rec["design"] == "carry-over-balanced"
    assert rec["seed"] is None and rec["sets"] is None
    assert rec["balanced"] is True  # 6 rounds is one whole set for n=3 (set_size(3) == 6)
    assert rec["positions"] == schedule.positions(IMPLS[:3], 6)
    assert rec["predecessors"] == schedule.predecessors(IMPLS[:3], 6)


def test_order_record_honors_design_and_seed_arguments():
    rec = schedule.order_record(IMPLS[:2], 4, design="carry-over-balanced", seed=42, sets=2)
    assert rec["design"] == "carry-over-balanced"
    assert rec["seed"] == 42
    assert rec["sets"] == 2


# -- order_record's "executed" parameter (review finding 10, round 2: what
# actually ran, not the plan, after an implementation failed mid-run) --

def test_order_record_with_executed_describes_what_ran_not_the_plan():
    planned = schedule.order_record(IMPLS[:3], 6)
    assert planned["balanced"] is True  # set_size(3) == 6: the plan alone is already balanced
    # "tlx" (IMPLS[2]) is excluded from every round after the first, as a
    # real mid-run failure would leave it.
    executed = [list(o) for o in schedule.schedule(IMPLS[:3], 6)]
    executed = [executed[0]] + [[n for n in row if n != "tlx"] for row in executed[1:]]
    rec = schedule.order_record(IMPLS[:3], 6, sets=1, executed=executed)
    assert rec["balanced"] is False
    assert rec["positions"] != planned["positions"]
    assert len(rec["positions"]["tlx"]) == 1, "tlx only ran the one round before it dropped out"
    assert len(rec["positions"]["cublas"]) == 6, "the survivors still ran every round"


def test_order_record_without_executed_falls_back_to_the_plan():
    rec = schedule.order_record(IMPLS[:3], 6, sets=1)
    assert rec == schedule.order_record(IMPLS[:3], 6, sets=1, executed=None)
