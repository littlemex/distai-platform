"""Command-line defaults that decide what is measured: the profiler, the
number of launches under Nsight Compute, and invalid arguments."""

import json

import pytest

from conftest import load

cli = load("cli")
profile = load("backends.cuda.profile")
record = load("record")


def finish(argv):
    p = cli.parser()
    opts = p.parse_args(argv)
    opts.shapes_arg = opts.shapes
    cli._finish_case_opts(p, opts)
    return opts


PROFILE = ["profile", "--op", "gemm", "--impl", "cublas", "--shapes", "GS1"]


def test_profile_defaults_to_nsys_capturing_only_the_timed_rounds():
    opts = finish(PROFILE)
    assert opts.profiler == "nsys"
    assert opts.rounds == 3
    args = profile.profiler_args(opts, "nsys", "/results/base")
    assert args[:2] == ["nsys", "profile"]
    assert "--capture-range=cudaProfilerApi" in args


@pytest.mark.parametrize("extra", [[], ["--rounds", "1"]])
def test_ncu_runs_one_launch_also_when_rounds_are_given(extra):
    opts = finish(PROFILE + ["--profiler", "ncu"] + extra)
    assert opts.rounds == 1
    assert opts.launches == 1


def test_explicit_launches_are_kept_under_ncu():
    assert finish(PROFILE + ["--profiler", "ncu", "--launches", "5"]).launches == 5


# -- replica, multi_rank, origin (RFC #169 section 14) --

def test_replica_defaults_to_zero_not_null(monkeypatch):
    # A non-null default: record_id embeds replica positionally, and
    # None would otherwise appear in it as "None".
    monkeypatch.delenv("JOB_COMPLETION_INDEX", raising=False)
    monkeypatch.delenv("ACCELBENCH_REPLICA", raising=False)
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.replica == 0


def test_job_completion_index_sets_replica(monkeypatch):
    monkeypatch.setenv("JOB_COMPLETION_INDEX", "2")
    monkeypatch.delenv("ACCELBENCH_REPLICA", raising=False)
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.replica == 2


def test_accelbench_replica_sets_replica_when_job_completion_index_is_absent(monkeypatch):
    # ACCELBENCH_REPLICA (section 14) must actually be read by the CLI,
    # not only accepted by ids.env_run_identity while the CLI reads
    # only Kubernetes' own JOB_COMPLETION_INDEX.
    monkeypatch.delenv("JOB_COMPLETION_INDEX", raising=False)
    monkeypatch.setenv("ACCELBENCH_REPLICA", "3")
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.replica == 3


def test_explicit_replica_flag_wins_over_both_environment_variables(monkeypatch):
    monkeypatch.setenv("JOB_COMPLETION_INDEX", "2")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "3")
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1", "--replica", "9"])
    assert opts.replica == 9


def test_negative_accelbench_replica_is_an_argument_error(monkeypatch):
    # Plain ``.isdigit()`` is never true for a leading "-", so
    # ACCELBENCH_REPLICA=-1 must be rejected with a clean argument
    # error, not silently accepted as -1 or fall through to 0.
    monkeypatch.delenv("JOB_COMPLETION_INDEX", raising=False)
    monkeypatch.setenv("ACCELBENCH_REPLICA", "-1")
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert e.value.code == 2


def test_non_numeric_accelbench_replica_is_an_argument_error(monkeypatch):
    monkeypatch.delenv("JOB_COMPLETION_INDEX", raising=False)
    monkeypatch.setenv("ACCELBENCH_REPLICA", "abc")
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert e.value.code == 2


def test_negative_replica_flag_is_an_argument_error(monkeypatch):
    monkeypatch.delenv("JOB_COMPLETION_INDEX", raising=False)
    monkeypatch.delenv("ACCELBENCH_REPLICA", raising=False)
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1", "--replica", "-5"])
    assert e.value.code == 2


def test_invalid_attempt_env_var_names_the_variable(monkeypatch, capsys):
    # The error must show which input (--attempt or ACCELBENCH_ATTEMPT)
    # produced the bad value, not only the value itself ("'a/b' is not
    # a valid accelbench id...").
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a/b")
    with pytest.raises(SystemExit):
        finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert "ACCELBENCH_ATTEMPT='a/b'" in capsys.readouterr().err


