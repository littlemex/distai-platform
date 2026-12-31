"""``cpu-step-attribution``: the CPU attribution extractor of RFC #169
section 14 ("CPU profiles").

Joins ``perf script`` output recorded with ``-k CLOCK_MONOTONIC`` (and,
for ``attribute_perf``, a time-based ``task-clock``/``cpu-clock`` event
with its ``period`` column kept -- see ``attribute_perf``'s own
docstring for why) and ``py-spy record --format chrometrace`` output to
the step file by time, and reports, per (step, phase), the top CPU
frames.

The two sources are never combined into one result.
``perf script`` gives discrete point-in-time leaf samples (one per
sampling interrupt, no duration); ``py-spy``'s chrometrace gives
durations (a span is open while a frame is on the call stack, and
consecutive identical samples are merged into one span by the recorder,
not by this module), and every frame on the sampled stack, not only the
leaf. Pooling the two into one counter mixes samples with spans and leaf
counts with inclusive-stack counts, so ``attribute_perf`` and
``attribute_pyspy`` are two separate functions with two separate result
shapes (``source: "perf"``/``"pyspy"`` in ``data``), and the CLI
(``__main__.py``) writes one derived file per source instead of merging
them before writing.

Clocks: ``perf record -k CLOCK_MONOTONIC`` makes ``perf script``'s own
timestamp column a direct ``CLOCK_MONOTONIC`` reading (seconds, with a
fractional part) on the same clock the step file uses, taken on the same
host -- no conversion needed, which is exactly why the RFC requires that
flag instead of leaving ``perf``'s clock choice unspecified. ``py-spy``'s
chrometrace ``ts`` is different: it is microseconds relative to when
``py-spy`` itself started recording, not an absolute reading on any named
clock, so it needs the sidecar RFC #169 section 14 describes ("a sidecar
records the capture start on the clock used by the step files, with its
uncertainty") to become comparable to the step file's intervals at all;
``read_pyspy_sidecar`` reads it (schema below; ``accelbench_step.
pyspy_sidecar`` writes it, including the ``python -m accelbench_step
pyspy-sidecar`` command-line form -- see its own README). Its
``uncertainty_ns`` is read, not discarded: the half of it on each side of
a step/phase boundary a split piece actually crosses is within the
margin of error of that boundary, measured as distance from the cut, not
the resulting piece's own length, so that time is reported separately
(``boundary_uncertain_inclusive_ms``/``boundary_uncertain_leaf_ms``,
see ``attribute_pyspy`` below) instead of being attributed to either
side with false confidence.
Neither accepted format in this module needs the step file's own
``CLOCK_REALTIME`` reading (``clock_pair``'s other half): ``perf``
already shares the step file's ``CLOCK_MONOTONIC`` clock directly, and
the sidecar is itself read on that same clock, so nothing here converts
between the two.

Only formats that keep per-sample times are accepted; this module raises
``AggregatedFormatError`` with a specific reason for a ``perf report``
summary, a folded/flamegraph stack text, or a non-chrometrace ``py-spy``
JSON shape (for example speedscope) -- "an aggregated flame graph cannot
be split by step" (RFC #169 section 14).

The chrometrace parsing below follows the Trace Event Format
specification literally (paired ``"B"``/``"E"`` events per thread, plus
``"X"`` complete events using their own ``dur``), and reconstructs, from
the resulting call-stack nesting, both *inclusive* time (every frame on
the stack while it was open) and *leaf* ("self") time (the span's own
time range with every directly nested child span's range subtracted out)
per frame. Confirmed against a real capture: a real ``py-spy record --format chrometrace`` capture of a vLLM
``EngineCore`` writes paired ``"B"``/``"E"`` events, not ``"X"`` complete
events, every event carries ``pid``/``tid``, and a real ``<module>``
frame's own ``filename`` is the literal string ``"<string>"`` (py-spy's
own placeholder, not a real path) -- see ``tests/unit/fixtures/
real-vllm-pyspy.sample.json`` and its README. Whether sibling spans on
one thread ever overlap, and whether ``"X"`` events ever nest, remain
unchecked against a real capture;
``test_cpu_attribution.py``'s own worked examples cover both cases so
the code does not assume either way.

Imports nothing beyond the standard library.
"""

import json
import re
from collections import Counter

DETAILS_SCHEMA = "accelbench/details/cpu-step-attribution/v1alpha1"
EXTRACTOR = "cpu-step-attribution"
EXTRACTOR_VERSION = "1"
PYSPY_SIDECAR_SCHEMA = "accelbench/pyspy-sidecar/v1alpha1"

TOP_FRAMES = 20

