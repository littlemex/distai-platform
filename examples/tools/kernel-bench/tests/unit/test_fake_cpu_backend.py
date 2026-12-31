"""End to end, with no GPU and no torch/triton installed at all (the same
guarantee ``tests/unit/test_core_imports.py`` checks statically): bench
against the fake CPU backend (``fake_cpu_backend``, a package outside
``kernel_bench`` entirely, registered here the same way a real plug-in
would be, through ``accelbench.backends``) produces real records, and
compare reads them back. ``migrate`` needs no backend at all (it only ever
reads already-written JSONL) and is covered on its own in
test_migrate.py.

Review finding 13: the fake backend now has three gemm implementations
(not one) -- a plain one, a tunable one with a non-Triton autotuner, and
one that fails mid-run, not at warm-up -- plus a real (if synthetic)
accuracy check, so this file exercises the tuning, mid-run-failure and
accuracy plug-in points through the real engine, not only through
``test_measurement.py``'s narrower, more isolated fakes. The last test,
``test_discovery_through_a_real_entry_points_txt``, proves the backend is
found through a genuine ``importlib.metadata`` entry point with no
monkeypatch at all, the same as a real plug-in distributed on its own
would be found after RFC #169 section 13 step 7."""

import dataclasses
import importlib.metadata
import json

import fake_cpu_backend
import pytest

from conftest import load

cli = load("cli")


class _FakeEntryPoint:
    name = "cpu"

    @staticmethod
    def load():
        return fake_cpu_backend.BACKEND


@pytest.fixture(autouse=True)
def _register_fake_backend(monkeypatch):
    def fake_entry_points(group=None):
        assert group == "accelbench.backends"
        return [_FakeEntryPoint]

    monkeypatch.setattr(importlib.metadata, "entry_points", fake_entry_points)


def _run(tmp_path, *extra):
    out = tmp_path / "records.jsonl"
    status = cli.main(["bench", "--op", "gemm", "--backend", "cpu", "--shapes", "GS1", "--accuracy", "off",
                       "--rounds", "2", "--out", str(out), "--no-stdout", *extra])
    lines = out.read_text(encoding="utf-8").splitlines()
    return status, [json.loads(line) for line in lines]


def test_bench_runs_every_implementation_of_the_fake_backend_with_no_torch_installed(tmp_path):
    status, recs = _run(tmp_path)
    # Three gemm implementations now (review finding 13): the plain one,
    # the tunable one and the one that fails mid-run -- the status
    # reflects the one genuine failure among them.
    assert status == cli.EXIT_ERROR == 1
    by_impl = {r["impl"]: r for r in recs}
    assert set(by_impl) == {"fake-plain", "fake-tunable", "fake-flaky"}
    for name in ("fake-plain", "fake-tunable"):
        assert by_impl[name]["error"] is None
        assert by_impl[name]["ms_median"] is not None
    assert by_impl["fake-plain"]["accelerator"]["type"] == "cpu"
    assert by_impl["fake-plain"]["accelerator"]["details"]["details_schema"] == \
        fake_cpu_backend.ACCELERATOR_DETAILS_SCHEMA


def test_the_tunable_implementation_actually_tunes(tmp_path):
    status, recs = _run(tmp_path, "--impl", "fake-tunable")
    assert status == cli.EXIT_OK
    (rec,) = recs
    assert rec["config"]["source"] == "autotune"
    assert rec["config"]["values"]["block"] in (16, 32)


def test_the_flaky_implementation_fails_in_the_interleaved_rounds_not_at_warm_up(tmp_path):
    # Review finding 13: a mid-run failure through the real engine, not a
    # warm-up failure -- FakeFlaky.FAIL_AFTER (10) matches the CLI's own
    # default --warmup, so every warm-up call succeeds and only the
    # interleaved rounds see it fail.
    status, recs = _run(tmp_path, "--impl", "fake-flaky")
    assert status == cli.EXIT_ERROR == 1
    (rec,) = recs
    assert rec["error"] is not None
    assert rec["warmup"]["first_call_error"] is None
    assert rec["skipped"] is None


def test_a_mid_run_failure_in_one_implementation_is_reflected_for_every_implementation_of_the_case(tmp_path):
    # Review finding 10: order.balanced comes from what actually ran
    # (executed_order), which fake-flaky's failure shortens -- and that is
    # recorded on every surviving implementation of the same case, not
    # only on fake-flaky's own record.
    status, recs = _run(tmp_path)
    assert status == cli.EXIT_ERROR
    by_impl = {r["impl"]: r for r in recs}
    for name in ("fake-plain", "fake-tunable", "fake-flaky"):
        assert by_impl[name]["timing"]["order"]["balanced"] is False


def test_accuracy_check_compares_every_implementation_against_a_real_independent_reference(tmp_path):
    # Review finding 13: accuracy_check is a real check (the same digest
    # formula computed directly from the case, never from an
    # implementation's own call()), not a backend that silently declines
    # every accuracy check.
    status, recs = _run(tmp_path, "--impl", "fake-plain,fake-tunable", "--accuracy", "fp64")
    assert status == cli.EXIT_OK
    for rec in recs:
        assert rec["accuracy"]["reference"] == "fake-cpu-digest"
        assert rec["accuracy"]["error"] is None
        assert rec["accuracy"]["outputs"]["out"]["max_abs"] == 0.0


