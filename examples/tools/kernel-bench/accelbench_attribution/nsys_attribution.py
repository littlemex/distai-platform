"""``nsys-step-attribution``: the GPU attribution extractor of RFC #169
section 8 and section 14 ("GPU profiles").

Reads a Nsight Systems SQLite export (``nsys export --type sqlite``) and
attributes each GPU kernel to the step and phase interval of the CPU
thread that launched it, through the CUDA runtime launch API's
correlation ID -- never by comparing GPU execution time against the
interval (section 8: "kernels attributed to the interval through the
launch API's correlation ID (NVTX ranges projected onto the GPU), not by
time overlap").

The step and phase intervals themselves come from this *same* capture's
``NVTX_EVENTS`` table, not from the step file of CONTRACT.md #3: the
``accelbench_step`` helper opens its ranges inside the very process being
profiled, so they share the launch API's own clock (host nanoseconds since
the capture started) with no conversion needed. (The step file's
``clock_pair`` line exists for the *CPU* extractor, ``cpu_attribution.py``,
to align ``perf``/``py-spy`` output that was recorded by a separate tool,
on its own clock, against the step file -- see that module.) This also
means ``nsys-step-attribution`` needs NVTX tracing enabled when the
capture was taken (``nsys profile -t cuda,nvtx ...``); without it, there
are no ``accelbench.step``/``accelbench.phase.*`` ranges in the export at
all, and this module raises a clear error rather than silently reporting
every kernel as unattributed.

Tables read, and the exact columns used from each, are the ``CREATE
TABLE`` statements of the Nsight Systems SQLite Schema Reference
(https://docs.nvidia.com/nsight-systems/AnalysisGuide/index.html#sqlite-schema,
read in full against the 2026.6 release, schema version 3.31.4 -- the
latest the vendor publishes; newer than the 2025.6.3 release this
directory's ``Dockerfile`` pins. The page's own note: "The SQLite schema
can and will change in the future", and the three-part version number
there distinguishes a breaking rename (minor) from an additive change
(micro) -- the columns below are all present, under the same names, in
every schema version release notes this was checked against at the time
of writing; see ``../README.md`` "Re-pinning" for where the Dockerfile's
own pin is updated, and update this citation together with it):

- ``CUPTI_ACTIVITY_KIND_KERNEL`` -- one row per kernel execution on the
  GPU: ``start``, ``end`` (device ns, used only to measure ``kernel_time``,
  never for attribution), ``correlationId`` (nullable; REFERENCES
  ``CUPTI_ACTIVITY_KIND_RUNTIME(correlationId)``), ``demangledName``
  /``shortName`` (REFERENCES ``StringIds``). A kernel replayed from a
  captured CUDA graph still carries its own ``correlationId``, which CUPTI
  attributes to the specific replay's own launch call (``cudaGraphLaunch``
  /``cuGraphLaunch``, itself a normal ``CUPTI_ACTIVITY_KIND_RUNTIME`` row
  with its own ``correlationId``) rather than to the capture-time launch;
  that one claim is not checked against a real capture by this issue (no
  GPU run; see REPORT.md's GPU plan) and is flagged in ``../README.md``
  "Known issues".
- ``CUPTI_ACTIVITY_KIND_MEMCPY``, ``CUPTI_ACTIVITY_KIND_MEMSET`` -- used
  when present (tables are created lazily; a capture with no memcpy/memset
  activity has neither), same shape as the kernel table for the columns
  used here (``start``, ``end``, ``correlationId``), reported as their own
  device-op kind instead of a kernel name.
- ``CUPTI_ACTIVITY_KIND_RUNTIME`` -- one row per CUDA runtime API call on
  the CPU (``cudaLaunchKernel``, ``cudaGraphLaunch``, ...): ``start``,
  ``end`` (host ns; this call's own CPU interval is what gets matched
  against step/phase intervals, never the kernel's device time),
  ``correlationId``, ``globalTid`` (the launching thread -- RFC #169
  section 14 requires matching across threads, for example PyTorch's
  autograd threads, by time, not by thread identity, so this column is
  read but never filtered on).
- ``NVTX_EVENTS`` -- one row per NVTX range or mark: ``start``, ``end``
  (host ns, same clock as the table above), ``eventType`` (looked up by
  name in ``ENUM_NSYS_EVENT_TYPE``, not hardcoded, for
  ``NvtxPushPopRange`` and ``NvtxDomainCreate``), ``domainId``,
  ``textId``/``text``, ``int64Value`` (the accelbench helper's step-number
  payload; see ``../accelbench_step/nvtx_compat.py``).
- ``StringIds`` -- ``id`` -> ``value``, resolving every ``*Id`` foreign key
  above.
- ``ENUM_NSYS_EVENT_TYPE`` -- ``name`` -> ``id``, resolving the
  ``NvtxPushPopRange``/``NvtxDomainCreate`` event type ids used above
  (documented as 59 and 75 in the schema reference's own enum listing for
  the release this was checked against; read from the table instead of
  hardcoded in case a release renumbers them).

``non_kernel_gap_ms`` (RFC #169 section 8): per (step, phase), the
interval's own wall time divided by its number of attributed device-op
calls, minus its attributed kernel time divided by the same count --
"the event time of an interval per call minus the time of the kernels
launched in that interval per call". ``None`` when the bucket attributed
no calls (the rate is undefined, not zero).

Imports nothing beyond the standard library (``sqlite3``).
"""