def test_invalid_attempt_flag_names_the_flag(monkeypatch, capsys):
    monkeypatch.delenv("ACCELBENCH_ATTEMPT", raising=False)
    with pytest.raises(SystemExit):
        finish(["bench", "--op", "gemm", "--shapes", "GS1", "--attempt", "a/b"])
    assert "--attempt='a/b'" in capsys.readouterr().err


def test_multi_rank_without_a_shared_run_id_is_an_argument_error(monkeypatch):
    # "a multi-rank run without a shared ID is an error" (RFC #169
    # section 14) -- multi_rank must actually be computed from
    # WORLD_SIZE, not hard-coded False, or every rank would silently
    # generate its own run_id instead.
    monkeypatch.setenv("WORLD_SIZE", "2")
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert e.value.code == 2


def test_multi_rank_with_a_shared_run_id_is_accepted(monkeypatch):
    monkeypatch.setenv("WORLD_SIZE", "2")
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "shared-run")
    monkeypatch.setenv("ACCELBENCH_RUN_KIND", "bench")
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.run_id == "shared-run"
    monkeypatch.delenv("WORLD_SIZE", raising=False)
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    monkeypatch.delenv("ACCELBENCH_RUN_KIND", raising=False)


def test_single_rank_is_not_multi_rank(monkeypatch):
    monkeypatch.delenv("WORLD_SIZE", raising=False)
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.run_id


def test_origin_with_more_than_one_case_is_an_argument_error(monkeypatch):
    # --origin on a multi-case run raises, the same as any other
    # self-contradictory identity (RunIdentityError) -- not merely
    # ignored with a warning.
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1,GS2", "--origin", "wl-1"])
    assert e.value.code == 2


def test_profile_forwards_origin_to_the_child(monkeypatch):
    # The profiled child must get --origin forwarded too, not only
    # --run-id and --attempt, or the child's own records would never
    # carry it.
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    opts = finish(PROFILE + ["--origin", "wl-1"])
    args = profile.child_args(opts, "/tmp/child.jsonl")
    assert "--origin" in args and args[args.index("--origin") + 1] == "wl-1"


def test_run_id_flag_wins_through_the_cli_even_when_the_environment_is_malformed(monkeypatch):
    # --run-id winning inside resolve_run_id is not enough on its own:
    # _finish_case_opts also calls ids.resolve_origin separately, with
    # no --origin of its own, so that second call must not read the
    # same malformed ACCELBENCH_RUN_ID from the real environment and
    # raise before ever reaching the origin_warning print below -- that
    # would exit 2 even though a valid --run-id was given.
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "bad/id")
    monkeypatch.delenv("ACCELBENCH_RUN_KIND", raising=False)
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1", "--run-id", "good-run"])
    assert opts.run_id == "good-run"
    assert opts.origin_run_id is None


def test_unknown_implementation_is_an_argument_error():
    with pytest.raises(SystemExit) as e:
        cli.main(["bench", "--op", "gemm", "--impl", "cublas,no-such-impl", "--shapes", "GS1"])
    assert e.value.code == 2


def test_backend_defaults_to_cuda():
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1"])
    assert opts.backend == "cuda"
    assert opts.backend_obj.name == "cuda"


def test_an_unregistered_backend_name_is_an_argument_error():
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1", "--backend", "no-such-backend"])
    assert e.value.code == 2


def test_list_with_a_broken_extra_suite_is_a_clean_exit_status_not_a_traceback(tmp_path, monkeypatch, capsys):
    # shapes.table_names/.tables both reach suites._load_all(), which
    # raises SuiteError naming the file -- _list must catch it the same
    # way every other kernel-bench failure gives a clean exit status, not
    # let it propagate as an uncaught traceback.
    suites = load("suites")
    monkeypatch.setattr(suites, "_LOADED", None)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "bad.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(broken))
    status = cli.main(["list"])
    assert status == 2
    assert "kernel-bench:" in capsys.readouterr().err


def test_save_tuned_configs_is_a_tune_only_option():
    with pytest.raises(SystemExit) as e:
        cli.parser().parse_args(["bench", "--op", "gemm", "--save-tuned-configs", "/tmp/store"])
    assert e.value.code == 2


