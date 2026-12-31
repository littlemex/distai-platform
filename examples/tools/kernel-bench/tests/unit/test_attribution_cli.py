"""CPU-only integration tests for `python -m accelbench_attribution
attribute` (RFC #169 section 14; the CLI shape is PROVISIONAL, see
REPORT.md)."""

import json
import sqlite3

from accelbench_attribution.__main__ import main

PUSH_POP, DOMAIN_CREATE = 900, 901


def _nsys_sqlite(path):
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE StringIds (id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE ENUM_NSYS_EVENT_TYPE (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE NVTX_EVENTS (
            start INTEGER, end INTEGER, eventType INTEGER, domainId INTEGER,
            textId INTEGER, text TEXT, int64Value INTEGER
        );
        CREATE TABLE CUPTI_ACTIVITY_KIND_RUNTIME (start INTEGER, end INTEGER, correlationId INTEGER);
        CREATE TABLE CUPTI_ACTIVITY_KIND_KERNEL (
            start INTEGER, end INTEGER, correlationId INTEGER, demangledName INTEGER, shortName INTEGER
        );
    """)
    conn.executemany("INSERT INTO ENUM_NSYS_EVENT_TYPE (id, name) VALUES (?, ?)",
                      [(PUSH_POP, "NvtxPushPopRange"), (DOMAIN_CREATE, "NvtxDomainCreate")])
    conn.execute("INSERT INTO StringIds (id, value) VALUES (1, 'accelbench.step')")
    conn.execute("INSERT INTO StringIds (id, value) VALUES (2, 'kernelA')")
    conn.execute("INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, textId) VALUES (0, NULL, ?, 100, 1)",
                 (DOMAIN_CREATE,))
    conn.execute("INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, int64Value) VALUES (0, 1000, ?, 100, 1)",
                 (PUSH_POP,))
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_RUNTIME (start, end, correlationId) VALUES (100, 110, 1)")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL (start, end, correlationId, demangledName, shortName) "
                 "VALUES (0, 500, 1, 2, 2)")
    conn.commit()
    conn.close()


def test_cli_nsys_writes_a_derived_envelope(tmp_path, capsys):
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--sqlite", str(sqlite_path)])
    assert status == 0
    written = out_dir / "derived" / "0-0" / "0.nsys-step-attribution.json"
    assert written.exists()
    env = json.loads(written.read_text())
    assert env["schema"] == "accelbench/derived/v1alpha1"
    assert env["record_id"] == "run-1/0/0/0"
    assert env["extractor"] == "nsys-step-attribution"
    assert env["data"]["per_interval"][0]["step"] == 1


def test_cli_cpu_writes_a_derived_envelope(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n'
        '{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "0", "attempt": "0", '
        '"rank": 0, "pid": 1, "step": 1, "phase": null, "start_ns": 0, "end_ns": 2000000000, '
        '"clock": "CLOCK_MONOTONIC"}\n'
    )
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text(
        "python 1/2 [000]  0.500000000:  1 cycles:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps_path),
                    "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "0-0" / "0.cpu-step-attribution.json"
    env = json.loads(written.read_text())
    assert env["data"]["per_interval"][0]["top_frames"][0]["frame"] == "my_function"


def test_cli_cpu_refuses_when_neither_perf_nor_pyspy_given(tmp_path, capsys):
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n')
    try:
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--steps", str(steps_path)])
        raised = False
    except SystemExit:
        raised = True
    assert raised
