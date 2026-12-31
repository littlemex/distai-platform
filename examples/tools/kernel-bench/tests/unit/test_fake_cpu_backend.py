"""End to end, with no GPU and no torch/triton installed at all (the same
guarantee ``tests/unit/test_core_imports.py`` checks statically): bench
against the fake CPU backend (``fake_cpu_backend``, a package outside
``kernel_bench`` entirely, registered here the same way a real plug-in
would be, through ``accelbench.backends``) produces real records, and
compare reads them back. ``migrate`` needs no backend at all (it only ever
reads already-written JSONL) and is covered on its own in
test_migrate.py."""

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


def test_bench_runs_on_the_fake_backend_with_no_torch_installed(tmp_path):
    out = tmp_path / "records.jsonl"
    status = cli.main(["bench", "--op", "gemm", "--backend", "cpu", "--shapes", "GS1", "--accuracy", "off",
                       "--rounds", "2", "--out", str(out), "--no-stdout"])
    assert status == cli.EXIT_OK
    lines = out.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    rec = json.loads(lines[0])
    assert rec["impl"] == "fake-plain"
    assert rec["accelerator"]["type"] == "cpu"
    assert rec["accelerator"]["details"]["details_schema"] == fake_cpu_backend.ACCELERATOR_DETAILS_SCHEMA
    assert rec["error"] is None
    assert rec["ms_median"] is not None


def test_compare_reads_back_what_bench_wrote_on_the_fake_backend(tmp_path, capsys):
    out = tmp_path / "records.jsonl"
    status = cli.main(["bench", "--op", "gemm", "--backend", "cpu", "--shapes", "GS1,GS2", "--accuracy", "off",
                       "--rounds", "2", "--out", str(out), "--no-stdout"])
    assert status == cli.EXIT_OK
    capsys.readouterr()
    status = cli.main(["compare", str(out), "--baseline", "fake-plain"])
    assert status == 0
    report = capsys.readouterr().out
    assert "fake-plain" in report


def test_list_shows_the_fake_backend_s_own_implementations(capsys):
    status = cli.main(["list", "--op", "gemm", "--backend", "cpu"])
    assert status == 0
    out = capsys.readouterr().out
    assert "implementations (cpu):" in out
    assert "fake-plain" in out
