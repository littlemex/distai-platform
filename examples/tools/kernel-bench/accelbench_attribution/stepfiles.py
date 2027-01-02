"""Reading a step file
(``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl``) into intervals
that an extractor can attribute samples against.

Imports nothing beyond the standard library.
"""

import bisect
import json

from accelbench_step.nvtx_names import PAGED_ATTENTION_STEP_KINDS
from accelbench_step.nvtx_names import PAGED_ATTENTION_STEP_SCHEMA
from accelbench_step.nvtx_names import STEPS_FILE_SCHEMA as SCHEMA


class StepFileError(ValueError):
    """The file is not a valid step file."""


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
    different runs). ``pid`` is one of the compared fields because a process
    that forks *after* writing its first interval line shares its parent's cached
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


def read_paged_attention_step_file(path_or_lines):
    """Every row of one rank's ``paged-attention-rank<rank>.jsonl``
    (``accelbench_step.paged_attention.PagedAttentionStepWriter``, Issue
    #184), in file order, each carrying ``{"run_id", "replica",
    "attempt", "rank", "pid", "kind"}`` plus -- depending on ``kind``
    (``PAGED_ATTENTION_STEP_KINDS``) -- either ``{"step",
    "num_sequences", "q_lens_histogram", "kv_lens_histogram"}``
    (``"histogram"``, one line per engine step) or ``{"q_heads",
    "kv_heads", "head_dim", "block_size", "kv_cache_dtype",
    "sliding_window"}`` (``"config"``, at most one line per writer
    identity; Issue #184's own follow-up -- see
    ``accelbench_step.paged_attention``'s module docstring for both).
    This function does not itself split rows by ``kind``: a caller that
    only wants one (``accelbench_attribution.__main__``'s own
    ``_paged_attention_histograms``/``_paged_attention_configs``) filters
    the returned list itself.

    Unlike ``read_step_file``, there is no required first ``clock_pair``
    line (neither row shape here carries a wall-clock interval to
    convert between clocks for -- see ``paged_attention.py``'s own module
    docstring), so an empty file is simply zero rows, not an error: an
    engine that never scheduled a sequence (or was never run at all with
    ``ACCELBENCH_PAGED_ATTENTION_HOOK=1``) legitimately produces no
    lines. Raises ``StepFileError`` when a line is not valid JSON, has
    the wrong ``schema``, has a ``kind`` other than one of
    ``PAGED_ATTENTION_STEP_KINDS``, or disagrees with an earlier line in
    this same file on ``(run_id, replica, attempt, rank, pid)`` -- the
    same "no two writers append to one file" check ``read_step_file``
    already makes, for the same reason (a ``"config"`` row shares this
    check with every ``"histogram"`` row in the same file, since both are
    written by the one writer this file is named for)."""
    if isinstance(path_or_lines, str):
        with open(path_or_lines, encoding="utf-8") as f:
            lines = f.readlines()
    else:
        lines = list(path_or_lines)
    rows = []
    identity = None
    for n, raw in enumerate(lines, 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
        except ValueError as e:
            raise StepFileError(f"line {n}: not valid JSON: {e}") from e
        if obj.get("schema") != PAGED_ATTENTION_STEP_SCHEMA:
            raise StepFileError(
                f"line {n}: schema is {obj.get('schema')!r}, expected {PAGED_ATTENTION_STEP_SCHEMA!r}")
        if obj.get("kind") not in PAGED_ATTENTION_STEP_KINDS:
            raise StepFileError(f"line {n}: kind is {obj.get('kind')!r}, expected one of "
                                 f"{PAGED_ATTENTION_STEP_KINDS!r}")
        this_identity = (obj.get("run_id"), obj.get("replica"), obj.get("attempt"), obj.get("rank"), obj.get("pid"))
        if identity is None:
            identity = this_identity
        elif this_identity != identity:
            raise StepFileError(
                f"line {n}: (run_id, replica, attempt, rank, pid) is {this_identity!r}, but line "
                f"1's was {identity!r}; this file mixes two writers' identities (RFC #169 section "
                "7: \"no two writers append to one file\")")
        rows.append(obj)
    return rows


class IntervalIndex:
    """Step and phase intervals of one rank, ready for point containment
    lookups by ``start_ns``/``end_ns`` (both ``CLOCK_MONOTONIC`` nanoseconds,
    the step file's own clock). ``step_at``/``phase_at``/``attribute`` are a
    linear scan each: a rank's step file is small enough (one line per
    step/phase, not per sample) that one call needs no interval tree.
    ``split`` (below) is called once per CPU sample span by
    ``cpu_attribution``, so its own boundary lookup is backed by the
    ``_boundaries`` sorted list precomputed here instead, turning an
    O(intervals) scan per call into one ``bisect`` slice."""

    def __init__(self, intervals):
        self.steps = sorted((i for i in intervals if i.get("phase") is None), key=lambda i: i["start_ns"])
        self.phases = sorted((i for i in intervals if i.get("phase") is not None), key=lambda i: i["start_ns"])
        bounds = set()
        for i in self.steps + self.phases:
            bounds.add(i["start_ns"])
            bounds.add(i["end_ns"])
        self._boundaries = sorted(bounds)

    def _containing_steps(self, ns):
        """Every step interval containing ``ns``, in no particular order
        (callers that need the narrowest one call ``step_at``; callers
        that need every enclosing step number, the way a phase's own tag
        must be checked, use this directly)."""
        return [i for i in self.steps if i["start_ns"] <= ns < i["end_ns"]]

    def step_at(self, ns):
        """The narrowest (innermost) step interval containing ``ns``, or
        ``None`` when none does. Nested ``step()`` ranges are legal (RFC
        #169 section 14's recursive-``step`` test exercises this on the
        writer side); the same "narrowest wins" rule ``phase_at`` uses
        for nested phases applies here too, so a launch inside an inner
        step is attributed to that inner step, not the outer one it also
        happens to be inside."""
        containing = self._containing_steps(ns)
        if not containing:
            return None
        return min(containing, key=lambda i: i["end_ns"] - i["start_ns"])

    def phase_at(self, ns, step_n=None, enclosing_steps=None):
        """The narrowest (innermost) phase interval containing ``ns``, or
        ``None`` when none does. When a phase interval's own ``step`` field
        is set (not ``None``), that phase is only a candidate when its tag
        is one of ``enclosing_steps`` (every step number currently open at
        ``ns``, not only the single narrowest ``step_n``) -- a phase opened
        under an outer step still encloses a launch that happens inside a
        narrower step nested within it (``step(0)`` > ``phase("rollout",
        step=0)`` > ``step(1)``: at a point inside ``step(1)``, the
        narrowest step is ``1``, but ``rollout`` -- tagged ``0`` -- is
        still open and must still match). ``enclosing_steps`` defaults to
        ``{step_n}`` (the pre-existing, narrowest-only behaviour) when not
        given explicitly, and to the empty set when ``step_n`` is also
        ``None``, in which case every phase matches on time alone
        regardless of its own tag -- no step is open at all, so there is
        nothing for a tag to disagree with. A phase with no ``step`` field
        (or ``None``) always matches on time alone."""
        if enclosing_steps is None:
            enclosing_steps = {step_n} if step_n is not None else set()
        containing = [i for i in self.phases if i["start_ns"] <= ns < i["end_ns"]
                      and (i.get("step") is None or not enclosing_steps or i["step"] in enclosing_steps)]
        if not containing:
            return None
        return min(containing, key=lambda i: i["end_ns"] - i["start_ns"])

    def attribute(self, ns):
        """``(step, phase)`` for a sample or launch at ``ns``: ``(None,
        None)`` when ``ns`` is outside every step interval -- a phase
        tagged to a step that has already ended is not a match either,
        even though a phase with no tag at all would normally match on
        time alone, because there is no open step left for a tagged
        phase to be checked against (``phase_at``'s own "match on time
        alone" fallback is for a phase with no tag; it must not revive
        an outer, already-ended step's tagged phase merely because no
        *other* step happens to be open right now). Otherwise: the
        narrowest containing phase's ``phase`` name (``None`` when there
        is none), and the step number that phase's row should be
        credited under -- that phase's own tagged step when it has one
        (which can be an *outer* step than the single narrowest one open
        at ``ns``, see ``phase_at``), or the containing step's own
        narrowest ``step`` number when the phase has no tag of its own
        or there is no phase."""
        containing_steps = self._containing_steps(ns)
        if not containing_steps:
            return None, None
        step_interval = min(containing_steps, key=lambda i: i["end_ns"] - i["start_ns"])
        step_n = step_interval["step"]
        enclosing_steps = {i["step"] for i in containing_steps}
        phase_interval = self.phase_at(ns, step_n, enclosing_steps)
        if phase_interval is None:
            return step_n, None
        phase_step = phase_interval["step"] if phase_interval.get("step") is not None else step_n
        return phase_step, phase_interval["phase"]

    def attribute_many(self, ns_sorted):
        """``(step, [(phase_step, phase), ...], [enclosing_step, ...])``
        for each ``ns`` in ``ns_sorted`` (an iterable already sorted
        ascending), computed with one sweep over this index's own
        boundaries instead of one linear scan per ``ns`` (a real serving
        capture had about 11,000 step/phase intervals against about
        650,000 perf samples, so a per-sample scan is roughly 7 billion
        point-in-interval tests; this is O(intervals + samples) once the
        samples are sorted, which every caller of this method already
        needs to do for its own output ordering).

        A zero-length interval (``start_ns == end_ns``) is never active
        at any ``ns`` and contributes to neither ``step``,
        ``phase``, nor ``enclosing_step`` -- its end event is skipped
        rather than scheduled to fire at the same instant its start
        event does (both sorting at the same ``ns``, ends ordered before
        starts so a real, positive-length interval's own close is seen
        before the next one's open), which would otherwise add it to
        the active set and then never remove it, since there is no
        later end event left for it: the active set would carry a
        phantom entry for the rest of this sweep, winning "narrowest"
        over every real interval for good.

        ``step`` is the single narrowest (innermost) step range open at
        ``ns`` -- the same "narrowest wins" rule ``step_at`` uses -- not
        every open step: unlike phases, a sample or launch is reported
        under exactly one step number for a caller, such as
        ``cpu_attribution``, that buckets its own whole-step row by one
        step number per sample, so nested ``step()`` ranges (legal; see
        ``step_at``'s own docstring) must pick a winner the same way
        every such caller does, or they would disagree with each other
        and with ``attribute``/``step_at`` on which step a nested launch
        belongs to. ``enclosing_step`` is the different question "every
        step row this launch's time should be credited to" -- every
        currently-open step's own number, outer-to-inner, so a caller
        that credits a kernel to every step row it is nested inside
        (RFC #169 section 8: rows are inclusive at every nesting level)
        is not limited to the narrowest one the way ``step`` is.

        ``phase`` is every phase interval actually containing ``ns`` at
        every nesting level, not only the narrowest one (RFC #169
        section 8's "kernels launched in that interval" is true of every
        phase a launch is nested inside, not only the innermost), in
        outer-to-inner order, each paired with the step number its own
        row should be credited under (``phase_step``): a phase explicitly
        tagged with one step (its NVTX payload's own ``step`` field) is a
        candidate whenever *that* step is any of ``enclosing_step`` --
        not only when it equals the single narrowest ``step`` above --
        since a phase opened inside an outer step still encloses a
        launch that happens inside a *narrower* step nested within it
        (for example ``step(0)`` > ``phase("rollout")`` > ``step(1)`` >
        a kernel: the kernel is inside ``rollout`` even though the
        narrowest step open at that point is ``1``, not ``rollout``'s
        own ``0``); ``phase_step`` is then that phase's own tagged step,
        so a caller crediting the row keeps using the row the phase's
        own wall time was seeded under, never a different step merely
        because it happened to be narrowest at one particular sample's
        own time. A phase with no ``step`` field (or ``None``) matches
        on time alone, with ``phase_step`` set to the single narrowest
        ``step`` above (there is no tag of its own to defer to). Do not
        call ``step_at``/``phase_at``/``attribute`` in a loop over many
        timestamps against one index; this method exists so nothing has
        to.
        """
        events = []
        for i in self.steps:
            if i["start_ns"] >= i["end_ns"]:
                continue  # zero-length: never active at any ns, see the docstring above
            events.append((i["start_ns"], 1, i))
            events.append((i["end_ns"], 0, i))
        for i in self.phases:
            if i["start_ns"] >= i["end_ns"]:
                continue
            events.append((i["start_ns"], 2, i))
            events.append((i["end_ns"], 0, i))
        # At one timestamp: an ending interval (0) is removed before a
        # starting step (1) or phase (2) is added, so a half-open
        # `[start, end)` interval that ends exactly where the next one
        # begins is handled correctly; a step starts before a phase
        # opened at the same instant, so the phase's own step tag can
        # already see its step active.
        events.sort(key=lambda e: (e[0], e[1]))
        active_steps = []  # every currently-open step range, outer-to-inner (push order; see below)
        active_phases = []  # insertion order is nesting order: NVTX push/pop is well-nested on one thread
        ei, n_events = 0, len(events)
        for ns in ns_sorted:
            while ei < n_events and events[ei][0] <= ns:
                _, kind, interval = events[ei]
                if kind == 0:
                    if interval.get("phase") is None:
                        active_steps[:] = [s for s in active_steps if s is not interval]
                    else:
                        active_phases[:] = [p for p in active_phases if p is not interval]
                elif kind == 1:
                    active_steps.append(interval)
                else:
                    active_phases.append(interval)
                ei += 1
            active_step = (min(active_steps, key=lambda i: i["end_ns"] - i["start_ns"])
                           if active_steps else None)
            step_n = active_step["step"] if active_step is not None else None
            # `active_steps`' own append order is outer-to-inner, the same
            # reasoning already relied on for `active_phases` above: NVTX
            # push/pop is well-nested on one thread, so an outer step is
            # always pushed before an inner one and popped after it,
            # and removing a popped step by identity (not by position)
            # never disturbs the relative order of the steps that remain.
            enclosing_steps = [s["step"] for s in active_steps]
            enclosing_step_set = set(enclosing_steps)
            # A phase's own tag is checked against *every* currently-open
            # step, not only the narrowest `step_n`: a phase opened under
            # an outer step still encloses a launch that happens inside a
            # narrower step nested within it (see the docstring above).
            phase_rows = [
                (p["step"] if p.get("step") is not None else step_n, p["phase"])
                for p in active_phases
                if p.get("step") is None or step_n is None or p["step"] in enclosing_step_set
            ]
            yield step_n, phase_rows, enclosing_steps

    def split(self, start_ns, end_ns):
        """Split ``[start_ns, end_ns)`` at every step/phase boundary it
        crosses, yielding ``(piece_start, piece_end, step, phase)`` pieces
        that each have one constant attribution (``attribute(piece_start)``
        is the same for every point in ``[piece_start, piece_end)``).

        A CPU-side duration that spans more than one
        step/phase interval -- for example a ``py-spy`` chrometrace span
        covering several raw samples that were merged because they shared
        a frame -- must be divided at the boundary it crosses, with each
        piece's own duration credited to its own interval, not the whole
        span credited to whichever interval its first instant happened to
        land in."""
        lo = bisect.bisect_right(self._boundaries, start_ns)
        hi = bisect.bisect_left(self._boundaries, end_ns)
        points = sorted({start_ns, end_ns, *self._boundaries[lo:hi]})
        for a, b in zip(points, points[1:]):
            if a >= b:
                continue
            step_n, phase_n = self.attribute(a)
            yield a, b, step_n, phase_n


def merge_ranges(ranges):
    """``ranges`` (a list of ``(start_ns, end_ns)`` pairs that may overlap
    or touch) collapsed into non-overlapping, time-ordered ranges covering
    the same total wall-clock time, once each: a recursive ``phase()``
    (or a step) that re-enters under the same name opens a second range
    nested inside, or overlapping, the first, and summing each range's
    own duration independently counts their overlap once per level of
    nesting instead of once. Used by ``nsys_attribution``'s own
    per-(step, phase) wall-time seeding for exactly this case;
    ``cpu_attribution`` keeps an independent copy of the same rule for
    its own frame merging rather than importing this one, so it can
    still truthfully say it imports nothing beyond the standard
    library."""
    if not ranges:
        return []
    ordered = sorted(ranges)
    merged = [list(ordered[0])]
    for start, end in ordered[1:]:
        if start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(s, e) for s, e in merged]
