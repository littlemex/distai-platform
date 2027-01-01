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
  ``impls``/``triton_kernels``/``envinfo``/``clocks``/``accuracy``/
  ``profile``/``backends.cuda.inputs`` live under
  ``kernel_bench.backends.cuda`` (the core/backend split moved the files,
  not just the import graph), named here by their dotted path under that
  package.
- The measurement logic, tested with fakes (``test_measurement.py``,
  ``test_accuracy.py``, ``test_compare.py``, ``test_cli.py``):
  ``runner.warm_up_case``, ``ctx.backend.tuning`` (a stub ``Backend``, not
  ``impls`` directly any more), ``timing.warmup``, ``timing.interleaved``,
  ``timing.launches_for``, ``timing.launch_bound``,
  ``backends.cuda.accuracy._Acc.add_counts``, ``compare.summarize``,
  ``cli`` option handling, ``backends.cuda.profile.profiler_args`` and
  ``.run`` with a fake ``subprocess.run``. ``make_record`` builds a valid
  record for them.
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
# measurement logic can be tested here with fakes. Dotted relative to
# "kernel_bench." (test_cpu_only.py does the importlib.import_module
# itself): the cuda-only ones live under "backends.cuda", including the
# package's own __init__ ("backends.cuda" itself), which imports none of
# torch/triton/pynvml at module level
# even though it assembles the whole CUDA Backend. "backends.cuda.
# triton_kernels" is deliberately not listed: it imports torch at module
# level (its @triton.jit kernels need both eagerly), same as before the
# move -- only the files that were always lazy about the device are here.
CPU_MODULES = ("record", "schedule", "shapes", "stats", "inputs", "compare", "third_party",
               "timing", "runner", "cli", "tuned_store",
               "ids", "migrate", "implementation", "backend", "sink", "suites",
               "backends", "backends.cuda", "backends.cuda.accuracy", "backends.cuda.impls",
               "backends.cuda.envinfo", "backends.cuda.profile",
               "backends.cuda.clocks", "backends.cuda.inputs", "export")

# The record fields RFC #169 (accelbench/v1alpha1) requires for every
# result, by their names in the record: top-level fields, and (field, key)
# for nested ones.
EXPECTED_FIELDS = (
    "run_id",
    "record_id",
    "attempt",
    "interleave_group_id",
    "accelerator",
    "toolchain",
    "impl",
    "op",
    "shape",
    "shape_key",
    "case_id",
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
    "clock_policy",
    "error",
)
EXPECTED_NESTED = (
    ("accelerator", "type"),
    ("accelerator", "name"),
    ("accelerator", "driver"),
    ("accelerator", "index"),
    ("toolchain", "versions"),
    ("input", "distribution"),
    ("timing", "method"),
    ("timing", "method_version"),
    ("clock_policy", "mode"),
)


def load(module):
    """Import kernel_bench.<module>, failing (not skipping) when it is missing."""
    try:
        return importlib.import_module(f"kernel_bench.{module}")
    except ImportError as e:
        pytest.fail(f"cannot import kernel_bench.{module} from {SEARCH_PATH}: {e}", pytrace=False)


def _order(impl_names, rounds):
    schedule = load("schedule")
    return schedule.order_record(impl_names, max(rounds, 1))


@pytest.fixture
def valid_record():
    record = load("record")
    op, dtype = "gemm", "bf16"
    shape = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    dist_input = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    return record.new_record(
        record_id="20261225T000000Z-abcdef/0/attempt-1/0",
        run_id="20261225T000000Z-abcdef",
        replica=0,
        attempt="attempt-1",
        interleave_group_id="ig-1",
        mode="bench",
        time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": "nvidia-gpu", "name": "NVIDIA B200", "driver": "595.112.07", "index": 0,
                     "details": {"uuid": "GPU-b200", "details_schema": "cuda-accelerator/1"}},
        toolchain={"name": "upstream", "versions": {"torch": "2.16.0"},
                  "details": {"python": "3.12.3", "details_schema": "cuda-toolchain/1"}},
        impl="cublas",
        impl_source=None,
        op=op,
        shape=shape,
        shape_key=record.compute_shape_key(op, shape, dtype, layout),
        case_id=record.compute_case_id(op, shape, dtype, layout, dist_input),
        dtype=dtype,
        layout=layout,
        input=dist_input,
        suite=None,
        config={"source": "library", "values": None},
        implementation={"provenance": None},
        timing={
            "method": "events", "method_version": "1", "interleaved": True,
            "rounds_requested": 3, "rounds": 3,
            "rounds_completed": 3, "launches_per_round": 10, "warmup_calls": 10,
            # 0, not one per round: this case has only one implementation
            # (cublas) to begin with, and timing.interleaved skips the
            # round-start discard entirely in that case (round-3 item 11;
            # there is no *other* implementation's residual state to guard
            # against) -- it cannot be a non-zero count the engine would
            # never actually produce for a single-implementation run.
            "discarded_calls": 0,
            "l2": "warm: the same inputs back to back, L2 not cleared",
            "order": _order(["cublas"], 3),
            "ms_rounds": [1.2, 1.25, 1.3], "ms_min": 1.2, "ms_max": 1.3,
            "cpu_issue_ms_rounds": None, "launch_bound": None, "sm_clock": None,
        },
        ms_median=1.25,
        ms_p10=1.21,
        ms_p90=1.29,
        flops=2 * 8192 * 8192 * 1024,
        flops_convention="2*M*N*K",
        tflops=110.0,
        accuracy={"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}},
        warmup={"calls": 10, "first_call_error": None},
        clock_policy={"mode": "unknown", "set_by": None, "evidence": [], "requested": [], "limits": []},
        telemetry=None,
        window=[],
        profile=None,
        artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None,
        error=None,
        skipped=None,
    )


