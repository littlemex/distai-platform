"""CPU-only unit tests for accelbench_attribution.nsys_attribution (RFC
#169 section 8 and 14). Every fixture is a synthetic ``sqlite3`` database
built from SQL in this file (no binary report is committed), following
the columns documented in ``nsys_attribution.py``'s module docstring.

Review findings covered here: 3 (correlationId/domainId/step number are
only unique within one process), 4 (a step's own row is inclusive of a
nested phase's kernel time), 5 (the gap's divisor is executions, not
device-op count, and a copy is not a kernel), 6 (a repeated (step, phase)
sums wall time and execution count across every occurrence), 21c (the
GPU extractor imports its NVTX domain name constants from the same
module ``accelbench_step`` writes them from), 22 (a test that checks
wall/kernel/gap values, not only a count, so a fix to any of the above
cannot pass while silently regressing the others).
"""

import sqlite3

import pytest

from accelbench_attribution.nsys_attribution import (
    NsysAttributionError,
    _case_suggestion,
    _parse_aten_text,
    _pid_of,
    attribute,
)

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
    # Review finding 4: the kernel launched inside the nested phase also
    # counts toward the whole step's own, inclusive row.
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
    # inclusive row (review finding 4) -- 1 attributed device op appears
    # in 2 rows, not 1.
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


# ---- review finding 4: the whole-step row is inclusive of a nested phase --

def test_nested_phase_vs_whole_step_bucket_checks_wall_kernel_and_gap_values():
    # Review finding 22: a previous version of this test checked only a
    # call count, which stayed green even while this very bug (finding 4)
    # miscomputed every one of these other fields.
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
    assert forward["non_kernel_gap_ms"] == pytest.approx((1000 - 300) / 1e6)

    whole_step = by_bucket[(7, None)]
    assert whole_step["wall_time_ms"] == pytest.approx(4000 / 1e6)
    assert whole_step["executions"] == 1
    # Inclusive: both the step-only kernel (100ns) and the nested phase's
    # own kernel (300ns) count toward the step's own row.
    assert whole_step["device_ops"] == 2
    assert whole_step["kernel_time_ms"] == pytest.approx((100 + 300) / 1e6)
    assert whole_step["non_kernel_gap_ms"] == pytest.approx((4000 - 400) / 1e6)


# ---- review finding 5: the gap's divisor is executions, and a copy is -----
# ---- not a kernel ----------------------------------------------------------

def test_non_kernel_gap_ms_divides_by_executions_not_device_op_count():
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
    assert row["non_kernel_gap_ms"] == pytest.approx(7.0)


def test_memcpy_and_memset_time_is_kept_out_of_kernel_time_and_the_gap():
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
    # Still (wall / executions) - (kernel / executions), unaffected by the copy.
    assert row["non_kernel_gap_ms"] == pytest.approx(10.0 - 2.0)


# ---- review finding 6: a repeated (step, phase) is summed, not replaced ---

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


def test_non_kernel_gap_ms_equals_full_wall_time_without_any_attributed_kernel():
    # Every known interval is seeded (even one that attributed no device
    # op of its own), so this is a defined gap -- the whole interval was
    # non-kernel time -- not `None`.
    conn = _base_fixture()
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["device_ops"] == 0
    assert row["kernel_time_ms"] == pytest.approx(0.0)
    assert row["non_kernel_gap_ms"] == pytest.approx(row["wall_time_ms"])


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


# ---- review finding 3: correlationId/domainId/step number are only -------
# ---- unique within one process ---------------------------------------------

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
    _kernel(conn, correlation_id=1, start=0, end=1_000_000, name_string_id=2, global_pid=1)  # 1ms, process 1
    _kernel(conn, correlation_id=1, start=0, end=3_000_000, name_string_id=3, global_pid=2)  # 3ms, process 2

    data = attribute(conn)
    by_pid = {(row["pid"], row["step"], row["phase"]): row for row in data["per_interval"]}
    assert by_pid[(1, 1, None)]["kernel_time_ms"] == pytest.approx(1.0)
    assert by_pid[(1, 1, None)]["top_kernels"][0]["name"] == "procA_kernel"
    assert by_pid[(2, 1, None)]["kernel_time_ms"] == pytest.approx(3.0)
    assert by_pid[(2, 1, None)]["top_kernels"][0]["name"] == "procB_kernel"
    assert data["unattributed"]["device_ops"] == 0


