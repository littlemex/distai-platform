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

from accelbench_attribution import derived
from accelbench_attribution.__main__ import _paged_attention_configs, _paged_attention_histograms, main
from accelbench_attribution.stepfiles import StepFileError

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


def _steps_file(path, pid=1, rank=0):
    path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n'
        '{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "0", "attempt": "0", '
        f'"rank": {rank}, "pid": {pid}, "step": 1, "phase": null, "start_ns": 0, "end_ns": 2000000000, '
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
    written = out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-1.json"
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
    written = out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-1.json"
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
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps_path),
                    "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "0-0" / "0" / "cpu-step-attribution-1.json"
    env = json.loads(written.read_text())
    assert env["data"]["source"] == "perf"
    assert env["data"]["per_interval"][0]["top_frames"][0]["frame"] == "my_function"
    # This rank's own identity, from the step file's own first interval
    # line -- not the --pid filter, which can differ (see
    # test_cli_cpu_filters_perf_samples_by_the_step_files_own_pid) --
    # stamped into the content itself so a reader can tell two ranks'
    # files apart even though they would share one record_id.
    assert env["data"]["rank"] == 0
    assert env["data"]["pid"] == 1


def test_cli_cpu_refuses_a_second_ranks_cpu_file_under_the_same_replica_and_attempt(tmp_path):
    # Two ranks (0 and 1) of one replica/attempt both resolve to the
    # same record_id (RFC #169 section 8); rank 0's own CPU derived file
    # already exists under derived/0-0/ when rank 1's own run starts, so
    # rank 1's run is refused rather than writing a file a reader could
    # not tell apart from rank 0's by record_id alone.
    out_dir = tmp_path / "run"
    steps0_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps0_path, pid=11, rank=0)
    perf0_path = tmp_path / "perf0.script.txt"
    perf0_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 rank0_fn (/bin/x)\n\n")
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps0_path),
                    "--perf", str(perf0_path)])
    assert status == 0

    steps1_path = tmp_path / "steps-rank1.jsonl"
    _steps_file(steps1_path, pid=22, rank=1)
    perf1_path = tmp_path / "perf1.script.txt"
    perf1_path.write_text("python 3/4 [000]  0.500000000:  1 task-clock:  7f00 rank1_fn (/bin/x)\n\n")
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps1_path),
                    "--perf", str(perf1_path)])
    assert status == 1
    # Only rank 0's own file exists; rank 1's run never wrote one.
    assert (out_dir / "derived" / "0-0" / "0" / "cpu-step-attribution-1.json").exists()
    assert not (out_dir / "derived" / "0-0" / "1").exists()


def test_cli_cpu_a_second_source_of_the_same_rank_is_not_a_collision_with_itself(tmp_path):
    # Running --pyspy after an earlier --perf for the *same* rank must
    # not trip the cross-rank refusal above: it is the same rank writing
    # a second derived file, not a different rank's.
    out_dir = tmp_path / "run"
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=11, rank=0)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps_path),
                    "--perf", str(perf_path)])
    assert status == 0

    pyspy_path = tmp_path / "pyspy.json"
    pyspy_path.write_text(json.dumps([
        {"ph": "X", "ts": 0, "dur": 100, "pid": 11, "tid": 1, "name": "mine"},
    ]))
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps(
        {"schema": "accelbench/pyspy-sidecar/v1alpha1", "capture_start_CLOCK_MONOTONIC_ns": 0,
         "uncertainty_ns": 0}))
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--steps", str(steps_path),
                    "--pyspy", str(pyspy_path), "--pyspy-sidecar", str(sidecar_path)])
    assert status == 0
    assert (out_dir / "derived" / "0-0" / "1" / "cpu-step-attribution-1.json").exists()


