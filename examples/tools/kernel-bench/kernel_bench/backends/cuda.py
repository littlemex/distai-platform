"""The ``cuda`` backend (RFC #169 sections 1 and 3): everything the engine
(``runner.py``) needs that is specific to an NVIDIA GPU through PyTorch and
Triton -- the device object, the two timers, the GEMM/attention case
factory, accuracy checking, NVTX and Nsight profiling. Every function here
that touches the device imports ``torch``/``triton`` lazily, inside itself,
so importing this module on a machine with neither installed still
succeeds (it is only ever imported lazily, from ``backend.get_backend``);
calling into it is what needs the device.

``REGISTRY``/``for_op``/``by_name`` and every concrete ``Impl`` (``impls.py``)
and the Triton kernels they wrap (``triton_kernels.py``) stay where they
are, imported here rather than moved under this package: physically
relocating ~10 files and every test that imports them by their current
dotted path would be a large, high-risk mechanical change with no
additional test-enforceable guarantee beyond what this module's own
``Backend`` object and ``tests/unit/test_core_imports.py`` already give
(PROVISIONAL -- see REPORT.md; RFC #169 section 13 step 7 is the real
extraction, once this package is its own distribution).
"""

from .. import accuracy, clocks, envinfo, impls, profile
from ..backend import Backend
from ..runner import CUDA_ACCELERATOR_DETAILS_SCHEMA, CUDA_TOOLCHAIN_DETAILS_SCHEMA

L2_NOTES = {
    "events": "warm: the same inputs back to back, L2 not cleared",
    "do_bench": "cold: triton.testing.do_bench clears L2 before every call",
}

NVTX_PREFIX = "kernel_bench"


def torch_dtype(name):
    import torch

    return {"bf16": torch.bfloat16, "fp16": torch.float16}[name]


def sync():
    import torch

    torch.cuda.synchronize()


def time_events(call, launches):
    """``(device_ms, cpu_issue_ms)`` per call over ``launches`` back-to-back
    calls; ``cpu_issue_ms`` is the host time per call over the first
    ``ISSUE_SAMPLE_CALLS`` of them. The inputs stay in L2 when they fit in
    it, as in the CUTLASS and CuTe DSL examples' own timing."""
    import time

    import torch

    issue_sample_calls = 32
    start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    sample = max(1, min(launches, issue_sample_calls))
    torch.cuda.synchronize()
    t0 = time.perf_counter()
    start.record()
    t1 = None
    for i in range(launches):
        call()
        if i + 1 == sample:
            t1 = time.perf_counter()
    end.record()
    torch.cuda.synchronize()
    return start.elapsed_time(end) / launches, (t1 - t0) * 1e3 / sample


def time_do_bench(call, _launches=None):
    """``triton.testing.do_bench`` (median), which clears L2 before every
    call: a cross-check, not comparable with ``time_events`` numbers."""
    import triton.testing

    return float(triton.testing.do_bench(call, warmup=25, rep=100, return_mode="median")), None


_TIMERS = {"events": time_events, "do_bench": time_do_bench}


def timer(method):
    """The timer for ``method`` (RFC #169 section 1's timer row; "events" or
    "do_bench"); raises ``ValueError`` for anything else, the same as the
    engine's own CLI validation does for ``--timer``."""
    try:
        return _TIMERS[method]
    except KeyError:
        raise ValueError(f"unknown timing method {method!r}; known: {', '.join(_TIMERS)}") from None


def nvtx_push(label):
    import torch

    torch.cuda.nvtx.range_push(label)


def nvtx_pop():
    import torch

    torch.cuda.nvtx.range_pop()


def make_case(op, shape, dtype, layout_token, dist, seed):
    dtype = torch_dtype(dtype)
    if op == "gemm":
        return impls.GemmCase(shape, dtype, layout_token, dist, seed)
    return impls.AttentionCase(shape, dtype, layout_token, dist, seed)


def accuracy_check(op):
    return accuracy.gemm if op == "gemm" else accuracy.attention


class CudaDevice:
    """The device operations the engine needs; a unit test, or another
    backend, passes its own object with the same methods."""

    def sync(self):
        sync()

    def free(self):
        import gc

        import torch

        gc.collect()
        torch.cuda.empty_cache()

    def profiler_start(self):
        import torch

        torch.cuda.profiler.start()

    def profiler_stop(self):
        import torch

        torch.cuda.profiler.stop()

    def clock_sampler(self, accelerator):
        return clocks.SmClockSampler((accelerator.get("details") or {}).get("uuid"))


BACKEND = Backend(
    name="cuda",
    device=CudaDevice,
    accelerator_info=envinfo.accelerator_info,
    toolchain_info=envinfo.toolchain_info,
    capability=envinfo.capability,
    implementations_for=impls.for_op,
    by_name=impls.by_name,
    make_case=make_case,
    timer=timer,
    timer_methods=tuple(_TIMERS),
    accuracy_check=accuracy_check,
    details_schema_accelerator=CUDA_ACCELERATOR_DETAILS_SCHEMA,
    details_schema_toolchain=CUDA_TOOLCHAIN_DETAILS_SCHEMA,
    nvtx_push=nvtx_push,
    nvtx_pop=nvtx_pop,
    supports_profiling=True,
    profile_run=profile.run,
    extra={"l2_notes": L2_NOTES},
)
