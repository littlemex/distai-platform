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
  ``CUPTI_ACTIVITY_KIND_RUNTIME(correlationId)``, unique only *within one
  process*, not across an export with several -- review finding 3),
  ``globalPid`` (the serialized id of the process that queued this
  kernel -- see "Serialized process and thread identifiers" below),
  ``demangledName``/``shortName`` (REFERENCES ``StringIds``). A kernel
  replayed from a captured CUDA graph still carries its own
  ``correlationId``, which CUPTI attributes to the specific replay's own
  launch call (``cudaGraphLaunch``/``cuGraphLaunch``, itself a normal
  ``CUPTI_ACTIVITY_KIND_RUNTIME`` row with its own ``correlationId``)
  rather than to the capture-time launch; that one claim is not checked
  against a real capture by this issue (no GPU run; see REPORT.md's GPU
  plan) and is flagged in ``../README.md`` "Known issues".
- ``CUPTI_ACTIVITY_KIND_MEMCPY``, ``CUPTI_ACTIVITY_KIND_MEMSET`` -- used
  when present (tables are created lazily; a capture with no memcpy/memset
  activity has neither), same shape as the kernel table for the columns
  used here (``start``, ``end``, ``correlationId``, ``globalPid`` when the
  export has it), reported as their own device-op kind instead of a
  kernel name, and kept **out of** ``kernel_time_ms``/``non_kernel_gap_ms``
  (review finding 5: a copy is not a kernel; their time is reported
  separately, under ``copy_time_ms``).
- ``CUPTI_ACTIVITY_KIND_RUNTIME`` -- one row per CUDA runtime API call on
  the CPU (``cudaLaunchKernel``, ``cudaGraphLaunch``, ...): ``start``,
  ``end`` (host ns; this call's own CPU interval is what gets matched
  against step/phase intervals, never the kernel's device time),
  ``correlationId``, ``globalTid`` (the launching thread -- RFC #169
  section 14 requires matching across threads, for example PyTorch's
  autograd threads, by time, not by thread identity, so the *thread* part
  of this column is read but never filtered on; the *process* part is,
  since a correlation id is unique only within one process -- review
  finding 3).
- ``NVTX_EVENTS`` -- one row per NVTX range or mark: ``start``, ``end``
  (host ns, same clock as the table above), ``eventType`` (looked up by
  name in ``ENUM_NSYS_EVENT_TYPE``, not hardcoded, for
  ``NvtxPushPopRange`` and ``NvtxDomainCreate``), ``domainId`` (process-
  scoped: an NVTX domain handle is local to the process that created it,
  so the same ``domainId`` number can name a different domain in a
  different process of the same capture -- review finding 3),
  ``textId``/``text``, ``int64Value`` (the accelbench helper's step
  number payload on both an ``accelbench.step`` range and, since review
  finding 10, an ``accelbench.phase.*`` range -- see
  ``../accelbench_step/nvtx_compat.py`` and ``nvtx_names.py``),
  ``globalTid``.
- ``StringIds`` -- ``id`` -> ``value``, resolving every ``*Id`` foreign key
  above.
- ``ENUM_NSYS_EVENT_TYPE`` -- ``name`` -> ``id``, resolving the
  ``NvtxPushPopRange``/``NvtxDomainCreate`` event type ids used above
  (documented as 59 and 75 in the schema reference's own enum listing for
  the release this was checked against; read from the table instead of
  hardcoded in case a release renumbers them).

**Serialized process and thread identifiers.** The same reference's
"Serialized process and thread identifiers" page gives the decode used
throughout this module: ``globalTid`` packs both ids into one 64-bit
value, and ``globalPid`` (present on ``CUPTI_ACTIVITY_KIND_KERNEL`` and,
when the export has it, the memcpy/memset tables) carries the decoded
process id directly, not the packed form --

    SELECT globalTid / 0x1000000 % 0x1000000 AS PID, globalTid % 0x1000000 AS TID FROM TABLE_NAME;

quoted from the page: "globalTid field includes both TID and PID values,
while globalPid only contains the PID value." This module reads that
literally: a process id derived from a ``globalTid`` (``_pid_of``) and a
process id read straight off a ``globalPid`` column are the same kind of
value and compared directly.

``non_kernel_gap_ms`` (RFC #169 section 8): "the event time of an
interval per call minus the time of the kernels launched in that
interval per call" -- "that interval" is read inclusively here (review
finding 4): the whole-step row (``phase: None``) counts every kernel
launched anywhere inside the step's own time range, including inside a
nested phase, exactly as "launched in that interval" says for the
*step's* interval; a phase row counts only kernels launched inside that
narrower phase range. "Per call" is read as "per occurrence of this
(step, phase) interval in the capture" (review finding 5: "a call is not
a kernel launch" -- one call, for example one ``cudaGraphLaunch``, can
itself launch "several kernels" with gaps between them, which the gap is
meant to catch, so the divisor cannot be the kernel count; and a
(step, phase) pair can itself recur, for example a phase entered twice in
one step under gradient accumulation -- review finding 6), reported as
``executions`` and summed/divided accordingly, with the device-op count
reported separately as ``device_ops``.

