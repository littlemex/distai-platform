"""Reading a step file (CONTRACT.md #3,
``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl``) into intervals
that an extractor can attribute samples against.

Imports nothing beyond the standard library.
"""

import json

from accelbench_step.nvtx_names import STEPS_FILE_SCHEMA as SCHEMA


class StepFileError(ValueError):
    """The file is not a valid step file (CONTRACT.md #3)."""


def read_step_file(path_or_lines):
    """``(clock_pair, intervals)`` of one rank's step file.

    ``clock_pair`` is the ``{"CLOCK_MONOTONIC_ns", "CLOCK_REALTIME_ns",
    "uncertainty_ns"}`` dict of the file's required first line.
    ``intervals`` is every following line, each a dict with at least
    ``run_id``, ``replica``, ``attempt``, ``rank``, ``step``, ``phase``,
    ``start_ns``, ``end_ns``, ``clock``, in file order.

    ``path_or_lines`` is a path (read as UTF-8) or an iterable of lines (for
    tests, so a fixture need not touch disk). Raises ``StepFileError`` when
    the first line is not the ``clock_pair`` line, when a later line is one,
    when a line is not valid JSON, or when two interval lines disagree on
    ``run_id``, ``replica``, ``attempt``, ``rank`` or ``pid`` (RFC #169
    section 7: "no two writers append to one file" -- a mix of identities
    in one file means that invariant was violated upstream, and reading
    the file as if it were one rank's own history would silently merge two
    different runs; review finding 9). ``pid`` joined the compared fields
    in review's second round, finding 11: a process that forks *after*
    writing its first interval line shares its parent's cached
    ``accelbench_step`` writer, including that writer's own ``self.pid``
    (set once, at construction, in the parent), so a child-written line
    looks identical to its parent's on every *other* field while still
    being a second, concurrent writer into the same file -- a real OS
    ``pid`` is unique to one process for the file's lifetime, and only
    this field can tell the two apart.
    """
    if isinstance(path_or_lines, str):
        with open(path_or_lines, encoding="utf-8") as f:
            lines = f.readlines()
    else:
        lines = list(path_or_lines)
    if not lines:
        raise StepFileError("step file is empty; the clock_pair line is required")
    clock_pair = None
    intervals = []
    for n, raw in enumerate(lines, 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError as e:
            raise StepFileError(f"line {n}: not valid JSON: {e}") from e
        if obj.get("schema") != SCHEMA:
            raise StepFileError(f"line {n}: schema is {obj.get('schema')!r}, expected {SCHEMA!r}")
        if obj.get("kind") == "clock_pair":
            if n != 1:
                raise StepFileError(f"line {n}: a second clock_pair line (the first is required "
                                     "to be line 1 and only line 1)")
            clock_pair = obj
            continue
        if clock_pair is None:
            raise StepFileError(f"line {n}: an interval line before the required clock_pair "
                                 "first line")
        identity = (obj.get("run_id"), obj.get("replica"), obj.get("attempt"), obj.get("rank"), obj.get("pid"))
        if intervals and identity != intervals[0][0]:
            raise StepFileError(
                f"line {n}: (run_id, replica, attempt, rank) is {identity!r}, but line 1's "
                f"interval was {intervals[0][0]!r}; this file mixes two writers' identities "
                "(RFC #169 section 7: \"no two writers append to one file\")")
        intervals.append((identity, obj))
    if clock_pair is None:
        raise StepFileError("no clock_pair line found")
    return clock_pair, [obj for _, obj in intervals]


def monotonic_to_realtime_ns(clock_pair, monotonic_ns):
    """Convert a ``CLOCK_MONOTONIC`` nanosecond reading taken in the same
    process as ``clock_pair`` into ``CLOCK_REALTIME`` nanoseconds, using the
    pair's own readings as the offset (RFC #169 section 14, "CPU
    profiles")."""
    offset = clock_pair["CLOCK_REALTIME_ns"] - clock_pair["CLOCK_MONOTONIC_ns"]
    return monotonic_ns + offset


class IntervalIndex:
    """Step and phase intervals of one rank, ready for point containment
    lookups by ``start_ns``/``end_ns`` (both ``CLOCK_MONOTONIC`` nanoseconds,
    the step file's own clock). Linear scan: a rank's step file is small
    enough (one line per step/phase, not per sample) that this needs no
    interval tree."""

    def __init__(self, intervals):
        self.steps = sorted((i for i in intervals if i.get("phase") is None), key=lambda i: i["start_ns"])
        self.phases = sorted((i for i in intervals if i.get("phase") is not None), key=lambda i: i["start_ns"])

    def step_at(self, ns):
        """The step interval containing ``ns``, or ``None``."""
        for i in self.steps:
            if i["start_ns"] <= ns < i["end_ns"]:
                return i
        return None

    def phase_at(self, ns, step_n=None):
        """The narrowest (innermost) phase interval containing ``ns``, or
        ``None`` when none does. When a phase interval's own ``step`` field
        is set (not ``None``) and ``step_n`` is given, that phase is only a
        candidate when the two agree: a phase explicitly tagged with one
        step is never attributed to a different step merely because their
        time ranges happen to overlap (review finding 14 -- a phase that
        outlives its own step, or two steps whose phase ranges physically
        overlap, must not be matched on time alone when the phase line
        itself already says which step it belongs to). A phase with no
        ``step`` field (or ``None``) matches on time alone, as before."""
        containing = [i for i in self.phases if i["start_ns"] <= ns < i["end_ns"]
                      and (i.get("step") is None or step_n is None or i["step"] == step_n)]
        if not containing:
            return None
        return min(containing, key=lambda i: i["end_ns"] - i["start_ns"])

    def attribute(self, ns):
        """``(step, phase)`` for a sample or launch at ``ns``: the
        containing step's ``step`` number (``None`` when ``ns`` is outside
        every step interval) and the narrowest containing phase's ``phase``
        name (``None`` when there is none, including when ``ns`` is outside
        every step)."""
        step_interval = self.step_at(ns)
        if step_interval is None:
            return None, None
        phase_interval = self.phase_at(ns, step_interval["step"])
        return step_interval["step"], (phase_interval["phase"] if phase_interval else None)

    def attribute_many(self, ns_sorted):
        """``(step, [phase, ...])`` for each ``ns`` in ``ns_sorted`` (an
        iterable already sorted ascending), computed with one sweep over
        this index's own boundaries instead of one linear scan per
        ``ns`` (second-round review finding 16: a real serving capture
        had about 11,000 step/phase intervals against about 650,000 perf
        samples, so a per-sample scan is roughly 7 billion point-in-
        interval tests; this is O(intervals + samples) once the samples
        are sorted, which every caller of this method already needs to
        do for its own output ordering). ``phase`` is every phase
        interval actually containing ``ns`` at every nesting level, not
        only the narrowest one (second-round review finding 4: RFC #169
        section 8's "kernels launched in that interval" is true of every
        phase a launch is nested inside, not only the innermost), in
        outer-to-inner order, each honoring its own ``step`` tag exactly
        as ``phase_at`` does. Do not call ``step_at``/``phase_at``/
        ``attribute`` in a loop over many timestamps against one index;
        this method exists so nothing has to.
        """
        events = []
        for i in self.steps:
            events.append((i["start_ns"], 1, i))
            events.append((i["end_ns"], 0, i))
        for i in self.phases:
            events.append((i["start_ns"], 2, i))
            events.append((i["end_ns"], 0, i))
        # At one timestamp: an ending interval (0) is removed before a
        # starting step (1) or phase (2) is added, so a half-open
        # `[start, end)` interval that ends exactly where the next one
        # begins is handled correctly; a step starts before a phase
        # opened at the same instant, so the phase's own step tag can
        # already see its step active.
        events.sort(key=lambda e: (e[0], e[1]))
        active_step = None
        active_phases = []  # insertion order is nesting order: NVTX push/pop is well-nested on one thread
        ei, n_events = 0, len(events)
        for ns in ns_sorted:
            while ei < n_events and events[ei][0] <= ns:
                _, kind, interval = events[ei]
                if kind == 0:
                    if interval.get("phase") is None:
                        if active_step is interval:
                            active_step = None
                    else:
                        active_phases[:] = [p for p in active_phases if p is not interval]
                elif kind == 1:
                    active_step = interval
                else:
                    active_phases.append(interval)
                ei += 1
            step_n = active_step["step"] if active_step is not None else None
            phase_names = [
                p["phase"] for p in active_phases
                if p.get("step") is None or step_n is None or p["step"] == step_n
            ]
            yield step_n, phase_names

    def split(self, start_ns, end_ns):
        """Split ``[start_ns, end_ns)`` at every step/phase boundary it
        crosses, yielding ``(piece_start, piece_end, step, phase)`` pieces
        that each have one constant attribution (``attribute(piece_start)``
        is the same for every point in ``[piece_start, piece_end)``).

        Review finding 1: a CPU-side duration that spans more than one
        step/phase interval -- for example a ``py-spy`` chrometrace span
        covering several raw samples that were merged because they shared
        a frame -- must be divided at the boundary it crosses, with each
        piece's own duration credited to its own interval, not the whole
        span credited to whichever interval its first instant happened to
        land in."""
        boundaries = {start_ns, end_ns}
        for i in self.steps:
            if start_ns < i["start_ns"] < end_ns:
                boundaries.add(i["start_ns"])
            if start_ns < i["end_ns"] < end_ns:
                boundaries.add(i["end_ns"])
        for i in self.phases:
            if start_ns < i["start_ns"] < end_ns:
                boundaries.add(i["start_ns"])
            if start_ns < i["end_ns"] < end_ns:
                boundaries.add(i["end_ns"])
        points = sorted(boundaries)
        for a, b in zip(points, points[1:]):
            if a >= b:
                continue
            step_n, phase_n = self.attribute(a)
            yield a, b, step_n, phase_n
