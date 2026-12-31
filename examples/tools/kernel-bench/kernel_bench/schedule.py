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