Imports nothing beyond the standard library (``sqlite3``).
"""

import sqlite3
from collections import Counter

from .nvtx_names import PHASE_DOMAIN_PREFIX, STEP_DOMAIN, phase_name_from_domain
from .stepfiles import IntervalIndex

DETAILS_SCHEMA = "accelbench/details/nsys-step-attribution/v1alpha1"
EXTRACTOR = "nsys-step-attribution"
EXTRACTOR_VERSION = "2"

TOP_KERNELS = 10

# Nsight Systems AnalysisGuide, "Serialized process and thread
# identifiers": PID = (global_tid // 0x1000000) % 0x1000000.
_PID_DIVISOR = 0x1000000


class NsysAttributionError(ValueError):
    """The export cannot be attributed (for example, no NVTX tracing)."""


def _pid_of(global_tid):
    """The process id packed into a ``globalTid`` value, or ``None`` when
    ``global_tid`` itself is ``None``."""
    if global_tid is None:
        return None
    return (global_tid // _PID_DIVISOR) % _PID_DIVISOR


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


def _table_has_column(conn, table, column):
    return any(row[1] == column for row in conn.execute(f"PRAGMA table_info({table})"))


def _step_number(text, int64_value):
    """The step number carried by an ``accelbench.step`` or
    ``accelbench.phase.*`` range: the NVTX int64 payload when present,
    else parsed back out of the fallback message ``nvtx_compat.annotate``
    writes when the installed binding has no ``payload=`` keyword
    (``"step N"`` or ``"... payload=N"``)."""
    if int64_value is not None:
        return int(int64_value)
    if text:
        parts = text.replace("payload=", " ").split()
        for tok in reversed(parts):
            if tok.lstrip("-").isdigit():
                return int(tok)
    return None


def load_step_phase_intervals(conn):
    """``{pid: IntervalIndex}``, one per process found among this
    capture's ``accelbench.step``/``accelbench.phase.<phase>`` NVTX
    ranges (review finding 3: an NVTX domain id, like a CUDA runtime
    correlation id, is unique only within the process that created it, so
    pooling every process's ranges into one index risks matching a range
    from the wrong process). Each phase interval's own ``step`` field is
    set from its NVTX payload when the range carries one (review finding
    10/14); ``None`` when it does not (an older capture, or a binding with
    no ``payload=`` support whose fallback text could not be parsed).
    Raises ``NsysAttributionError`` when the capture has no NVTX tracing
    at all, or no accelbench ranges in it."""
    if not _table_exists(conn, "NVTX_EVENTS"):
        raise NsysAttributionError(
            "no NVTX_EVENTS table in this export; re-run `nsys profile` with NVTX tracing "
            "enabled (-t cuda,nvtx) so the accelbench_step helper's ranges are captured "
            "(RFC #169 section 14)")
    strings = _string_table(conn)
    push_pop = _event_type_id(conn, "NvtxPushPopRange")
    domain_create = _event_type_id(conn, "NvtxDomainCreate")

    # domainId is process-scoped: {pid: {domainId: name}}.
    domain_names = {}
    for domain_id, text_id, text, global_tid in conn.execute(
            "SELECT domainId, textId, text, globalTid FROM NVTX_EVENTS "
            "WHERE eventType = ? AND domainId IS NOT NULL", (domain_create,)):
        pid = _pid_of(global_tid)
        name = strings.get(text_id) if text_id is not None else text
        domain_names.setdefault(pid, {})[domain_id] = name

    intervals_by_pid = {}
    rows = conn.execute(
        "SELECT start, end, domainId, textId, text, int64Value, globalTid FROM NVTX_EVENTS "
        "WHERE eventType = ? AND end IS NOT NULL", (push_pop,))
    for start, end, domain_id, text_id, text, int64_value, global_tid in rows:
        pid = _pid_of(global_tid)
        # Domain 0 is always "Default" (no NvtxDomainCreate row of its
        # own); every other domain id is looked up in this same process's
        # own table, never another process's.
        name = "Default" if domain_id == 0 else domain_names.get(pid, {}).get(domain_id)
        if name is None:
            continue
        resolved_text = strings.get(text_id) if text_id is not None else text
        step_n = _step_number(resolved_text, int64_value)
        bucket = intervals_by_pid.setdefault(pid, [])
        if name == STEP_DOMAIN:
            if step_n is None:
                continue
            bucket.append({"step": step_n, "phase": None, "start_ns": start, "end_ns": end})
        elif name.startswith(PHASE_DOMAIN_PREFIX):
            phase_name = phase_name_from_domain(name)
            bucket.append({"step": step_n, "phase": phase_name, "start_ns": start, "end_ns": end})
    if not intervals_by_pid:
        raise NsysAttributionError(
            "NVTX tracing is present but no accelbench.step/accelbench.phase.* ranges were "
            "found; was the workload run with accelbench_step (RFC #169 section 14)?")
    return {pid: IntervalIndex(intervals) for pid, intervals in intervals_by_pid.items()}


def _device_ops(conn, strings):
    """Every kernel, memcpy and memset row, as ``(pid, start, end,
    correlation_id, name, kind)``; ``kind`` is ``"kernel"``, ``"memcpy"``
    or ``"memset"``; ``pid`` is the row's own ``globalPid`` when the table
    has that column, else ``None`` (attribution then falls back to the
    single process found among this capture's launches, when there is
    exactly one -- see ``attribute``). Memcpy/memset rows have no name of
    their own and are reported by kind instead."""
    has_global_pid = _table_has_column(conn, "CUPTI_ACTIVITY_KIND_KERNEL", "globalPid")
    pid_col = "globalPid" if has_global_pid else "NULL"
    for pid, start, end, corr, demangled, short in conn.execute(
            f"SELECT {pid_col}, start, end, correlationId, demangledName, shortName "
            "FROM CUPTI_ACTIVITY_KIND_KERNEL"):
        name = strings.get(demangled) or strings.get(short) or "(unknown kernel)"
        yield pid, start, end, corr, name, "kernel"
    for table, kind in (("CUPTI_ACTIVITY_KIND_MEMCPY", "memcpy"), ("CUPTI_ACTIVITY_KIND_MEMSET", "memset")):
        if not _table_exists(conn, table):
            continue
        pid_col = "globalPid" if _table_has_column(conn, table, "globalPid") else "NULL"
        for pid, start, end, corr in conn.execute(f"SELECT {pid_col}, start, end, correlationId FROM {table}"):
            yield pid, start, end, corr, kind, kind


def _runtime_launch_times(conn):
    """``{pid: {correlationId: (start, end)}}`` of every
    ``CUPTI_ACTIVITY_KIND_RUNTIME`` row with a non-null ``correlationId``:
    the CPU-side interval of the launch API call, used for attribution
    instead of the device op's own (GPU) start/end. ``correlationId`` is
    unique only within one process (review finding 3), so this is keyed
    by process first."""
    if not _table_exists(conn, "CUPTI_ACTIVITY_KIND_RUNTIME"):
        raise NsysAttributionError("no CUPTI_ACTIVITY_KIND_RUNTIME table in this export")
    out = {}
    for corr, start, end, global_tid in conn.execute(
            "SELECT correlationId, start, end, globalTid FROM CUPTI_ACTIVITY_KIND_RUNTIME "
            "WHERE correlationId IS NOT NULL"):
        out.setdefault(_pid_of(global_tid), {})[corr] = (start, end)
    return out


def _new_bucket():
    # ``by_name_time``/``by_name_calls`` are kept as two parallel
    # Counters, not one: a single merged Counter of total time per name
    # cannot recover how many device ops shared that name once the
    # per-op records have been summed into it.
    return {"kernel_time_ns": 0, "copy_time_ns": 0, "device_ops": 0, "executions": 0, "wall_ns": 0,
            "by_name_time": Counter(), "by_name_calls": Counter()}


def attribute(conn):
    """Attribute every kernel/memcpy/memset of ``conn`` (a ``sqlite3``
    connection open on an ``nsys export --type sqlite`` database) to its
    step and phase interval, within the process that launched it.

    Returns ``{"per_interval": [...], "unattributed": {...}}``
    (``details_schema`` ``accelbench/details/nsys-step-attribution/
    v1alpha1``). Each ``per_interval`` row: ``pid`` (the process this
    interval belongs to, so two processes' same-numbered step never
    collide in one list -- review finding 3), ``step``, ``phase`` (``None``
    for the whole-step row), ``wall_time_ms`` (summed over every NVTX
    range occurrence of this ``(step, phase)``, review finding 6),
    ``executions`` (how many such occurrences there were), ``kernel_time_ms``
    (kernel device time only, launched anywhere inside this interval,
    inclusive of any nested phase for a whole-step row -- review finding
    4), ``copy_time_ms`` (memcpy/memset device time, kept out of
    ``kernel_time_ms``/``non_kernel_gap_ms`` -- review finding 5),
    ``device_ops`` (total kernel+memcpy+memset count, reported for
    visibility only -- it is not the gap's divisor), ``non_kernel_gap_ms``
    (``wall_time_ms / executions - kernel_time_ms / executions``),
    ``top_kernels`` (up to ``TOP_KERNELS`` rows of ``{"name", "kind",
    "count", "time_ms"}``, by total time, kernel time only).
    ``unattributed`` has the same ``device_ops``/``kernel_time_ms``/
    ``copy_time_ms``/``top_kernels`` shape, for device ops whose launch
    could not be placed in any step interval of their own process (no
    ``correlationId``, no matching runtime row, a launch time outside
    every ``accelbench.step`` range of that process, or a process this
    capture has no step/phase ranges for at all)."""
    by_pid = load_step_phase_intervals(conn)
    strings = _string_table(conn)
    launches_by_pid = _runtime_launch_times(conn)
    only_pid = next(iter(by_pid)) if len(by_pid) == 1 else None

    buckets = {}  # (pid, step, phase) -> _new_bucket()
    unattributed = _new_bucket()

    def bucket_for(pid, step, phase):
        return buckets.setdefault((pid, step, phase), _new_bucket())

    # Seed one row per interval this capture actually has, even one that
    # attributed no device op at all: a phase that ran no GPU work is
    # itself a result, not a row to silently drop. Repeated occurrences
    # of the same (pid, step, phase) -- review finding 6 -- are summed
    # here, in wall time and in executions, before any device op is
    # considered.
    for pid, index in by_pid.items():
        for i in index.steps:
            b = bucket_for(pid, i["step"], None)
            b["wall_ns"] += i["end_ns"] - i["start_ns"]
            b["executions"] += 1
        for i in index.phases:
            enclosing = next((s for s in index.steps if s["start_ns"] <= i["start_ns"] < s["end_ns"]
                               and (i.get("step") is None or i["step"] == s["step"])), None)
            if enclosing is None:
                continue
            b = bucket_for(pid, enclosing["step"], i["phase"])
            b["wall_ns"] += i["end_ns"] - i["start_ns"]
            b["executions"] += 1

    for op_pid, start, end, corr, name, kind in _device_ops(conn, strings):
        duration_ns = max(0, end - start)
        pid = op_pid if op_pid is not None else only_pid
        launch = launches_by_pid.get(pid, {}).get(corr) if pid is not None and corr is not None else None
        if launch is None:
            target_step_phase = []
        else:
            index = by_pid.get(pid)
            step_n, phase_n = index.attribute(launch[0]) if index is not None else (None, None)
            if step_n is None:
                target_step_phase = []
            else:
                # Inclusive: a kernel inside a nested phase also counts
                # toward the whole-step row (review finding 4).
                target_step_phase = [(pid, step_n, None)]
                if phase_n is not None:
                    target_step_phase.append((pid, step_n, phase_n))
        if not target_step_phase:
            unattributed["device_ops"] += 1
            if kind == "kernel":
                unattributed["kernel_time_ns"] += duration_ns
                unattributed["by_name_time"][(name, kind)] += duration_ns
                unattributed["by_name_calls"][(name, kind)] += 1
            else:
                unattributed["copy_time_ns"] += duration_ns
            continue
        for key in target_step_phase:
            target = bucket_for(*key)
            target["device_ops"] += 1
            if kind == "kernel":
                target["kernel_time_ns"] += duration_ns
                target["by_name_time"][(name, kind)] += duration_ns
                target["by_name_calls"][(name, kind)] += 1
            else:
                target["copy_time_ns"] += duration_ns

    def top_kernels(by_name_time, by_name_calls):
        ranked = sorted(by_name_time.items(), key=lambda kv: kv[1], reverse=True)[:TOP_KERNELS]
        return [{"name": name, "kind": kind, "count": by_name_calls[(name, kind)], "time_ms": ns / 1e6}
                for (name, kind), ns in ranked]

    per_interval = []
    for (pid, step_n, phase_n), agg in sorted(
            buckets.items(), key=lambda kv: (kv[0][0] if kv[0][0] is not None else -1, kv[0][1], kv[0][2] or "")):
        executions = agg["executions"]
        wall_ms = agg["wall_ns"] / 1e6
        kernel_ms = agg["kernel_time_ns"] / 1e6
        gap_ms = (wall_ms / executions) - (kernel_ms / executions) if executions else None
        per_interval.append({
            "pid": pid, "step": step_n, "phase": phase_n, "wall_time_ms": wall_ms,
            "executions": executions, "kernel_time_ms": kernel_ms,
            "copy_time_ms": agg["copy_time_ns"] / 1e6, "device_ops": agg["device_ops"],
            "non_kernel_gap_ms": gap_ms,
            "top_kernels": top_kernels(agg["by_name_time"], agg["by_name_calls"]),
        })

    return {
        "per_interval": per_interval,
        "unattributed": {
            "device_ops": unattributed["device_ops"],
            "kernel_time_ms": unattributed["kernel_time_ns"] / 1e6,
            "copy_time_ms": unattributed["copy_time_ns"] / 1e6,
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