def test_use_tuned_configs_is_a_bench_only_option():
    with pytest.raises(SystemExit) as e:
        cli.parser().parse_args(["tune", "--op", "gemm", "--use-tuned-configs", "/tmp/store"])
    assert e.value.code == 2


def test_tune_opts_default_tuned_store_fields():
    opts = finish(["tune", "--op", "gemm", "--shapes", "GS1"])
    assert opts.tuned_store_save is None and opts.tuned_store_use is None
    assert opts.allow_triton_disk_cache is False


def test_bench_wires_the_tuned_store_flags():
    opts = finish(["bench", "--op", "gemm", "--shapes", "GS1", "--use-tuned-configs", "/tmp/store",
                   "--allow-triton-disk-cache"])
    assert opts.tuned_store_use == "/tmp/store"
    assert opts.tuned_store_save is None
    assert opts.allow_triton_disk_cache is True


def test_tune_wires_save_tuned_configs():
    opts = finish(["tune", "--op", "gemm", "--shapes", "GS1", "--save-tuned-configs", "/tmp/store"])
    assert opts.tuned_store_save == "/tmp/store"


class FakeProfiler:
    """Stands for subprocess.run: answers --version, and for the profiled
    command writes the child's records and the report, then returns
    ``returncode``."""

    def __init__(self, records, returncode, report=True):
        self.records, self.returncode, self.report = records, returncode, report

    def __call__(self, command, **kwargs):
        from types import SimpleNamespace

        record = load("record")
        if "--version" in command:
            return SimpleNamespace(stdout="NVIDIA Nsight Systems version 2025.6.3\n", returncode=0)
        child_out = command[command.index("--out") + 1]
        base = command[command.index("-o") + 1]
        with open(child_out, "w", encoding="utf-8") as f:
            for r in self.records:
                f.write(record.dumps(r) + "\n")
        if self.report:
            with open(base + ".nsys-rep", "wb") as f:
                f.write(b"report")
        return SimpleNamespace(returncode=self.returncode)


def run_profile(tmp_path, monkeypatch, records, returncode, report=True):
    runner = load("runner")
    monkeypatch.setenv("KERNEL_BENCH_NSYS", "/opt/nsys/bin/nsys")
    monkeypatch.setattr(profile.subprocess, "run", FakeProfiler(records, returncode, report))
    opts = finish(PROFILE + ["--out-dir", str(tmp_path)])
    writer = runner.Writer(stdout=False)
    status = profile.run(opts, writer)
    return status, writer.records


def test_profile_keeps_the_timing_when_only_the_accuracy_check_failed(tmp_path, monkeypatch):
    from conftest import make_record

    failed = {"reference": "float64", "outputs": {}, "error": "reference: OutOfMemoryError"}
    child = make_record("cublas", [1.0, 1.0, 1.0], mode="profile", accuracy=failed)
    status, (rec,) = run_profile(tmp_path, monkeypatch, [child], returncode=1)
    assert status == 1
    assert rec["error"] is None
    assert rec["ms_median"] == 1.0
    assert rec["artifacts"][0]["sha256"]


def test_profile_without_a_report_is_an_error_without_timing(tmp_path, monkeypatch):
    from conftest import make_record

    child = make_record("cublas", [1.0, 1.0, 1.0], mode="profile")
    status, (rec,) = run_profile(tmp_path, monkeypatch, [child], returncode=0, report=False)
    assert status == 1
    assert "wrote no report" in rec["error"]
    assert rec["ms_median"] is None and rec["tflops"] is None


def test_profile_unexplained_exit_status_is_an_error(tmp_path, monkeypatch):
    from conftest import make_record

    child = make_record("cublas", [1.0, 1.0, 1.0], mode="profile")
    status, (rec,) = run_profile(tmp_path, monkeypatch, [child], returncode=1)
    assert status == 1
    assert "exited with status 1" in rec["error"]
    assert rec["ms_median"] is None


def test_exit_status_separates_failed_skipped_and_measured():
    from conftest import make_record

    ok = make_record("cublas", [1.0, 1.0, 1.0])
    skipped = make_record("triton-09-tma-persistent-ws", [], skipped="needs compute capability 9.0 or newer")
    failed = make_record("triton", [], error="RuntimeError: boom")
    assert cli.exit_status([ok, skipped]) == cli.EXIT_OK == 0
    assert cli.exit_status([skipped, skipped]) == cli.EXIT_NOTHING_RAN == 3
    assert cli.exit_status([]) == cli.EXIT_NOTHING_RAN
    assert cli.exit_status([ok, skipped, failed]) == cli.EXIT_ERROR == 1


