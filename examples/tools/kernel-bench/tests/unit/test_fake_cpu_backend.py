"""End to end, with no GPU and no torch/triton installed at all (the same
guarantee ``tests/unit/test_core_imports.py`` checks statically): bench
against the fake CPU backend (``fake_cpu_backend``, a package outside
``kernel_bench`` entirely, registered here the same way a real plug-in
would be, through ``accelbench.backends``) produces real records, and
compare reads them back. ``migrate`` needs no backend at all (it only ever
reads already-written JSONL) and is covered on its own in
test_migrate.py.

The fake backend has three gemm implementations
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
import os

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
    # Three gemm implementations: the plain one,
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


def test_tune_with_save_tuned_configs_actually_writes_a_usable_store_entry(tmp_path):
    """round-3 item 12: a previous response, defending finding 6, claimed
    an end-to-end test showed "a tuned config still saved" -- citing a
    ``bench`` run of ``fake-plain``, which is not tunable at all, and
    touches no store whatsoever. This is the real thing: ``tune``, with
    ``--save-tuned-configs``, against ``fake-tunable`` (the one
    implementation here with an autotuner), and no accuracy check
    (tuning never needs one) -- then the store file itself, read back
    directly from disk (``tuned_store.path_for``), proves the entry
    ``runner.py``'s own ``_save_tuned_config`` wrote is the exact config
    ``fake-tunable`` picked, not merely that the CLI exited clean."""
    tuned_store = load("tuned_store")
    store_dir = tmp_path / "store"
    out = tmp_path / "records.jsonl"
    status = cli.main(["tune", "--op", "gemm", "--backend", "cpu", "--shapes", "GS1", "--impl", "fake-tunable",
                       "--accuracy", "off", "--rounds", "2", "--out", str(out), "--no-stdout",
                       "--save-tuned-configs", str(store_dir)])
    assert status == cli.EXIT_OK
    recs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    (rec,) = recs
    assert rec["config"]["source"] == "autotune"
    assert rec["config"]["values"]["block"] in (16, 32)

    store_path = tuned_store.path_for(str(store_dir), "gemm", "fake-tunable", rec["accelerator"]["name"],
                                      rec["toolchain"]["name"])
    assert os.path.exists(store_path), store_path
    with open(store_path, encoding="utf-8") as f:
        entries = json.load(f)["entries"]
    assert len(entries) == 1
    (entry,) = entries.values()
    assert entry["config"] == rec["config"]["values"]
    assert entry["shape"] == rec["shape"]
    assert entry["dtype"] == rec["dtype"]


def test_the_flaky_implementation_fails_in_the_interleaved_rounds_not_at_warm_up(tmp_path):
    # A mid-run failure through the real engine, not a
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
    # order.balanced comes from what actually ran
    # (executed_order), which fake-flaky's failure shortens -- and that is
    # recorded on every surviving implementation of the same case, not
    # only on fake-flaky's own record.
    status, recs = _run(tmp_path)
    assert status == cli.EXIT_ERROR
    by_impl = {r["impl"]: r for r in recs}
    for name in ("fake-plain", "fake-tunable", "fake-flaky"):
        assert by_impl[name]["timing"]["order"]["balanced"] is False


def test_accuracy_check_compares_every_implementation_against_a_real_independent_reference(tmp_path):
    # accuracy_check is a real check (the same digest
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
    """A case this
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


def _write_extra_suite(tmp_path, monkeypatch, op, table, rows, source=None):
    """A real suite file, read through ``suites.py``'s own file-reading and
    validation path (``KERNEL_BENCH_EXTRA_SUITES``) -- not a
    ``GemmShape``/``AttentionShape`` built by hand and spliced directly
    into ``shapes.GEMM_TABLES``/``ATTENTION_TABLES``, which would still
    pass every test below even if ``suites.gemm_tables``/
    ``attention_tables`` dropped ``origin=row.get("origin")`` entirely, or
    ``shapes.resolve`` dropped ``row.origin`` when it rebuilds an
    attention row (round-3 item 9)."""
    suites = load("suites")
    shapes = load("shapes")
    extra_dir = tmp_path / "extra_suites"
    extra_dir.mkdir(exist_ok=True)
    data = {"schema": "accelbench/suite/v1alpha1", "op": op, "table": table, "source": source, "rows": rows}
    (extra_dir / f"{op}-{table}.json").write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(extra_dir))
    monkeypatch.setattr(suites, "_LOADED", None)
    monkeypatch.setattr(shapes, "_GEMM_TABLES_CACHE", None)
    monkeypatch.setattr(shapes, "_ATTENTION_TABLES_CACHE", None)


