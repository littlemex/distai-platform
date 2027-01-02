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
``NVTX_EVENTS`` table, not from the step file: the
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
  process*, not across an export with several),
  ``globalPid`` (the serialized id of the process that queued this
  kernel -- see "Serialized process and thread identifiers" below),
  ``demangledName``/``shortName`` (REFERENCES ``StringIds``). A kernel
  replayed from a captured CUDA graph still carries its own
  ``correlationId``, which CUPTI attributes to the specific replay's own
  launch call (``cudaGraphLaunch``/``cuGraphLaunch``, itself a normal
  ``CUPTI_ACTIVITY_KIND_RUNTIME`` row with its own ``correlationId``)
  rather than to the capture-time launch; that one claim is not checked
  against a real capture of a CUDA-graph-using workload, and is flagged
  in ``../README.md`` "Known issues".
- ``CUPTI_ACTIVITY_KIND_MEMCPY``, ``CUPTI_ACTIVITY_KIND_MEMSET`` -- used
  when present (tables are created lazily; a capture with no memcpy/memset
  activity has neither), same shape as the kernel table for the columns
  used here (``start``, ``end``, ``correlationId``, ``globalPid`` when the
  export has it), reported as their own device-op kind instead of a
  kernel name, and kept **out of** ``kernel_time_ms`` (a copy is not a
  kernel; their time is reported separately, under ``copy_time_ms``,
  which is not subtracted from ``non_kernel_gap_per_execution_ms``
  either -- copy time can remain inside the gap rather than being
  accounted for on its own).
