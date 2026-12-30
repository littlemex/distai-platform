"""Command-line defaults that decide what is measured: the profiler, the
number of launches under Nsight Compute, and invalid arguments."""

import pytest

from conftest import load

cli = load("cli")
profile = load("profile")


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


def test_unknown_implementation_is_an_argument_error():
    with pytest.raises(SystemExit) as e:
        cli.main(["bench", "--op", "gemm", "--impl", "cublas,no-such-impl", "--shapes", "GS1"])
    assert e.value.code == 2


def test_there_is_no_backend_option_without_a_second_backend():
    with pytest.raises(SystemExit) as e:
        cli.parser().parse_args(["bench", "--op", "gemm", "--backend", "cuda"])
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
    assert rec["profile"]["report_sha256"]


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
    assert rec["profile"]["report"].endswith(ext)
    assert rec["profile"]["report_bytes"] == len(b"report")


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