def test_profile_of_an_implementation_that_cannot_run_here_is_skipped(tmp_path, monkeypatch):
    from conftest import make_record

    child = make_record("cublas", [], mode="profile", skipped="needs compute capability 9.0 or newer")
    status, (rec,) = run_profile(tmp_path, monkeypatch, [child], returncode=3, report=False)
    assert status == 3
    assert rec["error"] is None and rec["skipped"]
    assert rec["profile"]["returncode"] == 3


class FakeNcu:
    """Nsight Compute that writes its report as ``BASE + ext``."""

    def __init__(self, records, ext):
        self.records, self.ext = records, ext

    def __call__(self, command, **kwargs):
        from types import SimpleNamespace

        record = load("record")
        if "--version" in command:
            return SimpleNamespace(stdout="NVIDIA (R) Nsight Compute Command Line Profiler\nVersion 2026.4.0.0\n",
                                   returncode=0)
        child_out = command[command.index("--out") + 1]
        base = command[command.index("--export") + 1]
        with open(child_out, "w", encoding="utf-8") as f:
            for r in self.records:
                f.write(record.dumps(r) + "\n")
        if self.ext:
            with open(base + self.ext, "wb") as f:
                f.write(b"report")
        return SimpleNamespace(returncode=0)


@pytest.mark.parametrize("ext", [".ncu-rep", ".ncu-repz"])
def test_profile_finds_the_ncu_report_under_either_extension(tmp_path, monkeypatch, ext):
    from conftest import make_record

    runner = load("runner")
    monkeypatch.setenv("KERNEL_BENCH_NCU", "/opt/ncu/ncu")
    monkeypatch.setattr(profile.envinfo, "profiling_admin_only", lambda: False)
    monkeypatch.setattr(profile.subprocess, "run", FakeNcu([make_record("cublas", [1.0, 1.0, 1.0], mode="profile")], ext))
    opts = finish(PROFILE + ["--profiler", "ncu", "--out-dir", str(tmp_path)])
    writer = runner.Writer(stdout=False)
    assert profile.run(opts, writer) == 0
    (rec,) = writer.records
    assert rec["error"] is None
    assert rec["artifacts"][0]["path"].endswith(ext)
    assert rec["artifacts"][0]["bytes"] == len(b"report")


def test_profile_names_every_ncu_report_it_looked_for(tmp_path, monkeypatch):
    from conftest import make_record

    runner = load("runner")
    monkeypatch.setenv("KERNEL_BENCH_NCU", "/opt/ncu/ncu")
    monkeypatch.setattr(profile.envinfo, "profiling_admin_only", lambda: False)
    monkeypatch.setattr(profile.subprocess, "run", FakeNcu([make_record("cublas", [1.0, 1.0, 1.0], mode="profile")], None))
    opts = finish(PROFILE + ["--profiler", "ncu", "--out-dir", str(tmp_path)])
    writer = runner.Writer(stdout=False)
    assert profile.run(opts, writer) == 1
    (rec,) = writer.records
    assert ".ncu-rep or " in rec["error"] and ".ncu-repz" in rec["error"]


# -- migrate's --out and error messages -----------------------------------

def test_migrate_cli_refuses_to_append_to_an_existing_out_file(tmp_path):
    from test_migrate import legacy_record

    src = tmp_path / "old.jsonl"
    src.write_text(json.dumps(legacy_record()) + "\n", encoding="utf-8")
    out = tmp_path / "new.jsonl"
    assert cli.main(["migrate", str(src), "--out", str(out)]) == 0
    first_run = out.read_text(encoding="utf-8")
    # A second migrate run against the same --out must not silently
    # append a second set of records with new, unrelated interleave
    # group ids.
    with pytest.raises(SystemExit):
        cli.main(["migrate", str(src), "--out", str(out)])
    assert out.read_text(encoding="utf-8") == first_run