# A perf script sample header, as printed by `perf script`. The default
# column set gives only a TID (no pid/tid pair, no [cpu] unless the
# sample actually carries one); `-F comm,pid,tid,time,cpu,event,ip,sym,dso`
# (this directory's README asks for `-F
# comm,pid,tid,time,event,ip,sym,dso`, which has no [cpu] either) gives a
# pid/tid pair. Both the pid and the [cpu] field are optional in this
# pattern, since the README's own exact commands do not produce either.
#   python  12345/12346 [003]  1234.567890123:      1 cycles:ppp:  ...   (pid/tid, cpu)
#   python  12346        1234.567890123:      1 cycles:ppp:  ...        (tid only, no cpu)
#             python 12346  1000.000001:  250000 task-clock:ppp:  ...   (recorded without `-g`:
#                                                                         `comm` is right-aligned
#                                                                         in 16 columns)
_PERF_HEADER_RE = re.compile(
    r"^\s*(?P<comm>\S.*?)\s+(?:(?P<pid>\d+)/)?(?P<tid>\d+)\s+(?:\[\d+\]\s*)?(?P<ts>\d+\.\d+):\s*(?P<rest>.*)$")
# The sample's own period and event name between the timestamp and the
# symbol, e.g. "250000 task-clock:ppp: ". The period is optional: `-F
# comm,pid,tid,time,event,ip,sym,dso` (missing `period` from its column
# list) has no leading count at all, so the rest of the line is just
# "cycles:ppp:  ..." with no number before the event name; this
# directory's README now asks for `-F
# comm,pid,tid,time,period,event,ip,sym,dso` instead, specifically so
# `attribute_perf` has this number to read (see its own docstring for
# why a mean gap between samples cannot stand in for it). The event
# name itself (with its own trailing ":ppp"/":HG"/etc. modifier, when
# `perf record` attached one) is captured too, so `attribute_perf` can
# refuse a non-time-based event (e.g. "cycles") instead of silently
# reading its `period` as if it were nanoseconds.
_PERF_EVENT_PREFIX_RE = re.compile(r"^(?:(?P<period>\d+)\s+)?(?P<event>\S+):\s*")
# A trailing symbol. `[^(]*?` for the frame name would not match a
# symbol that itself
# contains a parenthesis (`c10::(anonymous namespace)::run`,
# `operator()`); the address, the final " (dso)" and the "+0x" offset are
# each stripped by their own anchored substitution instead, so a
# parenthesis that is part of the symbol's own text is never touched.
_PERF_LEADING_ADDR_RE = re.compile(r"^[0-9a-fA-F]+\s+")
_PERF_TRAILING_DSO_RE = re.compile(r"\s+\([^()]*\)\s*$")
_PERF_TRAILING_OFFSET_RE = re.compile(r"\+0x[0-9a-fA-F]+$")
# perf report's own aggregated summary: a header naming its columns, or a
# percentage-prefixed row.
_PERF_REPORT_MARKERS = (
    re.compile(r"^#\s*Overhead\b", re.M),
    re.compile(r"^\s*\d+(?:\.\d+)?%\s", re.M),
)


class AggregatedFormatError(ValueError):
    """The input has no per-sample times (RFC #169 section 14: "an
    aggregated flame graph cannot be split by step")."""


class MissingSamplePeriodError(ValueError):
    """``attribute_perf`` was given samples with no ``period`` (RFC #169
    section 14: CPU time must come from the sample period, not a mean
    gap between samples) and no ``default_period_ns``/``--perf-frequency``
    fallback to use instead."""


_TIME_BASED_PERF_EVENTS = frozenset({"task-clock", "cpu-clock"})


class UnsupportedPerfEventError(ValueError):
    """``attribute_perf`` was given a sample recorded with a perf event
    other than ``task-clock``/``cpu-clock`` (for example ``cycles``, an
    event-count event, not a time-based one). This module's own
    ``sampled_ms`` is every kept sample's own ``period`` field summed and
    read as nanoseconds (see ``attribute_perf``'s docstring); that field
    is only nanoseconds of CPU time for a time-based event -- a
    ``cycles`` sample's own ``period`` is a cycle count, and reading it
    as nanoseconds without warning would silently report a wrong
    ``sampled_ms`` with no indication anything was off. Re-record with
    ``perf record -e task-clock`` (or ``cpu-clock``) ``-k
    CLOCK_MONOTONIC ...`` instead."""


def _perf_symbol(rest):
    s = rest.strip()
    s = _PERF_TRAILING_DSO_RE.sub("", s)
    s = _PERF_TRAILING_OFFSET_RE.sub("", s)
    s = _PERF_LEADING_ADDR_RE.sub("", s).strip()
    return s or None


