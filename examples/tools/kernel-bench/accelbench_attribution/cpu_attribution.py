"""``cpu-step-attribution``: the CPU attribution extractor of RFC #169
section 14 ("CPU profiles").

Joins ``perf script`` output recorded with ``-k CLOCK_MONOTONIC`` and
``py-spy record --format chrometrace`` output to the step file of
CONTRACT.md #3 by time, and reports, per (step, phase), the top CPU
frames by sample count and share.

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
``read_pyspy_sidecar`` reads it (schema below, PROVISIONAL: cluster glue,
which would write it when it launches ``py-spy``, is out of scope for
this change -- see ``../README.md`` "Known issues" and REPORT.md).
``stepfiles.monotonic_to_realtime_ns`` is the general ``CLOCK_MONOTONIC``
<-> ``CLOCK_REALTIME`` conversion CONTRACT.md #3's ``clock_pair`` line
exists for; neither accepted format in this module needs it (``perf``
already shares the step file's clock, and the sidecar is itself read on
that same clock), so it is not called from here, only tested directly
(``test_stepfiles.py``) against a hand-computed example.

Only formats that keep per-sample times are accepted; this module raises
``AggregatedFormatError`` with a specific reason for a ``perf report``
summary, a folded/flamegraph stack text, or a non-chrometrace ``py-spy``
JSON shape (for example speedscope) -- "an aggregated flame graph cannot
be split by step" (RFC #169 section 14).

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

# A perf script sample header, as printed by `perf script` with its default
# column set (comm, pid/tid, [cpu], timestamp:, the rest of the line):
#   python  12345/12346 [003]  1234.567890123:      1 cycles:ppp:  ...
# PROVISIONAL (not checked against a real `perf script` run; see
# REPORT.md): this is perf's own documented default output layout, not
# re-verified here. The pid/tid pair is required so a sample is never
# mistaken for an unrelated line of free text.
_PERF_HEADER_RE = re.compile(
    r"^(?P<comm>\S.*?)\s+(?P<pid>\d+)/(?P<tid>\d+)\s+\[\d+\]\s*(?P<ts>\d+\.\d+):\s*(?P<rest>.*)$")
# The sample count and event name between the timestamp and the symbol,
# e.g. "1 cycles:ppp: ", present on a header line but not on an indented
# call-chain line.
_PERF_EVENT_PREFIX_RE = re.compile(r"^\d+\s+\S+:\s*")
# A trailing symbol, with an optional leading address and an optional
# "+0x.." offset and "(module)" both stripped, so that every sample of one
# function counts as the same frame regardless of its exact offset or
# which shared object resolved it, e.g. "ffffffff81234567 some_function+0x20
# (/path/to/binary)" -> "some_function".
_PERF_SYMBOL_RE = re.compile(
    r"^(?:[0-9a-fA-F]+\s+)?(?P<frame>[^\s(][^(]*?)(?:\+0x[0-9a-fA-F]+)?(?:\s+\([^)]*\))?\s*$")
# perf report's own aggregated summary: a header naming its columns, or a
# percentage-prefixed row.
_PERF_REPORT_MARKERS = (
    re.compile(r"^#\s*Overhead\b", re.M),
    re.compile(r"^\s*\d+(?:\.\d+)?%\s", re.M),
)


class AggregatedFormatError(ValueError):
    """The input has no per-sample times (RFC #169 section 14: "an
    aggregated flame graph cannot be split by step")."""


def _perf_symbol(rest):
    m = _PERF_SYMBOL_RE.match(rest.strip())
    return m.group("frame").strip() if m and m.group("frame").strip() else None


def parse_perf_script(text):
    """``[(monotonic_ns, frame), ...]`` of a ``perf script`` text output
    recorded with ``-k CLOCK_MONOTONIC``. Raises ``AggregatedFormatError``
    when ``text`` looks like an aggregated ``perf report`` instead, or
    when it has no recognizable per-sample lines at all."""
    if any(p.search(text) for p in _PERF_REPORT_MARKERS):
        raise AggregatedFormatError(
            "this looks like an aggregated `perf report` (percentages, no per-sample times); "
            "`perf script` output recorded with `perf record -k CLOCK_MONOTONIC` is required")
    samples = []
    current = None  # [ts_ns, frames]
    for line in text.splitlines():
        header = _PERF_HEADER_RE.match(line)
        if header:
            if current is not None:
                samples.append(current)
            ts_ns = int(round(float(header.group("ts")) * 1e9))
            rest = _PERF_EVENT_PREFIX_RE.sub("", header.group("rest").strip(), count=1)
            leaf = _perf_symbol(rest)
            current = [ts_ns, [leaf] if leaf else []]
            continue
        if current is None:
            continue
        if not line.strip():
            samples.append(current)
            current = None
            continue
        frame = _perf_symbol(line)
        if frame:
            current[1].append(frame)
    if current is not None:
        samples.append(current)
    if not samples:
        raise AggregatedFormatError(
            "no per-sample `perf script` lines found (comm pid/tid [cpu] timestamp:); an "
            "aggregated report or an unsupported perf output format is not accepted")
    out = []
    for ts_ns, frames in samples:
        out.append((ts_ns, frames[0] if frames else "(unknown)"))
    return out


def read_pyspy_sidecar(obj):
    """``(capture_start_ns, uncertainty_ns)`` (``CLOCK_MONOTONIC``) from a
    parsed sidecar JSON object. Raises ``ValueError`` when the schema does
    not match."""
    if obj.get("schema") != PYSPY_SIDECAR_SCHEMA:
        raise ValueError(f"sidecar schema is {obj.get('schema')!r}, expected {PYSPY_SIDECAR_SCHEMA!r}")
    return obj["capture_start_CLOCK_MONOTONIC_ns"], obj.get("uncertainty_ns", 0)


def parse_pyspy_chrometrace(obj, capture_start_ns):
    """``[(monotonic_ns, frame), ...]`` of a parsed ``py-spy record
    --format chrometrace`` JSON object, using ``capture_start_ns`` (from
    ``read_pyspy_sidecar``) to convert each event's capture-relative
    microsecond ``ts`` into an absolute ``CLOCK_MONOTONIC`` reading.

    Every complete (``"ph": "X"``) event with a ``name`` is one sample of
    one stack frame active at that moment -- py-spy emits one such event
    per depth of the sampled stack, so a frame several levels up from the
    leaf is counted once per sample it was active in, the same as the
    leaf; "top frames" over many samples is therefore a profile across the
    whole stack, not leaf-only. Raises ``AggregatedFormatError`` when
    ``obj`` is not chrometrace-shaped (for example a speedscope profile)."""
    if not isinstance(obj, dict) or "traceEvents" not in obj:
        if isinstance(obj, dict) and ("profiles" in obj or "shared" in obj):
            raise AggregatedFormatError(
                "this looks like a speedscope profile, not chrometrace; py-spy record "
                "--format chrometrace is required")
        raise AggregatedFormatError("not a chrometrace object (no \"traceEvents\" list); an "
                                     "aggregated py-spy format (for example flamegraph or raw) "
                                     "is not accepted")
    events = obj["traceEvents"]
    if not isinstance(events, list):
        raise AggregatedFormatError("\"traceEvents\" is not a list")
    out = []
    for event in events:
        if event.get("ph") != "X" or "name" not in event or "ts" not in event:
            continue
        out.append((capture_start_ns + int(round(event["ts"] * 1000)), event["name"]))
    if not out:
        raise AggregatedFormatError("no complete (\"ph\": \"X\") events with a per-sample "
                                     "\"ts\" found in traceEvents")
    return out


def attribute(index, samples):
    """Attribute ``samples`` (an iterable of ``(monotonic_ns, frame)``, as
    returned by ``parse_perf_script``/``parse_pyspy_chrometrace``) against
    ``index`` (a ``stepfiles.IntervalIndex`` built from one rank's step
    file).

    Returns ``{"per_interval": [...], "unattributed": {...}}`` (details
    schema ``accelbench/details/cpu-step-attribution/v1alpha1``). Each
    ``per_interval`` row: ``step``, ``phase``, ``samples`` (total
    attributed), ``top_frames`` (up to ``TOP_FRAMES`` rows of ``{"frame",
    "count", "share"}``, ``share`` = ``count / samples`` for that row).
    ``unattributed`` has the same ``samples``/``top_frames`` shape, for
    samples outside every step interval."""
    buckets = {}
    unattributed = Counter()

    def bucket_for(step, phase):
        return buckets.setdefault((step, phase), Counter())

    for ns, frame in samples:
        step_n, phase_n = index.attribute(ns)
        (unattributed if step_n is None else bucket_for(step_n, phase_n))[frame] += 1

    def rows(counter):
        total = sum(counter.values())
        ranked = counter.most_common(TOP_FRAMES)
        return total, [{"frame": frame, "count": count, "share": count / total if total else None}
                        for frame, count in ranked]

    per_interval = []
    for (step_n, phase_n), counter in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        total, top = rows(counter)
        per_interval.append({"step": step_n, "phase": phase_n, "samples": total, "top_frames": top})
    total, top = rows(unattributed)
    return {"per_interval": per_interval, "unattributed": {"samples": total, "top_frames": top}}
