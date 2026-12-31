"""Command-line defaults that decide what is measured: the profiler, the
number of launches under Nsight Compute, and invalid arguments."""

import pytest

from conftest import load

cli = load("cli")
profile = load("backends.cuda.profile")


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


# -- replica, multi_rank, origin (RFC #169 section 14; review findings 10, 15, 3) --

def test_replica_defaults_to_zero_not_null(monkeypatch):
    # Review finding 15: a non-null default -- record_id embeds replica
    # positionally, and None would otherwise appear in it as "None".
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
    # Review finding 15: ACCELBENCH_REPLICA (section 14) was accepted by
    # ids.env_run_identity but never actually read by the CLI, only
    # Kubernetes' own JOB_COMPLETION_INDEX was.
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
    # Review finding 13, round 2: os.environ.get(ENV_REPLICA, "").lstrip("-")
    # .isdigit() stripped the leading minus away before checking digits, so
    # ACCELBENCH_REPLICA=-1 passed the check and was accepted as -1.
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


def test_multi_rank_without_a_shared_run_id_is_an_argument_error(monkeypatch):
    # Review finding 10: "a multi-rank run without a shared ID is an
    # error" (RFC #169 section 14) -- multi_rank was hard-coded False, so
    # every rank silently generated its own run_id instead.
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
    # Review finding 3: --origin on a multi-case run used to be ignored
    # with a warning; it now raises, the same as any other
    # self-contradictory identity (RunIdentityError).
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    with pytest.raises(SystemExit) as e:
        finish(["bench", "--op", "gemm", "--shapes", "GS1,GS2", "--origin", "wl-1"])
    assert e.value.code == 2


def test_profile_forwards_origin_to_the_child(monkeypatch):
    # Review finding 4: the profiled child used to get --run-id and
    # --attempt but not --origin, so the child's own records never
    # carried it.
    monkeypatch.delenv("ACCELBENCH_RUN_ID", raising=False)
    opts = finish(PROFILE + ["--origin", "wl-1"])
    args = profile.child_args(opts, "/tmp/child.jsonl")
    assert "--origin" in args and args[args.index("--origin") + 1] == "wl-1"


def test_run_id_flag_wins_through_the_cli_even_when_the_environment_is_malformed(monkeypatch):
    # Review finding 1, round 2: --run-id already won inside resolve_run_id
    # (finding 11, round 1), but _finish_case_opts then called
    # ids.resolve_origin separately, with no --origin of its own, and that
    # second call read the same malformed ACCELBENCH_RUN_ID from the real
    # environment and raised before ever reaching the origin_warning print
    # below -- the CLI exited 2 even though a valid --run-id was given.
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