def make_record(impl, rounds, run_id="run-1", replica=0, uuid="GPU-a", toolchain="upstream", mode="bench",
                accelerator_type="nvidia-gpu", accelerator_name="fake", op="gemm", accuracy=None,
                launch_bound=None, error=None, skipped=None, attempt="attempt-1", interleave_group_id=None):
    """A valid record of a GEMM on GS1 with the given per-round times
    (none for an error record)."""
    record, stats, ids_mod = load("record"), load("stats"), load("ids")
    shape = {"id": "GS1", "table": "smoke", "dims": {"M": 1024, "N": 1024, "K": 1024}}
    dtype = "bf16"
    layout = {"b": {"stored": "NK"}}
    dist_input = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    group = interleave_group_id or f"ig-{run_id}-{replica}-{uuid}-{toolchain}-{mode}"
    values = dict(
        record_id=ids_mod.record_id(run_id, replica, attempt, 0),
        run_id=run_id, mode=mode, replica=replica, attempt=attempt, interleave_group_id=group,
        time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": accelerator_type, "name": accelerator_name, "driver": "0", "index": 0,
                     "details": {"uuid": uuid, "details_schema": "cuda-accelerator/1"}},
        toolchain={"name": toolchain, "versions": {},
                  "details": {"python": "3.12", "details_schema": "cuda-toolchain/1"}},
        impl=impl, impl_source=None, op=op,
        shape=shape,
        shape_key=record.compute_shape_key(op, shape, dtype, layout),
        case_id=record.compute_case_id(op, shape, dtype, layout, dist_input),
        dtype=dtype, layout=layout, input=dist_input, suite=None,
        config={"source": "library", "values": None},
        implementation={"provenance": None},
        timing={
            # "rounds" is the rounded-up round count that actually ran
            # (runner.py always sets both "rounds_requested" and "rounds"
            # to >= 1 by construction, even when an error or skip meant 0
            # rounds completed -- "rounds_completed" is the one that can
            # be 0, schema minimum 0). The schema's own "minimum" on
            # "rounds" is enforced, so this fixture must keep it >= 1 even
            # for an error/skipped record (len(rounds) == 0). "rounds" and
            # "rounds_requested" are separate fields (the originally
            # requested count and the rounded one that ran); this fixture
            # has no rounding of its own to show, so both fields share the
            # same value.
            "method": "events", "method_version": "1", "interleaved": True,
            "rounds_requested": max(len(rounds), 1), "rounds": max(len(rounds), 1),
            "rounds_completed": len(rounds), "launches_per_round": 10, "warmup_calls": 10,
            # 0, not len(rounds): this fixture always builds a single-
            # implementation record (_order([impl], ...) above takes one
            # name), and timing.interleaved skips the round-start discard
            # entirely in that case (round-3 item 11) -- len(rounds) was
            # never what the real engine would have produced here, only
            # what an older version of timing.interleaved (one discard
            # per round, with no single-implementation exception) would
            # have.
            "discarded_calls": 0,
            "l2": "warm: the same inputs back to back, L2 not cleared",
            "order": _order([impl], len(rounds)),
            "ms_rounds": rounds, "ms_min": None, "ms_max": None,
            "cpu_issue_ms_rounds": None, "launch_bound": launch_bound, "sm_clock": None,
        },
        flops=2 * 1024 ** 3, flops_convention="2*M*N*K",
        ms_median=None, ms_p10=None, ms_p90=None, tflops=None,
        accuracy=accuracy, warmup=None,
        clock_policy={"mode": "unknown", "set_by": None, "evidence": [], "requested": [], "limits": []},
        telemetry=None, window=[], profile=None, artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=error, skipped=skipped,
    )
    if error is None and skipped is None:
        s = stats.summarize(rounds)
        values["timing"]["ms_min"], values["timing"]["ms_max"] = s["ms_min"], s["ms_max"]
        values.update(ms_median=s["ms_median"], ms_p10=s["ms_p10"], ms_p90=s["ms_p90"],
                      tflops=2 * 1024 ** 3 / s["ms_median"] * 1e-9)
    r = record.new_record(**values)
    record.check(r)
    return r