def parse_perf_script(text):
    """``[(monotonic_ns, pid, tid, frame, period_ns, event), ...]`` of a
    ``perf script`` text output recorded with ``-k CLOCK_MONOTONIC``.
    ``pid`` is ``None`` when the header line carried only a TID (perf
    script's own default column set); callers that need to filter by
    process can only do so for samples whose ``pid`` is not
    ``None``, and should treat an all-``None`` ``pid`` column as "this
    capture cannot be filtered by process" rather than silently keeping
    everything. ``tid`` is always present -- the header's thread id
    column is required by this function's own accepted format (``comm
    [pid/]tid [cpu] timestamp:``), unlike ``pid``, which is only there
    when the "pid/tid" form was used. ``period_ns`` is the sample's own
    ``period`` field (the leading count before the event name, e.g. the
    ``250000`` in ``250000 task-clock:ppp:``) when the line carries one,
    or ``None`` when it does not (the event name has no leading count at
    all) -- this function does not convert or validate it (it is only a
    number in whatever unit the recorded event counts, ns for a
    ``task-clock``/``cpu-clock`` event); see ``attribute_perf`` for how
    it is used and why a mean gap between samples cannot stand in for
    it. ``event`` is the sample's own event name with any trailing
    modifier (``:ppp``, ``:HG``, etc.) stripped (``"task-clock"`` from
    ``"task-clock:ppp"``), or ``None`` when no event token could be
    read at all; this function does not validate it either -- see
    ``attribute_perf`` for why a ``period`` is only meaningful as
    nanoseconds for a time-based event. Raises ``AggregatedFormatError``
    when ``text`` looks like an aggregated ``perf report`` instead, or
    when it has no recognizable per-sample lines at all."""
    if any(p.search(text) for p in _PERF_REPORT_MARKERS):
        raise AggregatedFormatError(
            "this looks like an aggregated `perf report` (percentages, no per-sample times); "
            "`perf script` output recorded with `perf record -k CLOCK_MONOTONIC` is required")
    samples = []
    current = None  # [ts_ns, pid, tid, frames, period_ns, event]
    for line in text.splitlines():
        header = _PERF_HEADER_RE.match(line)
        if header:
            if current is not None:
                samples.append(current)
            ts_ns = int(round(float(header.group("ts")) * 1e9))
            pid = int(header.group("pid")) if header.group("pid") else None
            tid = int(header.group("tid"))
            rest_text = header.group("rest").strip()
            prefix = _PERF_EVENT_PREFIX_RE.match(rest_text)
            period_ns = int(prefix.group("period")) if prefix and prefix.group("period") else None
            event = prefix.group("event").split(":")[0] if prefix else None
            rest = rest_text[prefix.end():] if prefix else rest_text
            leaf = _perf_symbol(rest)
            current = [ts_ns, pid, tid, [leaf] if leaf else [], period_ns, event]
            continue
        if current is None:
            continue
        if not line.strip():
            samples.append(current)
            current = None
            continue
        frame = _perf_symbol(line)
        if frame:
            current[3].append(frame)
    if current is not None:
        samples.append(current)
    if not samples:
        raise AggregatedFormatError(
            "no per-sample `perf script` lines found (comm [pid/]tid [cpu] timestamp:); an "
            "aggregated report or an unsupported perf output format is not accepted")
    out = []
    for ts_ns, pid, tid, frames, period_ns, event in samples:
        out.append((ts_ns, pid, tid, frames[0] if frames else "(unknown)", period_ns, event))
    return out


def read_pyspy_sidecar(obj):
    """``(capture_start_ns, uncertainty_ns)`` (``CLOCK_MONOTONIC``) from a
    parsed sidecar JSON object. Raises ``ValueError`` when the schema does
    not match."""
    if obj.get("schema") != PYSPY_SIDECAR_SCHEMA:
        raise ValueError(f"sidecar schema is {obj.get('schema')!r}, expected {PYSPY_SIDECAR_SCHEMA!r}")
    return obj["capture_start_CLOCK_MONOTONIC_ns"], obj.get("uncertainty_ns", 0)


def _pyspy_thread_key(event):
    return event.get("pid"), event.get("tid")


