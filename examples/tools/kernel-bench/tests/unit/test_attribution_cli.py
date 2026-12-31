"""CPU-only integration tests for `python -m accelbench_attribution
attribute` (RFC #169 section 14).

Covered here: both derived files from one `cpu` run
share one record_id; `--perf` and `--pyspy` together write two
derived files, one per source, each hashed against its own report; a
`--pid` filter, defaulting from the step file's own first interval;
`--run-id`/`--replica`/`--attempt` are validated, not just the step
file's own writer-side fields."""

import json
import os
import sqlite3

import pytest

from accelbench_attribution.__main__ import main

PUSH_POP, DOMAIN_CREATE = 900, 901


def _nsys_sqlite(path):
    conn = sqlite3.connect(path)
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
    conn.execute("INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, textId, globalTid) "
                 "VALUES (0, NULL, ?, 100, 1, 1)", (DOMAIN_CREATE,))
    conn.execute("INSERT INTO NVTX_EVENTS (start, end, eventType, domainId, int64Value, globalTid) "
                 "VALUES (0, 1000, ?, 100, 1, 1)", (PUSH_POP,))
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_RUNTIME (start, end, correlationId, globalTid) "
                 "VALUES (100, 110, 1, 1)")
    conn.execute("INSERT INTO CUPTI_ACTIVITY_KIND_KERNEL (start, end, correlationId, demangledName, shortName) "
                 "VALUES (0, 500, 1, 2, 2)")
    conn.commit()
    conn.close()


def _steps_file(path, pid=1):
    path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n'
        '{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "0", "attempt": "0", '
        f'"rank": 0, "pid": {pid}, "step": 1, "phase": null, "start_ns": 0, "end_ns": 2000000000, '
        '"clock": "CLOCK_MONOTONIC"}\n'
    )


# ---- nsys ------------------------------------------------------------

def test_cli_nsys_writes_a_derived_envelope(tmp_path):
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--sqlite", str(sqlite_path),
                    "--report", str(report_path)])
    assert status == 0
    written = out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-2.json"
    assert written.exists()
    env = json.loads(written.read_text())
    assert env["schema"] == "accelbench/derived/v1alpha1"
    assert env["record_id"] == "run-1/0/0/0"
    assert env["extractor"] == "nsys-step-attribution"
    assert env["data"]["per_interval"][0]["step"] == 1


def test_cli_nsys_prints_a_human_readable_summary_to_stderr_not_stdout(tmp_path, capsys):
    # stdout keeps its documented, scriptable contract (exactly the path
    # written); the summary is a second, human-facing stream, not a
    # replacement for it.
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--sqlite", str(sqlite_path),
                    "--report", str(report_path)])
    assert status == 0
    captured = capsys.readouterr()
    written = out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-2.json"
    assert captured.out.strip() == str(written)
    assert "nsys-step-attribution summary" in captured.err
    assert "step 1" in captured.err


def test_cli_no_summary_suppresses_the_stderr_summary(tmp_path, capsys):
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--sqlite", str(sqlite_path),
                    "--report", str(report_path), "--no-summary"])
    assert status == 0
    assert capsys.readouterr().err == ""


def test_cli_nsys_refuses_without_report(tmp_path):
    # Without --report, the derived file's sha256
    # would silently name the SQLite export instead of the real report.
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--sqlite", str(sqlite_path)])


def test_cli_nsys_requires_sqlite(tmp_path):
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--out-dir", str(tmp_path / "run")])


def test_cli_nsys_requires_attempt_explicitly(tmp_path):
    # nsys has no step file to read a
    # real --attempt from, and accelbench_step's own default is a random
    # per-process id this CLI cannot guess on nsys's behalf;
    # omitting --attempt here must be a loud, specific error, not a
    # silent "0" that very likely does not match the run's own directory.
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--sqlite", str(sqlite_path), "--report", str(report_path)])


# ---- cpu ----------------------------------------------------------------

def test_cli_cpu_writes_a_derived_envelope(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps_path),
                    "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "0-0" / "0" / "cpu-step-attribution-2.json"
    env = json.loads(written.read_text())
    assert env["data"]["source"] == "perf"
    assert env["data"]["per_interval"][0]["top_frames"][0]["frame"] == "my_function"


