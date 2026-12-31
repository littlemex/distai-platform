"""A scale regression for accelbench_attribution.nsys_attribution
(review's third round, early real-GPU finding on top of finding 8): a
real vLLM capture with ``--pytorch=autograd-shapes-nvtx`` had
``nsys-step-attribution`` running for several minutes on one core,
confirming finding 8's own complexity claim -- a linear scan of every
ATen range per kernel, twice per kernel, is O(kernels x ranges), and a
capture with roughly 10**5 kernels and 10**6 ATen ranges can mean
roughly 10**11 comparisons.

``_sweep_aten_ranges`` replaced that with one O(ranges) sweep per
(pid, tid) and an O(1) amortized lookup per kernel (a stack, since NVTX
push/pop ranges on one thread are always properly nested), so the whole
of ``attribute()`` is O(kernels + ranges + intervals) once the kernels'
launches are sorted, not O(kernels x ranges). This test builds a
synthetic capture with about 200,000 kernels and about 50,000 ATen
ranges -- large enough that the old O(kernels x ranges) scan (about
10**10 comparisons here) would not finish in any reasonable CI time
budget -- and requires ``attribute()`` itself to finish within
``TIME_BUDGET_S`` on the runner this is intended to run on (a shared
EC2 CPU-only runner, not a laptop): see REPORT.md for the time actually
measured there.
"""

import sqlite3
import time

from accelbench_attribution.nsys_attribution import attribute

PUSH_POP, DOMAIN_CREATE = 900, 901
N_ATEN_RANGES = 50_000
KERNELS_PER_RANGE = 4
N_KERNELS = N_ATEN_RANGES * KERNELS_PER_RANGE  # 200,000
RANGE_SPAN_NS = 1_000  # each ATen range is 1us, back-to-back, non-overlapping
TIME_BUDGET_S = 30.0


def _build_conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE StringIds (id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE ENUM_NSYS_EVENT_TYPE (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE NVTX_EVENTS (
            start INTEGER, end INTEGER, eventType INTEGER, domainId INTEGER,
            textId INTEGER, text TEXT, int64Value INTEGER, globalTid INTEGER
        );
        CREATE TABLE CUPTI_ACTIVITY_KIND_RUNTIME (
            start INTEGER, end INTEGER, correlationId INTEGER, globalTid INTEGER
        );
        CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (
            start INTEGER, end INTEGER, correlationId INTEGER, demangledName INTEGER, shortName INTEGER,
            globalPid INTEGER
        );
    """)
    conn.executemany("INSERT INTO ENUM_NSYS_EVENT_TYPE (id, name) VALUES (?, ?)",
                      [(PUSH_POP, "NvtxPushPopRange"), (DOMAIN_CREATE, "NvtxDomainCreate")])
    conn.execute("INSERT INTO StringIds (id, value) VALUES (1, 'accelbench.step')")
    conn.execute("INSERT INTO StringIds (id, value) VALUES (2, 'kernelA')")
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, textId, globalTid) "
        "VALUES (0, NULL, ?, 100, 1, 1)", (DOMAIN_CREATE,))
    whole_span_ns = N_ATEN_RANGES * RANGE_SPAN_NS
    # One step, covering every ATen range and every kernel below.
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, int64Value, globalTid) "
        "VALUES (0, ?, ?, 100, 1, 1)", (whole_span_ns, PUSH_POP))

    # N_ATEN_RANGES back-to-back, non-overlapping ATen ranges in the
    # default domain (domainId 0), each with a real `aten::mm` shape so
    # a case_suggestion lookup (the "mappable ancestor" walk) also runs
    # on every one of them, not just the narrowest-range lookup.
    aten_rows = []
    for i in range(N_ATEN_RANGES):
        start = i * RANGE_SPAN_NS
        end = start + RANGE_SPAN_NS
        text = "aten::mm, op_id = 0, sizes = [[128, 128], [128, 128]], input_op_ids = [-1, -1]"
        aten_rows.append((start, end, PUSH_POP, text, 1))
    conn.executemany(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, text, globalTid) "
        "VALUES (?, ?, ?, 0, ?, ?)", aten_rows)

    # KERNELS_PER_RANGE kernels launched inside each ATen range.
    runtime_rows = []
    kernel_rows = []
    corr = 1
    for i in range(N_ATEN_RANGES):
        range_start = i * RANGE_SPAN_NS
        for k in range(KERNELS_PER_RANGE):
            launch_ns = range_start + k  # within [range_start, range_start + RANGE_SPAN_NS)
            runtime_rows.append((launch_ns, launch_ns + 1, corr, 1))
            kernel_rows.append((0, 100, corr, 2, 2))
            corr += 1
    conn.executemany(
        "INSERT INTO CUPTI_ACTIVITY_KIND_RUNTIME (start, end, correlationId, globalTid) "
        "VALUES (?, ?, ?, ?)", runtime_rows)
    conn.executemany(
        "INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL (start, end, correlationId, demangledName, shortName) "
        "VALUES (?, ?, ?, ?, ?)", kernel_rows)
    conn.commit()
    return conn


def test_attribute_scales_to_200k_kernels_and_50k_aten_ranges_within_budget():
    # No pytest-timeout dependency: a plain wall-clock measurement around
    # the call, asserted against TIME_BUDGET_S, is enough to fail loudly
    # on a regression without adding a new third-party test dependency.
    conn = _build_conn()
    start = time.perf_counter()
    data = attribute(conn)
    elapsed_s = time.perf_counter() - start
    assert elapsed_s < TIME_BUDGET_S, (
        f"attribute() took {elapsed_s:.1f}s against a {N_KERNELS} kernel / {N_ATEN_RANGES} ATen "
        f"range capture, over the {TIME_BUDGET_S}s budget (review's third round, finding 8 and the "
        "early real-GPU finding on top of it)")
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    whole_step = by_bucket[(1, None)]
    assert whole_step["device_ops"] == N_KERNELS
    assert whole_step["top_kernels"][0]["case_suggestion"] is not None
