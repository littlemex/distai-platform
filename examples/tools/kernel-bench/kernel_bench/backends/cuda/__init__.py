"""The ``cuda`` backend (RFC #169 sections 1 and 3): everything the engine
(``runner.py``) needs that is specific to an NVIDIA GPU through PyTorch and
Triton -- the device object, the two timers, the GEMM/attention case
factory, accuracy checking, clock-policy reading, tuned-configuration
reuse, NVTX and Nsight profiling. Every function here that touches the
device imports ``torch``/``triton`` lazily, inside itself, so importing
this module on a machine with neither installed still succeeds (it is only
ever imported lazily, from ``backend.get_backend``); calling into it is
what needs the device.

``impls``/``triton_kernels``/``envinfo``/``clocks``/``accuracy``/
``profile``/``inputs.fill`` live inside this
package, not at the top of ``kernel_bench`` -- the engine reaches none
of them directly any more, only through the ``Backend`` object below, so a
second backend (Neuron or otherwise) needs no change to the engine and an
open-source reader can see the split by where the files are, not only by
reading the engine's imports.
"""

from . import accuracy, clocks, envinfo, impls, profile
from ... import backend as backend_mod
from ...backend import Backend

CUDA_ACCELERATOR_TYPE = "nvidia-gpu"
CUDA_ACCELERATOR_DETAILS_SCHEMA = "cuda-accelerator/1"
CUDA_TOOLCHAIN_DETAILS_SCHEMA = "cuda-toolchain/1"
# Whatever the core compares, the backend writes into common fields:
# every package version the core's comparisons key or warn on (RFC #169
# section 4's table) belongs in toolchain.versions, not toolchain.details.
_TOOLCHAIN_VERSION_KEYS = ("python", "torch_cuda", "cudnn", "triton_module_version")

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
# "events" needs the engine to calibrate a launch count first (how many
# back-to-back calls reach --target-ms); "do_bench" manages its own
# warmup/repeat internally and ignores launches -- the backend declares
# this itself through CALIBRATED_TIMERS below, never a literal name the
# engine special-cases.
CALIBRATED_TIMERS = ("events",)
DEFAULT_TIMER = "events"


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
    if op == "paged_attention":
        return impls.PagedAttentionCase(shape, dtype, layout_token, dist, seed)
    return impls.AttentionCase(shape, dtype, layout_token, dist, seed)


_ACCURACY_CHECK_BY_OP = {"gemm": accuracy.gemm, "attention": accuracy.attention,
                         "paged_attention": accuracy.paged_attention}


def accuracy_check(op):
    return _ACCURACY_CHECK_BY_OP[op]


def accelerator_record(index=0):
    return backend_mod.shape_accelerator(envinfo.accelerator_info(index), CUDA_ACCELERATOR_DETAILS_SCHEMA)


def toolchain_record():
    return backend_mod.shape_toolchain(envinfo.toolchain_info(), CUDA_TOOLCHAIN_DETAILS_SCHEMA,
                                        _TOOLCHAIN_VERSION_KEYS)


def clock_policy(accelerator):
    """Starts from the neutral default every backend shares
    (``mode: "unknown"`` until RFC #169 step 8a) and adds the power limit
    and maximum SM clock this backend already reads at the start of a run,
    as a ``limits`` entry the engine can read through a common field
    instead of reaching into ``accelerator.details`` itself
    (``compare.clock_below_max`` reads this entry)."""
    policy = backend_mod.default_clock_policy(accelerator)
    details = accelerator.get("details") or {}
    limits, evidence = list(policy["limits"]), list(policy["evidence"])
    if details.get("power_limit_w") is not None:
        limits.append({"name": "power_limit_w", "value": details["power_limit_w"], "unit": "W"})
        evidence.append(f"observed power.limit = {details['power_limit_w']} W (nvidia-smi, start of run)")
    if details.get("clocks_max_sm_mhz") is not None:
        limits.append({"name": "clocks_max_sm_mhz", "value": details["clocks_max_sm_mhz"], "unit": "MHz"})
        evidence.append(f"observed clocks.max.sm = {details['clocks_max_sm_mhz']} MHz (nvidia-smi, start of run)")
    return {**policy, "limits": limits, "evidence": evidence}


class CudaTuning:
    """Triton autotuner-cache reuse, behind
    ``backend.Backend.tuning``'s generic protocol: the engine calls only
    these six methods, never ``impls.py`` directly, so a second backend's
    own (non-Triton) autotuner never gets a Triton-shaped cache operation
    applied to it by mistake."""

    def reset(self, autotuner):
        impls.reset_autotuner(autotuner)

    def use_cached_config(self, autotuner, config):
        return impls.use_cached_config(autotuner, config)

    def enable_disk_cache(self, autotuner):
        impls.enable_triton_disk_cache(autotuner)

    def last_disk_cache_hit(self, autotuner):
        return impls.last_disk_cache_hit(autotuner)

    def pin(self, autotuner, call):
        """``pin(autotuner, call) -> call``: the engine never passes a
        third, caller-supplied ``chosen`` argument -- that would require
        the engine to read a Triton-specific attribute name
        (``getattr(autotuner, "best_config", None)``) from *outside* this
        backend, which would both contradict ``backend.py``'s own
        two-argument documentation and leave a backend whose autotuner
        names its own choice something else (``.choice``, say) handed
        ``None`` every time, silently pinning nothing. This backend reads
        its own autotuner's choice itself, through the one attribute name
        Triton actually uses."""
        return impls.pin_config(autotuner, getattr(autotuner, "best_config", None), call)

    def compatibility_key(self, toolchain):
        """The stored value a tuned-store entry is compared against
        (``runner._entry_compatible``): Triton's own module version, since
        a config's meta-parameters can look identical while meaning
        something else under a different compiler."""
        return (toolchain.get("versions") or {}).get("triton_module_version")


TUNING = CudaTuning()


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
    accelerator_record=accelerator_record,
    toolchain_record=toolchain_record,
    capability=envinfo.capability,
    clock_policy=clock_policy,
    implementations_for=impls.for_op,
    by_name=impls.by_name,
    make_case=make_case,
    timer=timer,
    timer_methods=tuple(_TIMERS),
    calibrated_timers=CALIBRATED_TIMERS,
    default_timer=DEFAULT_TIMER,
    accuracy_check=accuracy_check,
    tuning=TUNING,
    nvtx_push=nvtx_push,
    nvtx_pop=nvtx_pop,
    supports_profiling=True,
    profile_run=profile.run,
    extra={"l2_notes": L2_NOTES},
)
