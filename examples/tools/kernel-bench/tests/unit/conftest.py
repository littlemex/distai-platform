"""Shared setup for the kernel-bench CPU-only unit tests (issue #167).

Interface assumed by these tests (written from the issue, not from the
implementation; the orchestrator reconciles any difference in names):

- A package ``kbench`` importable from the example root, from ``src/``, or
  from the directory named by ``KBENCH_PYTHONPATH``.
- ``kbench.record``
  - ``REQUIRED_FIELDS``: the field names every result record carries,
    a superset of ``EXPECTED_FIELDS`` below.
  - ``validate(record: dict) -> None``: raises ``ValueError`` (or a
    subclass) for an invalid record.
  - ``dumps(record: dict) -> str``: one JSONL line (no newline inside),
    validating first.
- ``kbench.schedule.interleave(impls, rounds)``: a list of ``rounds``
  orders, each a permutation of ``impls``.
- ``kbench.shapes``
  - ``GEMM_SHAPES``: mapping of name to ``(M, N, K)``; holds GB1-GB16 of
    the TLX paper Table 3.
  - ``ATTENTION_SHAPES``: the attention table of the paper, a mapping or a
    sequence whose entries are ``(B, H, S, D)`` tuples or objects/mappings
    with ``B``, ``H``, ``S``, ``D``.
- ``kbench.flops``
  - ``gemm_flops(M, N, K)``
  - ``attention_flops(B, H, S, D, causal=False, backward=False)``
- None of these four modules imports torch or triton at import time.
"""

import importlib
import os
import sys
from pathlib import Path

import pytest

BASE_DIR = Path(__file__).resolve().parents[2]
SEARCH_PATH = [p for p in (os.environ.get("KBENCH_PYTHONPATH"), str(BASE_DIR / "src"), str(BASE_DIR)) if p]
for p in reversed(SEARCH_PATH):
    if p not in sys.path:
        sys.path.insert(0, p)

# The record fields issue #167 lists for every result.
EXPECTED_FIELDS = (
    "run_id",
    "gpu",
    "driver",
    "versions",
    "impl",
    "shape",
    "layout",
    "config",
    "ms",
    "tflops",
    "error",
    "input_dist",
    "timing_method",
)


def load(module):
    """Import kbench.<module>, failing (not skipping) when it is missing."""
    try:
        return importlib.import_module(f"kbench.{module}")
    except ImportError as e:
        pytest.fail(f"cannot import kbench.{module} from {SEARCH_PATH}: {e}", pytrace=False)


@pytest.fixture
def valid_record():
    return {
        "run_id": "20261225T000000-test",
        "gpu": "NVIDIA B200",
        "driver": "595.112.07",
        "versions": {"torch": "2.16.0+cu132"},
        "impl": "cublas",
        "shape": {"M": 8192, "N": 8192, "K": 1024},
        "layout": "row-major",
        "config": {"source": "heuristic"},
        "ms": 1.25,
        "tflops": 1400.0,
        "error": 1.5e-4,
        "input_dist": "normal(0,1)",
        "timing_method": "interleaved-warm",
    }
