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
    """Whether, across ``rounds`` rounds, every implementation followed
    every other implementation an equal number of times (a carry-over
    balanced design; RFC #169 section 6, F8). Trivially true for zero or
    one implementation (nothing to balance) and for two (there is only one
    possible predecessor); the rotate-by-one order used until step 3 is not
    balanced for three or more, which is exactly F8."""
    names = list(impls)
    if len(names) <= 2:
        return True
    others = set(names)
    for name, preds in predecessors(names, rounds).items():
        seen = [p for p in preds if p is not None]
        tally = {}
        for p in seen:
            tally[p] = tally.get(p, 0) + 1
        if set(tally) != (others - {name}) or len(set(tally.values())) > 1:
            return False
    return True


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
