"""The order in which implementations are timed (RFC #169 section 6).

The default is carry-over balanced: a Williams design. For ``n``
implementations, one *set* is ``n`` rounds when ``n`` is even, ``2n``
rounds when ``n`` is odd; within a set, every implementation follows every
other implementation an equal number of times across the rounds (the
switch from the end of one round to the start of the next is not part of
the balance -- every round still starts with one discarded measurement of
its first implementation, so a slow drift of the GPU during a run affects
every implementation alike and no implementation is always preceded by
the same one other implementation, as a plain rotation would be, F8).
``--rounds`` is rounded up to a whole number of sets (``rounded_rounds``);
the rounding itself is recorded in ``timing.rounds``.

The even-``n`` square below is the standard construction for a Latin
square balanced for immediate carry-over (every ordered pair of distinct
treatments occurs as a consecutive pair exactly once across its ``n``
rows): row ``i``, column ``j`` is ``(j // 2 + i) % n`` for an even ``j``,
``(n - (j - 1) // 2 - 1 + i) % n`` for an odd one. For odd ``n`` the same
square is not balanced on its own (it is still a Latin square, so it is
*position*-balanced, but several ordered pairs are missing entirely and
others are doubled); appending each of its rows reversed gives the
standard ``2n``-row fix, after which every ordered pair occurs exactly
twice.
"""


def _williams_square(n):
    """One ``n``-row Latin square (each row and each column a permutation
    of ``range(n)``), balanced for immediate carry-over on its own when
    ``n`` is even; see the module docstring."""
    rows = []
    for i in range(n):
        row = []
        for j in range(n):
            if j % 2 == 0:
                val = (j // 2 + i) % n
            else:
                val = (n - (j - 1) // 2 - 1 + i) % n
            row.append(val)
        rows.append(row)
    return rows


def set_size(n):
    """Rounds in one balanced set for ``n`` implementations (RFC #169
    section 6): ``n`` when even, ``2n`` when odd; 1 for 0 or 1
    implementation (nothing to balance, so every round is its own,
    trivially balanced, "set")."""
    if n <= 1:
        return 1
    return n if n % 2 == 0 else 2 * n


def rounded_rounds(n, requested):
    """``requested`` rounded up to a whole number of balanced sets for
    ``n`` implementations (RFC #169 section 6: 15 becomes 18 for three
    implementations, whose set size is 6)."""
    if requested < 1:
        raise ValueError("requested must be >= 1")
    size = set_size(n)
    return -(-requested // size) * size


def carry_over_balanced_set(impls):
    """One balanced set (RFC #169 section 6) of ``impls``, as a list of
    rows (each a permutation of ``impls``): the Williams square above for
    an even number of implementations, that square followed by each of
    its rows reversed for an odd number, or a single row for 0 or 1."""
    names = list(impls)
    n = len(names)
    if n <= 1:
        return [list(names)] if n else []
    square = _williams_square(n)
    if n % 2 == 1:
        square = square + [list(reversed(row)) for row in square]
    return [[names[idx] for idx in row] for row in square]


def schedule(impls, rounds):
    """The order of every round, as a list of ``rounds`` lists: whole
    balanced sets back to back, truncated to ``rounds`` rows (the caller
    decides whether ``rounds`` is itself already a whole number of sets;
    ``rounded_rounds`` computes that)."""
    if rounds < 1:
        raise ValueError("rounds must be >= 1")
    names = list(impls)
    if not names:
        return [[] for _ in range(rounds)]
    one_set = carry_over_balanced_set(names)
    reps = -(-rounds // len(one_set))
    return (one_set * reps)[:rounds]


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
    same number of times (a carry-over balanced design; RFC #169 section
    6, F8). Trivially true for zero or one implementation (no pair to
    balance). Counts every ordered pair over the schedule actually run
    (not an assumed, unbroken one), so a round count that is not a whole
    number of sets -- or a design that never balances at all, like the
    plain rotation this one replaced -- is correctly reported as not
    balanced instead of only checking each name's own predecessors."""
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


def order_record(impls, rounds, design="carry-over-balanced", seed=None, sets=None):
    """``timing.order`` (RFC #169 sections 4 and 6): how the implementations
    of one case were ordered this run. ``sets`` is the number of balanced
    sets ``rounds`` covers for this design (``rounds / set_size(len(impls))``
    when that is exact, i.e. whenever the caller already rounded ``rounds``
    with ``rounded_rounds``); left as given (``None`` by default) for a
    design this module does not itself generate, such as a migrated
    record's unknown design."""
    names = list(impls)
    return {
        "design": design,
        "seed": seed,
        "sets": sets,
        "balanced": is_balanced(names, rounds),
        "positions": positions(names, rounds),
        "predecessors": predecessors(names, rounds),
    }
