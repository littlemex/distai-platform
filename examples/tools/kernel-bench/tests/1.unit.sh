#!/usr/bin/env bash
# CPU-only unit tests for examples/tools/kernel-bench (issue #167): the
# result record, the round order, the shape tables, the FLOP counts, and the
# measurement logic (configuration capture, autotuner reset, warm-up retry,
# interleaving, launches per measurement, accuracy statistics, compare) with
# fake implementations and timers. No AWS credentials, no cluster, no GPU
# and no torch (the interface the tests assume is listed in
# tests/unit/conftest.py).
#
# Needs Linux or macOS with bash and uv; run from anywhere:
#   bash examples/tools/kernel-bench/tests/1.unit.sh
# KERNEL_BENCH_PYTHONPATH may name the directory that contains the
# kernel_bench package if it is not the example root.
set -euo pipefail

BASE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${BASE_DIR}"

if ! command -v uv >/dev/null 2>&1; then
    echo "FAIL: uv not installed"
    exit 1
fi

echo "[kernel-bench unit tests] python: $(python3 --version)"
uv run -q --no-project --with pytest==8.3.4 python -m pytest tests/unit -v