def test_cli_cpu_refuses_when_neither_perf_nor_pyspy_given(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n')
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--steps", str(steps_path)])


def test_cli_requires_steps_for_cpu(tmp_path):
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run")])


def test_cli_cpu_takes_attempt_from_the_step_file_when_not_given(tmp_path):
    # --attempt has no default of its
    # own; left unset, the CLI reads it from the step file's own
    # first interval line instead of silently writing a literal "0" that
    # may not be this run's real attempt at all.
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n'
        '{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "0", '
        '"attempt": "a1b2c3", "rank": 0, "pid": 1, "step": 1, "phase": null, "start_ns": 0, '
        '"end_ns": 2000000000, "clock": "CLOCK_MONOTONIC"}\n')
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
                    "--steps", str(steps_path), "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "0-a1b2c3" / "0" / "cpu-step-attribution-2.json"
    assert written.exists()
    assert json.loads(written.read_text())["record_id"] == "run-1/0/a1b2c3/0"


def test_cli_cpu_rejects_an_attempt_that_disagrees_with_the_step_file(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)  # writes attempt "0"
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--attempt", "not-0",
              "--out-dir", str(tmp_path / "run"), "--steps", str(steps_path), "--perf", str(perf_path)])


def test_cli_cpu_rejects_a_run_id_that_disagrees_with_the_step_file(tmp_path):
    # Unlike --replica/--attempt, --run-id has no "read it from the step
    # file when not given" branch at all -- it is always required and
    # always checked (_reconcile_cpu_identity's own unconditional
    # `if opts.run_id != recorded_run_id`), not only when explicitly
    # disagreeing values are compared for replica/attempt.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)  # writes run_id "run-1"
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-2",
              "--out-dir", str(tmp_path / "run"), "--steps", str(steps_path), "--perf", str(perf_path)])


def test_cli_cpu_takes_replica_from_the_step_file_when_not_given(tmp_path):
    # A CLI default of the
    # literal "0", filled in by `argparse` on its own, would be indistinguishable
    # from a caller who explicitly asked for replica 0 -- a rank running
    # as replica 1 that simply omitted --replica would be silently paired
    # with replica 0's own directory instead of its own. Left unset, the
    # CLI must read it from the step file's own first interval line, the
    # same way it already does for --attempt.
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n'
        '{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "1", '
        '"attempt": "0", "rank": 0, "pid": 1, "step": 1, "phase": null, "start_ns": 0, '
        '"end_ns": 2000000000, "clock": "CLOCK_MONOTONIC"}\n')
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
                    "--steps", str(steps_path), "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "1-0" / "0" / "cpu-step-attribution-2.json"
    assert written.exists()
    assert json.loads(written.read_text())["record_id"] == "run-1/1/0/0"


def test_cli_cpu_rejects_a_replica_that_disagrees_with_the_step_file(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)  # writes replica "0"
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "not-0",
              "--out-dir", str(tmp_path / "run"), "--steps", str(steps_path), "--perf", str(perf_path)])


def test_cli_nsys_defaults_replica_to_0_without_a_step_file(tmp_path):
    # nsys has no step file to read --replica from; it must still
    # default to "0" rather than being left unresolved.
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--attempt", "0",
                    "--out-dir", str(out_dir), "--sqlite", str(sqlite_path), "--report", str(report_path)])
    assert status == 0
    assert (out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-2.json").exists()


def test_cli_cpu_refuses_ambiguous_report_with_both_sources(tmp_path):
    # --report with both --perf and
    # --pyspy would stamp both derived files with the same one hash.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    pyspy_path = tmp_path / "pyspy.chrometrace.json"
    pyspy_path.write_text(json.dumps({"traceEvents": [
        {"ph": "X", "ts": 500000, "dur": 10, "name": "py_frame", "pid": 1, "tid": 1}]}))
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps({
        "schema": "accelbench/pyspy-sidecar/v1alpha1", "capture_start_CLOCK_MONOTONIC_ns": 0,
        "uncertainty_ns": 0}))
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--steps", str(steps_path), "--perf", str(perf_path), "--pyspy", str(pyspy_path),
              "--pyspy-sidecar", str(sidecar_path), "--report", str(perf_path)])


def test_cli_cpu_filters_perf_samples_by_the_step_files_own_pid(tmp_path):
    # With no --pid given, the CLI defaults the perf
    # pid filter to the step file's own first interval's "pid" field.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text(
        "python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n"
        "python 2/3 [000]  0.600000000:  1 cycles:  7f00 not_mine (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
          "--steps", str(steps_path), "--perf", str(perf_path)])
    env = json.loads((out_dir / "derived" / "0-0" / "0" / "cpu-step-attribution-2.json").read_text())
    assert env["data"]["other_process_samples"] == 1
    frames = {f["frame"] for row in env["data"]["per_interval"] for f in row["top_frames"]}
    assert frames == {"mine"}