def test_compare_reads_back_what_bench_wrote_on_the_fake_backend(tmp_path, capsys):
    # Only fake-plain/fake-tunable here, not fake-flaky: this test is about
    # compare reading bench's own output back, not about a mid-run failure
    # (covered by test_the_flaky_implementation_... above), and fake-flaky's
    # deliberate error would otherwise make compare's own exit status
    # non-zero for an unrelated reason.
    _run(tmp_path, "--shapes", "GS1,GS2", "--impl", "fake-plain,fake-tunable")
    out = tmp_path / "records.jsonl"
    capsys.readouterr()
    status = cli.main(["compare", str(out), "--baseline", "fake-plain"])
    assert status == 0
    report = capsys.readouterr().out
    assert "fake-plain" in report
    assert "fake-tunable" in report


def test_a_backend_with_no_accuracy_check_still_exits_clean(tmp_path, monkeypatch):
    """Review finding 6, round 2 (second strict round): a case this
    backend cannot check at all (``accuracy_check(op)`` returns None) is
    not a failure, end to end through the real CLI exit-status logic
    (``record.has_error``, ``cli.EXIT_ERROR``) -- the README's rule that a
    *failed* check gives exit status 1 does not apply to one that was
    never run."""
    # Backend is a frozen dataclass; swap the module's own BACKEND for one
    # with no accuracy check, rather than mutating the real one in place.
    no_accuracy_backend = dataclasses.replace(fake_cpu_backend.BACKEND, accuracy_check=lambda op: None)
    monkeypatch.setattr(fake_cpu_backend, "BACKEND", no_accuracy_backend)
    status, recs = _run(tmp_path, "--impl", "fake-plain", "--accuracy", "fp64")
    assert status == cli.EXIT_OK
    for rec in recs:
        assert rec["accuracy"]["error"] is None
        assert rec["accuracy"]["unsupported"] == "not supported by this backend"


def test_a_suite_rows_own_origin_reaches_the_record_with_no_origin_flag(tmp_path, monkeypatch):
    """review finding 1, round 2 ("suite file -> resolve() -> run() ->
    record['origin']", still untested after the hashability fix): a real
    row carrying its own ``origin`` (the shape a suite file produces, RFC
    #169 section 13 step 4) must end up as that case's record['origin'],
    through ``shapes.resolve`` and ``runner.Context._origin_for``, with no
    ``--origin`` flag on the command line at all."""
    shapes = load("shapes")
    origin_row = shapes.GemmShape("origin-row", 1024, 1024, 1024, "smoke",
                                   origin={"run_id": "train-1", "step": 1200})
    monkeypatch.setitem(shapes.GEMM_TABLES, "smoke", list(shapes.GEMM_TABLES["smoke"]) + [origin_row])

    status, recs = _run(tmp_path, "--shapes", "origin-row", "--impl", "fake-plain")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "train-1", "step": 1200}


def test_the_origin_flag_overrides_a_suite_rows_own_origin(tmp_path, monkeypatch):
    """Same row as above, but ``--origin`` is also given: review finding 1,
    round 2's own fix comment says ``--origin`` always wins over a suite
    entry's own origin (``runner.Context._origin_for``) -- this is the
    untested precedence the finding named."""
    shapes = load("shapes")
    origin_row = shapes.GemmShape("origin-row-2", 1024, 1024, 1024, "smoke",
                                   origin={"run_id": "train-1", "step": 1200})
    monkeypatch.setitem(shapes.GEMM_TABLES, "smoke", list(shapes.GEMM_TABLES["smoke"]) + [origin_row])

    status, recs = _run(tmp_path, "--shapes", "origin-row-2", "--impl", "fake-plain", "--origin", "cli-wins")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "cli-wins"}


def test_list_shows_every_implementation_of_the_fake_backend(capsys):
    status = cli.main(["list", "--op", "gemm", "--backend", "cpu"])
    assert status == 0
    out = capsys.readouterr().out
    assert "implementations (cpu):" in out
    for name in ("fake-plain", "fake-tunable", "fake-flaky"):
        assert name in out


def test_discovery_through_a_real_entry_points_txt(tmp_path, monkeypatch):
    """The whole point of an entry point group (RFC #169 section 13 step
    7, review finding 13's "ideally genuine entry_points.txt"): a backend
    found by ``importlib.metadata`` itself, from a real ``entry_points.txt``
    on a real ``.dist-info``, with no monkeypatch of ``entry_points`` at
    all -- unlike every other test in this file, which stubs discovery for
    speed. ``fake_cpu_backend`` is already importable (this test file's own
    directory is on ``sys.path``); this ``.dist-info`` only adds the
    metadata that makes ``importlib.metadata.entry_points(group=...)``
    name it for real. The autouse fixture's monkeypatch of ``entry_points``
    (every other test in this file) is undone first."""
    from conftest import load

    monkeypatch.undo()  # drop the autouse fixture's fake entry_points() for this one test
    backend_mod = load("backend")

    dist_info = tmp_path / "fake_cpu_backend_dist-0.0.0.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: fake-cpu-backend-dist\nVersion: 0.0.0\n",
                                        encoding="utf-8")
    (dist_info / "entry_points.txt").write_text(
        "[accelbench.backends]\ncpu = fake_cpu_backend:BACKEND\n", encoding="utf-8")

    monkeypatch.syspath_prepend(str(tmp_path))

    backend = backend_mod.get_backend("cpu")
    assert backend.name == "cpu"
    assert backend is fake_cpu_backend.BACKEND
