"""CPU-only end-to-end test of ``nsys-step-attribution`` against a real
capture (RFC #169 section 8/14).

Every other test of this extractor (``test_nsys_attribution.py``) builds
its own hand-written SQLite fixture, which can hide a bug a real capture
would expose: a hand-written fixture's own
``globalPid`` column is not packed the way a real Nsight Systems
export packs it (see
``test_nsys_attribution.py``'s
``test_two_processes_reusing_the_same_correlation_id_and_domain_id_do_not_collide``,
right next to this file, which packs it the real way): a hand-written
fixture alone would let ``globalPid`` being read raw instead of decoded
go uncaught, with every hand-written test still passing while a real
capture's kernels all silently went unattributed. This file loads
``fixtures/real-train.sqlite.sql`` -- a cut of a real Nsight Systems
2025.6.3 SQLite export of a short training run (see ``fixtures/
README.md`` for provenance and size) -- into an in-memory database and
runs the real ``attribute()`` entry point against it end to end, asserting
concrete attributed numbers computed directly from the fixture's own rows
(not copied from this module's output), so a regression of the pid
decode, the step/phase seeding, or the kernel/memcpy/memset split would
change a number here, not just a pass/fail.
"""

import pathlib
import sqlite3

import pytest

from accelbench_attribution.nsys_attribution import attribute

FIXTURE_PATH = pathlib.Path(__file__).parent / "fixtures" / "real-train.sqlite.sql"

# The real export's tables have many more columns than this module reads
# (see nsys_attribution.py's own module docstring for the ones that
# matter); this schema only needs the columns the fixture's own INSERT
# statements name.
_SCHEMA = """
CREATE TABLE StringIds (id INTEGER PRIMARY KEY, value TEXT);
CREATE TABLE ENUM_NSYS_EVENT_TYPE (id INTEGER PRIMARY KEY, name TEXT);
CREATE TABLE NVTX_EVENTS (
    start INTEGER, end INTEGER, eventType INTEGER, textId INTEGER, text TEXT,
    domainId INTEGER, int64Value INTEGER, globalTid INTEGER
);
CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (
    start INTEGER, end INTEGER, correlationId INTEGER, globalPid INTEGER,
    demangledName INTEGER, shortName INTEGER
);
CREATE TABLE CUPTI_ACTIVITY_KIND_RUNTIME (
    start INTEGER, end INTEGER, correlationId INTEGER, globalTid INTEGER
);
CREATE TABLE CUPTI_ACTIVITY_KIND_MEMCPY (start INTEGER, end INTEGER, correlationId INTEGER, globalPid INTEGER);
CREATE TABLE CUPTI_ACTIVITY_KIND_MEMSET (start INTEGER, end INTEGER, correlationId INTEGER, globalPid INTEGER);
"""


@pytest.fixture
def real_capture_conn():
    conn = sqlite3.connect(":memory:")
    conn.executescript(_SCHEMA)
    conn.executescript(FIXTURE_PATH.read_text(encoding="utf-8"))
    yield conn
    conn.close()


def test_fixture_file_is_present_and_sized_as_documented():
    # A cheap, specific guard against the fixture silently growing or
    # being replaced by something else: fixtures/README.md's own
    # provenance entry names this exact row count.
    assert FIXTURE_PATH.exists()
    text = FIXTURE_PATH.read_text(encoding="utf-8")
    assert text.count("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL") == 300
    assert text.count("INSERT INTO CUPTI_ACTIVITY_KIND_MEMCPY") == 14
    assert text.count("INSERT INTO CUPTI_ACTIVITY_KIND_MEMSET") == 50
    assert text.count("INSERT INTO NVTX_EVENTS") == 324


def test_real_capture_attributes_kernels_instead_of_none(real_capture_conn):
    # On the real capture's globalPid encoding, a naive per-kernel pid
    # extraction attributes *no* kernel at all (every one of them, plus
    # every memcpy/memset, falls into `unattributed`). 364 device ops
    # are in this fixture (300 kernel +
    # 14 memcpy + 50 memset); 14 of them have a launch that falls outside
    # every one of the 80 kept step ranges (computed directly against the
    # fixture's own rows, independent of this module) -- the other 350
    # must be attributed, not unattributed, for pid decoding to be
    # working correctly.
    data = attribute(real_capture_conn)
    assert data["unattributed"]["device_ops"] == 14
    attributed_device_ops = sum(row["device_ops"] for row in data["per_interval"])
    # Inclusive crediting means a kernel inside a
    # phase is also counted in that phase's enclosing step row, so this
    # sum over-counts versus 350 whenever a phase row exists; it must
    # never be smaller than 350 (every attributed op reaches at least its
    # own whole-step row) and the rows it comes from must span more than
    # one step, proving this is not one lucky bucket.
    assert attributed_device_ops >= 350
    distinct_steps = {row["step"] for row in data["per_interval"] if row["phase"] is None}
    assert len(distinct_steps) == 80


def test_real_capture_step_zero_matches_hand_computed_device_time(real_capture_conn):
    # Computed directly from the fixture's own rows (a raw join of
    # CUPTI_ACTIVITY_KIND_KERNEL/MEMCPY/MEMSET against
    # CUPTI_ACTIVITY_KIND_RUNTIME by correlationId, and the launch's own
    # start against step 0's [3230848170, 3528550704) window), not read
    # back from this module's own output -- see this test file's module
    # docstring.
    data = attribute(real_capture_conn)
    row = next(r for r in data["per_interval"] if r["pid"] == 1946 and r["step"] == 0 and r["phase"] is None)
    assert row["device_ops"] == 28
    assert row["kernel_time_ms"] == pytest.approx(0.332544)
    assert row["copy_time_ms"] == pytest.approx(0.00096)
    assert row["top_kernels"][0]["name"] == "ampere_sgemm_32x128_tn"
    assert row["top_kernels"][0]["kind"] == "kernel"


def test_real_capture_every_kernel_decodes_to_one_process(real_capture_conn):
    # All 364 device ops in this fixture are this one real run's own
    # process (pid 1946, independently decoded from globalTid in
    # test_nsys_attribution.py's test_pid_of_decodes_the_documented_nsight_systems_formula);
    # the per_interval rows must never invent a second pid out of a
    # mis-decoded globalPid.
    data = attribute(real_capture_conn)
    assert {row["pid"] for row in data["per_interval"]} == {1946}