def test_cli_cpu_both_perf_and_pyspy_write_two_files_sharing_one_record_id(tmp_path):
    # Readers join derived files on record_id; both
    # extractor runs for one `cpu` invocation must share the same one.
    # Perf and py-spy are never merged into one
    # file.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    pyspy_path = tmp_path / "pyspy.chrometrace.json"
    pyspy_path.write_text(json.dumps({"traceEvents": [
        {"ph": "X", "ts": 500000, "dur": 10, "name": "py_frame", "pid": 1, "tid": 1}]}))
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps({
        "schema": "accelbench/pyspy-sidecar/v1alpha1", "capture_start_CLOCK_MONOTONIC_ns": 0,
        "uncertainty_ns": 0}))
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
                    "--steps", str(steps_path), "--perf", str(perf_path), "--pyspy", str(pyspy_path),
                    "--pyspy-sidecar", str(sidecar_path)])
    assert status == 0
    derived_dir = out_dir / "derived" / "0-0"
    # Each source got its own `n` subdirectory (`n` is
    # a directory, not a filename prefix).
    written = sorted(str(p.relative_to(derived_dir)) for p in derived_dir.glob("*/*"))
    assert written == [os.path.join("0", "cpu-step-attribution-2.json"),
                        os.path.join("1", "cpu-step-attribution-2.json")]
    envs = [json.loads((derived_dir / name).read_text()) for name in written]
    record_ids = {env["record_id"] for env in envs}
    assert record_ids == {"run-1/0/0/0"}
    sources = {env["data"]["source"] for env in envs}
    assert sources == {"perf", "pyspy"}


def test_cli_n_cannot_be_given_with_both_perf_and_pyspy(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 cycles:  7f00 mine (/bin/x)\n\n")
    pyspy_path = tmp_path / "pyspy.chrometrace.json"
    pyspy_path.write_text(json.dumps({"traceEvents": [
        {"ph": "X", "ts": 500000, "dur": 10, "name": "py_frame", "pid": 1, "tid": 1}]}))
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps({
        "schema": "accelbench/pyspy-sidecar/v1alpha1", "capture_start_CLOCK_MONOTONIC_ns": 0,
        "uncertainty_ns": 0}))
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
              "--steps", str(steps_path), "--perf", str(perf_path), "--pyspy", str(pyspy_path),
              "--pyspy-sidecar", str(sidecar_path), "--n", "0"])


# ---- id validation ----------------------------------------------------

def test_cli_rejects_a_bad_run_id(tmp_path):
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "-bad-", "--out-dir", str(tmp_path / "run"),
              "--steps", str(tmp_path / "missing.jsonl")])


def test_cli_rejects_a_bad_replica_or_attempt(tmp_path):
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "has space",
              "--out-dir", str(tmp_path / "run"), "--steps", str(tmp_path / "missing.jsonl")])
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--attempt", "-bad-",
              "--out-dir", str(tmp_path / "run"), "--steps", str(tmp_path / "missing.jsonl")])


# ---- common mistakes are a message, not a raw traceback -----------------

def test_cli_cpu_reports_a_missing_perf_file_instead_of_a_raw_traceback(tmp_path, capsys):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
                    "--steps", str(steps_path), "--perf", str(tmp_path / "does-not-exist.txt")])
    assert status == 1
    assert "could not open a required input" in capsys.readouterr().err


def test_cli_cpu_reports_a_bad_pyspy_sidecar_schema_instead_of_a_raw_traceback(tmp_path, capsys):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    pyspy_path = tmp_path / "pyspy.chrometrace.json"
    pyspy_path.write_text(json.dumps({"traceEvents": [
        {"ph": "X", "ts": 0, "dur": 10, "name": "f", "pid": 1, "tid": 1}]}))
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps({"schema": "not-the-right-schema"}))
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
                    "--steps", str(steps_path), "--pyspy", str(pyspy_path), "--pyspy-sidecar", str(sidecar_path)])
    assert status == 1
    assert "a required input could not be read" in capsys.readouterr().err


def test_cli_nsys_reports_a_sqlite_path_that_is_not_a_database_instead_of_a_raw_traceback(tmp_path, capsys):
    sqlite_path = tmp_path / "profile.nsys-rep"  # the report, not its `nsys export` output -- a common mistake
    sqlite_path.write_bytes(b"this is not a sqlite database")
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0", "--attempt", "0",
                    "--out-dir", str(tmp_path / "run"), "--sqlite", str(sqlite_path), "--report", str(sqlite_path)])
    assert status == 1
    assert "not readable as a SQLite database" in capsys.readouterr().err
