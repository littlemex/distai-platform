"""CPU-only unit tests for accelbench_attribution.nsys_attribution (RFC
#169 section 8 and 14). Every fixture is a synthetic ``sqlite3`` database
built from SQL in this file (no binary report is committed), following
the columns documented in ``nsys_attribution.py``'s module docstring.
"""

import sqlite3

import pytest

from accelbench_attribution.nsys_attribution import NsysAttributionError, attribute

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
            start INTEGER, end INTEGER, correlationId INTEGER, demangledName INTEGER, shortName INTEGER
        );
    """)
    conn.executemany("INSERT INTO ENUM_NSYS_EVENT_TYPE (id, name) VALUES (?, ?)",
                      [(PUSH_POP, "NvtxPushPopRange"), (DOMAIN_CREATE, "NvtxDomainCreate")])
    return conn


def _strings(conn, values):
    """``values``: ``{id: text}``. Returns nothing; inserts rows."""
    conn.executemany("INSERT INTO StringIds (id, value) VALUES (?, ?)", values.items())


def _domain_create(conn, domain_id, name_string_id):
    conn.execute("INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, textId) VALUES (0, NULL, ?, ?, ?)",
                 (DOMAIN_CREATE, domain_id, name_string_id))


def _nvtx_range(conn, domain_id, start, end, int64_value=None, text=None, global_tid=1):
    conn.execute(
        "INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, text, int64Value, globalTid) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (start, end, PUSH_POP, domain_id, text, int64_value, global_tid))


def _runtime_call(conn, correlation_id, start, end, global_tid=1):
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_RUNTIME (start, end, correlationId, globalTid) "
                 "VALUES (?, ?, ?, ?)", (start, end, correlation_id, global_tid))


def _kernel(conn, correlation_id, start, end, name_string_id):
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL (start, end, correlationId, demangledName, shortName) "
                 "VALUES (?, ?, ?, ?, ?)", (start, end, correlation_id, name_string_id, name_string_id))


def _base_fixture():
    """One step (step 7, [1000, 5000) host ns) with one nested phase
    ("forward", [1500, 2500))."""
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "accelbench.phase.forward", 3: "kernelA"})
    _domain_create(conn, 100, 1)
    _domain_create(conn, 200, 2)
    _nvtx_range(conn, 100, 1000, 5000, int64_value=7)
    _nvtx_range(conn, 200, 1500, 2500, text="forward")
    return conn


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
    # nested phase), even though only the phase row received a call.
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert set(by_bucket) == {(7, None), (7, "forward")}
    row = by_bucket[(7, "forward")]
    assert row["calls"] == 1
    assert row["top_kernels"][0]["name"] == "kernelA"
    assert by_bucket[(7, None)]["calls"] == 0
    assert data["unattributed"]["calls"] == 0


# ---- a kernel launched outside any step ----------------------------------

def test_kernel_launched_before_any_step_interval_is_unattributed():
    conn = _base_fixture()
    _runtime_call(conn, correlation_id=55, start=1600, end=1610)
    _kernel(conn, correlation_id=55, start=100_000, end=100_500, name_string_id=3)
    # A warm-up kernel launched well before the step range even starts.
    _runtime_call(conn, correlation_id=56, start=50, end=60)
    _kernel(conn, correlation_id=56, start=200_000, end=200_100, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["calls"] == 1
    assert data["unattributed"]["top_kernels"][0]["count"] == 1
    assert sum(row["calls"] for row in data["per_interval"]) == 1


def test_kernel_with_no_correlation_id_is_unattributed():
    conn = _base_fixture()
    _kernel(conn, correlation_id=None, start=100_000, end=100_500, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["calls"] == 1


def test_kernel_whose_correlation_id_has_no_matching_runtime_row_is_unattributed():
    conn = _base_fixture()
    _kernel(conn, correlation_id=999, start=100_000, end=100_500, name_string_id=3)
    data = attribute(conn)
    assert data["unattributed"]["calls"] == 1


# ---- nested phase inside step (through the GPU extractor's own loader) ----

def test_nested_phase_vs_whole_step_bucket():
    conn = _base_fixture()
    _runtime_call(conn, correlation_id=1, start=1200, end=1210)  # inside step, before the phase
    _kernel(conn, correlation_id=1, start=0, end=100, name_string_id=3)
    _runtime_call(conn, correlation_id=2, start=1800, end=1810)  # inside the phase
    _kernel(conn, correlation_id=2, start=0, end=100, name_string_id=3)
    data = attribute(conn)
    by_bucket = {(row["step"], row["phase"]): row["calls"] for row in data["per_interval"]}
    assert by_bucket == {(7, None): 1, (7, "forward"): 1}


# ---- non_kernel_gap_ms, hand-computed -------------------------------------

def test_non_kernel_gap_ms_single_call():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "kernelA"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=1)  # 10 ms wall
    _runtime_call(conn, correlation_id=1, start=100, end=110)
    _kernel(conn, correlation_id=1, start=0, end=2_000_000, name_string_id=2)  # 2 ms device time
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["wall_time_ms"] == pytest.approx(10.0)
    assert row["kernel_time_ms"] == pytest.approx(2.0)
    assert row["calls"] == 1
    assert row["non_kernel_gap_ms"] == pytest.approx(8.0)


def test_non_kernel_gap_ms_two_calls_is_normalized_per_call():
    conn = _connect()
    _strings(conn, {1: "accelbench.step", 2: "kernelA", 3: "kernelB"})
    _domain_create(conn, 100, 1)
    _nvtx_range(conn, 100, 0, 10_000_000, int64_value=1)  # 10 ms wall, regardless of call count
    _runtime_call(conn, correlation_id=1, start=100, end=110)
    _kernel(conn, correlation_id=1, start=0, end=2_000_000, name_string_id=2)  # 2 ms
    _runtime_call(conn, correlation_id=2, start=200, end=210)
    _kernel(conn, correlation_id=2, start=0, end=1_000_000, name_string_id=3)  # 1 ms
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["calls"] == 2
    assert row["kernel_time_ms"] == pytest.approx(3.0)
    # (wall_ms / calls) - (kernel_ms / calls) = (10 / 2) - (3 / 2) = 3.5
    assert row["non_kernel_gap_ms"] == pytest.approx(3.5)


def test_non_kernel_gap_ms_is_null_without_attributed_calls():
    conn = _base_fixture()
    data = attribute(conn)
    row = data["per_interval"][0]
    assert row["calls"] == 0
    assert row["non_kernel_gap_ms"] is None


# ---- top_kernels count is calls sharing a name, not unique names ---------

def test_top_kernels_count_is_the_number_of_calls_sharing_that_name():
    conn = _base_fixture()
    for i, (corr, start) in enumerate([(10, 1600), (11, 1700), (12, 1800)]):
        _runtime_call(conn, correlation_id=corr, start=start, end=start + 5)
        _kernel(conn, correlation_id=corr, start=0, end=100, name_string_id=3)  # all "kernelA"
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["calls"] == 3
    assert row["top_kernels"][0]["name"] == "kernelA"
    assert row["top_kernels"][0]["count"] == 3


# ---- memcpy/memset, when present ------------------------------------------

def test_memcpy_table_is_attributed_when_present():
    conn = _base_fixture()
    conn.executescript(
        "CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY (start INTEGER, end INTEGER, correlationId INTEGER);")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY (start, end, correlationId) VALUES (0, 1000, 77)")
    _runtime_call(conn, correlation_id=77, start=1600, end=1610)
    data = attribute(conn)
    row = next(r for r in data["per_interval"] if (r["step"], r["phase"]) == (7, "forward"))
    assert row["calls"] == 1
    assert row["top_kernels"][0]["kind"] == "memcpy"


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