- ``CUPTI_ACTIVITY_KIND_RUNTIME`` -- one row per CUDA runtime API call on
  the CPU (``cudaLaunchKernel``, ``cudaGraphLaunch``, ...): ``start``,
  ``end`` (host ns; this call's own CPU interval is what gets matched
  against step/phase intervals, never the kernel's device time),
  ``correlationId``, ``globalTid`` (the launching thread -- RFC #169
  section 14 requires matching across threads, for example PyTorch's
  autograd threads, by time, not by thread identity, so the *thread* part
  of this column is read but never filtered on; the *process* part is,
  since a correlation id is unique only within one process).
- ``NVTX_EVENTS`` -- one row per NVTX range or mark: ``start``, ``end``
  (host ns, same clock as the table above), ``eventType`` (looked up by
  name in ``ENUM_NSYS_EVENT_TYPE``, not hardcoded, for
  ``NvtxPushPopRange`` and ``NvtxDomainCreate``), ``domainId`` (process-
  scoped: an NVTX domain handle is local to the process that created it,
  so the same ``domainId`` number can name a different domain in a
  different process of the same capture),
  ``textId``/``text``, ``int64Value`` (the accelbench helper's step
  number payload on both an ``accelbench.step`` range and an
  ``accelbench.phase.*`` range -- see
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
value --

    SELECT globalTid / 0x1000000 % 0x1000000 AS PID, globalTid % 0x1000000 AS TID FROM TABLE_NAME;

and, despite the page's prose reading as if ``globalPid`` (present on
``CUPTI_ACTIVITY_KIND_KERNEL`` and, when the export has it, the
memcpy/memset tables) already carried the decoded PID on its own, a real
capture disproves that: a kernel row's ``globalPid`` for a process whose
pid is, say, ``4242`` can be ``(0x1000000 + 4242) * 0x1000000 ==
281546145660928`` -- ``_pid_of``'s own formula, applied to that value,
still recovers ``4242``, the same way it would from a ``globalTid`` --
so reading ``globalPid`` raw does not match any process a capture has
launches for, and every kernel silently becomes unattributed.
``_device_ops`` therefore
runs ``globalPid`` through ``_pid_of`` exactly like a ``globalTid``,
below; this module never compares a raw ``globalPid`` against a
decoded pid.

``non_kernel_gap_per_execution_ms`` (RFC #169 section 8): "the event time of an
interval per call minus the time of the kernels launched in that
interval per call" -- "that interval" is read inclusively here: the
whole-step row (``phase: None``) counts every kernel
launched anywhere inside the step's own time range, including inside a
nested phase, exactly as "launched in that interval" says for the
*step's* interval; a phase row counts only kernels launched inside that
narrower phase range. "Per call" is read as "per occurrence of this
(step, phase) interval in the capture" ("a call is not
a kernel launch" -- one call, for example one ``cudaGraphLaunch``, can
itself launch "several kernels" with gaps between them, which the gap is
meant to catch, so the divisor cannot be the kernel count; and a
(step, phase) pair can itself recur, for example a phase entered twice in
one step under gradient accumulation), reported as
``executions`` and summed/divided accordingly, with the device-op count
reported separately as ``device_ops``.

Imports nothing beyond the standard library (``sqlite3``, ``ast`` --
parsing PyTorch's own ``emit_nvtx`` shape-list text, see the "enclosing
PyTorch op" note below -- and ``re``) plus ``accelbench_step.nvtx_names``
(the NVTX domain name constants are shared from there, not duplicated
here).
"""

import ast
import re
import sqlite3
from collections import Counter

from accelbench_step.nvtx_names import PHASE_DOMAIN_PREFIX, STEP_DOMAIN, phase_name_from_domain
from kernel_bench.paged_kv import expand_histogram

from .stepfiles import IntervalIndex, merge_ranges

DETAILS_SCHEMA = "accelbench/details/nsys-step-attribution/v1alpha1"
EXTRACTOR = "nsys-step-attribution"
EXTRACTOR_VERSION = "1"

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


def _tid_of(global_tid):
    """The thread id packed into a ``globalTid`` value (the low
    ``_PID_DIVISOR`` bits -- the same "Serialized process and thread
    identifiers" formula ``_pid_of`` reads the high bits from), or
    ``None`` when ``global_tid`` itself is ``None``."""
    if global_tid is None:
        return None
    return global_tid % _PID_DIVISOR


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


def _step_number(int64_value):
    """The step number carried by an ``accelbench.step`` or
    ``accelbench.phase.*`` range: its NVTX int64 payload, or ``None``
    when the range carries none at all (a capture made with a different,
    unpinned ``nvtx`` release whose ``range_push``/``emit_nvtx`` does not
    accept ``payload=`` at all; see ``accelbench_step/nvtx_compat.py``).
    This function does not fall back to parsing the range's message text
    for that case, since ``nvtx>=0.2.10`` is pinned and always accepts
    ``payload=``."""
    return int(int64_value) if int64_value is not None else None


def load_step_phase_intervals(conn):
    """``{pid: IntervalIndex}``, one per process found among this
    capture's ``accelbench.step``/``accelbench.phase.<phase>`` NVTX
    ranges (an NVTX domain id, like a CUDA runtime
    correlation id, is unique only within the process that created it, so
    pooling every process's ranges into one index risks matching a range
    from the wrong process). Each phase interval's own ``step`` field is
    set from its NVTX payload when the range carries one;
    ``None`` when it does not (an older capture, or a binding with
    no ``payload=`` support -- see ``_step_number``, which does not fall
    back to parsing the range's own message text for that case).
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
        "SELECT start, end, domainId, int64Value, globalTid FROM NVTX_EVENTS "
        "WHERE eventType = ? AND end IS NOT NULL", (push_pop,))
    for start, end, domain_id, int64_value, global_tid in rows:
        pid = _pid_of(global_tid)
        # Domain 0 is always "Default" (no NvtxDomainCreate row of its
        # own); every other domain id is looked up in this same process's
        # own table, never another process's.
        name = "Default" if domain_id == 0 else domain_names.get(pid, {}).get(domain_id)
        if name is None:
            continue
        step_n = _step_number(int64_value)
        # ``intervals_by_pid.setdefault(pid, [])`` must not run for a
        # range in some other, unrelated NVTX domain: an empty list is
        # still a key, and the "no accelbench ranges at all" check below
        # tests the dict's emptiness, not whether any of its lists has
        # anything in it. Create (or touch) the bucket only inside the
        # two branches that actually append to it.
        if name == STEP_DOMAIN:
            if step_n is None:
                continue
            intervals_by_pid.setdefault(pid, []).append(
                {"step": step_n, "phase": None, "start_ns": start, "end_ns": end})
        elif name.startswith(PHASE_DOMAIN_PREFIX):
            phase_name = phase_name_from_domain(name)
            intervals_by_pid.setdefault(pid, []).append(
                {"step": step_n, "phase": phase_name, "start_ns": start, "end_ns": end})
    if not intervals_by_pid:
        raise NsysAttributionError(
            "NVTX tracing is present but no accelbench.step/accelbench.phase.* ranges were "
            "found; was the workload run with accelbench_step (RFC #169 section 14)?")
    return {pid: IntervalIndex(intervals) for pid, intervals in intervals_by_pid.items()}


def _device_ops(conn, strings):
    """Every kernel, memcpy and memset row, as ``(pid, start, end,
    correlation_id, name, kind)``; ``kind`` is ``"kernel"``, ``"memcpy"``
    or ``"memset"``; ``pid`` is the row's own ``globalPid`` **decoded
    through** ``_pid_of`` (despite its
    name, ``globalPid`` is packed exactly like ``globalTid``, not a bare
    PID -- see the module docstring's "Serialized process and thread
    identifiers" section) when the table has that column, else ``None``
    (attribution then falls back to the single process found among this
    capture's launches, when there is exactly one -- see ``attribute``).
    Memcpy/memset rows have no name of their own and are reported by kind
    instead."""
    # Guarded exactly like the memcpy/memset tables just below: a capture
    # with no GPU kernels at all (for example a trace that only moved
    # data, or one taken while the workload happened to issue none) has
    # no CUPTI_ACTIVITY_KIND_KERNEL table at all, and querying it
    # unconditionally would raise a raw sqlite3.OperationalError ("no
    # such table") instead of this module simply reporting zero kernels,
    # the way it already does for an absent memcpy/memset table.
    if _table_exists(conn, "CUPTI_ACTIVITY_KIND_KERNEL"):
        has_global_pid = _table_has_column(conn, "CUPTI_ACTIVITY_KIND_KERNEL", "globalPid")
        pid_col = "globalPid" if has_global_pid else "NULL"
        for raw_pid, start, end, corr, demangled, short in conn.execute(
                f"SELECT {pid_col}, start, end, correlationId, demangledName, shortName "
                "FROM CUPTI_ACTIVITY_KIND_KERNEL"):
            name = strings.get(demangled) or strings.get(short) or "(unknown kernel)"
            yield _pid_of(raw_pid), start, end, corr, name, "kernel"
    for table, kind in (("CUPTI_ACTIVITY_KIND_MEMCPY", "memcpy"), ("CUPTI_ACTIVITY_KIND_MEMSET", "memset")):
        if not _table_exists(conn, table):
            continue
        pid_col = "globalPid" if _table_has_column(conn, table, "globalPid") else "NULL"
        for raw_pid, start, end, corr in conn.execute(f"SELECT {pid_col}, start, end, correlationId FROM {table}"):
            yield _pid_of(raw_pid), start, end, corr, kind, kind


def _runtime_launch_times(conn):
    """``{pid: {correlationId: (start, end, globalTid)}}`` of every
    ``CUPTI_ACTIVITY_KIND_RUNTIME`` row with a non-null ``correlationId``:
    the CPU-side interval of the launch API call, used for attribution
    instead of the device op's own (GPU) start/end. ``correlationId`` is
    unique only within one process, so this is keyed
    by process first. ``globalTid`` (the launching thread) is kept
    alongside the interval so a kernel's enclosing PyTorch op can be
    looked up on the same thread it was launched from (see
    ``_sweep_aten_ranges``, below)."""
    if not _table_exists(conn, "CUPTI_ACTIVITY_KIND_RUNTIME"):
        raise NsysAttributionError("no CUPTI_ACTIVITY_KIND_RUNTIME table in this export")
    out = {}
    for corr, start, end, global_tid in conn.execute(
            "SELECT correlationId, start, end, globalTid FROM CUPTI_ACTIVITY_KIND_RUNTIME "
            "WHERE correlationId IS NOT NULL"):
        out.setdefault(_pid_of(global_tid), {})[corr] = (start, end, global_tid)
    return out


# ---- the enclosing PyTorch op and its input shapes (CUPTI gives
# ---- grid/block, not a GEMM's M/N/K or an attention call's B/H/S/D) --
# ------------------------------------------------------------------
#
# `nsys profile --pytorch=autograd-shapes-nvtx` is, per the Nsight
# Systems User Guide's own "PyTorch Profiling" section
# (https://archive.docs.nvidia.com/nsight-systems/2025.6/UserGuide/index.html#pytorch-profiling,
# the version-pinned archive of the exact release this directory's
# Dockerfile pins, 2025.6.3 -- see ../README.md "Re-pinning"), exactly
# `torch.autograd.profiler.emit_nvtx(record_shapes=True)` turned on from
# the `nsys profile` command line instead of a code change: it pushes one
# NVTX range per ATen op into the *same*, default NVTX domain (`domainId`
# 0 -- never `accelbench.step`/`accelbench.phase.*`, so there is no
# collision with those ranges), with the op's input shapes burned into the
# range's own text, not a separate NVTX payload field. (The same option
# also lists `--pytorch=functions-trace-shapes`: a *different*, higher-
# level mechanism -- annotating `forward`/`backward`/`step` operations,
# not individual ATen calls -- whose own shape text format this module
# does not assume and does not read; only the `autograd-shapes-nvtx`/
# `emit_nvtx` format below is parsed.) The exact format
# (`torch/csrc/autograd/profiler_kineto.cpp`'s `getNvtxStr`, unchanged
# across the PyTorch releases checked for this) is the op name followed,
# in no fixed order and each optional, by ``, seq = <N>``, ``, op_id =
# <N>``, ``, input_op_ids = <list>`` and ``, sizes = <shapes>`` -- a
# fixed-order regex either leaves ``, op_id =
# <N>`` stuck onto the op name (so it no longer matches anything in
# ``_GEMM_ATEN_OPS``/``_ATTENTION_ATEN_OPS``) or lets a trailing ``, "
# "input_op_ids = [...]`` after ``sizes`` get swallowed into the greedy
# ``sizes`` match, which then fails ``ast.literal_eval``. This module
# instead strips the scalar fields by regex and extracts ``sizes``/
# ``input_op_ids`` by bracket-depth matching (``_extract_bracketed_field``),
# so the three can appear in any order or combination and a tensor shape
# that itself contains ``], [`` is never mistaken for the field's own end.
# `<shapes>` is a single flat `[dim, dim, ...]` list when the op has
# exactly one tensor argument, or a list of such lists (`[[...], [...]]`)
# for more than one -- both are valid Python list literals, parsed with
# `ast.literal_eval` rather than a hand-rolled number parser. A non-tensor
# argument (for example `addmm`'s `beta`/`alpha` scalars) is reported as an
# empty `[]` in its own position in that list, same as PyTorch's own
# `getNvtxStr`; this module's own per-op shape readers below skip over
# those rather than requiring an exact shape-list length (for example
# `addmm`'s own shape list, `[[512], [64, 128], [128, 512], [], []]`,
# has five entries for a three-tensor-argument call, the extra two
# being its `beta`/`alpha` scalars).
#
# Confirmed against a real `--pytorch=autograd-shapes-nvtx` capture of a
# live vLLM serving session -- see ../README.md "Capturing a kernel's
# own PyTorch op and input shapes" for the real text and how
# `_parse_aten_text` handles it, and
# `tests/unit/fixtures/real-vllm-varlen-fwd.samples.json` for two real
# captured `_vllm_fa2_C::varlen_fwd` texts, picked from a capture with
# 168 distinct real call shapes (`tests/unit/fixtures/README.md`).
_ATEN_SCALAR_FIELD_RE = re.compile(r", (?:seq|op_id) = -?\d+")

# kernel_bench's own op vocabulary this maps an ATen (or, for attention, a
# vLLM custom dispatcher) op onto (one definition: `kernel_bench/shapes.py`'s
# own `OPS`): a single map from op name to kernel_bench op kind, not two
# separate lists -- an op maps onto exactly one kernel_bench op kind, so
# there is only one fact to record per op, not an "is it in list A" and
# a separate "is it in list B". The op names themselves are this module's own closed list,
# since kernel_bench has no equivalent table to import (it is agnostic to
# which op produced a shape it is given).
_ATEN_OP_KINDS = {
    "aten::mm": "gemm",
    "aten::addmm": "gemm",
    "aten::matmul": "gemm",
    "aten::linear": "gemm",
    "aten::scaled_dot_product_attention": "attention",
    # A real vLLM 0.34.0 serving capture's single largest kernel calls
    # vLLM's own vendored flash-attention kernel directly through
    # `torch.ops._vllm_fa2_C.varlen_fwd`, never through
    # `aten::scaled_dot_product_attention`; without this entry, this map
    # would leave `case_suggestion` as `None` for the single largest
    # kernel in that kind of capture even though its shapes are known.
    # The op's own argument order (`q, k, v, ...`, the
    # packed/varlen shape convention `_case_suggestion` reads below) is
    # Dao-AILab/flash-attention's own, long-stable `mha_varlen_fwd`
    # (`csrc/flash_attn/flash_api.cpp`), which vLLM vendors and registers
    # under this name.
    "_vllm_fa2_C::varlen_fwd": "attention",
}
_MAPPABLE_ATEN_OPS = tuple(_ATEN_OP_KINDS)

# kernel_bench/cli.py's own argparse `choices=` for `--dtype`: mirrored
# here, not imported, because importing the CLI module to read one
# literal tuple would be a heavier dependency than the tuple itself; keep
# this in sync with cli.py by hand. (``--layout``'s own choices, `nk`/
# `kn`, are not mirrored: see ``_case_suggestion``'s docstring for why
# this module never fills that field in.)
_BENCH_DTYPES = ("bf16", "fp16")
# A kernel's own (mangled or demangled) name usually names its dtype
# directly (CUTLASS/cuBLAS template instantiations do, e.g. a real kernel
# named ..._bf16_s16816gemm...): a best-effort,
# order-sensitive substring search, not a guarantee -- a dtype found this
# way that is not one of kernel_bench's own `_BENCH_DTYPES` is reported
# as `observed_dtype` instead of forced into `dtype`.
_DTYPE_HINTS = ("bf16", "fp16", "fp8_e4m3", "fp8_e5m2", "fp8", "tf32", "int8", "fp32", "fp64", "__nv_bfloat16")
# CUDA/CUTLASS kernels name the bf16 scalar type `__nv_bfloat16`, not
# `bf16` (seen in a real vLLM serving capture's own second-largest
# kernel): this is the one hint token that is
# not already kernel_bench's own `--dtype` spelling, so it is translated
# before being compared against `_BENCH_DTYPES`, below.
_DTYPE_ALIASES = {"__nv_bfloat16": "bf16"}


def _extract_bracketed_field(text, key):
    """``(value_text, rest)`` for a ``", <key> = [...]"`` field anywhere in
    ``text``, found by bracket-depth matching rather than a regex: a
    naive greedy ``\\[.*\\]`` either stops at
    the first ``]`` it sees (wrong for a shape list, which nests brackets)
    or, used non-greedily across the *whole* text, swallows a sibling
    field's own brackets that happen to come right after this one's
    closing ``]``. ``value_text`` is the field's own ``[...]`` substring
    (not yet parsed); ``rest`` is ``text`` with that field (and its
    leading ``, <key> = ``) removed, so a second field can be extracted
    from what remains. ``(None, text)`` when ``key`` is not present, or
    its brackets never close."""
    marker = f", {key} = ["
    idx = text.find(marker)
    if idx == -1:
        return None, text
    start = idx + len(marker) - 1  # the "[" itself
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                end = i + 1
                return text[start:end], text[:idx] + text[end:]
    return None, text


def _parse_aten_text(text):
    """``(op, shapes)`` from one ``emit_nvtx(record_shapes=True)`` range's
    text (see the module-level note above), or ``(None, None)`` when
    ``text`` carries no ``sizes = `` shapes at all (most ATen ops do not
    take a tensor whose shape is interesting here, and ranges from
    ``--pytorch=autograd-nvtx``/``functions-trace`` -- without the
    ``-shapes`` suffix -- never have one)."""
    if not text:
        return None, None
    rest = _ATEN_SCALAR_FIELD_RE.sub("", text)
    sizes_text, rest = _extract_bracketed_field(rest, "sizes")
    _, rest = _extract_bracketed_field(rest, "input_op_ids")  # not read, only removed so it cannot pollute the op name
    if sizes_text is None:
        return None, None
    try:
        parsed = ast.literal_eval(sizes_text)
    except (ValueError, SyntaxError):
        return None, None
    if not isinstance(parsed, list):
        return None, None
    # A single tensor argument is not wrapped in an extra list (see the
    # module-level note's quote of `getNvtxStr`); normalize to "one list
    # of shapes" either way.
    shapes = parsed if (parsed and isinstance(parsed[0], list)) or not parsed else [parsed]
    op = rest.strip()
    return (op or None), shapes


def _freeze_shapes(shapes):
    """``shapes`` (a list of lists of ints) as a hashable, immutable value,
    so ``(op, _freeze_shapes(shapes))`` can be a ``Counter`` key -- the
    same reason ``by_name_time``/``by_name_calls`` key on ``(name, kind)``
    tuples instead of a mutable pair."""
    return tuple(tuple(s) for s in shapes)


def _load_aten_shape_ranges(conn, strings):
    """``{(pid, tid): [{"start_ns", "end_ns", "op", "shapes"}, ...]}`` of
    every NVTX range in the capture's default domain (``domainId`` 0)
    that carries ATen input shapes (see the module-level note above),
    sorted by ``start_ns``. Returns an empty dict when the capture has
    none (an ordinary capture without ``--pytorch=autograd-shapes-nvtx``/
    ``functions-trace-shapes``) -- this is not an error, unlike a capture
    with no ``accelbench.step`` ranges at all (``load_step_phase_intervals``
    requires NVTX tracing; this does not require PyTorch op tracing on
    top of it)."""
    if not _table_exists(conn, "NVTX_EVENTS"):
        return {}
    try:
        push_pop = _event_type_id(conn, "NvtxPushPopRange")
    except NsysAttributionError:
        return {}
    out = {}
    rows = conn.execute(
        "SELECT start, end, textId, text, globalTid FROM NVTX_EVENTS "
        "WHERE eventType = ? AND domainId = 0 AND end IS NOT NULL", (push_pop,))
    for start, end, text_id, text, global_tid in rows:
        resolved_text = strings.get(text_id) if text_id is not None else text
        op, shapes = _parse_aten_text(resolved_text)
        if op is None:
            continue
        key = (_pid_of(global_tid), _tid_of(global_tid))
        out.setdefault(key, []).append({"start_ns": start, "end_ns": end, "op": op, "shapes": shapes})
    for ranges in out.values():
        ranges.sort(key=lambda r: r["start_ns"])
    return out


def _sweep_aten_ranges(ranges, ns_sorted):
    """For each ``ns`` in ``ns_sorted`` (ascending), the narrowest and the
    narrowest *mappable* (``_MAPPABLE_ATEN_OPS``) ATen range of ``ranges``
    (one thread's own list from ``_load_aten_shape_ranges``, already
    sorted by ``start_ns``) enclosing it, as a list of ``(narrowest,
    mappable)`` pairs in the same order as ``ns_sorted``. "Narrowest"
    is the same rule ``IntervalIndex.phase_at`` uses for nested phases,
    since ATen ops nest too (``addmm`` calling into ``mm``), and the
    innermost one is the one that actually issued the kernel launch
    being asked about; "mappable" is restricted to ranges whose own
    ``op`` is one ``_case_suggestion`` can map onto a ``kernel_bench``
    op, because
    ``aten::scaled_dot_product_attention`` dispatches to an inner,
    unmapped op such as ``aten::_scaled_dot_product_flash_attention``,
    whose own range is the narrowest *overall* but is never in
    ``_case_suggestion``'s mapping -- a suggestion built from the
    narrowest range alone is always ``None`` for every attention call,
    so the mappable search walks outward past such inner ops to the
    nearest mappable ancestor instead, while the narrowest range (for
    the row's own ``aten_op``/``aten_shapes`` display fields) still
    comes from the true narrowest range, since that is the more
    precise, more informative answer to "what op actually issued this
    kernel" even when it is not one this module maps.

    Scanning every range per kernel,
    twice, once per kernel, is an O(ranges) scan per kernel, so a real
    capture with ``~10**5`` kernels and ``~10**6`` ATen ranges
    (``--pytorch=autograd-shapes-nvtx`` on a model with many small ops)
    can mean ``~10**11`` comparisons. NVTX push/pop ranges on one
    thread are always properly nested (never partially overlap -- a
    range's parent never closes before it does), so the ranges
    enclosing a given ``ns`` are exactly the stack of ranges opened and
    not yet closed when a left-to-right sweep reaches ``ns``: the
    narrowest is the top of that stack, and the narrowest mappable one
    is the nearest mappable entry at or below it. One O(ranges) sweep,
    with an O(1) amortized lookup per query, avoids the two O(ranges)
    scans per kernel a per-kernel linear search would need."""
    if not ranges:
        return [(None, None) for _ in ns_sorted]
    events = []
    for r in ranges:
        if r["start_ns"] >= r["end_ns"]:
            continue  # zero-length: its pop would sort before its own push and never close it
        events.append((r["start_ns"], 1, r))  # push: processed after a pop at the same ns
        events.append((r["end_ns"], 0, r))  # pop: a range ending exactly at ns is not active at ns
    events.sort(key=lambda e: (e[0], e[1]))
    stack = []
    ei, n_events = 0, len(events)
    out = []
    for ns in ns_sorted:
        while ei < n_events and events[ei][0] <= ns:
            _, kind, r = events[ei]
            if kind == 1:
                stack.append(r)
            else:
                for j in range(len(stack) - 1, -1, -1):
                    if stack[j] is r:
                        del stack[j]
                        break
            ei += 1
        narrowest = stack[-1] if stack else None
        mappable = None
        for r in reversed(stack):
            if r["op"] in _MAPPABLE_ATEN_OPS:
                mappable = r
                break
        out.append((narrowest, mappable))
    return out


def _dtype_hint(kernel_name):
    """A best-effort dtype read off a kernel's own name (see the
    ``_DTYPE_HINTS`` note above), normalized through ``_DTYPE_ALIASES``
    (``__nv_bfloat16`` -> ``bf16``), or ``None`` when none of the known
    tokens appear in it."""
    lowered = kernel_name.lower()
    for token in _DTYPE_HINTS:
        if token in lowered:
            return _DTYPE_ALIASES.get(token, token)
    return None


def _case_suggestion(op, shapes, kernel_name, histogram=None, config=None):
    """``(case_suggestion, unavailable_reason)``: a ``kernel_bench bench``
    case to try next (RFC #169 section 14's loop closing on itself), when
    ``op`` is one this module knows how to turn into one of
    ``kernel_bench``'s own ops, per ``_ATEN_OP_KINDS`` (``gemm``:
    ``aten::mm``/``addmm``/``matmul``/``linear``, 2D only -- a batched
    ``matmul``'s shapes are reported as-is in ``aten_shapes`` but no case
    is suggested for it, since ``kernel_bench``'s own gemm case is not
    batched; ``attention``: ``aten::scaled_dot_product_attention``'s own
    padded ``[B, H, S, D]`` convention), or ``(None, None)`` when the op
    is outside this mapping or a shape this mapping cannot read with
    confidence (reporting nothing is preferred over a wrong shape).
    ``unavailable_reason`` is set (with ``case_suggestion`` staying
    ``None``) only for an op this module recognizes but has a specific,
    named reason to believe no ``kernel_bench`` case can ever express --
    ``_vllm_fa2_C::varlen_fwd``'s real, paged-KV-cache call shape, unless
    ``histogram`` resolves it (see below) -- so a reader can tell "not
    attempted" from "tried and structurally impossible" apart in the
    derived data.

    ``histogram``: optional ``(num_sequences, q_lens_histogram,
    kv_lens_histogram)``, the one per-step row (if any)
    ``attribute()`` found for this kernel's own ``(pid, step)``
    (``accelbench_step.paged_attention``'s step file, Issue #184,
    RFC #169 section 14). Only consulted for ``_vllm_fa2_C::varlen_fwd``:
    its real call shape alone never carries ``s_kv`` (see the reason text
    built below), but a matching histogram carries the per-sequence
    query/KV lengths the profiled scheduler actually used that step,
    which is exactly what a ``paged_attention`` case needs and a shape
    alone cannot give. ``kernel_bench``'s own ``paged_attention`` case has
    no ``--shapes AxBxCxD``-style inline token the way ``gemm``/
    ``attention`` do (a suite row's ``q_lens``/``kv_lens`` arrays have no
    short form), so the suggestion this builds is a ready-to-paste suite
    row (``suite_row``), not a ``shapes`` string -- see
    ``accelbench_attribution/README.md``.

    ``config``: optional ``{"q_heads", "kv_heads", "head_dim",
    "block_size", "kv_cache_dtype", "sliding_window"}`` (Issue #184's own
    follow-up), the one ``"kind": "config"`` row (if any) ``attribute()``
    found for this kernel's own ``pid`` (``accelbench_step.
    paged_attention.paged_attention_config``, recorded once per run from
    the real engine, never guessed). Also only consulted for
    ``_vllm_fa2_C::varlen_fwd``, and only together with a usable
    ``histogram`` -- see ``_paged_attention_suggestion_from_histogram``'s
    own docstring for how it is cross-checked before being trusted.

    ``--layout`` is deliberately left out (``None``): ``kernel_bench``'s
    own ``nk``/``kn`` names which memory layout the B matrix has, and
    nothing read here (CUTLASS's unrelated ``tn``/``nt``/... operand
    naming in a kernel's own name, if present, is a different convention
    this module does not translate) establishes that with any confidence."""
    dtype_token = _dtype_hint(kernel_name)
    dtype = dtype_token if dtype_token in _BENCH_DTYPES else None
    base = {"dtype": dtype, "layout": None}
    if dtype_token is not None and dtype is None:
        base["observed_dtype"] = dtype_token  # named in the kernel but not one `--dtype` accepts
    if _ATEN_OP_KINDS.get(op) == "gemm" and shapes:
        dims = None
        if op in ("aten::mm", "aten::matmul") and len(shapes) == 2 and len(shapes[0]) == 2 and len(shapes[1]) == 2:
            (m, k1), (k2, n) = shapes[0], shapes[1]
            if k1 == k2:
                dims = (m, n, k1)
        elif op == "aten::addmm" and len(shapes) >= 3 and len(shapes[1]) == 2 and len(shapes[2]) == 2:
            # `addmm(bias, mat1, mat2, beta=1, alpha=1)`: `mat1`/`mat2` are
            # always shapes[1]/shapes[2] regardless of how many trailing
            # `[]` entries the non-tensor `beta`/`alpha` scalars add
            # (see the module-level note above `_ATEN_SCALAR_FIELD_RE`);
            # a check of `len(shapes) == 3` would reject every real
            # `addmm` call, which has five entries.
            (m, k1), (k2, n) = shapes[1], shapes[2]
            if k1 == k2:
                dims = (m, n, k1)
        elif op == "aten::linear" and len(shapes) >= 2 and len(shapes[0]) >= 1 and len(shapes[1]) == 2:
            out_features, in_features = shapes[1]
            if shapes[0][-1] == in_features:
                # `nn.Linear` applies to every leading dimension of its
                # input via an implicit flatten (`[8, 128, 256]` with a
                # `[512, 256]` weight is a `1024x512x256` GEMM, not a
                # `1x512x256` one): M
                # is the product of every dimension but the last, which
                # for an already-2D input (`[batch, in_features]`) is just
                # `batch`.
                m = 1
                for d in shapes[0][:-1]:
                    m *= d
                dims = (m, out_features, in_features)
        if dims is None:
            return None, None
        m, n, k = dims
        return {"op": "gemm", "shapes": f"{m}x{n}x{k}", **base}, None
    if _ATEN_OP_KINDS.get(op) == "attention" and shapes:
        if len(shapes[0]) == 4:
            # `aten::scaled_dot_product_attention`'s own padded convention:
            # query/key/value are each `[B, H, S, D]`.
            b, h, s_q, d = shapes[0]
            s_kv = shapes[1][2] if len(shapes) > 1 and len(shapes[1]) == 4 else s_q
            return {"op": "attention", "shapes": f"{b}x{h}x{s_q}x{s_kv}x{d}", **base}, None
        if len(shapes[0]) == 3 and len(shapes) > 1 and len(shapes[1]) == 4:
            # `_vllm_fa2_C::varlen_fwd`'s own real call shape (confirmed
            # against the two real signatures saved to
            # tests/unit/fixtures/real-vllm-varlen-fwd.samples.json,
            # picked from a capture with 168 distinct real call shapes):
            # query is packed, `[total_tokens,
            # num_heads, head_dim]`, every sequence's tokens concatenated
            # along dim 0 (no batch dimension in its own shape), but k/v
            # are *not* a matching packed `[total_tokens, num_heads,
            # head_dim]` -- they are vLLM's own paged KV-cache buffer,
            # `[num_blocks, block_size, 2, head_dim]`, a fixed-size
            # allocation shared by every call regardless of how many
            # tokens or sequences this particular call processes. Its
            # shape says nothing at all about how much of the cache any
            # one sequence in this call actually attends to (`s_kv`) --
            # that lives in `block_table`'s and `cu_seqlens_k`'s own
            # *values*, not in any tensor's *shape*, and this module reads
            # only shapes (`emit_nvtx(record_shapes=True)`'s own limit,
            # not something a position-in-the-argument-list guess could
            # fix). `s_kv` is therefore unknowable here for every call,
            # including a single-sequence one: there is no case, however
            # small, where this op's real call shape is expressible as
            # `kernel_bench`'s dense `attention` case, in either its
            # uniform-length form (`--op attention --shapes BxHxSxD`) or
            # its explicit-query/key-value-length form (`--op attention
            # --shapes BxHxSQxSKVxD`): neither has any notion of a paged
            # cache or a per-sequence context length read from a side
            # table at all. `h`/`d` (head count/dimension) and,
            # when `cu_seqlens_q` is present at its own real position
            # (`shapes[4]`, a 1-D tensor of length `num_sequences + 1`),
            # the batch size `b` are still read and reported in the
            # reason text below, for a human to see what *was* knowable
            # even though no case could be built from it.
            total_q, h, d = shapes[0]
            block_size = shapes[1][1] if len(shapes[1]) >= 2 else None
            d_cache = shapes[1][3] if len(shapes[1]) == 4 else None
            b = shapes[4][0] - 1 if len(shapes) > 4 and len(shapes[4]) == 1 and shapes[4][0] >= 1 else None
            suggestion = _paged_attention_suggestion_from_histogram(
                histogram, total_q=total_q, q_heads=h, head_dim=d, block_size=block_size, base=base,
                config=config)
            if suggestion is not None:
                return suggestion, None
            if histogram is None:
                histogram_note = (
                    "A matching accelbench_step.paged_attention per-step histogram "
                    "(ACCELBENCH_PAGED_ATTENTION_HOOK=1; Issue #184) would let this turn into a "
                    "real paged_attention suite-row suggestion instead (kv_heads/sliding_window come "
                    "from the same hook's own recorded attention config, once a matching histogram is "
                    "there to attach them to) -- see accelbench_step/README.md and "
                    "accelbench_attribution/README.md.")
            else:
                histogram_note = (
                    "A per-step histogram was found for this (pid, step), but it did not hold "
                    f"together with this call's own total_q={total_q} (see "
                    "_paged_attention_suggestion_from_histogram), so it was not trusted.")
            reason = (
                "_vllm_fa2_C::varlen_fwd's key/value are vLLM's paged KV-cache buffer "
                f"(shape {shapes[1]}), not a per-call tensor: the real per-sequence context "
                "length (s_kv) lives in block_table's and cu_seqlens_k's own values, which "
                "--pytorch=autograd-shapes-nvtx's shapes-only capture never records, so no "
                "kernel_bench attention case (a dense, uniform-length [B, H, S, D] shape) can "
                f"be built from this call. Read from the capture: total_q={total_q}, h={h}, "
                f"d={d}" + (f" (cache head_dim={d_cache})" if d_cache is not None and d_cache != d else "") +
                (f", b={b} sequences (from cu_seqlens_q)" if b is not None else
                 ", b=? (cu_seqlens_q not found at its expected position)") +
                ". kernel_bench would need an attention case that accepts real per-sequence "
                "lengths and a paged KV cache, not a single uniform S across the batch. "
                + histogram_note)
            return None, reason
        return None, None
    return None, None


def _paged_attention_suggestion_from_histogram(histogram, *, total_q, q_heads, head_dim, block_size, base,
                                                config=None):
    """A ``paged_attention`` suite-row suggestion built from
    ``_case_suggestion``'s own ``histogram``/``config`` arguments (see
    its docstring), or ``None`` when ``histogram`` is absent or does not
    hold together with this call's own shape -- the caller falls back to
    the existing ``unavailable_reason`` text either way, never raising: a
    suggestion from an approximate, best-effort source (see below) must
    never be worse than reporting nothing.

    ``q_lens``/``kv_lens`` are read back from the histogram with
    ``kernel_bench.paged_kv.expand_histogram``, which -- by construction
    (that function's own docstring) -- returns both lists sorted
    ascending, not in the scheduler's real per-sequence order: the
    histogram never carried that order to begin with (it is a size-bounded
    ``[[length, count], ...]``, not a per-sequence list), so pairing
    ``q_lens[i]`` with ``kv_lens[i]`` after sorting both ascending is
    already the best this module can do, not a regression from some more
    precise pairing it could have kept instead. This is noted in the
    returned suggestion's own ``note`` field, not hidden, regardless of
    ``config``: a recorded attention config says nothing about
    per-sequence pairing, only about head counts/dims that are the same
    for every sequence in the batch.

    This re-pairing can never violate ``kernel_bench.suites``'s own
    ``kv_lens[i] >= q_lens[i]`` row check: every *original* (q, kv) pair
    the workload-side hook saw already had ``kv >= q``
    (``sequence_lengths_from_scheduler_output``'s own construction,
    ``kv_len = computed_tokens + q_len``), which means, for every
    threshold ``t``, at most as many sequences have ``kv <= t`` as have
    ``q <= t`` (``kv <= t`` implies ``q <= kv <= t``) -- and that is
    exactly the condition under which independently sorting both lists
    ascending keeps ``sorted_kv[i] >= sorted_q[i]`` at every index, even
    though the *pairing itself* is no longer the real one.

    ``kv_heads``/``sliding_window``: ``kv_heads`` cannot be read from this
    call's own shape at all (vLLM's real capture -- see
    ``_case_suggestion``'s own long comment above -- never carries a
    ``kv_heads`` axis on the paged KV-cache buffer), and ``sliding_window``
    is not in the shape either; without a matching ``config``, this falls
    back to assuming ``kv_heads == q_heads`` (no GQA, i.e. MHA) -- the one
    assumption that is always structurally valid (every model's own
    ``kv_heads`` divides its ``q_heads``, and ``kv_heads == q_heads`` is
    the trivial, always-valid case of that) -- and ``sliding_window: null``,
    even though many real serving deployments use GQA with fewer KV heads,
    or a sliding window, than that names.

    A usable ``config`` (Issue #184's own follow-up) replaces both
    guesses with the recorded, real values instead, but only once it is
    cross-checked against three fields this function already has from
    the real call's own shape with no need to guess at all --
    ``config["q_heads"] == q_heads``, ``config["head_dim"] == head_dim``,
    ``config["block_size"] == block_size`` -- plus ``config["kv_heads"]``
    itself describing a real GQA grouping (a positive int, no larger than
    ``q_heads``, dividing it evenly): agreement on all three whole-call
    fields is this function's only way to tell "this recorded config
    belongs to the very engine that produced this call" apart from "this
    config happens to be present but describes a different model or
    process" (the two share one ``pid``, which is already a strong
    signal by construction -- ``accelbench_step.paged_attention`` writes
    both a rank's histogram and its config rows under the real OS
    ``pid`` of the one process that recorded them -- but cross-checking
    costs nothing and catches a bug, not only an adversarial case). A
    ``config`` that fails this check is treated exactly like no
    ``config`` at all, never partially trusted (field by field): falling
    back to the always-valid guess is safe, emitting an internally
    inconsistent suite row (one ``suites._check_paged_attention_row``
    would itself refuse to load) is not."""
    if histogram is None or block_size is None:
        return None
    num_sequences, q_hist, kv_hist = histogram
    try:
        q_lens = expand_histogram(q_hist)
        kv_lens = expand_histogram(kv_hist)
    except ValueError:
        return None
    if len(q_lens) != num_sequences or len(kv_lens) != num_sequences or num_sequences == 0:
        return None
    if sum(q_lens) != total_q:
        # This histogram's own num_sequences/q_lens do not add up to this
        # call's own total_q (wrong (pid, step), or a step that scheduled
        # more than one varlen_fwd call) -- reporting nothing is preferred
        # over a shape that silently disagrees with the call it is
        # supposedly describing.
        return None
    config_ok = (
        config is not None
        and config.get("q_heads") == q_heads
        and config.get("head_dim") == head_dim
        and config.get("block_size") == block_size
        and isinstance(config.get("kv_heads"), int) and not isinstance(config.get("kv_heads"), bool)
        and 1 <= config["kv_heads"] <= q_heads and q_heads % config["kv_heads"] == 0
    )
    if config_ok:
        kv_heads = config["kv_heads"]
        sliding_window = config.get("sliding_window")
        if not (sliding_window is None or (isinstance(sliding_window, int)
                                            and not isinstance(sliding_window, bool) and sliding_window >= 1)):
            sliding_window = None  # not a value suites._check_paged_attention_row would accept either
        kv_heads_note = (
            "kv_heads and sliding_window come from the attention config accelbench_step.paged_attention "
            "recorded once for this run (ACCELBENCH_PAGED_ATTENTION_HOOK=1), cross-checked against this "
            "call's own q_heads/head_dim/block_size -- not a guess."
        )
    else:
        kv_heads = q_heads
        sliding_window = None
        kv_heads_note = (
            "kv_heads assumes no GQA (kv_heads == q_heads) and sliding_window assumes none, since the "
            "real capture's own shape carries neither, and no recorded attention config "
            "(ACCELBENCH_PAGED_ATTENTION_HOOK=1, accelbench_step.paged_attention) was available for "
            "this run, or it did not agree with this call's own q_heads/head_dim/block_size -- correct "
            "both by hand when the real model's own values are known."
        )
    row = {
        "id": "SUGGESTED1", "num_sequences": num_sequences, "q_heads": q_heads, "kv_heads": kv_heads,
        "D": head_dim, "block_size": block_size, "causal": True, "sliding_window": sliding_window,
        "q_lens": q_lens, "kv_lens": kv_lens,
    }
    extra = dict(base)
    if config_ok and config.get("kv_cache_dtype") is not None:
        extra["kv_cache_dtype"] = config["kv_cache_dtype"]
    return {
        "op": "paged_attention", "shapes": None, "suite_row": row,
        "note": (
            "paged_attention has no --shapes inline token (q_lens/kv_lens have no short form): "
            "paste suite_row into a suite file's rows (accelbench_attribution/README.md) and run "
            "with --op paged_attention --shapes <that row's own id>. q_lens/kv_lens are sorted "
            "ascending, not the scheduler's real per-sequence pairing (the histogram this was "
            "built from never carried that order). " + kv_heads_note
        ),
        **extra,
    }


def _new_bucket():
    # ``by_name_time``/``by_name_calls``/``by_name_aten``/``by_name_case``
    # are kept as parallel structures, not merged into one: a single
    # merged Counter of total time per name cannot recover how many
    # device ops shared that name, or which ATen op (and input shapes)
    # most often enclosed them, once the per-op records have been summed
    # into it. ``by_name_aten`` keys its own inner ``Counter`` by *time*
    # (not count: a kernel run 100x
    # at 1us in a small shape and 10x at 1ms in a large one is a case
    # study in a large shape mattering far more than a frequent small one,
    # so ranking by count alone would always pick the small one), so its
    # ``most_common`` already answers "which (op, shapes) pair cost the
    # most total device time", both for the ``aten_op``/``aten_shapes``
    # display fields (the narrowest enclosing op, whatever it is) and,
    # from the separate ``by_name_case`` (the narrowest *mappable*
    # ancestor -- see ``_sweep_aten_ranges``), for
    # ``case_suggestion``.
    return {"kernel_time_ns": 0, "copy_time_ns": 0, "device_ops": 0, "executions": 0, "wall_ns": 0,
            "by_name_time": Counter(), "by_name_calls": Counter(), "by_name_aten": {}, "by_name_case": {}}


def attribute(conn, pid=None, paged_attention_histograms=None, paged_attention_configs=None):
    """Attribute every kernel/memcpy/memset of ``conn`` (a ``sqlite3``
    connection open on an ``nsys export --type sqlite`` database) to its
    step and phase interval, within the process that launched it.

    ``paged_attention_histograms``: optional ``{(pid, step):
    (num_sequences, q_lens_histogram, kv_lens_histogram)}`` (Issue #184,
    RFC #169 section 14) -- the CLI's own merge of every
    ``accelbench_step.paged_attention.PagedAttentionStepWriter`` row it
    was given (``accelbench_attribution.stepfiles.
    read_paged_attention_step_file``), keyed by each row's own real
    ``pid``/``step`` so it lines up with this function's own ``(pid,
    step)`` buckets with no further rank/pid translation needed (both are
    the OS pid of the one profiled process, by construction -- see
    ``accelbench_step.paged_attention.PagedAttentionStepWriter.
    write_step``). Only ever consulted for a ``_vllm_fa2_C::varlen_fwd``-
    named kernel's own ``case_suggestion`` (``_case_suggestion``'s own
    ``histogram`` argument); every other kernel, and every row of
    ``unattributed`` (which has no single ``(pid, step)`` of its own),
    ignores it entirely. ``None`` (the default) is exactly the previous
    behaviour.

    ``paged_attention_configs``: optional ``{pid: {"q_heads", "kv_heads",
    "head_dim", "block_size", "kv_cache_dtype", "sliding_window"}}``
    (Issue #184's own follow-up) -- the CLI's own merge of every
    ``"kind": "config"`` row found across the same files
    ``paged_attention_histograms`` was built from, keyed by ``pid`` alone
    (this row is written at most once per writer, never once per step,
    so there is no ``step`` to key it by -- see
    ``accelbench_step.paged_attention.paged_attention_config``). Also
    only ever consulted for a ``_vllm_fa2_C::varlen_fwd``-named kernel's
    own ``case_suggestion``, and only together with a matching entry in
    ``paged_attention_histograms`` (``_paged_attention_suggestion_from_
    histogram`` needs both, and cross-checks the config against that same
    call's own shape before trusting it -- see its own docstring). A
    ``pid`` this gives no entry for, or ``None``/empty altogether (the
    default), keeps the previous, ``kv_heads == q_heads``-guessing
    behaviour for that pid's suggestions.

    ``pid``, when given, scopes the whole result to that one process: a
    capture that shares one ``nsys profile`` session across several
    independent ``accelbench_step``-instrumented processes (RFC #169's
    own multi-process scenario) must still let each process get its own
    derived file, holding only its own data. A ``pid`` this capture's
    ``accelbench.step``/``accelbench.phase.*`` ranges never mention at
    all raises ``NsysAttributionError`` -- a derived file must only ever
    hold the process it names, so an absent or mistyped ``--pid`` is a
    loud refusal, never a silent fall-through to every process's data
    merged together: without this check, a ``--pid`` typo or a ``--pid``
    this capture never ranged would silently produce the same
    all-processes result as leaving ``--pid`` off entirely, with no way
    to tell the two apart from the derived file alone.

    ``pid=None`` (the CLI's own default, when ``--pid`` is simply not
    given) raises ``NsysAttributionError`` too, but only when the capture
    actually has more than one process with its own ranges: every
    derived file this CLI writes is named for exactly one ``--replica``,
    and merging two processes' rows into the one derived file that name
    picks out would be the same "a derived file must only ever hold the
    process it names" violation a wrong ``--pid`` already refuses. A
    single-process capture still needs no ``--pid`` at all -- there is
    only one process to pick, so there is nothing to disambiguate, and
    the CLI's documented, common case ("a plain `nsys profile -- python
    train.py` capturing one rank") keeps working either way.

    Returns ``{"per_interval": [...], "unattributed": {...}}``
    (``details_schema`` ``accelbench/details/nsys-step-attribution/
    v1alpha1``). Each ``per_interval`` row: ``pid`` (the process this
    interval belongs to, so two processes' same-numbered step never
    collide in one list), ``step``, ``phase`` (``None``
    for the whole-step row), ``wall_time_ms`` (summed over every NVTX
    range occurrence of this ``(step, phase)``),
    ``executions`` (how many such occurrences there were), ``kernel_time_ms``
    (kernel device time only, launched anywhere inside this interval,
    inclusive of any nested phase for a whole-step row, and, for a
    whole-step row itself, inclusive of every step nested inside it
    too: a kernel launched during a nested ``step(1)`` still counts
    toward the outer ``step(0)``'s own row, since that outer row's
    ``wall_time_ms`` already includes the inner step's span),
    ``copy_time_ms`` (memcpy/memset device time, kept out of
    ``kernel_time_ms`` but reported separately and not subtracted from
    ``non_kernel_gap_per_execution_ms``, so copy time can remain inside
    the gap rather than being accounted for on its own),
    ``device_ops`` (total kernel+memcpy+memset count, reported for
    visibility only -- it is not the gap's divisor), ``non_kernel_gap_per_execution_ms``
    (``wall_time_ms / executions - kernel_time_ms / executions``),
    ``top_kernels`` (up to ``TOP_KERNELS`` rows of ``{"name", "kind",
    "count", "time_ms", "aten_op", "aten_shapes", "case_suggestion",
    "case_suggestion_unavailable"}``, by total time, kernel time only;
    the last four are ``None`` unless the capture has PyTorch op shapes --
    ``--pytorch=autograd-shapes-nvtx`` -- and, for ``case_suggestion``,
    the enclosing op is also one this module maps onto a ``kernel_bench``
    op -- see the "enclosing PyTorch op" note above ``_parse_aten_text``.
    ``case_suggestion_unavailable`` is set, with ``case_suggestion``
    staying ``None``, only when this module recognizes the enclosing op
    but has a specific, named reason no ``kernel_bench`` case can ever
    express it -- ``_vllm_fa2_C::varlen_fwd``'s real, paged-KV-cache call
    shape, unless ``paged_attention_histograms`` resolves it for this
    particular ``(pid, step)`` (Issue #184; see ``_case_suggestion``'s
    own docstring), in which case ``case_suggestion`` holds a real
    ``paged_attention`` suite-row suggestion instead and
    ``case_suggestion_unavailable`` stays ``None``; both are ``None``
    together for every other op, mapped or not, with nothing specific to
    say).
    ``unattributed`` has the same ``device_ops``/``kernel_time_ms``/
    ``copy_time_ms``/``top_kernels`` shape, for device ops whose launch
    could not be placed in any step interval of their own process (no
    ``correlationId``, no matching runtime row, a launch time outside
    every ``accelbench.step`` range of that process, or a process this
    capture has no step/phase ranges for at all). That last cause is
    reachable two different ways, not only when the result is unscoped:
    an *explicit* ``pid`` drops every op decoded to any *other* process
    outright, before it can reach ``unattributed`` -- see the loop
    below's own comment -- so an explicitly scoped result never
    explains another process's missing ranges this way; but ``pid=None``
    on a capture with exactly one process (the common case needing no
    ``--pid`` at all) does *not* drop another, uninstrumented process's
    ops the same way -- with no ``pid`` filter active, they are not
    excluded up front, so an op decoded to a process this capture has no
    ranges for falls through to ``unattributed`` instead, for this same
    underlying reason."""
    histograms = paged_attention_histograms or {}
    configs = paged_attention_configs or {}
    by_pid = load_step_phase_intervals(conn)
    filter_pid = pid
    if filter_pid is not None and filter_pid not in by_pid:
        raise NsysAttributionError(
            f"--pid {filter_pid} has no accelbench.step/accelbench.phase.* NVTX ranges in this "
            f"capture (the process ids this capture does have ranges for: {sorted(by_pid)}); "
            f"refusing rather than silently attributing every process's data into a derived file "
            f"named for one process that is not here")
    if filter_pid is None and len(by_pid) > 1:
        raise NsysAttributionError(
            f"this capture has accelbench.step/accelbench.phase.* ranges for more than one "
            f"process ({sorted(by_pid)}); pass --pid to scope the derived file to one of them -- "
            f"a derived file named for one --replica must not hold another process's data "
            f"either, the same reason a wrong --pid is refused rather than merged. A capture "
            f"with ranges for only one process needs no --pid at all")
    if filter_pid is not None:
        by_pid = {filter_pid: by_pid[filter_pid]}
    strings = _string_table(conn)
    launches_by_pid = _runtime_launch_times(conn)
    aten_by_thread = _load_aten_shape_ranges(conn, strings)
    only_pid = next(iter(by_pid)) if len(by_pid) == 1 else None

    buckets = {}  # (pid, step, phase) -> _new_bucket()
    unattributed = _new_bucket()

    def bucket_for(pid, step, phase):
        return buckets.setdefault((pid, step, phase), _new_bucket())

    # Seed one row per interval this capture actually has, even one that
    # attributed no device op at all: a phase that ran no GPU work is
    # itself a result, not a row to silently drop. ``executions`` counts
    # every raw occurrence of the same (pid, step, phase), including a
    # repeat under gradient accumulation (see this function's own
    # docstring) and a recursive re-entry under the same number/name.
    # ``wall_ns`` cannot be each occurrence's own duration summed the
    # same way, though: a recursive `step()`/`phase()` re-entering under
    # the same number/name opens a second range nested inside, or
    # overlapping, the first, and summing each occurrence's own duration
    # independently would count their overlap once per level of
    # nesting. Each occurrence's range is collected here and unioned
    # (``merge_ranges``, below) once every occurrence is known, so
    # overlapping occurrences are counted once and sequential,
    # non-overlapping ones (whose ranges never touch) still sum to the
    # same total they always did.
    step_ranges = {}  # (pid, step) -> [(start_ns, end_ns), ...]
    phase_ranges = {}  # (pid, step, phase) -> [(start_ns, end_ns), ...]
    for pid, index in by_pid.items():
        for i in index.steps:
            bucket_for(pid, i["step"], None)["executions"] += 1
            step_ranges.setdefault((pid, i["step"]), []).append((i["start_ns"], i["end_ns"]))
        for i in index.phases:
            # A phase's enclosing step is looked up by the phase's own
            # ``step`` tag number directly when the NVTX payload carries
            # one, never by re-deriving it from `start_ns`/`end_ns`
            # overlap: a phase can
            # start before its step does, outlive it, or (in a capture
            # whose binding never filled the tag at all) carry no step
            # number, and a time-based `next(...)` search picks whichever
            # step merely *overlaps* the phase's start, which is not
            # always the step the phase was actually opened under.
            if i.get("step") is not None:
                candidates = [s for s in index.steps if s["step"] == i["step"]]
                if not candidates:
                    enclosing = None
                elif len(candidates) == 1:
                    enclosing = candidates[0]
                else:
                    # The step number can repeat across epochs (``for i,
                    # batch in enumerate(loader): with step(i)`` restarts
                    # at 0 every epoch). Picking the *first* step with this number clips
                    # every later epoch's phases against epoch 0's stale
                    # interval. Pick the candidate this phase overlaps the
                    # most instead; when it overlaps none of them (the
                    # phase's own step range already closed by the time
                    # this phase opened), fall back to the candidate that
                    # ended most recently before the phase started.
                    def _overlap_ns(s, _i=i):
                        return max(0, min(_i["end_ns"], s["end_ns"]) - max(_i["start_ns"], s["start_ns"]))

                    best = max(candidates, key=_overlap_ns)
                    if _overlap_ns(best) > 0:
                        enclosing = best
                    else:
                        preceding = [s for s in candidates if s["end_ns"] <= i["start_ns"]]
                        enclosing = max(preceding, key=lambda s: s["end_ns"]) if preceding else candidates[0]
            else:
                enclosing = next((s for s in index.steps if s["start_ns"] <= i["start_ns"] < s["end_ns"]), None)
            if enclosing is None:
                continue
            # The row itself exists whenever an enclosing step was found
            # by tag or by time: "a phase
            # opened after its step ends gets no row at all" -- a tagged
            # phase with zero time overlap with its own step must still
            # get a row, with a defined, zero wall time, not silently
            # vanish). Only the *overlap* between the phase's own span
            # and its step's own span is credited as wall time, not the
            # phase's whole span: a phase opened before its step starts,
            # or still open after its step ends, must not claim wall
            # time outside the step it is being folded into, and a tagged
            # phase with no overlap at all contributes zero, not a
            # negative or nonsensical amount.
            overlap_start = max(i["start_ns"], enclosing["start_ns"])
            overlap_end = min(i["end_ns"], enclosing["end_ns"])
            bucket_for(pid, enclosing["step"], i["phase"])["executions"] += 1
            if overlap_end > overlap_start:
                phase_ranges.setdefault((pid, enclosing["step"], i["phase"]), []).append(
                    (overlap_start, overlap_end))

    # The union, per key, of every occurrence collected above -- see the
    # comment where ``step_ranges``/``phase_ranges`` are seeded. A key
    # with no positive-length range at all (every occurrence had zero
    # overlap) is left at ``_new_bucket()``'s own ``wall_ns: 0`` default,
    # which is the same value a single such occurrence would have
    # contributed on its own.
    for (pid, step), ranges in step_ranges.items():
        bucket_for(pid, step, None)["wall_ns"] = sum(e - s for s, e in merge_ranges(ranges))
    for (pid, step, phase), ranges in phase_ranges.items():
        bucket_for(pid, step, phase)["wall_ns"] = sum(e - s for s, e in merge_ranges(ranges))

    # Resolve every op's pid and launch once, up front: ``attribute_many``
    # needs each pid's device ops
    # sorted by their *launch*'s own start time before it can sweep them
    # against that pid's step/phase boundaries in one pass, so the ops
    # have to be buffered and grouped by pid first instead of attributed
    # one at a time as ``_device_ops`` yields them.
    resolved = []
    for op_pid, start, end, corr, name, kind in _device_ops(conn, strings):
        pid = op_pid if op_pid is not None else only_pid
        # A device op whose own (decoded) process does not match
        # ``filter_pid`` belongs to a different process entirely -- drop
        # it here, before it can reach ``unattributed`` below, not only
        # out of ``buckets``: a derived file scoped to one pid must not
        # report another process's otherwise-unattributed kernels as if
        # they were its own unattributed work either.
        if filter_pid is not None and pid != filter_pid:
            continue
        launch = launches_by_pid.get(pid, {}).get(corr) if pid is not None and corr is not None else None
        resolved.append({
            "pid": pid, "duration_ns": max(0, end - start), "name": name, "kind": kind, "launch": launch,
            "step_n": None, "phase_rows": (), "enclosing_steps": (),
        })

    by_pid_ops = {}
    for r in resolved:
        if r["launch"] is not None:
            by_pid_ops.setdefault(r["pid"], []).append(r)
    for pid, ops in by_pid_ops.items():
        index = by_pid.get(pid)
        if index is None:
            continue
        ops.sort(key=lambda r: r["launch"][0])
        launch_times = [op["launch"][0] for op in ops]
        for op, (step_n, phase_rows, enclosing_steps) in zip(ops, index.attribute_many(launch_times)):
            op["step_n"], op["phase_rows"], op["enclosing_steps"] = step_n, phase_rows, enclosing_steps

    # One sweep per (pid, tid) instead
    # of one O(ranges) scan per kernel, twice: see ``_sweep_aten_ranges``.
    aten_groups = {}
    for r in resolved:
        launch = r["launch"]
        if launch is not None and r["kind"] == "kernel":
            aten_groups.setdefault((r["pid"], _tid_of(launch[2])), []).append(r)
    for (pid, tid), ops in aten_groups.items():
        ops.sort(key=lambda op: op["launch"][0])
        thread_ranges = aten_by_thread.get((pid, tid), ())
        for op, (enclosing, mappable) in zip(
                ops, _sweep_aten_ranges(thread_ranges, [op["launch"][0] for op in ops])):
            op["aten_enclosing"], op["aten_mappable"] = enclosing, mappable

    for r in resolved:
        pid, duration_ns, name, kind, launch = r["pid"], r["duration_ns"], r["name"], r["kind"], r["launch"]
        aten_op, aten_shapes, case_op, case_shapes = (None, None, None, None)
        if launch is not None and kind == "kernel":
            enclosing = r.get("aten_enclosing")
            if enclosing is not None:
                aten_op, aten_shapes = enclosing["op"], enclosing["shapes"]
            # The narrowest *mappable* ancestor can differ from the
            # narrowest range above (`scaled_dot_product_attention`'s
            # own inner op is never mappable) -- see ``_sweep_aten_ranges``.
            mappable = r.get("aten_mappable")
            if mappable is not None:
                case_op, case_shapes = mappable["op"], mappable["shapes"]
        if launch is None or r["step_n"] is None:
            target_step_phase = []
        else:
            # Inclusive at every nesting level, not only the narrowest
            # one -- for steps and phases alike. A kernel launched inside
            # a nested `step(1)` itself nested inside `step(0)` counts
            # toward *every* enclosing step's own whole-step row
            # (`enclosing_steps`, outer-to-inner, from `attribute_many`),
            # not only the innermost (`r["step_n"]`): crediting it only
            # to the innermost step would leave the outer step's own
            # `wall_time_ms` (which already includes the inner step's
            # span, since NVTX ranges nest physically) with no matching
            # `kernel_time_ms` for that time, making it look like an
            # idle, non-kernel gap when it was not. A kernel launched
            # inside a 3-level-deep phase counts toward its own phase,
            # every phase enclosing it, and the whole-step row the same
            # way; each phase row is keyed by that phase's own
            # `phase_step` (`r["phase_rows"]`'s own ``(phase_step,
            # phase_name)`` pairs from `attribute_many`) -- the step the
            # phase's own NVTX payload is tagged with, which can be an
            # *outer* step than `r["step_n"]`'s own narrowest one when a
            # narrower step is nested inside the phase (for example
            # `step(0)` > `phase("rollout")` > `step(1)` > this kernel:
            # `rollout` is tagged `step=0`, not `1`, and must be credited
            # to the `(0, "rollout")` row that phase's own wall time was
            # seeded under above, not to a new `(1, "rollout")` row that
            # would never match it). A recursive, same-named phase
            # (``[(0, "forward"), (0, "forward")]`` in ``phase_rows``,
            # from a recursive `@phase("forward")`) would otherwise
            # appear twice here, crediting this one kernel's time and
            # count to that one row twice over; de-duplicate the keys --
            # `dict.fromkeys` keeps the first occurrence's own position,
            # preserving the outer-to-inner order the step rows and the
            # loop below both rely on -- so one launch is credited to
            # each distinct row exactly once no matter how many of its
            # enclosing ranges share a name.
            target_step_phase = list(dict.fromkeys(
                [(pid, step_number, None) for step_number in r["enclosing_steps"]]
                + [(pid, phase_step, phase_name) for phase_step, phase_name in r["phase_rows"]]))
        if not target_step_phase:
            unattributed["device_ops"] += 1
            if kind == "kernel":
                unattributed["kernel_time_ns"] += duration_ns
                unattributed["by_name_time"][(name, kind)] += duration_ns
                unattributed["by_name_calls"][(name, kind)] += 1
                if aten_op is not None:
                    unattributed["by_name_aten"].setdefault((name, kind), Counter())[
                        (aten_op, _freeze_shapes(aten_shapes))] += duration_ns
                if case_op is not None:
                    unattributed["by_name_case"].setdefault((name, kind), Counter())[
                        (case_op, _freeze_shapes(case_shapes))] += duration_ns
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
                if aten_op is not None:
                    target["by_name_aten"].setdefault((name, kind), Counter())[
                        (aten_op, _freeze_shapes(aten_shapes))] += duration_ns
                if case_op is not None:
                    target["by_name_case"].setdefault((name, kind), Counter())[
                        (case_op, _freeze_shapes(case_shapes))] += duration_ns
            else:
                target["copy_time_ns"] += duration_ns

    def top_kernels(by_name_time, by_name_calls, by_name_aten, by_name_case, histogram=None, config=None):
        # `histogram`: this bucket's own (pid, step)'s paged-attention
        # histogram, if any (see `attribute()`'s own `paged_attention_histograms`
        # docstring) -- `None` for `unattributed` (no single (pid, step) of
        # its own) and for any other bucket this capture has no matching
        # row for. `config`: this bucket's own pid's recorded attention
        # config, if any (see `attribute()`'s own `paged_attention_configs`
        # docstring) -- `None` the same two ways.
        ranked = sorted(by_name_time.items(), key=lambda kv: kv[1], reverse=True)[:TOP_KERNELS]
        rows = []
        for (name, kind), ns in ranked:
            row = {"name": name, "kind": kind, "count": by_name_calls[(name, kind)], "time_ms": ns / 1e6,
                   "aten_op": None, "aten_shapes": None, "case_suggestion": None,
                   "case_suggestion_unavailable": None}
            aten_counter = by_name_aten.get((name, kind))
            if aten_counter:
                # `most_common` on a Counter keyed by accumulated *time*,
                # not occurrence
                # count, so the (op, shapes) pair reported is the one
                # that cost the most total device time under this name,
                # not merely the most frequent one.
                (op, shapes), _ = aten_counter.most_common(1)[0]
                row["aten_op"] = op
                row["aten_shapes"] = [list(s) for s in shapes]  # frozen tuple-of-tuples -> JSON-friendly lists
            case_counter = by_name_case.get((name, kind))
            if case_counter:
                (op, shapes), _ = case_counter.most_common(1)[0]
                row["case_suggestion"], row["case_suggestion_unavailable"] = \
                    _case_suggestion(op, [list(s) for s in shapes], name, histogram=histogram, config=config)
            rows.append(row)
        return rows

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
            "non_kernel_gap_per_execution_ms": gap_ms,
            "top_kernels": top_kernels(
                agg["by_name_time"], agg["by_name_calls"], agg["by_name_aten"], agg["by_name_case"],
                histogram=histograms.get((pid, step_n)), config=configs.get(pid)),
        })

    return {
        "per_interval": per_interval,
        "unattributed": {
            "device_ops": unattributed["device_ops"],
            "kernel_time_ms": unattributed["kernel_time_ns"] / 1e6,
            "copy_time_ms": unattributed["copy_time_ns"] / 1e6,
            "top_kernels": top_kernels(
                unattributed["by_name_time"], unattributed["by_name_calls"],
                unattributed["by_name_aten"], unattributed["by_name_case"]),
        },
    }