def test_cli_cpu_refuses_when_neither_perf_nor_pyspy_given(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path)  # a real interval line: this test is about --perf/--pyspy, not an empty steps file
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
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
                    "--steps", str(steps_path), "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "0-a1b2c3" / "0" / "cpu-step-attribution-1.json"
    assert written.exists()
    assert json.loads(written.read_text())["record_id"] == "run-1/0/a1b2c3/0"


def test_cli_cpu_rejects_an_attempt_that_disagrees_with_the_step_file(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)  # writes attempt "0"
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 my_function (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
                    "--steps", str(steps_path), "--perf", str(perf_path)])
    assert status == 0
    written = out_dir / "derived" / "1-0" / "0" / "cpu-step-attribution-1.json"
    assert written.exists()
    assert json.loads(written.read_text())["record_id"] == "run-1/1/0/0"


def test_cli_cpu_rejects_a_replica_that_disagrees_with_the_step_file(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)  # writes replica "0"
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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
    assert (out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-1.json").exists()


def test_cli_cpu_refuses_ambiguous_report_with_both_sources(tmp_path):
    # --report with both --perf and
    # --pyspy would stamp both derived files with the same one hash.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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
        "python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n"
        "python 2/3 [000]  0.600000000:  1 task-clock:  7f00 not_mine (/bin/x)\n\n")
    out_dir = tmp_path / "run"
    main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(out_dir),
          "--steps", str(steps_path), "--perf", str(perf_path)])
    env = json.loads((out_dir / "derived" / "0-0" / "0" / "cpu-step-attribution-1.json").read_text())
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
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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
    assert written == [os.path.join("0", "cpu-step-attribution-1.json"),
                        os.path.join("1", "cpu-step-attribution-1.json")]
    envs = [json.loads((derived_dir / name).read_text()) for name in written]
    record_ids = {env["record_id"] for env in envs}
    assert record_ids == {"run-1/0/0/0"}
    sources = {env["data"]["source"] for env in envs}
    assert sources == {"perf", "pyspy"}


def test_cli_n_cannot_be_given_with_both_perf_and_pyspy(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 mine (/bin/x)\n\n")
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


def test_cli_cpu_reports_a_non_json_pyspy_input_with_a_specific_error(tmp_path, capsys):
    # --perf's own aggregated formats already get a named error
    # (AggregatedFormatError, from parse_perf_script); a non-JSON
    # --pyspy input (a flame graph, a folded-stack file, ...) is not
    # valid JSON, so this needs its own specific check: without one it
    # would fail inside json.load with the same generic "a required
    # input could not be read" message every other malformed-JSON input
    # gets, rather than a message that names --pyspy and the format it
    # needs.
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    pyspy_path = tmp_path / "pyspy.flamegraph.txt"
    pyspy_path.write_text("main;foo;bar 12\nmain;foo;baz 34\n")  # a folded stack, not JSON at all
    sidecar_path = tmp_path / "pyspy.sidecar.json"
    sidecar_path.write_text(json.dumps({"schema": "accelbench/pyspy-sidecar/v1alpha1",
                                         "capture_start_CLOCK_MONOTONIC_ns": 0, "uncertainty_ns": 0}))
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
                    "--steps", str(steps_path), "--pyspy", str(pyspy_path), "--pyspy-sidecar", str(sidecar_path)])
    assert status == 1
    err = capsys.readouterr().err
    assert "not valid JSON" in err and "--pyspy" in err and "chrometrace" in err


def test_cli_cpu_reports_a_missing_steps_file_instead_of_a_raw_traceback(tmp_path, capsys):
    # _reconcile_cpu_identity runs inside main()'s own try (alongside
    # every other read), so a missing --steps file's FileNotFoundError
    # gets the same "could not open a required input" message every
    # other missing file already gets, rather than escaping uncaught.
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
                    "--steps", str(tmp_path / "does-not-exist.jsonl"), "--perf", str(tmp_path / "perf.txt")])
    assert status == 1
    assert "could not open a required input" in capsys.readouterr().err