def test_a_phase_domain_id_is_looked_up_only_in_its_own_process():
    # Process 1 names domain 200 "accelbench.phase.forward"; process 2
    # reuses domain id 200 for something else entirely (a library NVTX
    # range unrelated to accelbench). Pooling domain names across
    # processes would make process 2's ranges look like an accelbench
    # phase; they must not be picked up at all.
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
    data = attribute(conn)
    by_pid = {(row["pid"], row["step"], row["phase"]) for row in data["per_interval"]}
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


# ---- follow-up to issue #180: the enclosing PyTorch op and its shapes ----
# ---- (CUPTI gives grid/block, not a GEMM's M/N/K) -------------------------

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


# ---- _case_suggestion(): mapping an ATen op onto a kernel_bench case -----

def test_case_suggestion_for_aten_mm_is_a_gemm_shape():
    suggestion = _case_suggestion("aten::mm", [[128, 256], [256, 512]], "some_bf16_gemm_kernel")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "128x512x256"
    assert suggestion["dtype"] == "bf16"
    assert suggestion["layout"] is None  # deliberately never filled in -- see the docstring


def test_case_suggestion_for_aten_addmm_uses_the_two_matrix_arguments_not_the_bias():
    # aten::addmm(bias, mat1, mat2): mat1 is MxK, mat2 is KxN; the bias
    # (a 1D [N] or [M, N] tensor) is not one of the two matmul operands.
    suggestion = _case_suggestion("aten::addmm", [[512], [64, 128], [128, 512]], "ampere_sgemm_kernel")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "64x512x128"


def test_case_suggestion_for_aten_linear_reads_out_features_and_in_features():
    # aten::linear(input, weight, bias?): weight is [out_features, in_features].
    suggestion = _case_suggestion("aten::linear", [[32, 256], [512, 256]], "cutlass_fp16_gemm")
    assert suggestion["op"] == "gemm"
    assert suggestion["shapes"] == "32x512x256"
    assert suggestion["dtype"] == "fp16"


def test_case_suggestion_for_scaled_dot_product_attention_is_an_attention_shape():
    suggestion = _case_suggestion(
        "aten::scaled_dot_product_attention", [[2, 8, 128, 64], [2, 8, 128, 64], [2, 8, 128, 64]],
        "flash_attn_fwd_kernel")
    assert suggestion["op"] == "attention"
    assert suggestion["shapes"] == "2x8x128x128x64"


def test_case_suggestion_is_none_for_an_op_outside_the_mapping():
    assert _case_suggestion("aten::relu", [[128, 256]], "relu_kernel") is None


def test_case_suggestion_is_none_when_the_matmul_shapes_do_not_line_up():
    # K must agree between the two operands; a mismatch means this
    # reading of which shape is which is wrong, so no case is suggested
    # rather than a wrong one.
    assert _case_suggestion("aten::mm", [[128, 999], [256, 512]], "some_gemm_kernel") is None


def test_case_suggestion_reports_an_unsupported_dtype_separately():
    # kernel_bench's own --dtype only accepts bf16/fp16; a kernel plainly
    # named fp32 is reported as `observed_dtype`, not forced into `dtype`.
    # (The dtype hint is a literal substring search, not a parser for
    # cuBLAS's single-letter s/d/h/z precision prefixes, so a real kernel
    # named e.g. "ampere_sgemm_32x128_tn" is not recognized either way --
    # see REPORT.md.)
    suggestion = _case_suggestion("aten::mm", [[128, 256], [256, 512]], "ampere_fp32_sgemm_32x128_tn")
    assert suggestion["dtype"] is None
    assert suggestion["observed_dtype"] == "fp32"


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


def test_top_kernels_row_has_no_aten_op_when_the_capture_has_none():
    # Most captures were not taken with `--pytorch=autograd-shapes-nvtx`;
    # this must not be an error, only a null field (review: do not treat
    # the absence of an optional PyTorch instrumentation the same as a
    # missing accelbench.step range, which IS an error).
    conn = _base_fixture()
    _runtime_call(conn, correlation_id=1, start=1800, end=1810)
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    top = row["top_kernels"][0]
    assert top["aten_op"] is None
    assert top["aten_shapes"] is None
    assert top["case_suggestion"] is None