import sqlite3
from collections import Counter

from .stepfiles import IntervalIndex

DETAILS_SCHEMA = "accelbench/details/nsys-step-attribution/v1alpha1"
EXTRACTOR = "nsys-step-attribution"
EXTRACTOR_VERSION = "1"

TOP_KERNELS = 10


class NsysAttributionError(ValueError):
    """The export cannot be attributed (for example, no NVTX tracing)."""


def _string_table(conn):
    return dict(conn.execute("SELECT id, value FROM StringIds"))


def _event_type_id(conn, name):
    try:
        row = conn.execute("SELECT id FROM ENUM_NSYS_EVENT_TYPE WHERE name = ?", (name,)).fetchone()
    except sqlite3.OperationalError as e:
        raise NsysAttributionError(
            f"no ENUM_NSYS_EVENT_TYPE table in this export (was it written by `nsys export "
            f"--type sqlite`?): {e}") from e
    if row is None:
        raise NsysAttributionError(f"ENUM_NSYS_EVENT_TYPE has no row named {name!r}")
    return row[0]


def _table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)).fetchone() is not None


def _nvtx_domain_names(conn, strings, domain_create_type):
    """``{domainId: name}``, from the ``NvtxDomainCreate`` rows of
    ``NVTX_EVENTS`` (that event's own ``domainId`` column names the domain
    being registered; its ``textId``/``text`` carries the name). Domain
    ``0`` is always ``"Default"`` (the domain used when none was
    specified; it has no ``NvtxDomainCreate`` row of its own)."""
    names = {0: "Default"}
    rows = conn.execute(
        "SELECT domainId, textId, text FROM NVTX_EVENTS WHERE eventType = ? AND domainId IS NOT NULL",
        (domain_create_type,))
    for domain_id, text_id, text in rows:
        names[domain_id] = strings.get(text_id) if text_id is not None else text
    return names


def _step_number(text, int64_value):
    """The step number of an ``accelbench.step`` range: the NVTX int64
    payload when present, else parsed back out of the fallback message
    ``nvtx_compat.annotate`` writes when the installed binding has no
    ``payload=`` keyword (``"step N"`` or ``"step N payload=N"``)."""
    if int64_value is not None:
        return int(int64_value)
    if text:
        parts = text.replace("payload=", " ").split()
        for tok in reversed(parts):
            if tok.lstrip("-").isdigit():
                return int(tok)
    return None