def test_cli_cpu_reports_a_malformed_steps_file_with_the_documented_exit_code(tmp_path, capsys):
    # A malformed --steps file is read by _reconcile_cpu_identity before
    # _run_cpu gets to it, and must exit with the same documented code
    # for "a required input could not be read" -- which is exactly what
    # a malformed step file is -- as everywhere else this CLI raises it,
    # not argparse's own exit code 2 for a bad command line.
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text("not valid json at all\n")
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--out-dir", str(tmp_path / "run"),
                    "--steps", str(steps_path), "--perf", str(tmp_path / "perf.txt")])
    assert status == 1
    assert "--steps" in capsys.readouterr().err


def test_cli_cpu_refuses_a_steps_file_with_only_the_clock_pair_line(tmp_path, capsys):
    # No interval line means no recorded identity to check --run-id
    # against at all; silently skipping that check instead of refusing
    # outright would let a stale or mistyped --run-id through unnoticed,
    # and there is also nothing in such a file for cpu-step-attribution
    # to attribute against.
    steps_path = tmp_path / "steps-rank0.jsonl"
    steps_path.write_text(
        '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 0, '
        '"CLOCK_REALTIME_ns": 0, "uncertainty_ns": 0}\n')
    status = main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0", "--attempt", "0",
                    "--out-dir", str(tmp_path / "run"), "--steps", str(steps_path),
                    "--perf", str(tmp_path / "perf.txt")])
    assert status == 1
    assert "--steps" in capsys.readouterr().err


def test_cli_default_n_retries_past_an_n_another_writer_claimed_in_the_race_window(tmp_path, monkeypatch):
    # derived.next_n (pick the smallest n with no existing directory)
    # and derived.write (create that n's own file, exclusively) are two
    # separate steps, with a window between them where a concurrent
    # writer can claim the same n. Simulated here by making the CLI's
    # own *first* next_n call return a stale 0 regardless of the real
    # filesystem state (as if this call had raced ahead of another
    # writer's own write()), while n=0's file already exists on disk --
    # so the first write() attempt must fail with FileExistsError, and
    # a retry's next_n call (the real function, every call after the
    # first) must see that directory and move on to n=1.
    sqlite_path = tmp_path / "profile.sqlite"
    _nsys_sqlite(str(sqlite_path))
    report_path = tmp_path / "profile.nsys-rep"
    report_path.write_bytes(b"not a real report, just hashed")
    out_dir = tmp_path / "run"
    claimed = out_dir / "derived" / "0-0" / "0" / "nsys-step-attribution-1.json"
    claimed.parent.mkdir(parents=True)
    claimed.write_text("not a real derived file, just claiming this n")
    real_next_n = derived.next_n
    calls = {"n": 0}

    def fake_next_n(*args, **kwargs):
        calls["n"] += 1
        return 0 if calls["n"] == 1 else real_next_n(*args, **kwargs)

    monkeypatch.setattr(derived, "next_n", fake_next_n)
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0",
                    "--attempt", "0", "--out-dir", str(out_dir), "--sqlite", str(sqlite_path),
                    "--report", str(report_path)])
    assert status == 0
    assert calls["n"] >= 2  # the first (stale) pick and at least one real retry
    assert (out_dir / "derived" / "0-0" / "1" / "nsys-step-attribution-1.json").exists()
    assert claimed.read_text() == "not a real derived file, just claiming this n"  # untouched, not overwritten


def test_cli_nsys_reports_a_sqlite_path_that_is_not_a_database_instead_of_a_raw_traceback(tmp_path, capsys):
    sqlite_path = tmp_path / "profile.nsys-rep"  # the report, not its `nsys export` output -- a common mistake
    sqlite_path.write_bytes(b"this is not a sqlite database")
    status = main(["attribute", "--extractor", "nsys", "--run-id", "run-1", "--replica", "0", "--attempt", "0",
                    "--out-dir", str(tmp_path / "run"), "--sqlite", str(sqlite_path), "--report", str(sqlite_path)])
    assert status == 1
    assert "not readable as a SQLite database" in capsys.readouterr().err