def test_a_suite_files_own_origin_reaches_the_gemm_record_with_no_origin_flag(tmp_path, monkeypatch):
    """A row from a real suite file, loaded through ``KERNEL_BENCH_EXTRA_SUITES``,
    carrying its own ``origin`` (RFC #169 section 13 step 4) must end up
    as that case's ``record['origin']``, through ``suites.gemm_tables``,
    ``shapes.resolve`` and ``runner.Context._origin_for``, with no
    ``--origin`` flag on the command line at all."""
    _write_extra_suite(tmp_path, monkeypatch, "gemm", "origintest", [
        {"id": "GOT1", "M": 1024, "N": 1024, "K": 1024, "origin": {"run_id": "train-1", "step": 1200}},
    ])
    status, recs = _run(tmp_path, "--shapes", "GOT1", "--impl", "fake-plain")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "train-1", "step": 1200}


def test_a_suite_files_own_origin_reaches_the_attention_record_too(tmp_path, monkeypatch):
    """The same guarantee, for attention: ``shapes.resolve`` rebuilds an
    attention row through a different path than gemm's
    (``attention_tables``/``AttentionShape``), with its own chance to drop
    ``row.origin`` along the way."""
    _write_extra_suite(tmp_path, monkeypatch, "attention", "origintest", [
        {"id": "AOT1", "B": 2, "H": 16, "S_q": 1024, "S_kv": 1024, "D": 128,
         "origin": {"run_id": "train-2", "step": 7}},
    ])
    status, recs = _run(tmp_path, "--op", "attention", "--shapes", "AOT1", "--impl", "fake-plain")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "train-2", "step": 7}


def test_the_origin_flag_overrides_a_suite_files_own_origin(tmp_path, monkeypatch):
    """Same real suite row as above, but ``--origin`` is also given:
    ``--origin`` always wins over a suite entry's own origin
    (``runner.Context._origin_for``)."""
    _write_extra_suite(tmp_path, monkeypatch, "gemm", "origintest", [
        {"id": "GOT2", "M": 1024, "N": 1024, "K": 1024, "origin": {"run_id": "train-1", "step": 1200}},
    ])
    status, recs = _run(tmp_path, "--shapes", "GOT2", "--impl", "fake-plain", "--origin", "cli-wins")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "cli-wins"}


def test_a_suite_files_own_origin_outranks_an_inherited_environment_origin(tmp_path, monkeypatch):
    """The precedence the response claimed was covered but no test ever
    set the environment for (round-3 item 9): with no ``--origin`` flag,
    an inherited ``ACCELBENCH_ORIGIN_RUN_ID`` must not outrank the suite
    row's own origin -- ``ids.resolve_origin``'s own docstring orders
    "--origin, then a suite entry's own origin, then
    ACCELBENCH_ORIGIN_RUN_ID", and ``runner.Context._origin_for`` is what
    actually applies that order once a shape is in hand."""
    ids = load("ids")
    _write_extra_suite(tmp_path, monkeypatch, "gemm", "origintest", [
        {"id": "GOT3", "M": 1024, "N": 1024, "K": 1024, "origin": {"run_id": "suite-wins"}},
    ])
    monkeypatch.setenv(ids.ENV_ORIGIN_RUN_ID, "env-loses")
    status, recs = _run(tmp_path, "--shapes", "GOT3", "--impl", "fake-plain")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "suite-wins"}


def test_an_inherited_environment_origin_is_used_when_the_shape_has_none(tmp_path, monkeypatch):
    """The other half of the same precedence: a plain row with no origin
    of its own falls through to the inherited ``ACCELBENCH_ORIGIN_RUN_ID``,
    not to ``None`` -- the environment is a real fallback, not dead code
    this check only ever disables."""
    ids = load("ids")
    _write_extra_suite(tmp_path, monkeypatch, "gemm", "origintest", [
        {"id": "GOT4", "M": 1024, "N": 1024, "K": 1024},
    ])
    monkeypatch.setenv(ids.ENV_ORIGIN_RUN_ID, "env-used")
    status, recs = _run(tmp_path, "--shapes", "GOT4", "--impl", "fake-plain")
    assert status == cli.EXIT_OK
    assert recs
    for rec in recs:
        assert rec["origin"] == {"run_id": "env-used"}


def test_list_shows_every_implementation_of_the_fake_backend(capsys):
    status = cli.main(["list", "--op", "gemm", "--backend", "cpu"])
    assert status == 0
    out = capsys.readouterr().out
    assert "implementations (cpu):" in out
    for name in ("fake-plain", "fake-tunable", "fake-flaky"):
        assert name in out


def test_discovery_through_a_real_entry_points_txt(tmp_path, monkeypatch):
    """The whole point of an entry point group (RFC #169 section 13 step
    7): a backend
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