def _pyspy_spans_for_thread(events, capture_start_ns):
    """Reconstruct the call-stack spans of one ``(pid, tid)``'s events, in
    file order: a ``"B"``/``"E"`` pair's duration is the time its frame
    was open on the stack; a complete (``"X"``) event uses its own ``dur``
    (reading only ``"X"`` events and ignoring ``dur`` entirely would
    credit every frame
    the same flat weight regardless of how long it ran). Returns a list
    of spans, each ``{"frame", "filename", "start_ns", "end_ns",
    "self_ranges", "forced_close"}``: ``self_ranges`` is ``[start_ns,
    end_ns)`` with
    every direct child span's own range removed, the "self"/leaf time
    distinguished from the span's "inclusive" ``[start_ns, end_ns)``.

    A ``"B"`` event still open on the stack when ``events`` runs out
    (the capture stopped mid-frame) is closed at
    this thread's own last seen timestamp, innermost frame first (the
    same order a real ``"E"`` would have closed them in), with
    ``forced_close`` set to ``True`` so a caller can report how many
    spans were truncated this way instead of it being invisible."""
    spans = []
    # Stack of open frames: each entry tracks its own direct children so
    # that, once popped, self time can be computed as [start, end) minus
    # the union of (already disjoint, by call-stack nesting) children.
    stack = []
    last_ts_ns = capture_start_ns

    def _filename(event):
        args = event.get("args")
        return args.get("filename") if isinstance(args, dict) else None

    def finish(frame, filename, start_ns, end_ns, forced_close=False):
        span = {"frame": frame, "filename": filename, "start_ns": start_ns, "end_ns": end_ns,
                "children": [], "forced_close": forced_close}
        spans.append(span)
        if stack:
            stack[-1]["children"].append(span)
        return span

    for event in events:
        ph = event.get("ph")
        if ph == "B":
            start_ns = capture_start_ns + int(round(event["ts"] * 1000))
            last_ts_ns = max(last_ts_ns, start_ns)
            stack.append({"frame": event.get("name"), "filename": _filename(event),
                           "start_ns": start_ns, "children": []})
        elif ph == "E":
            end_ns = capture_start_ns + int(round(event["ts"] * 1000))
            last_ts_ns = max(last_ts_ns, end_ns)
            if not stack:
                continue
            opened = stack.pop()
            span = finish(opened["frame"], opened["filename"], opened["start_ns"], end_ns)
            span["children"] = opened["children"]
        elif ph == "X" and "dur" in event:
            start_ns = capture_start_ns + int(round(event["ts"] * 1000))
            end_ns = start_ns + int(round(event["dur"] * 1000))
            last_ts_ns = max(last_ts_ns, end_ns)
            finish(event.get("name"), _filename(event), start_ns, end_ns)

    # Any frame still open when the events ran out never got a matching
    # "E": close it at the last timestamp this thread's own events
    # reached, popping from the top (innermost) down, exactly the order
    # a real "E" for each would have arrived in.
    while stack:
        opened = stack.pop()
        span = finish(opened["frame"], opened["filename"], opened["start_ns"], last_ts_ns, forced_close=True)
        span["children"] = opened["children"]

    out = []
    for span in spans:
        children = sorted(span["children"], key=lambda c: c["start_ns"])
        self_ranges = []
        cursor = span["start_ns"]
        for child in children:
            if child["start_ns"] > cursor:
                self_ranges.append((cursor, child["start_ns"]))
            cursor = max(cursor, child["end_ns"])
        if cursor < span["end_ns"]:
            self_ranges.append((cursor, span["end_ns"]))
        out.append({"frame": span["frame"], "filename": span["filename"], "start_ns": span["start_ns"],
                     "end_ns": span["end_ns"], "self_ranges": self_ranges, "forced_close": span["forced_close"]})
    return out


def parse_pyspy_chrometrace(obj, capture_start_ns):
    """``[span, ...]`` (see ``_pyspy_spans_for_thread``) of a parsed
    ``py-spy record --format chrometrace`` JSON value, using
    ``capture_start_ns`` (from ``read_pyspy_sidecar``) to convert each
    event's capture-relative microsecond ``ts``/``dur`` into absolute
    ``CLOCK_MONOTONIC`` nanoseconds.

    ``obj`` is either a bare list of trace events, or a dict with a
    ``"traceEvents"`` list -- a real ``py-spy record --format
    chrometrace`` capture (checked against one real EngineCore capture,
    ``tests/unit/fixtures/real-vllm-pyspy.sample.json`` -- see its
    README) writes the bare list; the Trace Event Format spec's
    own JSON Object Format (``{"traceEvents": [...], ...}``) is accepted
    too, since nothing rules out some other py-spy version, or another
    tool producing the same documented input shape, writing that instead.
    Raises ``AggregatedFormatError`` when ``obj`` is not chrometrace-shaped
    at all (for example a speedscope profile) or has no events this module
    can turn into a span."""
    if isinstance(obj, list):
        events = obj
    elif isinstance(obj, dict) and isinstance(obj.get("traceEvents"), list):
        events = obj["traceEvents"]
    else:
        if isinstance(obj, dict) and ("profiles" in obj or "shared" in obj):
            raise AggregatedFormatError(
                "this looks like a speedscope profile, not chrometrace; py-spy record "
                "--format chrometrace is required")
        raise AggregatedFormatError(
            "not a chrometrace value (neither a bare list of events -- the shape a real "
            "py-spy record --format chrometrace capture writes -- nor a {\"traceEvents\": "
            "[...]} object); an aggregated py-spy format (for example flamegraph or raw) "
            "is not accepted")
    by_thread = {}
    for event in events:
        ph = event.get("ph")
        if ph not in ("B", "E", "X") or "ts" not in event:
            continue
        if ph == "X" and "dur" not in event:
            continue
        by_thread.setdefault(_pyspy_thread_key(event), []).append(event)
    if not by_thread:
        raise AggregatedFormatError("no complete (\"ph\": \"X\" with \"dur\") or paired "
                                     "(\"ph\": \"B\"/\"E\") events found in traceEvents")
    spans = []
    for thread_key, thread_events in by_thread.items():
        for span in _pyspy_spans_for_thread(thread_events, capture_start_ns):
            span["thread"] = thread_key  # see attribute_pyspy
            spans.append(span)
    return spans