def load_step_phase_intervals(conn):
    """The ``accelbench.step``/``accelbench.phase.<phase>`` NVTX ranges of
    this capture, as an ``IntervalIndex`` (reused from
    ``stepfiles.py``: both extractors attribute by the same point-in-
    interval rule). Raises ``NsysAttributionError`` when the capture has
    no NVTX tracing at all, or no accelbench ranges in it."""
    if not _table_exists(conn, "NVTX_EVENTS"):
        raise NsysAttributionError(
            "no NVTX_EVENTS table in this export; re-run `nsys profile` with NVTX tracing "
            "enabled (-t cuda,nvtx) so the accelbench_step helper's ranges are captured "
            "(RFC #169 section 14)")
    strings = _string_table(conn)
    push_pop = _event_type_id(conn, "NvtxPushPopRange")
    domain_create = _event_type_id(conn, "NvtxDomainCreate")
    domains = _nvtx_domain_names(conn, strings, domain_create)
    rows = conn.execute(
        "SELECT start, end, domainId, textId, text, int64Value FROM NVTX_EVENTS "
        "WHERE eventType = ? AND end IS NOT NULL", (push_pop,))
    intervals = []
    for start, end, domain_id, text_id, text, int64_value in rows:
        name = domains.get(domain_id)
        if name is None:
            continue
        resolved_text = strings.get(text_id) if text_id is not None else text
        if name == "accelbench.step":
            step_n = _step_number(resolved_text, int64_value)
            if step_n is None:
                continue
            intervals.append({"step": step_n, "phase": None, "start_ns": start, "end_ns": end})
        elif name.startswith("accelbench.phase."):
            phase_name = name[len("accelbench.phase."):]
            intervals.append({"step": None, "phase": phase_name, "start_ns": start, "end_ns": end})
    if not intervals:
        raise NsysAttributionError(
            "NVTX tracing is present but no accelbench.step/accelbench.phase.* ranges were "
            "found; was the workload run with accelbench_step (RFC #169 section 14)?")
    return IntervalIndex(intervals)


def _device_ops(conn, strings):
    """Every kernel, memcpy and memset row, as ``(start, end, correlation_id,
    name, kind)``; ``kind`` is ``"kernel"``, ``"memcpy"`` or ``"memset"``.
    Memcpy/memset rows have no name of their own and are reported by kind
    instead (RFC #169 section 14 names only the kernel case explicitly;
    the task that defined this extractor also asked for the memcpy tables
    "if present", so they are folded into the same device-op list rather
    than requiring a second pass)."""
    for start, end, corr, demangled, short in conn.execute(
            "SELECT start, end, correlationId, demangledName, shortName FROM CUPTI_ACTIVITY_KIND_KERNEL"):
        name = strings.get(demangled) or strings.get(short) or "(unknown kernel)"
        yield start, end, corr, name, "kernel"
    for table, kind in (("CUPTI_ACTIVITY_KIND_MEMCPY", "memcpy"), ("CUPTI_ACTIVITY_KIND_MEMSET", "memset")):
        if not _table_exists(conn, table):
            continue
        for start, end, corr in conn.execute(f"SELECT start, end, correlationId FROM {table}"):
            yield start, end, corr, kind, kind


def _runtime_launch_times(conn):
    """``{correlationId: (start, end)}`` of every ``CUPTI_ACTIVITY_KIND_
    RUNTIME`` row with a non-null ``correlationId``: the CPU-side interval
    of the launch API call, used for attribution instead of the device
    op's own (GPU) start/end."""
    if not _table_exists(conn, "CUPTI_ACTIVITY_KIND_RUNTIME"):
        raise NsysAttributionError("no CUPTI_ACTIVITY_KIND_RUNTIME table in this export")
    out = {}
    for corr, start, end in conn.execute(
            "SELECT correlationId, start, end FROM CUPTI_ACTIVITY_KIND_RUNTIME WHERE correlationId IS NOT NULL"):
        out[corr] = (start, end)
    return out


def _bucket_wall_ns(index, step_n, phase_n):
    """The wall-time duration backing one ``(step, phase)`` output row: the
    step's own NVTX interval when ``phase_n`` is ``None`` (see
    ``attribute``'s docstring for what that includes), else the duration
    of the one phase interval of that name nested inside that step's own
    interval. ``None`` when no such interval exists (should not happen for
    a bucket that came from ``IntervalIndex.attribute``, but a row is
    still produced, with a null wall time, rather than raising, so one
    missing interval does not hide every other row's results)."""
    if phase_n is None:
        for i in index.steps:
            if i["step"] == step_n:
                return i["end_ns"] - i["start_ns"]
        return None
    step_interval = next((i for i in index.steps if i["step"] == step_n), None)
    if step_interval is None:
        return None
    for i in index.phases:
        if i["phase"] == phase_n and step_interval["start_ns"] <= i["start_ns"] < step_interval["end_ns"]:
            return i["end_ns"] - i["start_ns"]
    return None