# ---- --paged-attention-steps (Issue #184) --------------------------------

def _paged_attention_steps_file(path, pid, step, num_sequences, q_hist, kv_hist, rank=0):
    path.write_text(json.dumps({
        "schema": "accelbench/paged-attention-step/v1alpha1", "kind": "histogram", "run_id": "run-1",
        "replica": "0", "attempt": "0", "rank": rank, "pid": pid, "step": step,
        "num_sequences": num_sequences, "q_lens_histogram": q_hist, "kv_lens_histogram": kv_hist,
    }) + "\n", encoding="utf-8")


def _paged_attention_config_file(path, pid, rank=0, q_heads=8, kv_heads=2, head_dim=64, block_size=16,
                                  kv_cache_dtype="auto", sliding_window=None):
    path.write_text(json.dumps({
        "schema": "accelbench/paged-attention-step/v1alpha1", "kind": "config", "run_id": "run-1",
        "replica": "0", "attempt": "0", "rank": rank, "pid": pid, "q_heads": q_heads, "kv_heads": kv_heads,
        "head_dim": head_dim, "block_size": block_size, "kv_cache_dtype": kv_cache_dtype,
        "sliding_window": sliding_window,
    }) + "\n", encoding="utf-8")


def test_paged_attention_histograms_is_none_without_any_paths():
    assert _paged_attention_histograms(None) is None
    assert _paged_attention_histograms([]) is None


