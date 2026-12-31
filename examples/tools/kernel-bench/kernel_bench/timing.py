"""Timers (cuda backend).

``events`` (default): CUDA events around ``launches`` back-to-back calls on
the same inputs, divided by ``launches``. The inputs stay in L2 when they fit
in it, as in the CUTLASS and CuTe DSL examples' own timing. The timed
interval holds everything a call does on the host and the device: the
Python wrapper, output allocation from PyTorch's caching allocator, the
autotuner's key lookup, autograd bookkeeping and the kernels. Next to the
device time, the host time to issue the first calls of the batch is kept
(``cpu_issue_ms``): when it is close to the device time, the device waited
for the host and the result is the issue rate, not the kernel's speed.

``do_bench``: ``triton.testing.do_bench`` (median), which clears L2 before
every call. It is offered as a cross-check; its numbers are not comparable
with ``events`` numbers.

Both run inside the interleaved schedule of ``schedule.py``: every round
times every implementation once, in rotated order.

Every function that touches the device takes the device operations as
arguments with CUDA defaults, so that the logic runs on a CPU in the unit
tests and a Neuron backend can pass its own.
"""

import math
import time

from .schedule import schedule

METHODS = ("events", "do_bench")
NVTX_PREFIX = "kernel_bench"
# Host issue time is taken over at most this many calls of a batch: few
# enough that the launch queue does not fill up and block the host, which
# would make a device-bound kernel look issue-bound.
ISSUE_SAMPLE_CALLS = 32
# A record is marked launch_bound when the host needs at least this share of
# the device time to issue one call.
LAUNCH_BOUND_RATIO = 0.9


def sync():
    import torch

    torch.cuda.synchronize()


class WarmupFailed(RuntimeError):
    """Both the first and the second attempt to prepare and call failed."""


# Each error kept in a warm-up failure is cut to this length, so that the two
# of WarmupFailed together stay below the length of a record's error
# (runner.ERROR_CHARS) and neither is lost.
ERROR_CHARS = 400


def _short(e):
    return repr(e)[:ERROR_CHARS]


def warmup(prepare, calls, sync=sync):
    """Prepare an implementation and call it ``calls`` times (at least once).

    ``prepare()`` returns an object with a ``call()`` method (``impls.Prepared``);
    building it may already run the kernel (the forward pass of a backward
    case). When preparing or the first call raises, both are tried once more:
    on success the first error is returned, so that it is recorded; when the
    second attempt fails too, ``WarmupFailed`` carries both errors. When a
    later warm-up call fails after a first error, ``WarmupFailed`` carries
    that failure and the first error.

    Returns ``(prepared, first_result, first_call_error)``."""
    first_error = None
    try:
        p = prepare()
        result = p.call()
        sync()
    except Exception as e1:  # noqa: BLE001
        first_error = _short(e1)
        try:
            p = prepare()
            result = p.call()
            sync()
        except Exception as e2:  # noqa: BLE001
            raise WarmupFailed(f"first call: {first_error}; second call: {_short(e2)}") from e2
    try:
        for _ in range(max(0, calls - 1)):
            p.call()
        sync()
    except Exception as e:  # noqa: BLE001
        if first_error is None:
            raise
        raise WarmupFailed(f"warm-up call: {_short(e)}; first call: {first_error}") from e
    return p, result, first_error


def time_events(call, launches):
    """``(device_ms, cpu_issue_ms)`` per call over ``launches`` back-to-back
    calls; ``cpu_issue_ms`` is the host time per call over the first
    ``ISSUE_SAMPLE_CALLS`` of them."""
    import torch

    start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    sample = max(1, min(launches, ISSUE_SAMPLE_CALLS))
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
    import triton.testing

    return float(triton.testing.do_bench(call, warmup=25, rep=100, return_mode="median")), None


def launches_for(call, target_ms, maximum=1000, measure=time_events):
    """The number of back-to-back calls that take about ``target_ms``,
    between 1 and ``maximum``.

    One untimed call comes first: after the caches are emptied, the first
    call's output allocation is a real device allocation, which must not be
    part of the estimate. The estimate from three calls is then checked by
    timing the batch itself and corrected when the batch is shorter than
    80 % of the target (a short call's time is dominated by fixed costs that
    three calls do not average out)."""
    measure(call, 1)

    def clamp(n):
        return max(1, min(maximum, int(n)))

    per_call = measure(call, 3)[0]
    n = maximum if per_call <= 0 else clamp(math.ceil(target_ms / per_call))
    for _ in range(3):
        total = measure(call, n)[0] * n
        if total >= 0.8 * target_ms or n >= maximum:
            break
        n = clamp(math.ceil(n * target_ms / total)) if total > 0 else maximum
    return n


def interleaved(calls, rounds, method="events", launches=None, nvtx=False, timer=None):
    """Time every implementation once per round, in rotated order.

    ``calls``: name -> zero-argument callable. ``launches``: name -> number of
    back-to-back calls per measurement (``events`` only). ``timer(call,
    launches)`` returns ``(device_ms, cpu_issue_ms or None)``; by default the
    timer of ``method``. Returns ``(ms, cpu_ms, errors)``: name -> list of
    per-round milliseconds, name -> list of per-round host issue times (None
    entries for ``do_bench``), and name -> the error that removed it from the
    remaining rounds."""
    if method not in METHODS:
        raise ValueError(f"unknown timing method {method!r}")
    if timer is None:
        timer = time_events if method == "events" else time_do_bench
    launches = launches or {}
    push = pop = None
    if nvtx:
        import torch

        push, pop = torch.cuda.nvtx.range_push, torch.cuda.nvtx.range_pop
    ms = {name: [] for name in calls}
    cpu_ms = {name: [] for name in calls}
    errors = {}
    for r, order in enumerate(schedule(list(calls), rounds)):
        for name in order:
            if name in errors:
                continue
            if push:
                push(f"{NVTX_PREFIX}/{name}/round{r}")
            try:
                device, cpu = timer(calls[name], launches.get(name))
                ms[name].append(device)
                cpu_ms[name].append(cpu)
            except Exception as e:  # noqa: BLE001
                errors[name] = f"failed in timing round {r}: {e!r}"[:500]
            finally:
                if pop:
                    pop()
    return ms, cpu_ms, errors


def launch_bound(ms_rounds, cpu_rounds):
    """True when the host needed at least ``LAUNCH_BOUND_RATIO`` of the
    device time to issue a call (median over rounds), None when unknown."""
    from .stats import percentile

    cpu = [c for c in cpu_rounds if c is not None]
    if not ms_rounds or len(cpu) != len(ms_rounds):
        return None
    return percentile(cpu, 50) >= LAUNCH_BOUND_RATIO * percentile(ms_rounds, 50)