def attribute_perf(index, samples, pid=None, default_period_ns=None):
    """Attribute perf's point samples (``[(monotonic_ns, pid, tid, frame,
    period_ns, event), ...]``, as returned by ``parse_perf_script``)
    against ``index`` (a ``stepfiles.IntervalIndex``).

    Every kept sample's own ``event`` (when present -- an older capture,
    or one recorded without ``event`` in its ``perf script -F`` column
    list, carries ``None``) must be ``task-clock`` or ``cpu-clock``: a
    ``period`` is only meaningful as nanoseconds of CPU time (see below)
    for a time-based event; a ``cycles`` or other event-count capture's
    own ``period`` is a count of that event, not nanoseconds, and would
    be silently misread as a wrong ``sampled_ms`` with no indication
    anything was off. This function raises ``UnsupportedPerfEventError``
    rather than guess at a conversion -- re-record with ``perf record -e
    task-clock`` (or ``cpu-clock``) instead.

    When ``pid`` is given, a sample whose own ``pid`` is not ``None`` and
    does not equal it is excluded and counted under
    ``other_process_samples`` instead of being attributed: a
    system-wide or launcher-wide ``perf record`` otherwise pools every
    process's samples into whichever rank's step file happens to be
    given. A sample whose own ``pid`` is ``None`` (the default, TID-only
    ``perf script`` column set) cannot be excluded
    this way -- there is no information to filter on -- and is counted
    separately, under ``unfiltered_samples``, instead of being silently
    kept as if it had been checked: a
    rank's own report must say "this many samples could not be checked
    against the requested process" rather than imply every attributed
    sample has already been confirmed to belong to it; a caller asking
    for a pid filter who sees ``unfiltered_samples > 0`` knows the
    capture needs `-F comm,pid,tid,time,period,event,ip,sym,dso` or
    better, not that the result is already clean).

    CPU time comes from each kept sample's own ``period_ns`` (the
    ``perf script`` ``period`` field, recorded with a time-based
    ``task-clock``/``cpu-clock`` event so it is already nanoseconds of
    that thread's own CPU time, not an event count), summed per bucket
    -- *not* from a mean gap between samples times a sample count. A
    thread with two samples 100s apart and a 0.25ms period each used
    about 0.5ms of CPU in that span, not 100s: a gap-based estimate
    (``samples * mean_gap``) reports roughly the thread's own *elapsed*
    span instead, which this function's own earlier implementation did,
    and which summed to far more "CPU time" than the capture's own
    wall-clock span times its CPU count actually allows. ``default_period_ns``
    (normally derived from ``--perf-frequency`` on the CLI, ``round(1e9
    / frequency_hz)``) is used for a sample whose own ``period_ns`` is
    ``None``; when any kept sample has neither its own ``period_ns`` nor
    this fallback, this function raises ``MissingSamplePeriodError``
    rather than silently falling back to a mean-gap estimate again.

    Returns ``{"source": "perf", "per_interval": [...], "unattributed":
    {...}, "other_process_samples": int, "unfiltered_samples": int,
    "mean_sample_interval_ms": float or None}``. Each ``per_interval``
    row: ``step``, ``phase``, ``samples`` (total attributed, a raw point
    count), ``sampled_ms`` -- CPU time, in the same sense
    ``py-spy``'s ``attribute_pyspy`` already reports time under that
    field name, the sum of every kept sample's own resolved period in
    that bucket, in milliseconds; a bucket with no samples reports
    ``0.0`` (a true statement here -- unlike a gap-based rate, a period
    sum needs no second sample to be meaningful). ``top_frames`` (up to
    ``TOP_FRAMES`` rows of ``{"frame", "count", "share"}``, ``share`` =
    ``count / samples`` for that row, leaf-only -- a perf sample names
    only the one frame executing at that instant). ``unattributed`` has
    the same ``samples``/``sampled_ms``/``top_frames`` shape, for
    samples outside every step interval. ``mean_sample_interval_ms``
    (this whole capture's own observed average gap between consecutive
    kept samples' timestamps, pooled across every thread -- reported
    only for visibility into the capture's own sampling density, no
    longer used for ``sampled_ms`` at all; ``None`` when fewer than two
    samples survive filtering, since a single point, or none, has no gap
    to measure any rate from)."""
    buckets = {}
    unattributed = {"frames": Counter(), "ms": 0.0}
    other_process = 0
    unfiltered = 0

    def bucket_for(step, phase):
        return buckets.setdefault((step, phase), {"frames": Counter(), "ms": 0.0})

    kept = []
    bad_events = set()
    for ns, sample_pid, tid, frame, period_ns, event in samples:
        if pid is not None:
            if sample_pid is not None and sample_pid != pid:
                other_process += 1
                continue
            if sample_pid is None:
                unfiltered += 1
        if event is not None and event not in _TIME_BASED_PERF_EVENTS:
            bad_events.add(event)
        kept.append((ns, tid, frame, period_ns))

    if bad_events:
        raise UnsupportedPerfEventError(
            f"{len(bad_events)} perf event name(s) other than task-clock/cpu-clock found among "
            f"the kept samples ({sorted(bad_events)!r}); `period` is only nanoseconds of CPU "
            "time for a time-based event (RFC #169 section 14) -- re-record with `perf record "
            "-e task-clock -k CLOCK_MONOTONIC ...` (or `cpu-clock`) instead")

    missing_period = sum(1 for *_, period_ns in kept if period_ns is None and default_period_ns is None)
    if missing_period:
        raise MissingSamplePeriodError(
            f"{missing_period} of {len(kept)} kept perf samples have no `period` field, and no "
            "--perf-frequency was given to derive one; CPU time cannot be estimated from a mean "
            "gap between samples (RFC #169 section 14). Re-record with a time-based event and "
            "ask `perf script` to print its period -- `perf record -e task-clock -k "
            "CLOCK_MONOTONIC ...`, then `perf script -F "
            "comm,pid,tid,time,period,event,ip,sym,dso ...` -- or pass --perf-frequency <hz> to "
            "derive a fixed period from a known sampling frequency instead")

    def resolved_period_ns(period_ns):
        return period_ns if period_ns is not None else default_period_ns

    # One sweep over the index's own step/phase boundaries, samples sorted
    # by time first, instead of one point query per sample: a
    # real serving capture had roughly 650,000
    # perf samples against roughly 11,000 step/phase intervals -- about 7
    # billion comparisons as a per-sample scan, O(intervals + samples)
    # this way). `phase_rows[-1]` is `(phase_step, phase_name)` of the
    # narrowest containing phase (the list is outer-to-inner); `phase_step`
    # is that phase's own tagged step, which can differ from `step_n` (the
    # narrowest step open at the sample's own time) when a narrower step is
    # nested inside the phase -- see `attribute_many`'s own docstring for
    # why this sample must still be credited under the phase's own tag,
    # not under whichever step merely happens to be narrowest.
    kept.sort(key=lambda s: s[0])
    ns_list = [ns for ns, _, _, _ in kept]
    # This capture's own average gap between consecutive kept samples, in
    # milliseconds, pooled across every thread -- visibility only, see
    # the docstring above for why `sampled_ms` below does not use this.
    mean_interval_ms = ((ns_list[-1] - ns_list[0]) / (len(ns_list) - 1) / 1e6) if len(ns_list) > 1 else None
    for (ns, tid, frame, period_ns), (step_n, phase_rows, _enclosing_steps) in zip(kept, index.attribute_many(ns_list)):
        if step_n is None:
            bucket = unattributed
        elif phase_rows:
            phase_step, phase_n = phase_rows[-1]
            bucket = bucket_for(phase_step, phase_n)
        else:
            bucket = bucket_for(step_n, None)
        bucket["frames"][frame] += 1
        bucket["ms"] += resolved_period_ns(period_ns) / 1e6

    def rows(bucket):
        counter = bucket["frames"]
        total = sum(counter.values())
        ranked = counter.most_common(TOP_FRAMES)
        return total, bucket["ms"], [{"frame": frame, "count": count, "share": count / total if total else None}
                                      for frame, count in ranked]

    per_interval = []
    for (step_n, phase_n), bucket in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        total, sampled_ms, top = rows(bucket)
        per_interval.append({"step": step_n, "phase": phase_n, "samples": total, "sampled_ms": sampled_ms,
                              "top_frames": top})
    total, sampled_ms, top = rows(unattributed)
    return {"source": "perf", "per_interval": per_interval,
            "unattributed": {"samples": total, "sampled_ms": sampled_ms, "top_frames": top},
            "other_process_samples": other_process, "unfiltered_samples": unfiltered,
            "mean_sample_interval_ms": mean_interval_ms}


