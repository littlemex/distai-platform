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