def test_migrate_cli_exits_non_zero_when_nothing_was_migrated(tmp_path):
    src = tmp_path / "empty.jsonl"
    src.write_text("not a record line at all\n", encoding="utf-8")
    out = tmp_path / "new.jsonl"
    assert cli.main(["migrate", str(src), "--out", str(out)]) == cli.EXIT_NOTHING_RAN
    # Nothing to write means --out is never created at all, not even
    # empty -- retrying with the same --out after fixing the input must
    # not first require deleting a zero-byte file.
    assert not out.exists()


def test_migrate_cli_prints_drop_notes_even_when_the_batch_aborts(tmp_path, capsys):
    # A note for a dropped input line must reach stderr whether the run
    # goes on to succeed or aborts partway through on a later line --
    # printing the notes only after a successful write hides them on
    # every abort path (MigrationError, InvalidRecord or FileExistsError).
    from test_migrate import legacy_record

    bad = legacy_record()
    del bad["layout"]
    src = tmp_path / "old.jsonl"
    src.write_text("this is not valid json at all {{{\n" + json.dumps(bad) + "\n", encoding="utf-8")
    out = tmp_path / "new.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["migrate", str(src), "--out", str(out)])
    err = capsys.readouterr().err
    assert f"{src}:1: not a kernel-bench record" in err
    assert "layout" in err
    assert not out.exists()


def test_migrate_cli_reports_every_dropped_line_not_only_the_ones_that_were_prefixed(tmp_path, capsys):
    # A garbage line (no "kernel-bench/v1" prefix at all) must be
    # reported the same way a prefixed-but-broken line already was, not
    # dropped with a bare `continue` and no message.
    from test_migrate import legacy_record

    good = legacy_record()
    src = tmp_path / "old.jsonl"
    src.write_text(
        '{"record": "accelbench/v1alpha1", "x": 1}\n'
        "this is not valid json at all {{{\n"
        + json.dumps(good) + "\n",
        encoding="utf-8",
    )
    out = tmp_path / "new.jsonl"
    assert cli.main(["migrate", str(src), "--out", str(out)]) == cli.EXIT_OK
    err = capsys.readouterr().err
    assert f"{src}:1: already in the new format" in err
    assert f"{src}:2: not a kernel-bench record" in err


def test_migrate_cli_error_names_the_file_line_and_run_id(tmp_path, capsys):
    from test_migrate import legacy_record

    bad = legacy_record()
    del bad["layout"]
    src = tmp_path / "old.jsonl"
    src.write_text(json.dumps(bad) + "\n", encoding="utf-8")
    out = tmp_path / "new.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["migrate", str(src), "--out", str(out)])
    err = capsys.readouterr().err
    assert str(src) in err and ":1" in err and "run_id 'run-1'" in err


def test_migrate_cli_leaves_no_partial_out_file_when_one_record_fails_final_validation(tmp_path, monkeypatch):
    # migrate_one's own checks (run identity, interleave grouping, ...)
    # pass for both records here; only record.dumps's schema validation
    # rejects the second one. render_lines must raise before --out is
    # created at all -- a real legacy accelerator.visible_devices string
    # that migrate_one happily carried through, with only the final
    # schema check catching it, is exactly this shape.
    from test_migrate import legacy_record

    good, bad = legacy_record(impl="cublas"), legacy_record(impl="triton", replica=1)
    src = tmp_path / "old.jsonl"
    src.write_text(json.dumps(good) + "\n" + json.dumps(bad) + "\n", encoding="utf-8")
    out = tmp_path / "new.jsonl"

    real_dumps = record.dumps
    calls = []

    def flaky_dumps(rec):
        calls.append(rec)
        if len(calls) == 2:
            raise record.InvalidRecord("synthetic failure for this test")
        return real_dumps(rec)

    from test_migrate import migrate
    monkeypatch.setattr(migrate.record, "dumps", flaky_dumps)
    with pytest.raises(SystemExit):
        cli.main(["migrate", str(src), "--out", str(out)])
    assert not out.exists()
    assert list(tmp_path.iterdir()) == [src]  # no stray temporary file either


# -- legacy lines and "nothing read" are named, not a silent empty table -

def test_compare_cli_names_legacy_lines_instead_of_a_silent_empty_table(tmp_path, capsys):
    from test_migrate import legacy_record

    src = tmp_path / "old.jsonl"
    src.write_text(json.dumps(legacy_record()) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(src)])
    err = capsys.readouterr().err
    assert "kernel-bench/v1" in err and "migrate" in err