def _merge_ranges(ranges):
    """``ranges`` (a list of ``(start_ns, end_ns)`` pairs that may overlap
    or touch) collapsed into non-overlapping, time-ordered ranges covering
    the same total wall-clock time: a
    frame that recurses on the call stack opens more than one span under
    its own name, and summing each occurrence's inclusive time
    independently counts the time they overlap once per level of
    recursion instead of once. (``nsys_attribution``'s own per-(step,
    phase) wall-time seeding applies this same union rule for a
    recursive ``phase()``/``step()``, as a separate copy: this module
    imports nothing beyond the standard library by design, so the two
    extractors stay independently usable rather than sharing a private
    helper neither's own module docstring would then describe
    accurately.)"""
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


def _qualify_frame(frame, filename):
    """``frame``, with its own ``filename`` appended when ``filename`` is
    a real path -- not ``None`` (a test fixture, or a span from a py-spy
    version/mode that does not report one) and not py-spy's own
    placeholder for a synthetic frame such as ``<module>`` (seen as the
    literal string ``"<string>"`` in a real capture, see
    ``tests/unit/fixtures/real-vllm-pyspy.sample.json``). Two different
    functions that happen to share a name (for example ``forward`` in
    two different modules) must not be merged into one row -- merging
    spans across threads needs this too, since two threads' spans are
    only "the same frame" when their file agrees too."""
    if not filename or filename.startswith("<"):
        return frame
    return f"{frame} ({filename})"


