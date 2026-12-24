"""Timers (cuda backend).

``events`` (default): CUDA events around ``launches`` back-to-back calls on
the same inputs, divided by ``launches``. The inputs stay in L2 when they fit
in it, as in the CUTLASS and CuTe DSL examples' own timing.

``do_bench``: ``triton.testing.do_bench`` (median), which clears L2 before
every call. It is offered as a cross-check; its numbers are not comparable
with ``events`` numbers.

Both run inside the interleaved schedule of ``schedule.py``: every round
times every implementation once, in rotated order.
"""

import math

from .schedule import schedule

METHODS = ("events", "do_bench")
NVTX_PREFIX = "kernel_bench"


def sync():
    import torch

    torch.cuda.synchronize()


def warmup(call, calls):
    """Run ``call`` ``calls`` times (at least once) and return
    ``(first_result, first_call_error)``. When the very first call raises and a
    second call succeeds, the first error is returned instead of raised, so
    that it is recorded; a second failure raises."""
    first_error = None
    try:
        result = call()
        sync()
    except Exception as e:  # noqa: BLE001
        first_error = repr(e)[:500]
        result = call()
        sync()
    for _ in range(max(0, calls - 1)):
        call()
    sync()
    return result, first_error


def time_events(call, launches):
    import torch

    start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
    torch.cuda.synchronize()
    start.record()
    for _ in range(launches):
        call()
    end.record()
    torch.cuda.synchronize()
    return start.elapsed_time(end) / launches


def time_do_bench(call):
    import triton.testing

    return float(triton.testing.do_bench(call, warmup=25, rep=100, return_mode="median"))


def launches_for(call, target_ms, maximum=1000):
    """The number of back-to-back calls that take about ``target_ms``,
    estimated from three calls, between 1 and ``maximum``."""
    per_call = time_events(call, 3)
    if per_call <= 0:
        return maximum
    return max(1, min(maximum, math.ceil(target_ms / per_call)))


def interleaved(calls, rounds, method="events", launches=None, nvtx=False):
    """Time every implementation once per round, in rotated order.

    ``calls``: name -> zero-argument callable. ``launches``: name -> number of
    back-to-back calls per measurement (``events`` only). Returns
    ``(ms, errors)``: name -> list of per-round milliseconds, and name -> the
    error that removed it from the remaining rounds."""
    import torch

    if method not in METHODS:
        raise ValueError(f"unknown timing method {method!r}")
    ms = {name: [] for name in calls}
    errors = {}
    for r, order in enumerate(schedule(list(calls), rounds)):
        for name in order:
            if name in errors:
                continue
            if nvtx:
                torch.cuda.nvtx.range_push(f"{NVTX_PREFIX}/{name}/round{r}")
            try:
                if method == "events":
                    ms[name].append(time_events(calls[name], launches[name]))
                else:
                    ms[name].append(time_do_bench(calls[name]))
            except Exception as e:  # noqa: BLE001
                errors[name] = f"failed in timing round {r}: {e!r}"[:500]
            finally:
                if nvtx:
                    torch.cuda.nvtx.range_pop()
    return ms, errors
