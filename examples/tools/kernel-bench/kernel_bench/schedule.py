"""The order in which implementations are timed.

Every round times every implementation once, and the order rotates by one
position per round: with implementations ``[a, b, c]``, round 0 is
``a b c``, round 1 is ``b c a``, round 2 is ``c a b``, round 3 is ``a b c``
again. A slow drift of the GPU (clock, temperature, power) during a run then
affects every implementation alike, and no implementation always runs right
after the same neighbour. With a number of rounds that is a multiple of the
number of implementations, every implementation takes every position equally
often.
"""


def rotated_order(impls, round_index):
    """The order of ``impls`` in round ``round_index`` (0-based)."""
    impls = list(impls)
    if round_index < 0:
        raise ValueError("round_index must be >= 0")
    if not impls:
        return []
    shift = round_index % len(impls)
    return impls[shift:] + impls[:shift]


def schedule(impls, rounds):
    """The order of every round, as a list of ``rounds`` lists."""
    if rounds < 1:
        raise ValueError("rounds must be >= 1")
    return [rotated_order(impls, r) for r in range(rounds)]


def positions(impls, rounds):
    """For each implementation, its 0-based position in each round."""
    table = {name: [] for name in impls}
    for order in schedule(impls, rounds):
        for pos, name in enumerate(order):
            table[name].append(pos)
    return table


def predecessors(impls, rounds):
    """For each implementation, the implementation that ran right before it
    in each round, or ``None`` for the one in position 0 (the switch from
    the end of one round to the start of the next is not part of a
    balanced design; RFC #169 section 6)."""
    table = {name: [] for name in impls}
    for order in schedule(impls, rounds):
        for pos, name in enumerate(order):
            table[name].append(order[pos - 1] if pos > 0 else None)
    return table


def is_balanced(impls, rounds):
    """Whether, across ``rounds`` rounds, every ordered pair of distinct
    implementations occurred as consecutive (predecessor, follower) the
    same number of times (a carry-over balanced design; RFC #169 section 6,
    F8). Trivially true for zero or one implementation (no pair to
    balance); the rotate-by-one order used until step 3 is not balanced
    for two or more -- review finding 5: counting only "is each
    implementation preceded equally often by the *other* implementations
    it was ever preceded by" (the previous check) is vacuous for exactly
    two implementations, since each has only one possible predecessor
    whatever its count, and ``is_balanced(["a", "b"], 1)`` returned
    ``True`` although ``b`` followed ``a`` once and ``a`` never followed
    ``b``; counting every ordered pair over the schedule actually run
    (not the first ``rounds`` of an assumed, unbroken schedule) also fixes
    an odd round count for two implementations (15 rounds split 8 versus
    7, not balanced either)."""
    names = list(impls)
    if len(names) <= 1:
        return True
    pair_counts = {}
    for order in schedule(names, rounds):
        for pos in range(1, len(order)):
            pair = (order[pos - 1], order[pos])
            pair_counts[pair] = pair_counts.get(pair, 0) + 1
    expected_pairs = {(x, y) for x in names for y in names if x != y}
    if set(pair_counts) != expected_pairs:
        return False
    return len(set(pair_counts.values())) <= 1


def order_record(impls, rounds, design="rotate-one", seed=None, sets=None):
    """``timing.order`` (RFC #169 sections 4 and 6): how the implementations
    of one case were ordered this run. ``sets`` is ``None`` for the
    rotate-by-one design (it is not organised into sets of rounds; that
    starts with the carry-over-balanced design of step 3)."""
    names = list(impls)
    return {
        "design": design,
        "seed": seed,
        "sets": sets,
        "balanced": is_balanced(names, rounds),
        "positions": positions(names, rounds),
        "predecessors": predecessors(names, rounds),
    }