def attribute_pyspy(index, spans, uncertainty_ns=0):
    """Attribute py-spy's spans (``[span, ...]``, as returned by
    ``parse_pyspy_chrometrace``) against ``index``, splitting each span's
    ``[start_ns, end_ns)`` -- and, separately, each of its ``self_ranges``
    -- at every step/phase boundary it crosses (``IntervalIndex.split``),
    and reporting a time, not a count, per frame.

    Within ``uncertainty_ns`` / 2 (the py-spy sidecar's own clock
    uncertainty) of either side of a step/phase
    boundary a piece actually crosses, time is reported under
    ``boundary_uncertain_*_ms`` instead of either bucket: the margin is measured as *distance from the
    boundary a piece was cut at*, not the resulting piece's own length --
    a short piece far from any boundary (for example a 0.3ms span in the
    middle of a 1s step) is not uncertain just because it is short, and a
    long piece that happens to start or end right at a cut is uncertain
    only in the narrow margin actually touching that cut, not along its
    whole length. The piece's two outer edges -- the span's own original
    ``start_ns``/``end_ns`` -- are never boundaries themselves and are
    never margined. Inclusive and leaf each keep their own
    ``boundary_uncertain_*_ms`` total: summing the two into one number would silently double the same physical
    span's margin whenever it has no nested children, since its leaf
    range then equals its inclusive range) -- they measure different
    things (every enclosing frame vs. only the one actually running) and
    are not meant to be added together.

    Returns ``{"source": "pyspy", "per_interval": [...], "unattributed":
    {...}, "boundary_uncertain_inclusive_ms": float,
    "boundary_uncertain_leaf_ms": float, "uncertainty_ns": int}``. Each
    ``per_interval`` row: ``step``, ``phase``, ``sampled_ms`` (named for
    this bucket's total *leaf* (sampled) wall time, not for its
    inclusive time -- it is the
    actual elapsed time any frame was running, which every enclosing
    frame's own inclusive time is a subset of, not a sum of inclusive
    times), ``top_frames_inclusive`` and ``top_frames_leaf``
    (up to ``TOP_FRAMES`` rows of ``{"frame", "time_ms", "share"}`` each).
    ``share`` in ``top_frames_leaf`` is against that row's own leaf total
    (leaf ranges are disjoint by construction, so they already sum to it);
    ``share`` in ``top_frames_inclusive`` is against that *same* leaf
    total, not the sum of every frame's own inclusive time: inclusive
    times nest -- a frame open for the
    bucket's whole 10ms with one child open for 3ms would sum to a 13ms
    "total" that gives the parent only a 77% share of its own bucket
    instead of 100%, and understates a root frame's share in direct
    proportion to how many frames were nested under it at any point,
    regardless of whether they overlapped it in time)."""
    inclusive = {}
    leaf = {}
    boundary_uncertain_inclusive_ns = 0
    boundary_uncertain_leaf_ns = 0
    half_uncertainty_ns = uncertainty_ns / 2

    def inc_for(step, phase):
        return inclusive.setdefault((step, phase), Counter())

    def leaf_for(step, phase):
        return leaf.setdefault((step, phase), Counter())

    def credit(ranges, frame, counters_for, which):
        nonlocal boundary_uncertain_inclusive_ns, boundary_uncertain_leaf_ns
        for start_ns, end_ns in ranges:
            pieces = list(index.split(start_ns, end_ns))
            n = len(pieces)
            for i, (piece_start, piece_end, step_n, phase_n) in enumerate(pieces):
                seg_start, seg_end = piece_start, piece_end
                if i > 0:  # this piece's own start is a real cut, not the span's own edge
                    margin_end = min(piece_start + half_uncertainty_ns, seg_end)
                    if margin_end > seg_start:
                        if which == "inclusive":
                            boundary_uncertain_inclusive_ns += margin_end - seg_start
                        else:
                            boundary_uncertain_leaf_ns += margin_end - seg_start
                        seg_start = margin_end
                if i < n - 1:  # this piece's own end is a real cut
                    margin_start = max(piece_end - half_uncertainty_ns, seg_start)
                    if margin_start < seg_end:
                        if which == "inclusive":
                            boundary_uncertain_inclusive_ns += seg_end - margin_start
                        else:
                            boundary_uncertain_leaf_ns += seg_end - margin_start
                        seg_end = margin_start
                if seg_end > seg_start:
                    target = counters_for(step_n, phase_n) if step_n is not None else counters_for(None, None)
                    target[frame] += seg_end - seg_start

    # Inclusive ranges are merged per (thread, frame, filename) before
    # crediting (so recursive frames are only counted once), not per bare
    # frame name alone: two threads each
    # running their own, independent 10ms in a frame called "wait" are
    # two real, concurrently-running 10ms spans, not one recursive
    # occurrence of the same call -- merging them by name alone would
    # give a 10ms "total" for 20ms of real, concurrent work, and would
    # make `sampled_ms` (itself a sum of *leaf* time, see this function's
    # own docstring) come out smaller than that frame's own inclusive
    # total, a contradiction. Self
    # (leaf) ranges are already disjoint by construction -- a frame's
    # own self time never overlaps another span's, recursive or not,
    # on its own thread -- and are credited per span occurrence; both
    # are displayed under the same, filename-qualified
    # name (``_qualify_frame``) so the two tables pair up a frame's
    # inclusive and leaf rows consistently, summed across every thread.
    inclusive_ranges_by_group = {}
    for span in spans:
        display = _qualify_frame(span["frame"], span.get("filename"))
        group_key = (span.get("thread"), span["frame"], span.get("filename"))
        inclusive_ranges_by_group.setdefault(group_key, (display, []))[1].append(
            (span["start_ns"], span["end_ns"]))
        credit(span["self_ranges"], display, leaf_for, "leaf")
    for display, ranges in inclusive_ranges_by_group.values():
        credit(_merge_ranges(ranges), display, inc_for, "inclusive")

    def rows(counter, total_ns=None):
        if total_ns is None:
            total_ns = sum(counter.values())
        ranked = sorted(counter.items(), key=lambda kv: kv[1], reverse=True)[:TOP_FRAMES]
        return total_ns, [{"frame": frame, "time_ms": ns / 1e6,
                            "share": ns / total_ns if total_ns else None} for frame, ns in ranked]

    keys = sorted({k for k in inclusive if k != (None, None)} | {k for k in leaf if k != (None, None)},
                  key=lambda kv: (kv[0], kv[1] or ""))
    per_interval = []
    for step_n, phase_n in keys:
        leaf_total_ns, leaf_top = rows(leaf.get((step_n, phase_n), Counter()))
        _, inc_top = rows(inclusive.get((step_n, phase_n), Counter()), total_ns=leaf_total_ns)
        per_interval.append({"step": step_n, "phase": phase_n, "sampled_ms": leaf_total_ns / 1e6,
                              "top_frames_inclusive": inc_top, "top_frames_leaf": leaf_top})
    unattr_leaf_total, unattr_leaf_top = rows(leaf.get((None, None), Counter()))
    _, unattr_inc_top = rows(inclusive.get((None, None), Counter()), total_ns=unattr_leaf_total)
    return {
        "source": "pyspy", "per_interval": per_interval,
        "unattributed": {"sampled_ms": unattr_leaf_total / 1e6, "top_frames_inclusive": unattr_inc_top,
                          "top_frames_leaf": unattr_leaf_top},
        "boundary_uncertain_inclusive_ms": boundary_uncertain_inclusive_ns / 1e6,
        "boundary_uncertain_leaf_ms": boundary_uncertain_leaf_ns / 1e6,
        "uncertainty_ns": uncertainty_ns,
    }
