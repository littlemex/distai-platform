"""CPU-only unit tests for accelbench_attribution.nsys_attribution (RFC
#169 section 8 and 14). Every fixture is a synthetic ``sqlite3`` database
built from SQL in this file (no binary report is committed), following
the columns documented in ``nsys_attribution.py``'s module docstring.

Covers: correlationId/domainId/step number being unique only within one
process; a step's own row being inclusive of a nested phase's kernel
time; the gap's divisor being executions, not device-op count, with a
copy never counted as a kernel; a repeated (step, phase) summing wall
time and execution count across every occurrence; the GPU extractor
importing its NVTX domain name constants from the same module
``accelbench_step`` writes them from; and checking wall/kernel/gap
values, not only a count, so a bug in any of the above cannot pass
while silently regressing the others.
"""

import json
import os
import sqlite3

import pytest

from accelbench_attribution.nsys_attribution import (
    _BENCH_DTYPES,
    NsysAttributionError,
    _case_suggestion,
    _paged_attention_suggestion_from_histogram,
    _parse_aten_text,
    _pid_of,
    _sweep_aten_ranges,
    attribute,
)
from accelbench_attribution.summary import render_nsys_summary

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _real_varlen_fwd_samples():
    """The two real ``_vllm_fa2_C::varlen_fwd`` NVTX texts in
    ``fixtures/real-vllm-varlen-fwd.samples.json`` (see ``fixtures/
    README.md`` for provenance), keyed by their own ``label``."""
    with open(os.path.join(FIXTURES, "real-vllm-varlen-fwd.samples.json"), encoding="utf-8") as f:
        samples = json.load(f)
    return {s["label"]: s for s in samples}

# Event type ids are deliberately not 59/75 (the schema reference's own
# numbers for the release this was checked against): the code looks them
# up by name, and the test fixture picking different numbers is exactly
# what proves that.
PUSH_POP = 900
DOMAIN_CREATE = 901


