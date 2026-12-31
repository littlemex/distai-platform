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
    ``run_id``, ``replica``, ``attempt`` or ``rank`` (RFC #169 section 7:
    "no two writers append to one file" -- a mix of identities in one file
    means that invariant was violated upstream, and reading the file as if
    it were one rank's own history would silently merge two different
    runs; review finding 9).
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
        identity = (obj.get("run_id"), obj.get("replica"), obj.get("attempt"), obj.get("rank"))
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
