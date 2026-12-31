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

RFC #169 section 6 also names a seeded random order as an available
design alongside this one; ``order_record``'s ``seed``/``design``
parameters already have room to describe one, but nothing in this module
generates one (review finding 16, round 2, deferred explicitly: a seeded
random order's own balance guarantee is not specified anywhere this
change can point to, so adding one now would be guessing at a design
rather than implementing one; see the README's Known issues).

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


def _positions_over(orders, impls):
    """For each implementation, its 0-based position in each row of
    ``orders`` (a list of already-decided per-round orders -- either the
    planned schedule, or ``timing.interleaved``'s own record of which
    implementations it actually attempted each round; see
    ``order_record``'s ``executed`` parameter, review finding 10, round 2)."""
    table = {name: [] for name in impls}
    for order in orders:
        for pos, name in enumerate(order):
            table[name].append(pos)
    return table


def _predecessors_over(orders, impls):
    """For each implementation, the implementation that ran right before it
    in each row of ``orders``, or ``None`` for the one in position 0 (the
    switch from the end of one round to the start of the next is not part
    of a balanced design; RFC #169 section 6)."""
    table = {name: [] for name in impls}
    for order in orders:
        for pos, name in enumerate(order):
            table[name].append(order[pos - 1] if pos > 0 else None)
    return table


def _is_balanced_over(orders, impls):
    """Whether, across the rows of ``orders``, every ordered pair of
    distinct implementations occurred as consecutive (predecessor,
    follower) the same number of times (a carry-over balanced design; RFC
    #169 section 6, F8). Trivially true for zero or one implementation (no
    pair to balance). Counts every ordered pair over the rows actually
    given (not an assumed, unbroken schedule), so a round count that is
    not a whole number of sets, a design that never balances at all (like
    the plain rotation this one replaced), a run an implementation
    failure cut short (review finding 10, round 2: ``orders`` can then be
    the actually-executed rows, shorter for the implementations that
    failed early), or an odd round count for two implementations (15
    rounds split 8 versus 7) is correctly reported as not balanced.
    Counting only "is each implementation preceded equally often by the
    *other* implementations it was ever preceded by" would be vacuous for
    exactly two implementations, since each has only one possible
    predecessor whatever its count -- that check alone would call this
    ``True`` for ``orders=[["a", "b"]]`` although ``b`` followed ``a``
    once and ``a`` never followed ``b``."""
    names = list(impls)
    if len(names) <= 1:
        return True
    pair_counts = {}
    for order in orders:
        for pos in range(1, len(order)):
            pair = (order[pos - 1], order[pos])
            pair_counts[pair] = pair_counts.get(pair, 0) + 1
    expected_pairs = {(x, y) for x in names for y in names if x != y}
    if set(pair_counts) != expected_pairs:
        return False
    return len(set(pair_counts.values())) <= 1


def positions(impls, rounds):
    """For each implementation, its 0-based position in each round of the
    *planned* schedule (``schedule(impls, rounds)``); see ``order_record``
    for the actually-executed equivalent."""
    return _positions_over(schedule(impls, rounds), impls)


def predecessors(impls, rounds):
    """For each implementation, the implementation that ran right before it
    in each round of the *planned* schedule, or ``None`` for the one in
    position 0 (the switch from the end of one round to the start of the
    next is not part of a balanced design; RFC #169 section 6)."""
    return _predecessors_over(schedule(impls, rounds), impls)


def is_balanced(impls, rounds):
    """Whether the *planned* schedule (``schedule(impls, rounds)``) is
    carry-over balanced; see ``_is_balanced_over`` for what "balanced"
    means and ``order_record`` for checking what was actually executed
    instead."""
    return _is_balanced_over(schedule(impls, rounds), list(impls))


def order_record(impls, rounds, design="carry-over-balanced", seed=None, sets=None, executed=None):
    """``timing.order`` (RFC #169 sections 4 and 6): how the implementations
    of one case were ordered this run. ``sets`` is the number of balanced
    sets ``rounds`` covers for this design (``rounds / set_size(len(impls))``
    when that is exact, i.e. whenever the caller already rounded ``rounds``
    with ``rounded_rounds``); left as given (``None`` by default) for a
    design this module does not itself generate, such as a migrated
    record's unknown design.

    ``executed``, when given, is the per-round list of implementations
    ``timing.interleaved`` actually attempted that round (``None`` by
    default, falling back to the planned ``schedule(impls, rounds)``):
    an implementation failing mid-run drops out of every round after the
    one it failed in, so the rows actually run are shorter for it than
    the plan assumed, and ``balanced``/``positions``/``predecessors``
    must describe what ran, not what was planned (review finding 10,
    round 2 -- this module used to have no way to report on anything but
    the plan, so a case's own records called every surviving
    implementation's schedule "balanced" even when a different
    implementation's mid-run failure had actually broken it)."""
    names = list(impls)
    orders = executed if executed is not None else schedule(names, rounds)
    return {
        "design": design,
        "seed": seed,
        "sets": sets,
        "balanced": _is_balanced_over(orders, names),
        "positions": _positions_over(orders, names),
        "predecessors": _predecessors_over(orders, names),
    }