def _connect():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE StringIds (id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE ENUM_NSYS_EVENT_TYPE (id INTEGER PRIMARY KEY, name TEXT, label TEXT);
        CREATE TABLE NVTX_EVENTS (
            start INTEGER, end INTEGER, eventType INTEGER, domainId INTEGER,
            textId INTEGER, text TEXT, int64Value INTEGER, globalTid INTEGER
        );
        CREATE TABLE CUPTI_ACTIVITY_KIND_RUNTIME (
            start INTEGER, end INTEGER, correlationId INTEGER, globalTid INTEGER, nameId INTEGER
        );
        CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (
            start INTEGER, end INTEGER, correlationId INTEGER, demangledName INTEGER, shortName INTEGER,
            globalPid INTEGER
        );
    """)
    conn.executemany("INSERT INTO ENUM_NSYS_EVENT_TYPE (id, name) VALUES (?, ?)",
                      [(PUSH_POP, "NvtxPushPopRange"), (DOMAIN_CREATE, "NvtxDomainCreate")])
    return conn


def _strings(conn, values):
    """``values``: ``{id: text}``. Returns nothing; inserts rows."""
    conn.executemany("INSERT INTO StringIds (id, value) VALUES (?, ?)", values.items())


def _domain_create(conn, domain_id, name_string_id, global_tid=1):
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, textId, globalTid) "
        "VALUES (0, NULL, ?, ?, ?, ?)", (DOMAIN_CREATE, domain_id, name_string_id, global_tid))


def _nvtx_range(conn, domain_id, start, end, int64_value=None, text=None, global_tid=1):
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, text, int64Value, globalTid) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (start, end, PUSH_POP, domain_id, text, int64_value, global_tid))


def _runtime_call(conn, correlation_id, start, end, global_tid=1):
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_RUNTIME (start, end, correlationId, globalTid) "
                 "VALUES (?, ?, ?, ?)", (start, end, correlation_id, global_tid))


def _kernel(conn, correlation_id, start, end, name_string_id, global_pid=None):
    conn.execute(
        "INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL (start, end, correlationId, demangledName, shortName, "
        "globalPid) VALUES (?, ?, ?, ?, ?, ?)",
        (start, end, correlation_id, name_string_id, name_string_id, global_pid))


def _base_fixture():
    """One step (step 7, [1000, 5000) host ns) with one nested phase
    ("forward", [1500, 2500))."""
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 1000, 5000, int64_value=7)
    _nvtx_range(conn, 200, 1500, 2500, int64_value=7, text="forward")
    return conn


def _global_tid(pid, tid=1):
    return pid * 0x1000000 + tid


def _aten_range(conn, start, end, text, global_tid=1):
    """An ``emit_nvtx(record_shapes=True)`` / ``--pytorch=autograd-shapes-
    nvtx`` range: the default NVTX domain (``domainId`` 0, "Default" --
    never a domain an ``NvtxDomainCreate`` row names, and never
    ``accelbench.step``/``accelbench.phase.*``)."""
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, text, globalTid) "
        "VALUES (?, ?, ?, 0, ?, ?)", (start, end, PUSH_POP, text, global_tid))


# ---- correlation across threads -----------------------------------------

def test_kernel_launched_from_a_different_thread_than_the_nvtx_range_is_still_attributed():
    conn = _base_fixture()
    # The accelbench.step/phase ranges were pushed on globalTid 1 (the main
    # thread); the launch call that actually ran the kernel is on globalTid
    # 99 (for example PyTorch's autograd thread). Attribution must still
    # succeed, by time, not by thread identity (RFC #169 section 14).
    _runtime_call(conn, correlation_id=55, start=1600, end=1610, global_tid=99)
    _kernel(conn, correlation_id=55, start=100_000, end=100_500, name_string_id=3)
    data = attribute(conn)
    # One row per interval the capture actually has (the whole step and the
    # nested phase), even though only the phase row received a launch.
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert set(by_bucket) == {(7, None), (7, "forward")}
    row = by_bucket[(7, "forward")]
    assert row["device_ops"] == 1
    assert row["top_kernels"][0]["name"] == "kernelA"
    # The kernel launched inside the nested phase also counts toward
    # the whole step's own, inclusive row.
    assert by_bucket[(7, None)]["device_ops"] == 1
    assert data["unattributed"]["device_ops"] == 0


# ---- a kernel launched outside any step ----------------------------------

def test_kernel_launched_before_any_step_interval_is_unattributed():
    conn = _base_fixture()
    _runtime_call(conn, correlation_id=55, start=1600, end=1610)
    _kernel(conn, correlation_id=55, start=100_000, end=100_500, name_string_id=3)
    # A warm-up kernel launched well before the step range even starts.
    _runtime_call(conn, correlation_id=56, start=50, end=60)
    _kernel(conn, correlation_id=56, start=200_000, end=200_100, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["device_ops"] == 1
    assert data["unattributed"]["top_kernels"][0]["count"] == 1
    # The attributed kernel (corr 55) is inside the nested "forward" phase,
    # so it counts toward both its own phase row and the whole step's
    # inclusive row -- 1 attributed device op appears in 2 rows, not 1.
    assert sum(row["device_ops"] for row in data["per_interval"]) == 2


def test_kernel_with_no_correlation_id_is_unattributed():
    conn = _base_fixture()
    _kernel(conn, correlation_id=None, start=100_000, end=100_500, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["device_ops"] == 1


def test_kernel_whose_correlation_id_has_no_matching_runtime_row_is_unattributed():
    conn = _base_fixture()
    _kernel(conn, correlation_id=999, start=100_000, end=100_500, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["device_ops"] == 1


def test_attribute_without_a_kernel_table_reports_zero_kernels_instead_of_raising():
    # A capture with no GPU kernels at all has no
    # CUPTI_ACTIVITY_KIND_KERNEL table (nsys omits a table it recorded
    # nothing into, the same as it already does for memcpy and memset),
    # and this must report zero kernels, not raise a raw
    # sqlite3.OperationalError ("no such table").
    conn = _base_fixture()
    conn.execute("DROP TABLE CUPTI_ACTIVITY_KIND_KERNEL")
    data = attribute(conn)
    assert data["unattributed"]["device_ops"] == 0
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert by_bucket[(7, None)]["device_ops"] == 0
    assert by_bucket[(7, "forward")]["device_ops"] == 0


# ---- the whole-step row is inclusive of a nested phase ---------------

def test_nested_phase_vs_whole_step_bucket_checks_wall_kernel_and_gap_values():
    # Checking wall/kernel/gap values, not only a call count, so an
    # inclusiveness miscomputation in any one of these fields cannot
    # stay green while the call count alone still matches.
    conn = _base_fixture()  # step 7 [1000, 5000) = 4000ns wall; phase "forward" [1500, 2500) = 1000ns wall
    _runtime_call(conn, correlation_id=1, start=1200, end=1210)  # inside the step, before the phase
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)  # 100ns device time
    _runtime_call(conn, correlation_id=2, start=1800, end=1810)  # inside the phase
    _kernel(conn, correlation_id=2, start=0, end=300, name_string_id=3)  # 300ns device time
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}

    forward = by_bucket[(7, "forward")]
    assert forward["wall_time_ms"] == pytest.approx(1000 / 1e6)
    assert forward["executions"] == 1
    assert forward["device_ops"] == 1
    assert forward["kernel_time_ms"] == pytest.approx(300 / 1e6)
    assert forward["non_kernel_gap_per_execution_ms"] == pytest.approx((1000 - 300) / 1e6)

    whole_step = by_bucket[(7, None)]
    assert whole_step["wall_time_ms"] == pytest.approx(4000 / 1e6)
    assert whole_step["executions"] == 1
    # Inclusive: both the step-only kernel (100ns) and the nested phase's
    # own kernel (300ns) count toward the step's own row.
    assert whole_step["device_ops"] == 2
    assert whole_step["kernel_time_ms"] == pytest.approx((100 + 300) / 1e6)
    assert whole_step["non_kernel_gap_per_execution_ms"] == pytest.approx((4000 - 400) / 1e6)


# ---- inclusive at every nesting level, not only the narrowest one ----

def test_a_kernel_in_a_three_level_nested_phase_credits_every_level():
    # forward (8ms) contains attention (6ms) with one 6ms kernel;
    # crediting the kernel only to the step row and the *narrowest*
    # phase would leave forward's own row reporting 0 kernel time (an
    # 8ms gap) instead of the real 2ms gap (8ms wall - 6ms kernel).
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward",
                     3: "accelbench.phase.attention", 4: "flash_attn_kernel"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _domain_create(conn, 300, 3)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=9)            # step 9, 10ms
    _nvtx_range(conn, 200, 1_000_000, 9_000_000, int64_value=9, text="forward")     # 8ms
    _nvtx_range(conn, 300, 2_000_000, 8_000_000, int64_value=9, text="attention")   # 6ms, nested in forward
    _runtime_call(conn, correlation_id=1, start=3_000_000, end=3_000_010)
    _kernel(conn, correlation_id=1, start=0, end=6_000_000, name_string_id=4)  # 6ms kernel
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert set(by_bucket) == {(9, None), (9, "forward"), (9, "attention")}
    for phase in (None, "forward", "attention"):
        row = by_bucket[(9, phase)]
        assert row["device_ops"] == 1, phase
        assert row["kernel_time_ms"] == pytest.approx(6.0), phase
    assert by_bucket[(9, "forward")]["wall_time_ms"] == pytest.approx(8.0)
    assert by_bucket[(9, "forward")]["non_kernel_gap_per_execution_ms"] == pytest.approx(2.0)  # 8ms - 6ms, not 8ms - 0ms
    assert by_bucket[(9, "attention")]["non_kernel_gap_per_execution_ms"] == pytest.approx(0.0)
    assert by_bucket[(9, None)]["non_kernel_gap_per_execution_ms"] == pytest.approx(4.0)  # 10ms - 6ms


def test_attribute_credits_an_inner_steps_kernel_to_every_enclosing_step_row():
    # step(0) wraps step(1) (RFC #169 section 8 allows nested step()
    # ranges, not only nested phase() ranges). A kernel launched inside
    # the inner step 1 physically runs inside the outer step 0's own
    # NVTX range too, so step 0's own whole-step row must be credited
    # with it as well -- crediting only the single narrowest step
    # (step 1) would leave step 0's row reporting the kernel's own time
    # as an uncredited "non-kernel gap" instead, even though step 0's
    # own wall_time_ms (built from its own NVTX range) already spans it.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "innerKernel"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=0)              # outer step 0, 10ms
    _nvtx_range(conn, 100, 2_000_000, 8_000_000, int64_value=1)       # inner step 1, 6ms, nested in step 0
    _runtime_call(conn, correlation_id=1, start=4_000_000, end=4_000_010)
    _kernel(conn, correlation_id=1, start=0, end=1_000_000, name_string_id=2)  # 1ms kernel, inside step 1
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert set(by_bucket) == {(0, None), (1, None)}
    assert by_bucket[(1, None)]["device_ops"] == 1
    assert by_bucket[(1, None)]["kernel_time_ms"] == pytest.approx(1.0)
    # The inner step's kernel is also credited to the outer step's own
    # whole-step row (inclusive at every nesting level, the same rule
    # already documented for nested phases above).
    assert by_bucket[(0, None)]["device_ops"] == 1
    assert by_bucket[(0, None)]["kernel_time_ms"] == pytest.approx(1.0)
    assert data["unattributed"]["device_ops"] == 0


def test_a_kernel_in_a_step_nested_inside_a_phase_tagged_to_the_outer_step_is_credited_to_that_phase():
    # step(0) > phase("rollout") > step(1) > a kernel: "rollout" is
    # tagged step=0 (its own NVTX payload), but the narrowest step open
    # at the kernel's own launch time is step 1, nested *inside*
    # "rollout". Before the `IntervalIndex.attribute_many` fix, a phase
    # was only a candidate when its own tag equalled the single
    # narrowest open step -- 0 != 1 here -- so "rollout" was dropped
    # even though step 0 (its own tag) was genuinely still open: the
    # (0, "rollout") row kept its full wall time (seeded from its own
    # NVTX range above) but got no kernel time at all, understating the
    # non_kernel_gap as if the kernel's own time were idle.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.rollout", 3: "innerKernel"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=0)                     # outer step 0, 10ms
    _nvtx_range(conn, 200, 100_000, 9_900_000, int64_value=0, text="rollout")  # "rollout", tagged step=0
    _nvtx_range(conn, 100, 2_000_000, 8_000_000, int64_value=1)             # inner step 1, nested in rollout
    _runtime_call(conn, correlation_id=1, start=4_000_000, end=4_000_010)
    _kernel(conn, correlation_id=1, start=0, end=1_000_000, name_string_id=3)  # 1ms kernel, inside step 1
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert set(by_bucket) == {(0, None), (1, None), (0, "rollout")}
    # Credited to its own narrowest step's whole-step row, to the outer
    # step's whole-step row (RFC #169 section 8: inclusive at every
    # nesting level), and to "rollout" -- the (0, "rollout") row its own
    # wall time was already seeded under, not a new, unmatched (1,
    # "rollout") row.
    assert by_bucket[(1, None)]["kernel_time_ms"] == pytest.approx(1.0)
    assert by_bucket[(0, None)]["kernel_time_ms"] == pytest.approx(1.0)
    assert by_bucket[(0, "rollout")]["kernel_time_ms"] == pytest.approx(1.0)
    assert by_bucket[(0, "rollout")]["device_ops"] == 1
    assert data["unattributed"]["device_ops"] == 0


# ---- step numbers repeat across epochs --------------------------------

def test_a_phase_tagged_with_a_step_number_that_repeats_across_epochs():
    # A training loop that restarts step numbering every epoch (``for i,
    # batch in enumerate(data_loader): with step(i)``) can tag a phase
    # with a step number more than one step interval shares. Picking the
    # *first* interval with that number clips every later epoch's phase
    # against the first epoch's own, long-closed interval instead of the
    # one it actually ran inside -- here, epoch 1's step 0 is [0, 1ms) and
    # epoch 2's step 0 is [2ms, 3ms); a "forward" phase tagged step=0 at
    # [2.2ms, 2.4ms)
    # (200us, entirely inside epoch 2's step) must be credited to epoch
    # 2's step, with its own 200us of wall time, not clipped to zero
    # against epoch 1's stale [0, 1ms) range.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 0, 1_000_000, int64_value=0)                      # epoch 1, step 0
    _nvtx_range(conn, 100, 2_000_000, 3_000_000, int64_value=0)              # epoch 2, step 0 (same number)
    _nvtx_range(conn, 200, 2_200_000, 2_400_000, int64_value=0, text="forward")  # inside epoch 2 only
    _runtime_call(conn, correlation_id=1, start=2_300_000, end=2_300_010)
    _kernel(conn, correlation_id=1, start=0, end=50_000, name_string_id=3)
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    forward = by_bucket[(0, "forward")]
    assert forward["wall_time_ms"] == pytest.approx(200_000 / 1e6)
    assert forward["executions"] == 1
    assert forward["device_ops"] == 1
    # The whole-step bucket is shared by step number alone (both epochs'
    # occurrences are step 0): its wall time is the sum of both epochs'
    # 1ms spans, and the kernel launched during epoch 2 still counts
    # toward it (the whole-step row's inclusiveness), not toward epoch 1's.
    whole_step = by_bucket[(0, None)]
    assert whole_step["executions"] == 2
    assert whole_step["wall_time_ms"] == pytest.approx(2_000_000 / 1e6)
    assert whole_step["device_ops"] == 1


# ---- a phase's own step tag, not time overlap, decides its bucket ----

def test_a_phase_tagged_with_a_step_number_is_not_matched_by_time_overlap():
    # A phase explicitly tagged step=1 that time-overlaps step 2's own
    # range (for example opened just before step 1 ends and still open
    # when step 2 starts) must be folded into step 1's row, not step 2's,
    # and must not claim wall time outside step 1's own span.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.optimizer", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 0, 1_000_000, int64_value=1)            # step 1: [0, 1ms)
    _nvtx_range(conn, 100, 1_000_000, 2_000_000, int64_value=2)    # step 2: [1ms, 2ms)
    # "optimizer" is tagged step=1 but physically overlaps into step 2's
    # own range (started before step 1 ended, closed after it did).
    _nvtx_range(conn, 200, 900_000, 1_100_000, int64_value=1, text="optimizer")
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert (2, "optimizer") not in by_bucket  # never folded into the step it only overlaps in time
    optimizer = by_bucket[(1, "optimizer")]
    # Credited only the [900_000, 1_000_000) overlap with step 1's own
    # span, not the phase's whole [900_000, 1_100_000) 200us.
    assert optimizer["wall_time_ms"] == pytest.approx(100_000 / 1e6)


def test_a_phase_tagged_with_a_step_opened_after_that_step_already_ended():
    # A phase opened after its own tagged step has already closed (no
    # time overlap with it at all) still gets a row, by tag, not by time.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.rollout", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 0, 1_000_000, int64_value=1)             # step 1: [0, 1ms)
    _nvtx_range(conn, 100, 1_000_000, 2_000_000, int64_value=2)     # step 2: [1ms, 2ms)
    # "rollout" is tagged step=1 but opens only after step 1 has ended
    # (a background rollout that outlives the training step that started
    # it); a time-based `next(...)` search keyed on this phase's own
    # start would find no step at all here, and silently drop it.
    _nvtx_range(conn, 200, 1_200_000, 1_500_000, int64_value=1, text="rollout")
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert (1, "rollout") in by_bucket
    rollout = by_bucket[(1, "rollout")]
    # No overlap with step 1's own [0, 1ms) span at all: zero wall time
    # credited (not the phase's own 300us, which lies entirely outside
    # the step it is tagged with), but the occurrence itself still
    # counts -- the row exists, by tag, rather than being dropped.
    assert rollout["wall_time_ms"] == pytest.approx(0.0)
    assert rollout["executions"] == 1


def test_an_untagged_phase_opened_before_its_overlapping_step_gets_a_zero_execution_row_with_a_null_gap():
    # An untagged phase (no NVTX int64 payload at all) is seeded into a
    # bucket by the time-point lookup in the main seeding loop below --
    # the step containing *the phase's own start*. When the phase opens
    # before any step does, that lookup finds no enclosing step and the
    # phase is never seeded at all (no bucket, no execution counted).
    # A kernel launched later, once a step has opened while the phase is
    # still open, is still attributed to (step, phase) by the device-op
    # loop's own, separate time-overlap lookup (IntervalIndex.
    # attribute_many, keyed on the *kernel's launch* time, not the
    # phase's start) -- creating this bucket for the first time with
    # kernel time but no execution ever counted into it. This is a
    # legitimate, if unusual, result (device_ops=1, executions=0,
    # non_kernel_gap_per_execution_ms=None), not data corruption: the
    # derived file still writes it (data is unconstrained JSON, null is
    # a valid value), but render_nsys_summary's ":.3f" formatting of a
    # None gap must not crash on it.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.rollout", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 200, 0, 10_000, text="rollout")       # untagged phase: [0, 10_000)
    _nvtx_range(conn, 100, 2_000, 8_000, int64_value=7)     # step 7: [2_000, 8_000), opens after the phase
    _runtime_call(conn, correlation_id=1, start=3_000, end=3_010)  # launched inside both
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert (7, "rollout") in by_bucket
    rollout = by_bucket[(7, "rollout")]
    assert rollout["device_ops"] == 1
    assert rollout["executions"] == 0
    assert rollout["non_kernel_gap_per_execution_ms"] is None
    # The derived file's writer needs only JSON-serializability (the
    # envelope's own "data" field is unconstrained, validated by this
    # module's code, not a schema -- derived-v1alpha1.json's own
    # description); None becomes JSON null, not a write-time failure.
    json.dumps(rollout)
    # A None gap formatted with ":.3f" raises TypeError; this call must
    # not raise.
    text = render_nsys_summary(data)
    assert "n/a" in text


# ---- the gap's divisor is executions, and a copy is not a kernel -----

def test_non_kernel_gap_per_execution_ms_divides_by_executions_not_device_op_count():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "kernelA", 3: "kernelB"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=1)  # 10 ms wall, one occurrence
    _runtime_call(conn, correlation_id=1, start=100, end=110)
    _kernel(conn, correlation_id=1, start=0, end=2_000_000, name_string_id=2)  # 2 ms
    _runtime_call(conn, correlation_id=2, start=200, end=210)
    _kernel(conn, correlation_id=2, start=0, end=1_000_000, name_string_id=3)  # 1 ms
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["executions"] == 1  # one accelbench.step range, regardless of device_ops
    assert row["device_ops"] == 2  # two kernels launched inside that one occurrence
    assert row["kernel_time_ms"] == pytest.approx(3.0)
    # (wall_ms / executions) - (kernel_ms / executions) = (10 / 1) - (3 / 1) = 7.0,
    # not (10 / 2) - (3 / 2) = 3.5 (the device-op count is not a "call":
    # RFC #169 section 8, "a call is not a kernel launch").
    assert row["non_kernel_gap_per_execution_ms"] == pytest.approx(7.0)


def test_memcpy_and_memset_time_is_kept_out_of_kernel_time_but_stays_inside_the_gap():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "kernelA"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=1)  # 10 ms wall
    conn.executescript(
        "CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY (start INTEGER, end INTEGER, correlationId INTEGER, "
        "globalPid INTEGER);")
    _runtime_call(conn, correlation_id=1, start=100, end=110)
    _kernel(conn, correlation_id=1, start=0, end=2_000_000, name_string_id=2)  # 2 ms kernel
    _runtime_call(conn, correlation_id=2, start=200, end=210)
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY (start, end, correlationId) VALUES (0, 4000000, 2)")
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["kernel_time_ms"] == pytest.approx(2.0)  # the memcpy's 4ms is not counted here
    assert row["copy_time_ms"] == pytest.approx(4.0)
    assert row["device_ops"] == 2
    # Still (wall / executions) - (kernel / executions): the memcpy's 4ms is not
    # subtracted here either, so it stays inside this 8ms gap rather than being
    # accounted for on its own.
    assert row["non_kernel_gap_per_execution_ms"] == pytest.approx(10.0 - 2.0)


# ---- a repeated (step, phase) is summed, not replaced -----------------

def test_a_phase_entered_twice_in_one_step_sums_wall_time_and_executions():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=1)  # one step, 10ms wall
    # "forward" entered twice within the same step (gradient accumulation).
    _nvtx_range(conn, 200, 1_000_000, 1_500_000, int64_value=1, text="forward")  # 0.5ms
    _nvtx_range(conn, 200, 3_000_000, 3_500_000, int64_value=1, text="forward")  # 0.5ms
    _runtime_call(conn, correlation_id=1, start=1_100_000, end=1_100_010)
    _kernel(conn, correlation_id=1, start=0, end=100_000, name_string_id=3)  # inside first occurrence
    _runtime_call(conn, correlation_id=2, start=3_100_000, end=3_100_010)
    _kernel(conn, correlation_id=2, start=0, end=200_000, name_string_id=3)  # inside second occurrence
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    forward = by_bucket[(1, "forward")]
    assert forward["executions"] == 2
    assert forward["wall_time_ms"] == pytest.approx(1.0)  # 0.5ms + 0.5ms, not just the first occurrence
    assert forward["device_ops"] == 2
    assert forward["kernel_time_ms"] == pytest.approx((100_000 + 200_000) / 1e6)


def test_non_kernel_gap_per_execution_ms_equals_full_wall_time_without_any_attributed_kernel():
    # Every known interval is seeded (even one that attributed no device
    # op of its own), so this is a defined gap -- the whole interval was
    # non-kernel time -- not `None`.
    conn = _base_fixture()
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["device_ops"] == 0
    assert row["kernel_time_ms"] == pytest.approx(0.0)
    assert row["non_kernel_gap_per_execution_ms"] == pytest.approx(row["wall_time_ms"])


# ---- top_kernels count is device ops sharing a name, not unique names ----

def test_top_kernels_count_is_the_number_of_device_ops_sharing_that_name():
    conn = _base_fixture()
    for corr, start in [(10, 1600), (11, 1700), (12, 1800)]:
        _runtime_call(conn, correlation_id=corr, start=start, end=start + 5)
        _kernel(conn, correlation_id=corr, start=0, end=100, name_string_id=3)  # all "kernelA"
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["device_ops"] == 3
    assert row["top_kernels"][0]["name"] == "kernelA"
    assert row["top_kernels"][0]["count"] == 3


# ---- memcpy/memset, when present ------------------------------------------

def test_memcpy_table_is_attributed_when_present():
    conn = _base_fixture()
    conn.executescript(
        "CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY (start INTEGER, end INTEGER, correlationId INTEGER, "
        "globalPid INTEGER);")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY (start, end, correlationId) VALUES (0, 1000, 77)")
    _runtime_call(conn, correlation_id=77, start=1600, end=1610)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["device_ops"] == 1
    assert row["top_kernels"] == []  # a copy is not a kernel; it never appears in top_kernels
    assert row["kernel_time_ms"] == pytest.approx(0.0)
    assert row["copy_time_ms"] == pytest.approx(1000 / 1e6)


# ---- correlationId/domainId/step number are only unique within one --
# ---- process -----------------------------------------------------------

def test_pid_of_decodes_the_documented_nsight_systems_formula():
    assert _pid_of(_global_tid(pid=7, tid=42)) == 7
    assert _pid_of(None) is None


def test_two_processes_reusing_the_same_correlation_id_and_domain_id_do_not_collide():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "procA_kernel", 3: "procB_kernel"})
    tid_a, tid_b = _global_tid(pid=1), _global_tid(pid=2)

    # Both processes independently create domain 100 for "accelbench.step"
    # (domainId is process-scoped, so this is a legitimate, unremarkable
    # coincidence, not a malformed capture).
    _domain_create(conn, 100, 1, global_tid=tid_a)
    _domain_create(conn, 100, 1, global_tid=tid_b)
    # Both processes also happen to use step number 1 and correlationId 1.
    _nvtx_range(conn, 100, 1000, 5000, int64_value=1, global_tid=tid_a)
    _nvtx_range(conn, 100, 1000, 5000, int64_value=1, global_tid=tid_b)
    _runtime_call(conn, correlation_id=1, start=1200, end=1210, global_tid=tid_a)
    _runtime_call(conn, correlation_id=1, start=1300, end=1310, global_tid=tid_b)
    # globalPid is packed exactly like globalTid (despite its name it
    # is not a bare PID), so a kernel row
    # claiming to belong to process 1/2 must carry the *packed* form
    # here too, the same `_global_tid` helper every globalTid column in
    # this file already uses -- a raw `global_pid=1`/`=2` would silently
    # decode to pid 0 for both and defeat the very collision this test
    # means to rule out.
    _kernel(conn, correlation_id=1, start=0, end=1_000_000, name_string_id=2,
            global_pid=_global_tid(pid=1, tid=0))  # 1ms, process 1
    _kernel(conn, correlation_id=1, start=0, end=3_000_000, name_string_id=3,
            global_pid=_global_tid(pid=2, tid=0))  # 3ms, process 2

    # A two-process capture requires --pid (see below); the collision
    # this test guards against is exercised by asking for
    # each process's own pid in turn, not by one unscoped call.
    data_a = attribute(conn, pid=1)
    data_b = attribute(conn, pid=2)
    row_a = next(r for r in data_a["per_interval"] if r["step"] == 1 and r["phase"] is None)
    row_b = next(r for r in data_b["per_interval"] if r["step"] == 1 and r["phase"] is None)
    assert row_a["kernel_time_ms"] == pytest.approx(1.0)
    assert row_a["top_kernels"][0]["name"] == "procA_kernel"
    assert row_b["kernel_time_ms"] == pytest.approx(3.0)
    assert row_b["top_kernels"][0]["name"] == "procB_kernel"
    assert data_a["unattributed"]["device_ops"] == 0
    assert data_b["unattributed"]["device_ops"] == 0


# ---- --pid must scope attribute() to that one process, not silently --
# ---- return the same all-processes result for every --pid ------------

def _two_process_capture():
    """Two independent processes (pid 1, pid 2), each with its own step 1
    and its own kernel, sharing one ``nsys`` capture -- the same shared,
    multi-process scenario a real ``nsys profile`` session wrapping two
    independent ``accelbench_step``-instrumented launches produces.
    Globally unique, packed exactly like the collision test
    above's fixture, but with distinct correlation ids and step numbers so
    a test can tell "the other process's row is simply missing" apart from
    "the other process's row collided with this one and was overwritten"."""
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "procA_kernel", 3: "procB_kernel"})
    tid_a, tid_b = _global_tid(pid=1), _global_tid(pid=2)
    _domain_create(conn, 100, 1, global_tid=tid_a)
    _domain_create(conn, 100, 1, global_tid=tid_b)
    _nvtx_range(conn, 100, 1000, 5000, int64_value=1, global_tid=tid_a)
    _nvtx_range(conn, 100, 2000, 9000, int64_value=1, global_tid=tid_b)
    _runtime_call(conn, correlation_id=11, start=1200, end=1210, global_tid=tid_a)
    _runtime_call(conn, correlation_id=22, start=2200, end=2210, global_tid=tid_b)
    _kernel(conn, correlation_id=11, start=0, end=1_000_000, name_string_id=2,
            global_pid=_global_tid(pid=1, tid=0))  # 1ms, process 1
    _kernel(conn, correlation_id=22, start=0, end=4_000_000, name_string_id=3,
            global_pid=_global_tid(pid=2, tid=0))  # 4ms, process 2
    return conn


def test_pid_scopes_the_result_to_that_one_process_only():
    data = attribute(_two_process_capture(), pid=1)
    pids = {row["pid"] for row in data["per_interval"]}
    assert pids == {1}
    row = next(r for r in data["per_interval"] if r["phase"] is None)
    assert row["kernel_time_ms"] == pytest.approx(1.0)
    assert row["top_kernels"][0]["name"] == "procA_kernel"
    # Process 2's own kernel must not even land in `unattributed`: a
    # derived file scoped to pid 1 must hold nothing of process 2's at
    # all, not "process 2's work, mislabelled as pid 1's own unattributed
    # work" -- a derived file must only ever hold the process it names.
    assert data["unattributed"]["device_ops"] == 0


def test_pid_scoping_is_symmetric_for_the_other_process():
    data = attribute(_two_process_capture(), pid=2)
    pids = {row["pid"] for row in data["per_interval"]}
    assert pids == {2}
    row = next(r for r in data["per_interval"] if r["phase"] is None)
    assert row["kernel_time_ms"] == pytest.approx(4.0)
    assert row["top_kernels"][0]["name"] == "procB_kernel"
    assert data["unattributed"]["device_ops"] == 0


def test_pid_absent_from_the_capture_is_refused_not_merged():
    # A pid must actually reach this function and scope the result: a
    # pid this capture's own accelbench ranges never mention must be a
    # loud refusal, not byte-for-byte the same all-processes result.
    with pytest.raises(NsysAttributionError, match="99999999"):
        attribute(_two_process_capture(), pid=99999999)


def test_pid_none_on_a_multi_process_capture_is_refused_naming_the_pids():
    # A two-process capture given no --pid at all has no single process
    # to scope the result to -- writing both processes' rows into
    # whichever one --replica's directory happened to be named on the
    # command line would mean a derived file named for one process
    # holds another's data, the same reason a wrong --pid is already
    # refused rather than merged (above). This differs from a wrong or
    # mistyped --pid only in cause, not outcome: both are refused.
    with pytest.raises(NsysAttributionError, match=r"\[1, 2\]"):
        attribute(_two_process_capture(), pid=None)


def test_pid_none_on_a_single_process_capture_still_works():
    # The common case -- one plain `nsys profile -- python train.py`
    # capturing one rank -- has nothing to disambiguate and must keep
    # working without --pid.
    data = attribute(_base_fixture())
    assert data["per_interval"]  # single-process rows; pid-scoping simply does not apply


def test_a_phase_domain_id_is_looked_up_only_in_its_own_process():
    # Process 1 names domain 200 "accelbench.phase.forward"; process 2
    # reuses domain id 200 for something else entirely (a library NVTX
    # range unrelated to accelbench). Pooling domain names across
    # processes would make process 2's ranges look like an accelbench
    # phase; they must not be picked up at all. A two-process capture
    # needs --pid, so each process is read with its own --pid instead
    # of one unscoped call.
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward", 3: "some_other_library"})
    tid_a, tid_b = _global_tid(pid=1), _global_tid(pid=2)
    _domain_create(conn, 100, 1, global_tid=tid_a)
    _domain_create(conn, 200, 2, global_tid=tid_a)
    _domain_create(conn, 100, 1, global_tid=tid_b)
    _domain_create(conn, 200, 3, global_tid=tid_b)  # same domainId, unrelated name, in process 2
    _nvtx_range(conn, 100, 0, 10_000, int64_value=1, global_tid=tid_a)
    _nvtx_range(conn, 200, 1000, 2000, int64_value=1, text="forward", global_tid=tid_a)
    _nvtx_range(conn, 100, 0, 10_000, int64_value=1, global_tid=tid_b)
    _nvtx_range(conn, 200, 1000, 2000, global_tid=tid_b)  # process 2's own, unrelated range
    data_a = attribute(conn, pid=1)
    data_b = attribute(conn, pid=2)
    by_pid = {(1, row["step"], row["phase"]) for row in data_a["per_interval"]}
    by_pid |= {(2, row["step"], row["phase"]) for row in data_b["per_interval"]}
    assert (1, 1, "forward") in by_pid
    assert (2, 1, "forward") not in by_pid  # process 2 has no phase at all, only its own step


# ---- refusal when NVTX tracing or accelbench ranges are missing -----------

def test_refuses_when_there_is_no_nvtx_events_table():
    conn = sqlite3.connect(":memory:")
    conn.executescript("CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (start INTEGER);")
    with pytest.raises(NsysAttributionError, match="NVTX"):
        attribute(conn)


def test_refuses_when_nvtx_has_no_accelbench_ranges():
    conn = _connect()
    _strings(conn, {1: "some_other_library"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 1000)
    with pytest.raises(NsysAttributionError, match="accelbench"):
        attribute(conn)


# ---- the enclosing PyTorch op and its shapes --------------------------
# ---- (CUPTI gives grid/block, not a GEMM's M/N/K) -----------------------

# ---- _BENCH_DTYPES drift ------------------------------------------------

def _find_dtype_choices(parser):
    for action in parser._actions:
        if getattr(action, "dest", None) == "dtype" and action.choices:
            return tuple(action.choices)
        if isinstance(getattr(action, "choices", None), dict):
            for sub in action.choices.values():
                found = _find_dtype_choices(sub)
                if found is not None:
                    return found
    return None


def test_bench_dtypes_matches_kernel_bench_clis_own_dtype_choices():
    # This module keeps its own copy of kernel_bench/cli.py's --dtype
    # choices (importing the CLI module itself would be a heavier
    # dependency than the one tuple it needs -- see _BENCH_DTYPES's own
    # comment), so this test checks that the two still agree. It reads
    # cli.py's own parser rather than a second hand copy of its choices,
    # so a real drift (not this test's own copy going stale the same
    # way) is what this catches.
    from kernel_bench import cli as kb_cli

    choices = _find_dtype_choices(kb_cli.parser())
    assert choices is not None
    assert _BENCH_DTYPES == choices


def test_parse_aten_text_reads_a_single_tensor_argument():
    op, shapes = _parse_aten_text("aten::relu, sizes = [128, 256]")
    assert op == "aten::relu"
    assert shapes == [[128, 256]]  # not wrapped by getNvtxStr when there is only one tensor


def test_parse_aten_text_reads_several_tensor_arguments():
    op, shapes = _parse_aten_text("aten::mm, sizes = [[128, 256], [256, 512]]")
    assert op == "aten::mm"
    assert shapes == [[128, 256], [256, 512]]


def test_parse_aten_text_reads_a_sequence_number_too():
    op, shapes = _parse_aten_text("aten::addmm, seq = 42, sizes = [[512], [128, 256], [256, 512]]")
    assert op == "aten::addmm"
    assert shapes == [[512], [128, 256], [256, 512]]


def test_parse_aten_text_returns_none_without_a_sizes_field():
    # A `--pytorch=autograd-nvtx`/`functions-trace` range (no `-shapes`
    # suffix) carries a name, sometimes a seq number, but never sizes.
    assert _parse_aten_text("aten::relu") == (None, None)
    assert _parse_aten_text("aten::relu, seq = 7") == (None, None)
    assert _parse_aten_text(None) == (None, None)


def test_parse_aten_text_returns_none_on_a_malformed_sizes_literal():
    assert _parse_aten_text("aten::mm, sizes = [[128, 256], [256, 512]") == (None, None)  # unbalanced


# ---- op_id/input_op_ids fields around sizes ---------------------------

def test_parse_aten_text_strips_an_op_id_field_from_the_op_name():
    # A fixed-order regex would leave ", op_id = 12" stuck onto the op
    # name, so it would match nothing in _ATEN_OP_KINDS.
    op, shapes = _parse_aten_text("aten::mm, op_id = 12, sizes = [[2, 3], [3, 4]]")
    assert op == "aten::mm"
    assert shapes == [[2, 3], [3, 4]]


def test_parse_aten_text_removes_a_trailing_input_op_ids_field():
    # A trailing ", input_op_ids = [...]" after sizes would otherwise be
    # swallowed into the greedy sizes match, making ast.literal_eval
    # fail on the resulting malformed text.
    op, shapes = _parse_aten_text(
        "aten::addmm, sizes = [[512], [64, 128], [128, 512]], input_op_ids = [3, 4, 5]")
    assert op == "aten::addmm"
    assert shapes == [[512], [64, 128], [128, 512]]


def test_parse_aten_text_handles_op_id_and_input_op_ids_together():
    op, shapes = _parse_aten_text(
        "aten::mm, op_id = 7, input_op_ids = [1, 2], sizes = [[2, 3], [3, 4]]")
    assert op == "aten::mm"
    assert shapes == [[2, 3], [3, 4]]


def test_parse_aten_text_of_a_real_emit_nvtx_capture():
    # The exact NVTX_EVENTS.text produced by a real PyTorch 2.14.0+cu130
    # emit_nvtx(record_shapes=True) capture -- input_op_ids' own value is
    # a list of tuples, not of plain ints (unlike the synthetic fixture
    # above), which bracket-depth matching handles the same way
    # (parentheses never change `[`/`]` depth).
    text = ("aten::addmm, op_id = 15450, sizes = [[1152], [2048, 896], [896, 1152], [], []], "
            "input_op_ids = [(443,0), (15444,0), (15447,0), (0,-1), (0,-1)]")
    op, shapes = _parse_aten_text(text)
    assert op == "aten::addmm"
    assert shapes == [[1152], [2048, 896], [896, 1152], [], []]
    suggestion, unavailable = _case_suggestion(
        op, shapes, "ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn")
    # The real capture's M=63/N=151936/K=896 bf16 LM-head GEMM is a
    # different occurrence of aten::mm, not this addmm call -- this only
    # confirms the real text parses and maps to a gemm case at all, not
    # this specific shape's M/N/K.
    assert suggestion["op"] == "gemm"
    assert suggestion["dtype"] == "bf16"
    assert unavailable is None


# ---- _case_suggestion(): mapping an ATen op onto a kernel_bench case -----

def test_case_suggestion_for_aten_mm_is_a_gemm_shape():
    suggestion, unavailable = _case_suggestion("aten::mm", [[128, 256], [256, 512]], "some_bf16_gemm_kernel")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "128x512x256"
    assert suggestion["dtype"] == "bf16"
    assert suggestion["layout"] is None  # deliberately never filled in -- see the docstring
    assert unavailable is None


def test_case_suggestion_for_aten_addmm_uses_the_two_matrix_arguments_not_the_bias():
    # aten::addmm(bias, mat1, mat2): mat1 is MxK, mat2 is KxN; the bias
    # (a 1D [N] or [M, N] tensor) is not one of the two matmul operands.
    suggestion, _ = _case_suggestion("aten::addmm", [[512], [64, 128], [128, 512]], "ampere_sgemm_kernel")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "64x512x128"


def test_case_suggestion_for_aten_addmm_with_non_tensor_beta_alpha_args():
    # addmm's non-tensor beta/alpha scalar arguments appear as their own
    # empty `[]` entries (five entries total for a three-tensor-argument
    # call); a bare `len(shapes) == 3` check would reject this, the
    # shape real addmm calls actually have.
    suggestion, _ = _case_suggestion(
        "aten::addmm", [[512], [64, 128], [128, 512], [], []], "ampere_sgemm_kernel")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "64x512x128"


def test_case_suggestion_for_aten_linear_reads_out_features_and_in_features():
    # aten::linear(input, weight, bias?): weight is [out_features, in_features].
    suggestion, _ = _case_suggestion("aten::linear", [[32, 256], [512, 256]], "cutlass_fp16_gemm")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "32x512x256"
    assert suggestion["dtype"] == "fp16"


def test_case_suggestion_for_aten_linear_flattens_leading_batch_dimensions():
    # nn.Linear applies to every leading dimension via an implicit
    # flatten, so a [8, 128, 256] input against a [512, 256] weight is a
    # 1024x512x256 GEMM (M = 8 * 128), not 1x512x256 (forcing M=1 for any
    # input with more than 2 dimensions would be wrong).
    suggestion, _ = _case_suggestion("aten::linear", [[8, 128, 256], [512, 256]], "cutlass_fp16_gemm")
    assert suggestion["shapes"] == "1024x512x256"


def test_case_suggestion_for_scaled_dot_product_attention_is_an_attention_shape():
    suggestion, unavailable = _case_suggestion(
        "aten::scaled_dot_product_attention", [[2, 8, 128, 64], [2, 8, 128, 64], [2, 8, 128, 64]],
        "flash_attn_fwd_kernel")
    assert suggestion["op"] == "attention"
    assert suggestion["shapes"] == "2x8x128x128x64"
    assert unavailable is None


# ---- a real capture: _vllm_fa2_C::varlen_fwd is always a paged -------
# ---- KV-cache call, never expressible as a kernel_bench case ---------
#
# k/v is not a packed, batch-less [total_tokens, num_heads, head_dim]
# tensor -- the same shape convention as q, the way
# aten::scaled_dot_product_attention's own padded [B, H, S, D]
# convention scales down to one sequence: shapes[1] is always 4D, the
# paged KV-cache buffer [num_blocks, block_size, 2, head_dim], never a
# 3D packed tensor shaped like q. Confirmed against the two real call
# shapes saved to fixtures/real-vllm-varlen-fwd.samples.json, picked
# from a real vllm==0.34.0 serving capture with 168 distinct real call
# shapes (fixtures/README.md). So `case_suggestion` stays `None` for
# this op in every real capture, for a reason one might not expect: not
# "no shape happened to match", but "the match condition itself never
# fires against a real call". cu_seqlens_q's own shape (one sequence
# count per call, read from the real text) shows 1 to 256 sequences
# packed into a single call, so a `b=1` assumption would be wrong by up
# to 256x whenever it fired.

def test_case_suggestion_for_a_real_batched_decode_capture_has_no_case_but_a_reason():
    sample = _real_varlen_fwd_samples()[
        "batched-decode-256-requests (512 tokens total, 256 sequences packed into one call)"]
    op, shapes = _parse_aten_text(sample["text"])
    assert op == "_vllm_fa2_C::varlen_fwd"
    suggestion, unavailable = _case_suggestion(op, shapes, "flash::flash_fwd_splitkv_kernel<...>")
    # Never a case: a paged KV cache has no single uniform S kernel_bench's
    # dense `attention` case could use, for any number of sequences,
    # including one -- see the comment above _case_suggestion's own
    # paged-KV branch.
    assert suggestion is None
    assert unavailable is not None
    assert "total_q=512" in unavailable
    assert "h=14" in unavailable
    assert "d=64" in unavailable
    # b is read from cu_seqlens_q's own shape ([257] -> 256 sequences),
    # matching the fixture's real cu_seqlens-derived sequence count.
    assert f"b={sample['real_num_sequences_from_cu_seqlens']} sequences" in unavailable
    assert "paged KV-cache buffer" in unavailable


def test_case_suggestion_for_a_real_single_sequence_decode_capture_also_has_no_case():
    # The smallest real call in the fixture set (one sequence, one token):
    # even here there is no case, because s_kv (how much of the shared
    # cache this one sequence attends to) is still only in cu_seqlens_k's
    # and block_table's *values*, never in any tensor's *shape*: a
    # single-sequence call is not a special case that happens to work.
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    op, shapes = _parse_aten_text(sample["text"])
    suggestion, unavailable = _case_suggestion(op, shapes, "flash::flash_fwd_splitkv_kernel<...>")
    assert suggestion is None
    assert "total_q=1" in unavailable
    assert "h=14" in unavailable
    assert "d=64" in unavailable
    assert f"b={sample['real_num_sequences_from_cu_seqlens']} sequences" in unavailable


def test_case_suggestion_for_vllm_varlen_fwd_without_cu_seqlens_reports_b_as_unknown():
    # A shapes list shorter than 5 entries (no sizes[4] at all, e.g. an
    # older/partial capture): b cannot be read, and the reason says so
    # explicitly rather than guessing or omitting it.
    suggestion, unavailable = _case_suggestion(
        "_vllm_fa2_C::varlen_fwd", [[577, 16, 64], [18662, 64, 2, 64], [18662, 64, 2, 64], [577, 16, 64]],
        "flash::flash_fwd_splitkv_kernel<...>")
    assert suggestion is None
    assert "b=? (cu_seqlens_q not found" in unavailable


def test_case_suggestion_for_vllm_varlen_fwd_notes_a_cache_head_dim_mismatch():
    # The paged cache's own head_dim (sizes[1][3]) is reported alongside
    # q's when the two disagree -- GQA's kv head count can differ from q's
    # head count in a real call, and a reader should see that the cache's
    # own last dimension was read too, not only q's.
    suggestion, unavailable = _case_suggestion(
        "_vllm_fa2_C::varlen_fwd", [[577, 16, 64], [18662, 64, 2, 128], [18662, 64, 2, 128], [577, 16, 64], [2]],
        "flash::flash_fwd_splitkv_kernel<...>")
    assert suggestion is None
    assert "cache head_dim=128" in unavailable


def test_top_kernels_row_maps_vllm_varlen_fwd_to_no_case_with_a_reason():
    sample = _real_varlen_fwd_samples()[
        "single-sequence-single-token-decode (b=1, s_q=1)"]
    op, shapes = _parse_aten_text(sample["text"])
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["aten_op"] == "_vllm_fa2_C::varlen_fwd"
    assert top["aten_shapes"] == shapes
    assert top["case_suggestion"] is None
    assert top["case_suggestion_unavailable"] is not None
    assert "total_q=1" in top["case_suggestion_unavailable"]


# ---- Issue #184: paged_attention case suggestion from a per-step
# histogram (attribute()'s own paged_attention_histograms) --------------

def test_attribute_uses_a_matching_histogram_to_build_a_real_case_suggestion():
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    # _base_fixture's step/phase NVTX ranges are pushed on globalTid=1,
    # which _pid_of decodes to pid 0; the fixture's own step number is 7
    # (see _base_fixture's own docstring) -- histograms is keyed by
    # exactly that (pid, step) pair, the same real identity
    # PagedAttentionStepWriter.write_step stamps every line with.
    histograms = {(0, 7): (1, [[1, 1]], [[33, 1]])}
    data = attribute(conn, paged_attention_histograms=histograms)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["case_suggestion_unavailable"] is None
    suggestion = top["case_suggestion"]
    assert suggestion["op"] == "paged_attention"
    assert suggestion["shapes"] is None  # no inline token for this op
    row_suggestion = suggestion["suite_row"]
    assert row_suggestion["num_sequences"] == 1
    assert row_suggestion["q_lens"] == [1]
    assert row_suggestion["kv_lens"] == [33]
    assert row_suggestion["q_heads"] == row_suggestion["kv_heads"] == 14
    assert row_suggestion["D"] == 64


def test_attribute_uses_a_matching_config_to_fill_in_real_kv_heads_and_sliding_window():
    # The real fixture's own shape: sizes[0] = [1, 14, 64] (total_q=1,
    # q_heads=14, head_dim=64), sizes[1] = [18662, 64, 2, 64]
    # (block_size=64) -- a config agreeing with all three is trusted.
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    histograms = {(0, 7): (1, [[1, 1]], [[33, 1]])}
    configs = {0: {"q_heads": 14, "kv_heads": 2, "head_dim": 64, "block_size": 64,
                   "kv_cache_dtype": "fp8", "sliding_window": 4096}}
    data = attribute(conn, paged_attention_histograms=histograms, paged_attention_configs=configs)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    suggestion = row["top_kernels"][0]["case_suggestion"]
    row_suggestion = suggestion["suite_row"]
    assert row_suggestion["q_heads"] == 14 and row_suggestion["kv_heads"] == 2
    assert row_suggestion["sliding_window"] == 4096
    assert suggestion["kv_cache_dtype"] == "fp8"
    assert "not a guess" in suggestion["note"]


def test_attribute_ignores_a_config_that_disagrees_with_this_calls_own_head_dim():
    # A config whose own head_dim does not match this call's real
    # head_dim (64) cannot belong to the engine that produced this call
    # -- falls back to the same kv_heads == q_heads guess as no config
    # at all.
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    histograms = {(0, 7): (1, [[1, 1]], [[33, 1]])}
    configs = {0: {"q_heads": 14, "kv_heads": 2, "head_dim": 999, "block_size": 64,
                   "kv_cache_dtype": "fp8", "sliding_window": 4096}}
    data = attribute(conn, paged_attention_histograms=histograms, paged_attention_configs=configs)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    suggestion = row["top_kernels"][0]["case_suggestion"]
    row_suggestion = suggestion["suite_row"]
    assert row_suggestion["q_heads"] == row_suggestion["kv_heads"] == 14  # fell back to the guess
    assert row_suggestion["sliding_window"] is None
    assert "kv_cache_dtype" not in suggestion
    assert "no recorded attention config" in suggestion["note"]


def test_attribute_without_paged_attention_configs_keeps_guessing_kv_heads():
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    histograms = {(0, 7): (1, [[1, 1]], [[33, 1]])}
    data = attribute(conn, paged_attention_histograms=histograms)  # paged_attention_configs=None
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    row_suggestion = row["top_kernels"][0]["case_suggestion"]["suite_row"]
    assert row_suggestion["q_heads"] == row_suggestion["kv_heads"] == 14


def test_attribute_falls_back_to_the_reason_when_no_histogram_matches_this_pid_and_step():
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    histograms = {(0, 999): (1, [[1, 1]], [[33, 1]])}  # wrong step -- never matches (0, 7)
    data = attribute(conn, paged_attention_histograms=histograms)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["case_suggestion"] is None
    assert "would let this turn into a real" in top["case_suggestion_unavailable"]


def test_attribute_without_paged_attention_histograms_keeps_the_old_behaviour():
    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, sample["text"])
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)  # paged_attention_histograms=None, the default
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["top_kernels"][0]["case_suggestion"] is None


# ---- Issue #184: _paged_attention_suggestion_from_histogram directly ----

def test_paged_attention_suggestion_from_histogram_pairs_sorted_ascending():
    suggestion = _paged_attention_suggestion_from_histogram(
        (2, [[1, 1], [5, 1]], [[5, 1], [17, 1]]), total_q=6, q_heads=8, head_dim=64, block_size=16, base={})
    assert suggestion["suite_row"]["q_lens"] == [1, 5]
    assert suggestion["suite_row"]["kv_lens"] == [5, 17]
    assert suggestion["suite_row"]["causal"] is True
    assert suggestion["suite_row"]["sliding_window"] is None


def test_paged_attention_suggestion_from_histogram_assumes_no_gqa():
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={})
    assert suggestion["suite_row"]["q_heads"] == suggestion["suite_row"]["kv_heads"] == 8


def test_paged_attention_suggestion_from_histogram_is_none_without_a_histogram():
    assert _paged_attention_suggestion_from_histogram(
        None, total_q=1, q_heads=1, head_dim=1, block_size=16, base={}) is None


def test_paged_attention_suggestion_from_histogram_is_none_without_a_block_size():
    assert _paged_attention_suggestion_from_histogram(
        (1, [[1, 1]], [[1, 1]]), total_q=1, q_heads=1, head_dim=1, block_size=None, base={}) is None


def test_paged_attention_suggestion_from_histogram_is_none_when_total_q_disagrees():
    # The histogram's own q_lens sum to 5, not this call's real total_q=1
    # -- reporting nothing is preferred over a suggestion that disagrees
    # with the very call it claims to describe.
    assert _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=1, q_heads=1, head_dim=1, block_size=16, base={}) is None


def test_paged_attention_suggestion_from_histogram_is_none_when_num_sequences_disagrees():
    assert _paged_attention_suggestion_from_histogram(
        (2, [[5, 1]], [[5, 1]]), total_q=5, q_heads=1, head_dim=1, block_size=16, base={}) is None


def test_paged_attention_suggestion_from_histogram_threads_base_through():
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=1, head_dim=1, block_size=16,
        base={"dtype": "bf16", "layout": None})
    assert suggestion["dtype"] == "bf16" and suggestion["layout"] is None


# ---- Issue #184 follow-up: _paged_attention_suggestion_from_histogram's
# own config argument ------------------------------------------------------

_MATCHING_CONFIG = {"q_heads": 8, "kv_heads": 2, "head_dim": 64, "block_size": 16,
                     "kv_cache_dtype": "fp8", "sliding_window": 4096}


def test_paged_attention_suggestion_from_histogram_uses_a_matching_config():
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={},
        config=_MATCHING_CONFIG)
    row = suggestion["suite_row"]
    assert row["kv_heads"] == 2
    assert row["sliding_window"] == 4096
    assert suggestion["kv_cache_dtype"] == "fp8"
    assert "not a guess" in suggestion["note"]


def test_paged_attention_suggestion_from_histogram_rejects_a_config_with_a_different_q_heads():
    config = dict(_MATCHING_CONFIG, q_heads=999)
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    row = suggestion["suite_row"]
    assert row["kv_heads"] == 8  # fell back to the q_heads == kv_heads guess
    assert "kv_cache_dtype" not in suggestion


def test_paged_attention_suggestion_from_histogram_rejects_a_config_with_a_different_block_size():
    config = dict(_MATCHING_CONFIG, block_size=999)
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    assert suggestion["suite_row"]["kv_heads"] == 8


def test_paged_attention_suggestion_from_histogram_rejects_a_kv_heads_that_does_not_divide_q_heads():
    config = dict(_MATCHING_CONFIG, kv_heads=3)  # 8 % 3 != 0 -- not a real GQA grouping
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    assert suggestion["suite_row"]["kv_heads"] == 8


def test_paged_attention_suggestion_from_histogram_rejects_a_kv_heads_larger_than_q_heads():
    config = dict(_MATCHING_CONFIG, kv_heads=16)
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    assert suggestion["suite_row"]["kv_heads"] == 8


def test_paged_attention_suggestion_from_histogram_treats_none_config_the_same_as_absent():
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=None)
    assert suggestion["suite_row"]["kv_heads"] == 8


def test_paged_attention_suggestion_from_histogram_sanitizes_an_invalid_sliding_window_in_the_config():
    config = dict(_MATCHING_CONFIG, sliding_window=0)  # suites._check_paged_attention_row would reject 0
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    assert suggestion["suite_row"]["kv_heads"] == 2  # kv_heads itself is still trusted
    assert suggestion["suite_row"]["sliding_window"] is None  # but the bad sliding_window is not


def test_paged_attention_suggestion_from_histogram_ignores_a_config_missing_kv_heads():
    config = dict(_MATCHING_CONFIG)
    del config["kv_heads"]
    suggestion = _paged_attention_suggestion_from_histogram(
        (1, [[5, 1]], [[5, 1]]), total_q=5, q_heads=8, head_dim=64, block_size=16, base={}, config=config)
    assert suggestion["suite_row"]["kv_heads"] == 8


def test_case_suggestion_is_none_for_an_op_outside_the_mapping():
    assert _case_suggestion("aten::relu", [[128, 256]], "relu_kernel") == (None, None)


def test_case_suggestion_is_none_when_the_matmul_shapes_do_not_line_up():
    # K must agree between the two operands; a mismatch means this
    # reading of which shape is which is wrong, so no case is suggested
    # rather than a wrong one.
    assert _case_suggestion("aten::mm", [[128, 999], [256, 512]], "some_gemm_kernel") == (None, None)


def test_case_suggestion_reports_an_unsupported_dtype_separately():
    # kernel_bench's own --dtype only accepts bf16/fp16; a kernel plainly
    # named fp32 is reported as `observed_dtype`, not forced into `dtype`.
    # (The dtype hint is a literal substring search, not a parser for
    # cuBLAS's single-letter s/d/h/z precision prefixes, so a real kernel
    # named e.g. "ampere_sgemm_32x128_tn" is not recognized either way.)
    suggestion, _ = _case_suggestion("aten::mm", [[128, 256], [256, 512]], "ampere_fp32_sgemm_32x128_tn")
    assert suggestion["dtype"] is None
    assert suggestion["observed_dtype"] == "fp32"


# ---- _sweep_aten_ranges(): zero-length ATen ranges ---------------------

def test_sweep_aten_ranges_skips_a_zero_length_range():
    # A zero-length ATen range (start_ns == end_ns -- an op nsys recorded
    # with no measurable duration of its own) must never be reported as
    # enclosing anything: at the one instant its push and pop events
    # both sort, the pop is ordered before the push, exactly the same
    # bug pattern `stepfiles.IntervalIndex.attribute_many` guards
    # against. Without this function's own zero-length skip, the range
    # would stay on the stack for the rest of the sweep, winning
    # "narrowest" over every later, real range for good.
    ranges = [
        {"start_ns": 100, "end_ns": 100, "op": "aten::relu"},   # zero-length
        {"start_ns": 200, "end_ns": 300, "op": "aten::mm"},
    ]
    results = _sweep_aten_ranges(ranges, [50, 150, 250, 350])
    narrowest_ops = [r["op"] if r else None for r, _mappable in results]
    assert narrowest_ops == [None, None, "aten::mm", None]


# ---- integration: the enclosing op recorded on a real top_kernels row ----

def test_top_kernels_row_carries_the_enclosing_aten_op_and_a_case_suggestion():
    conn = _base_fixture()  # step 7 [1000, 5000); phase "forward" [1500, 2500), step=7
    _aten_range(conn, 1700, 1900, "aten::mm, sizes = [[128, 256], [256, 512]]")
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)  # inside both the phase and the aten range
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)  # "kernelA"
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["name"] == "kernelA"
    assert top["aten_op"] == "aten::mm"
    assert top["aten_shapes"] == [[128, 256], [256, 512]]
    assert top["case_suggestion"] == {"op": "gemm", "shapes": "128x512x256", "dtype": None, "layout": None}
    assert top["case_suggestion_unavailable"] is None


def test_top_kernels_row_picks_the_narrowest_enclosing_aten_op():
    # addmm (outer, [1600, 2000)) calling into mm (inner, [1700, 1900)):
    # the kernel is launched from the inner op, which is the one that
    # actually issued the CUDA call.
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000, "aten::addmm, sizes = [[512], [64, 128], [128, 512]]")
    _aten_range(conn, 1700, 1900, "aten::mm, sizes = [[64, 128], [128, 512]]")
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["top_kernels"][0]["aten_op"] == "aten::mm"


def test_top_kernels_row_walks_outward_to_a_mappable_op_for_the_suggestion():
    # aten::scaled_dot_product_attention dispatches to an inner,
    # unmapped op
    # (aten::_scaled_dot_product_flash_attention); the kernel's narrowest
    # enclosing range is that inner op, which is never in
    # _case_suggestion's mapping, so a suggestion built from the
    # narrowest range alone is always None. aten_op/aten_shapes (the
    # display fields) still report the true narrowest op; only
    # case_suggestion walks outward to the nearest mappable ancestor.
    conn = _base_fixture()
    _aten_range(conn, 1600, 2000,
                "aten::scaled_dot_product_attention, "
                "sizes = [[2, 8, 128, 64], [2, 8, 128, 64], [2, 8, 128, 64]]")
    _aten_range(conn, 1700, 1900, "aten::_scaled_dot_product_flash_attention, sizes = [[2, 8, 128, 64]]")
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["aten_op"] == "aten::_scaled_dot_product_flash_attention"  # the true narrowest range
    assert top["case_suggestion"]["op"] == "attention"  # found by walking out to the mappable ancestor
    assert top["case_suggestion"]["shapes"] == "2x8x128x128x64"


def test_top_kernels_row_has_no_aten_op_when_the_capture_has_none():
    # Most captures were not taken with `--pytorch=autograd-shapes-nvtx`;
    # this must not be an error, only a null field. The absence of an
    # optional PyTorch instrumentation is not the same as a missing
    # accelbench.step range, which IS an error.
    conn = _base_fixture()
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["aten_op"] is None
    assert top["aten_shapes"] is None
    assert top["case_suggestion"] is None
    assert top["case_suggestion_unavailable"] is None


# ---- README's own worked example (regenerated, not hand-edited) --------

def test_readme_sample_summary_is_generated_not_hand_written():
    # accelbench_attribution/README.md's "How to read the derived file"
    # section shows render_nsys_summary's own output for a worked
    # example, and a hand-picked wall/kernel pair whose arithmetic
    # difference does not match the printed gap is exactly the error
    # this guards against; this test pins the exact text this module's
    # own attribute()/render_nsys_summary() produce for one concrete,
    # internally-consistent capture, so the README's copy can be
    # regenerated from a real run instead of recomputed by hand.
    conn = _connect()
    _strings(conn, {
        1: "accelbench.step", 2: "accelbench.phase.forward", 3: "accelbench.phase.backward",
        4: "ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn",
        5: "flash::flash_fwd_splitkv_kernel<...>",
        6: "fused_elementwise_kernel",
        7: "ampere_bf16_s16816gemm_bf16_256x128_ldg8_f2f_stages_32x3_nn",
    })
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _domain_create(conn, 300, 3)
    _nvtx_range(conn, 100, 0, 97_400_000, int64_value=3)                  # step 3: [0, 97.4ms)
    _nvtx_range(conn, 200, 0, 42_100_000, int64_value=3, text="forward")  # forward: [0, 42.1ms)
    _nvtx_range(conn, 300, 42_100_000, 97_400_000, int64_value=3, text="backward")  # backward: [42.1ms, 97.4ms)

    # forward: three kernels, 18.200 + 9.400 + 3.950 = 31.550ms kernel time.
    _aten_range(conn, 900_000, 1_100_000, "aten::mm, sizes = [[2048, 4096], [4096, 4096]]")
    _runtime_call(conn, correlation_id=1, start=1_000_000, end=1_000_010)
    _kernel(conn, correlation_id=1, start=0, end=18_200_000, name_string_id=4)

    sample = _real_varlen_fwd_samples()["single-sequence-single-token-decode (b=1, s_q=1)"]
    _aten_range(conn, 4_900_000, 5_100_000, sample["text"])
    _runtime_call(conn, correlation_id=2, start=5_000_000, end=5_000_010)
    _kernel(conn, correlation_id=2, start=0, end=9_400_000, name_string_id=5)

    _runtime_call(conn, correlation_id=3, start=10_000_000, end=10_000_010)  # no aten range: untracked op
    _kernel(conn, correlation_id=3, start=0, end=3_950_000, name_string_id=6)

    # backward: one kernel, 48.020ms kernel time.
    _runtime_call(conn, correlation_id=4, start=50_000_000, end=50_000_010)
    _kernel(conn, correlation_id=4, start=0, end=48_020_000, name_string_id=7)

    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    forward, backward = by_bucket[(3, "forward")], by_bucket[(3, "backward")]
    assert forward["wall_time_ms"] == pytest.approx(42.100)
    assert forward["kernel_time_ms"] == pytest.approx(31.550)
    # This gap is real arithmetic (wall minus kernel), not a hand-picked
    # number.
    assert forward["non_kernel_gap_per_execution_ms"] == pytest.approx(42.100 - 31.550)
    assert backward["wall_time_ms"] == pytest.approx(55.300)
    assert backward["kernel_time_ms"] == pytest.approx(48.020)
    assert backward["non_kernel_gap_per_execution_ms"] == pytest.approx(55.300 - 48.020)

    text = render_nsys_summary(data)
    # Pinned verbatim from a real run of this module's own
    # attribute()/render_nsys_summary() over the capture built above
    # (examples/tools/kernel-bench/tests/0.static.sh's own "no
    # process-history language" check already keeps this comment from
    # claiming otherwise); accelbench_attribution/README.md's "How to
    # read the derived file" sample is this same text.
    assert text == (
        "nsys-step-attribution summary\n"
        "\n"
        "step 3:\n"
        "  wall=97.400ms kernel=79.570ms non_kernel_gap_per_execution=17.830ms calls=1\n"
        "    48.020ms x1 ampere_bf16_s16816gemm_bf16_256x128_ldg8_f2f_stages_32x3_nn\n"
        "    18.200ms x1 ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn "
        "aten_op=aten::mm shapes=[[2048, 4096], [4096, 4096]]\n"
        "    9.400ms x1 flash::flash_fwd_splitkv_kernel<...> aten_op=_vllm_fa2_C::varlen_fwd "
        "shapes=[[1, 14, 64], [18662, 64, 2, 64], [18662, 64, 2, 64], [1, 14, 64], [2], [2], "
        "[1], [], [1, 32], [], [], [], [], [], [], [], [], [], [], [], [], []]\n"
        "    3.950ms x1 fused_elementwise_kernel\n"
        "\n"
        "step 3 / phase backward:\n"
        "  wall=55.300ms kernel=48.020ms non_kernel_gap_per_execution=7.280ms calls=1\n"
        "    48.020ms x1 ampere_bf16_s16816gemm_bf16_256x128_ldg8_f2f_stages_32x3_nn\n"
        "\n"
        "step 3 / phase forward:\n"
        "  wall=42.100ms kernel=31.550ms non_kernel_gap_per_execution=10.550ms calls=1\n"
        "    18.200ms x1 ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn "
        "aten_op=aten::mm shapes=[[2048, 4096], [4096, 4096]]\n"
        "    9.400ms x1 flash::flash_fwd_splitkv_kernel<...> aten_op=_vllm_fa2_C::varlen_fwd "
        "shapes=[[1, 14, 64], [18662, 64, 2, 64], [18662, 64, 2, 64], [1, 14, 64], [2], [2], "
        "[1], [], [1, 32], [], [], [], [], [], [], [], [], [], [], [], [], []]\n"
        "    3.950ms x1 fused_elementwise_kernel\n"
        "\n"
        "Try the highest-time suggested kernel in isolation (step 3, "
        "ampere_bf16_s16816gemm_bf16_128x64_ldg8_f2f_stages_32x6_tn):\n"
        "  python -m kernel_bench bench --op gemm --shapes 2048x4096x4096 --dtype bf16"
    )