def test_paged_attention_histograms_merges_one_file(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    _paged_attention_steps_file(path, pid=42, step=7, num_sequences=1, q_hist=[[1, 1]], kv_hist=[[33, 1]])
    histograms = _paged_attention_histograms([str(path)])
    assert histograms == {(42, 7): (1, [[1, 1]], [[33, 1]])}


def test_paged_attention_histograms_merges_two_files_with_different_pids(tmp_path):
    path0 = tmp_path / "paged-attention-rank0.jsonl"
    path1 = tmp_path / "paged-attention-rank1.jsonl"
    _paged_attention_steps_file(path0, pid=10, step=0, num_sequences=1, q_hist=[[1, 1]], kv_hist=[[1, 1]], rank=0)
    _paged_attention_steps_file(path1, pid=11, step=0, num_sequences=1, q_hist=[[2, 1]], kv_hist=[[2, 1]], rank=1)
    histograms = _paged_attention_histograms([str(path0), str(path1)])
    assert set(histograms) == {(10, 0), (11, 0)}


def test_paged_attention_histograms_rejects_two_files_naming_the_same_pid_and_step(tmp_path):
    path0 = tmp_path / "a.jsonl"
    path1 = tmp_path / "b.jsonl"
    _paged_attention_steps_file(path0, pid=10, step=0, num_sequences=1, q_hist=[[1, 1]], kv_hist=[[1, 1]])
    _paged_attention_steps_file(path1, pid=10, step=0, num_sequences=1, q_hist=[[2, 1]], kv_hist=[[2, 1]])
    with pytest.raises(StepFileError, match="already seen"):
        _paged_attention_histograms([str(path0), str(path1)])


def test_paged_attention_histograms_ignores_a_config_row_in_the_same_file(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    path.write_text(
        json.dumps({"schema": "accelbench/paged-attention-step/v1alpha1", "kind": "config", "run_id": "run-1",
                     "replica": "0", "attempt": "0", "rank": 0, "pid": 42, "q_heads": 8, "kv_heads": 2,
                     "head_dim": 64, "block_size": 16, "kv_cache_dtype": "auto", "sliding_window": None}) + "\n"
        + json.dumps({"schema": "accelbench/paged-attention-step/v1alpha1", "kind": "histogram", "run_id": "run-1",
                       "replica": "0", "attempt": "0", "rank": 0, "pid": 42, "step": 7, "num_sequences": 1,
                       "q_lens_histogram": [[1, 1]], "kv_lens_histogram": [[33, 1]]}) + "\n",
        encoding="utf-8")
    histograms = _paged_attention_histograms([str(path)])
    assert histograms == {(42, 7): (1, [[1, 1]], [[33, 1]])}


# ---- _paged_attention_configs (Issue #184 follow-up) --------------------

def test_paged_attention_configs_is_none_without_any_paths():
    assert _paged_attention_configs(None) is None
    assert _paged_attention_configs([]) is None


def test_paged_attention_configs_merges_one_file(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    _paged_attention_config_file(path, pid=42, q_heads=8, kv_heads=2, head_dim=64, block_size=16,
                                  kv_cache_dtype="fp8", sliding_window=4096)
    configs = _paged_attention_configs([str(path)])
    assert configs == {42: {"q_heads": 8, "kv_heads": 2, "head_dim": 64, "block_size": 16,
                             "kv_cache_dtype": "fp8", "sliding_window": 4096}}


def test_paged_attention_configs_merges_two_files_with_different_pids(tmp_path):
    path0 = tmp_path / "paged-attention-rank0.jsonl"
    path1 = tmp_path / "paged-attention-rank1.jsonl"
    _paged_attention_config_file(path0, pid=10, rank=0)
    _paged_attention_config_file(path1, pid=11, rank=1)
    configs = _paged_attention_configs([str(path0), str(path1)])
    assert set(configs) == {10, 11}


def test_paged_attention_configs_rejects_two_files_naming_the_same_pid(tmp_path):
    path0 = tmp_path / "a.jsonl"
    path1 = tmp_path / "b.jsonl"
    _paged_attention_config_file(path0, pid=10)
    _paged_attention_config_file(path1, pid=10)
    with pytest.raises(StepFileError, match="already has a recorded attention config"):
        _paged_attention_configs([str(path0), str(path1)])


def test_paged_attention_configs_ignores_a_histogram_row_in_the_same_file(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    path.write_text(
        json.dumps({"schema": "accelbench/paged-attention-step/v1alpha1", "kind": "histogram", "run_id": "run-1",
                     "replica": "0", "attempt": "0", "rank": 0, "pid": 42, "step": 7, "num_sequences": 1,
                     "q_lens_histogram": [[1, 1]], "kv_lens_histogram": [[33, 1]]}) + "\n"
        + json.dumps({"schema": "accelbench/paged-attention-step/v1alpha1", "kind": "config", "run_id": "run-1",
                       "replica": "0", "attempt": "0", "rank": 0, "pid": 42, "q_heads": 8, "kv_heads": 2,
                       "head_dim": 64, "block_size": 16, "kv_cache_dtype": "auto", "sliding_window": None}) + "\n",
        encoding="utf-8")
    configs = _paged_attention_configs([str(path)])
    assert configs == {42: {"q_heads": 8, "kv_heads": 2, "head_dim": 64, "block_size": 16,
                             "kv_cache_dtype": "auto", "sliding_window": None}}


def test_cli_paged_attention_steps_is_refused_with_extractor_cpu(tmp_path):
    steps_path = tmp_path / "steps-rank0.jsonl"
    _steps_file(steps_path, pid=1)
    perf_path = tmp_path / "perf.script.txt"
    perf_path.write_text("python 1/2 [000]  0.500000000:  1 task-clock:  7f00 my_function (/bin/x)\n\n")
    paged_path = tmp_path / "paged-attention-rank0.jsonl"
    _paged_attention_steps_file(paged_path, pid=1, step=0, num_sequences=1, q_hist=[[1, 1]], kv_hist=[[1, 1]])
    with pytest.raises(SystemExit):
        main(["attribute", "--extractor", "cpu", "--run-id", "run-1", "--replica", "0", "--attempt", "0",
              "--out-dir", str(tmp_path / "run"), "--steps", str(steps_path), "--perf", str(perf_path),
              "--paged-attention-steps", str(paged_path)])