def test_compare_cli_exits_non_zero_when_no_records_of_any_kind_are_read(tmp_path, capsys):
    src = tmp_path / "empty.jsonl"
    src.write_text("not a record line at all\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(src)])


@pytest.mark.parametrize("fmt", ["md", "csv"])
def test_compare_cli_format_md_csv_refuses_a_record_that_fails_record_check(tmp_path, capsys, fmt):
    # --format md/csv publishes a table, so every record behind it is
    # validated (record.check) before comparison_fn ever runs, the same
    # way export --public validates before scrubbing -- a malformed
    # record must get this same clean, caught refusal, never an
    # uncaught exception from inside an aggregation step (accuracy_
    # summary among others) that assumes record.check already accepted
    # the shape it is walking. Writing the mutated line with plain
    # json.dumps, not record.dumps, since record.dumps would itself
    # raise on a record this invalid -- read_jsonl never validates on
    # the way in, only on this path, below.
    from conftest import make_record

    rec = make_record("cublas", [1.0, 1.0, 1.0])
    rec["mode"] = "not-a-real-mode"  # mode is a closed enum; this value fails record.check.
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(rec) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(path), "--format", fmt])
    err = capsys.readouterr().err
    assert "must itself pass 'kernel-bench export --public'" in err
    assert "not-a-real-mode" not in err  # redacted by default (no --show-secrets).


@pytest.mark.parametrize("fmt", ["text", "md", "csv"])
def test_compare_cli_a_non_dict_accuracy_output_entry_does_not_crash(tmp_path, capsys, fmt):
    # accuracy.outputs has no declared shape at the schema level
    # (additionalProperties: true, free-form per op) -- record.check
    # accepts a plain string under "c" the same as it accepts a real
    # {"max_abs": ..., "mean_abs": ...} object there, so this reaches
    # comparison_fn (compare.summarize's own accuracy_summary) rather
    # than being refused up front the way the invalid-mode record above
    # is. accuracy_summary's own isinstance(o, dict) guard must skip this
    # entry rather than crash on o.get("mean_abs") against a plain str.
    from conftest import make_record

    rec = make_record("cublas", [1.0, 1.0, 1.0], accuracy={"reference": "float64", "outputs": {"c": "x"}})
    path = tmp_path / "non-dict-output.jsonl"
    path.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    cli.main(["compare", str(path), "--format", fmt])
    out = capsys.readouterr().out
    assert out  # completed and printed a report/table, rather than crashing


@pytest.mark.parametrize("fmt", ["text", "md", "csv"])
def test_compare_cli_a_non_finite_mean_abs_does_not_crash(tmp_path, capsys, fmt):
    # A mean_abs of NaN or Infinity (never produced by this package's own
    # accuracy.py, but a hand-edited or legacy-migrated record's own
    # mean_abs can hold any float at all) must not crash the "compare"
    # command end to end, through either the plain-text report or a
    # published md/csv table -- accuracy_summary's own math.isfinite
    # check already excludes it from the row's mean_abs_error, so the
    # row that results has one less mean, never no row and no crash.
    from conftest import make_record

    broken = {"reference": "float64", "outputs": {"c": {"max_abs": 0.0, "mean_abs": float("nan"),
                                                          "nonfinite": 0}}}
    rec = make_record("cublas", [1.0, 1.0, 1.0], accuracy=broken)
    path = tmp_path / "nonfinite-mean.jsonl"
    path.write_text(json.dumps(rec) + "\n", encoding="utf-8")  # record.dumps itself rejects NaN
    cli.main(["compare", str(path), "--format", fmt])
    out = capsys.readouterr().out
    assert out  # completed and printed a report/table, rather than crashing


