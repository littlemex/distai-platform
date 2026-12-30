"""Shared setup for the kernel-bench CPU-only unit tests (issue #167).

Interface under test (``kernel_bench``, importable from the example root or
from the directory named by ``KERNEL_BENCH_PYTHONPATH``):

- ``kernel_bench.record``
  - ``FIELDS``: the top-level field names of a result record, a superset of
    ``EXPECTED_FIELDS`` below; ``new_record(**values)`` fills every field.
  - ``validate(record) -> list[str]``: the problems of a record, empty when
    it is valid; ``check(record)`` raises ``ValueError`` for an invalid one.
  - ``dumps(record) -> str``: one JSONL line; raises ``ValueError`` for a
    record that ``validate`` rejects.
- ``kernel_bench.schedule.schedule(impls, rounds)``: a list of ``rounds``
  orders, each a permutation of ``impls``.
- ``kernel_bench.shapes``
  - ``GEMM_TABLES["paper"]``: rows with ``id``, ``M``, ``N``, ``K``; GB1-GB16
    of the TLX paper Table 3.
  - ``ATTENTION_TABLES["paper"]``: rows with ``id``, ``B``, ``H``, ``S_q``,
    ``S_kv``, ``D``, ``phase`` and ``causal``; the paper's Table 6.
  - ``gemm_flops(M, N, K)``, ``attention_flops(B, H, S_q, S_kv, D, causal, phase)``.
- The modules listed in ``CPU_MODULES`` import neither torch nor triton.
- The measurement logic, tested with fakes (``test_measurement.py``,
  ``test_accuracy.py``, ``test_compare.py``, ``test_cli.py``):
  ``runner.warm_up_case``, ``impls.reset_autotuner``, ``timing.warmup``,
  ``timing.interleaved``, ``timing.launches_for``, ``timing.launch_bound``,
  ``accuracy._Acc.add_counts``, ``compare.summarize``, ``cli`` option
  handling, ``profile.profiler_args`` and ``profile.run`` with a fake
  ``subprocess.run``. ``make_record`` builds a valid record for them.
"""

import importlib
import os
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parents[2]
SEARCH_PATH = [p for p in (os.environ.get("KERNEL_BENCH_PYTHONPATH"), str(BASE_DIR)) if p]
for p in reversed(SEARCH_PATH):
    if p not in sys.path:
        sys.path.insert(0, p)

# Modules that import neither torch nor triton when loaded; the device code
# of the others is imported inside the functions that need it, so that the
# measurement logic can be tested here with fakes.
CPU_MODULES = ("record", "schedule", "shapes", "stats", "inputs", "compare", "third_party",
               "timing", "accuracy", "impls", "runner", "envinfo", "profile", "cli", "tuned_store", "clocks")

# The record fields issue #167 lists for every result, by their names in
# the record: top-level fields, and (field, key) for nested ones.
EXPECTED_FIELDS = (
    "run_id",
    "accelerator",
    "toolchain",
    "impl",
    "op",
    "shape",
    "dtype",
    "layout",
    "input",
    "config",
    "timing",
    "ms_median",
    "ms_p10",
    "ms_p90",
    "tflops",
    "accuracy",
    "error",
)
EXPECTED_NESTED = (
    ("accelerator", "type"),
    ("accelerator", "name"),
    ("accelerator", "driver"),
    ("toolchain", "packages"),
    ("input", "distribution"),
    ("timing", "method"),
)


def load(module):
    """Import kernel_bench.<module>, failing (not skipping) when it is missing."""
    try:
        return importlib.import_module(f"kernel_bench.{module}")
    except ImportError as e:
        pytest.fail(f"cannot import kernel_bench.{module} from {SEARCH_PATH}: {e}", pytrace=False)


@pytest.fixture
def valid_record():
    record = load("record")
    return record.new_record(
        run_id="20261225T000000Z-abcdef",
        mode="bench",
        replica=0,
        time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": "nvidia-gpu", "name": "NVIDIA B200", "driver": "595.112.07"},
        toolchain={"name": "upstream", "python": "3.12.3", "packages": {"torch": "2.16.0"}},
        impl="cublas",
        impl_source=None,
        op="gemm",
        shape={"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}},
        dtype="bf16",
        layout={"a": {"stored": "MK"}, "b": {"stored": "NK"}},
        input={"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0},
        config={"source": "library", "values": None},
        timing={"method": "events", "rounds": 3, "launches_per_round": 10, "ms_rounds": [1.2, 1.25, 1.3]},
        ms_median=1.25,
        ms_p10=1.21,
        ms_p90=1.29,
        flops=2 * 8192 * 8192 * 1024,
        flops_convention="2*M*N*K",
        tflops=110.0,
        accuracy={"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}},
        warmup={"calls": 10, "first_call_error": None},
        profile=None,
        error=None,
    )


def make_record(impl, rounds, run_id="run-1", replica=0, uuid="GPU-a", toolchain="upstream", mode="bench",
                accelerator_type="nvidia-gpu", accelerator_name="fake", op="gemm", accuracy=None,
                launch_bound=None, error=None, skipped=None):
    """A valid record of a GEMM on GS1 with the given per-round times
    (none for an error record)."""
    record, stats = load("record"), load("stats")
    values = dict(
        run_id=run_id, mode=mode, replica=replica, time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": accelerator_type, "name": accelerator_name, "driver": "0",
                     "uuid": uuid},
        toolchain={"name": toolchain, "python": "3.12", "packages": {}},
        impl=impl, op=op,
        shape={"id": "GS1", "table": "smoke", "dims": {"M": 1024, "N": 1024, "K": 1024}},
        dtype="bf16", layout={"b": {"stored": "NK"}},
        input={"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0},
        config={"source": "library", "values": None},
        timing={"method": "events", "rounds": len(rounds), "launches_per_round": 10, "ms_rounds": rounds,
                "launch_bound": launch_bound},
        flops=2 * 1024 ** 3, flops_convention="2*M*N*K", accuracy=accuracy, error=error, skipped=skipped,
    )
    if error is None and skipped is None:
        s = stats.summarize(rounds)
        values.update(ms_median=s["ms_median"], ms_p10=s["ms_p10"], ms_p90=s["ms_p90"],
                      tflops=2 * 1024 ** 3 / s["ms_median"] * 1e-9)
    r = record.new_record(**values)
    record.check(r)
    return r