def attribute(conn):
    """Attribute every kernel/memcpy/memset of ``conn`` (a ``sqlite3``
    connection open on an ``nsys export --type sqlite`` database) to its
    step and phase interval.

    Returns ``{"per_interval": [...], "unattributed": {...}}``
    (``details_schema`` ``accelbench/details/nsys-step-attribution/
    v1alpha1``). Each ``per_interval`` row: ``step``, ``phase`` (``None``
    for the whole-step row -- RFC #169 section 8 docstring above explains
    what that includes), ``wall_time_ms`` (the NVTX interval's own
    duration), ``kernel_time_ms`` (sum of attributed device-op device
    time), ``non_kernel_gap_ms`` (``None`` when the bucket has no
    attributed calls), ``calls`` (attributed device-op count),
    ``top_kernels`` (up to ``TOP_KERNELS`` rows of ``{"name", "kind",
    "count", "time_ms"}``, by total time). ``unattributed`` has the same
    ``calls``/``kernel_time_ms``/``top_kernels`` shape, for device ops
    whose launch could not be placed in any step interval (no
    ``correlationId``, no matching runtime row, or a launch time outside
    every ``accelbench.step`` range)."""
    index = load_step_phase_intervals(conn)
    strings = _string_table(conn)
    launches = _runtime_launch_times(conn)

    def _new_bucket():
        # ``by_name_time``/``by_name_calls`` are kept as two parallel
        # Counters, not one: a single merged Counter of total time per
        # name cannot recover how many calls shared that name once the
        # per-call records have been summed into it.
        return {"kernel_time_ns": 0, "calls": 0, "by_name_time": Counter(), "by_name_calls": Counter()}

    buckets = {}  # (step, phase) -> _new_bucket()
    unattributed = _new_bucket()

    def bucket_for(step, phase):
        return buckets.setdefault((step, phase), _new_bucket())

    # Seed one row per interval this capture actually has, even one that
    # attributed no device op at all: a phase that ran no GPU work is
    # itself a result, not a row to silently drop.
    for i in index.steps:
        bucket_for(i["step"], None)
    for i in index.phases:
        enclosing = next((s for s in index.steps if s["start_ns"] <= i["start_ns"] < s["end_ns"]), None)
        if enclosing is not None:
            bucket_for(enclosing["step"], i["phase"])

    for start, end, corr, name, kind in _device_ops(conn, strings):
        duration_ns = max(0, end - start)
        launch = launches.get(corr) if corr is not None else None
        if launch is None:
            target = unattributed
        else:
            step_n, phase_n = index.attribute(launch[0])
            target = unattributed if step_n is None else bucket_for(step_n, phase_n)
        target["kernel_time_ns"] += duration_ns
        target["calls"] += 1
        target["by_name_time"][(name, kind)] += duration_ns
        target["by_name_calls"][(name, kind)] += 1

    def top_kernels(by_name_time, by_name_calls):
        ranked = sorted(by_name_time.items(), key=lambda kv: kv[1], reverse=True)[:TOP_KERNELS]
        return [{"name": name, "kind": kind, "count": by_name_calls[(name, kind)], "time_ms": ns / 1e6}
                for (name, kind), ns in ranked]

    per_interval = []
    for (step_n, phase_n), agg in sorted(buckets.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
        wall_ns = _bucket_wall_ns(index, step_n, phase_n)
        wall_ms = wall_ns / 1e6 if wall_ns is not None else None
        kernel_ms = agg["kernel_time_ns"] / 1e6
        calls = agg["calls"]
        gap_ms = None
        if calls and wall_ms is not None:
            gap_ms = (wall_ms / calls) - (kernel_ms / calls)
        per_interval.append({
            "step": step_n, "phase": phase_n, "wall_time_ms": wall_ms, "kernel_time_ms": kernel_ms,
            "non_kernel_gap_ms": gap_ms, "calls": calls,
            "top_kernels": top_kernels(agg["by_name_time"], agg["by_name_calls"]),
        })

    return {
        "per_interval": per_interval,
        "unattributed": {
            "calls": unattributed["calls"],
            "kernel_time_ms": unattributed["kernel_time_ns"] / 1e6,
            "top_kernels": top_kernels(unattributed["by_name_time"], unattributed["by_name_calls"]),
        },
    }


def attribute_file(sqlite_path):
    """``attribute()`` on the database at ``sqlite_path`` (opened
    read-only)."""
    conn = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    try:
        return attribute(conn)
    finally:
        conn.close()