@pytest.mark.parametrize("fmt", ["md", "csv"])
def test_compare_cli_format_md_csv_redacts_a_comparison_fn_valueerror_by_default(tmp_path, capsys, fmt):
    # comparison_fn (compare.summarize, the default --comparison ratios)
    # raises a ValueError that names the record's own accelerator type
    # when no --baseline is given and that type has no default baseline
    # (compare._baseline_for) -- --format md/csv publishes a table, so
    # this refusal gets the same reveal-gated treatment as every other
    # one in this mode: a fixed, field-free message unless --show-secrets
    # is given. --format text is unaffected (checked separately below).
    from conftest import make_record

    rec = make_record("cublas", [1.0, 1.0, 1.0], accelerator_type="acme-internal-npu")
    path = tmp_path / "no-baseline.jsonl"
    path.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(path), "--format", fmt])
    err = capsys.readouterr().err
    assert "acme-internal-npu" not in err  # redacted by default (no --show-secrets).
    assert "ratios comparison failed" in err
    assert "--show-secrets" in err


@pytest.mark.parametrize("fmt", ["md", "csv"])
def test_compare_cli_format_md_csv_show_secrets_reveals_the_comparison_fn_valueerror(tmp_path, capsys, fmt):
    from conftest import make_record

    rec = make_record("cublas", [1.0, 1.0, 1.0], accelerator_type="acme-internal-npu")
    path = tmp_path / "no-baseline.jsonl"
    path.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(path), "--format", fmt, "--show-secrets"])
    err = capsys.readouterr().err
    assert "acme-internal-npu" in err  # --show-secrets reveals the real message.


def test_compare_cli_format_text_never_redacts_a_comparison_fn_valueerror(tmp_path, capsys):
    # --format text already shows every other raw value in this mode;
    # --format md/csv's own reveal gate (tested above) must not change
    # this format's existing, already-raw behaviour.
    from conftest import make_record

    rec = make_record("cublas", [1.0, 1.0, 1.0], accelerator_type="acme-internal-npu")
    path = tmp_path / "no-baseline.jsonl"
    path.write_text(record.dumps(rec) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["compare", str(path)])  # --format defaults to "text".
    err = capsys.readouterr().err
    assert "acme-internal-npu" in err


# -- unified compare reporting/exit status --------------------------------

def _write_jsonl(path, records):
    path.write_text("\n".join(record.dumps(r) for r in records) + "\n", encoding="utf-8")


def test_comparison_choices_are_the_renamed_ones_not_the_rfc_letters(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["compare", "x.jsonl", "--comparison", "b1"])
    assert "invalid choice" in capsys.readouterr().err


def test_per_group_and_absolute_now_report_errors_and_exit_non_zero(tmp_path):
    from conftest import make_record

    path = tmp_path / "recs.jsonl"
    _write_jsonl(path, [make_record("cublas", [], error="ValueError: boom")])
    assert cli.main(["compare", str(path), "--comparison", "per-group"]) == cli.EXIT_ERROR
    assert cli.main(["compare", str(path), "--comparison", "absolute"]) == cli.EXIT_ERROR


def test_compare_json_does_not_print_the_underlying_raw_record(tmp_path, capsys):
    # Every row compare.summarize/compare_a/compare_b2 returns carries its
    # own "_sample"/"_record" (the one real record a published table's
    # formatters read before scrubbing it) alongside "_collided_ids" --
    # internal bookkeeping for this module's own formatters, never part of
    # --json's own row shape (--json is one of this module's own "for this
    # run's own operator, not for publishing" formats, same as --format
    # text, so a first-class row key such as "run_id"/"run_ids" is
    # supposed to stay raw here; only the underscore-prefixed internal
    # keys, and the complete record nested under them, are not).
    from conftest import make_record

    path = tmp_path / "recs.jsonl"
    _write_jsonl(path, [make_record("cublas", [1.0], run_id="team-shadow-ops-raw-run")])
    assert cli.main(["compare", str(path), "--json"]) == cli.EXIT_OK
    out = capsys.readouterr().out
    for line in out.splitlines():
        row = json.loads(line)
        assert not any(key.startswith("_") for key in row), f"internal key leaked into --json: {row.keys()}"


def test_include_profile_is_rejected_for_per_group_and_absolute(tmp_path, capsys):
    from conftest import make_record

    path = tmp_path / "recs.jsonl"
    _write_jsonl(path, [make_record("cublas", [1.0, 1.0, 1.0])])
    for comparison in ("per-group", "absolute"):
        with pytest.raises(SystemExit):
            cli.main(["compare", str(path), "--comparison", comparison, "--include-profile"])
        assert "only applies to --comparison ratios" in capsys.readouterr().err
