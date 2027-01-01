"""The measurement loop (core): warm-up with retry, the number of
back-to-back calls per measurement, the interleaved schedule, and the
launch-bound check.

Every function here takes the device operations it needs (``sync``,
``measure``, ``timer``, the NVTX push/pop pair) as arguments, with no
default that would pull in an accelerator package: a backend supplies its
own (RFC #169 section 1, "the timer passed as a function" is the existing
seam; section 3's plug-in protocol). This module itself imports nothing
beyond the standard library (``tests/unit/test_core_imports.py``).

Both of a backend's own timing methods (events, do_bench) run inside the
interleaved schedule of ``schedule.py``: every round times every
implementation once, in the carry-over-balanced order.
"""

import math

from .schedule import schedule

NVTX_PREFIX = "kernel_bench"
# Host issue time is taken over at most this many calls of a batch: few
# enough that the launch queue does not fill up and block the host, which
# would make a device-bound kernel look issue-bound.
ISSUE_SAMPLE_CALLS = 32
# A record is marked launch_bound when the host needs at least this share of
# the device time to issue one call.
LAUNCH_BOUND_RATIO = 0.9


class WarmupFailed(RuntimeError):
    """Both the first and the second attempt to prepare and call failed."""


# Each error kept in a warm-up failure is cut to this length, so that the two
# of WarmupFailed together stay below the length of a record's error
# (runner.ERROR_CHARS) and neither is lost.
ERROR_CHARS = 400


def _short(e):
    return repr(e)[:ERROR_CHARS]


def warmup(prepare, calls, sync):
    """Prepare an implementation and call it ``calls`` times (at least once).

    ``prepare()`` returns an object with a ``call()`` method (``impls.Prepared``);
    building it may already run the kernel (the forward pass of a backward
    case). ``sync()`` blocks until the device has finished every call issued
    so far; the backend supplies it (CUDA: ``torch.cuda.synchronize``).

    When preparing or the first call raises, both are tried once more: on
    success the first error is returned, so that it is recorded; when the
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


def launches_for(call, target_ms, measure, maximum=1000):
    """The number of back-to-back calls that take about ``target_ms``,
    between 1 and ``maximum``. ``measure(call, launches)`` returns
    ``(device_ms_per_call, cpu_issue_ms_or_None)``; the backend's own
    timer (CUDA: ``time_events``).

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


def interleaved(calls, rounds, timer, launches=None, nvtx_push=None, nvtx_pop=None):
    """Time every implementation once per round, in the carry-over-balanced
    order (``schedule.py``).

    ``calls``: name -> zero-argument callable. ``launches``: name -> number of
    back-to-back calls per measurement (meaningful only to ``timer``).
    ``timer(call, launches)`` returns ``(device_ms, cpu_issue_ms_or_None)``;
    the backend's own timer for the requested method (CUDA:
    ``time_events``/``time_do_bench``), never resolved here from a method
    name, so this module needs no table of method names of its own.
    ``nvtx_push(label)``/``nvtx_pop()`` wrap each call for profiling when
    given (CUDA: ``torch.cuda.nvtx``); omitted (the default) when the
    backend has none or profiling is not requested.

    Every round, before it is timed for real, discards one measurement of
    that round's first still-live implementation, whenever this case
    started with more than one implementation (``schedule.py``'s own
    module docstring): the switch from the end of one round to the start
    of the next is not part of the carry-over balance the schedule gives
    every *other* transition, so without this, whichever implementation a
    round happens to start with would carry an uncontrolled,
    position-dependent bias (a slow clock-speed drift, a cache left warm
    or cold by whatever ran last in the previous round) that the balanced
    design was supposed to rule out for everyone. With only one
    implementation to begin with, there is no *other* implementation's
    residual state to guard against, so the discard is skipped entirely
    rather than making an extra, never-reported call (this matters most
    in profile mode, the one mode that always runs exactly one
    implementation while something -- Nsight Systems/Compute -- is
    watching every kernel launch); note that this is keyed on how many
    implementations the case started with, not how many are still live,
    so a sole survivor among several that failed earlier is still
    discarded each round. The discarded call's own result and any
    exception it raises are both thrown away; a discard is never what
    removes an implementation from the run, only its real, counted
    measurement later in the same round can do that.

    Returns ``(ms, cpu_ms, errors, discarded_calls, executed)``: name ->
    list of per-round milliseconds, name -> list of per-round host issue
    times (``None`` entries when ``timer`` does not report one), name ->
    the error that removed it from the remaining rounds, the total number
    of discarded calls made (one per round that still had a live
    implementation to start it), and the per-round list of implementations
    actually attempted that round (shorter than the planned order once a
    different implementation has already failed and dropped out --
    ``schedule.order_record``'s ``executed`` parameter uses this, not the
    plan, for ``positions``/``predecessors``/``balanced``)."""
    launches = launches or {}
    ms = {name: [] for name in calls}
    cpu_ms = {name: [] for name in calls}
    errors = {}
    discarded_calls = 0
    executed = []
    names = list(calls)
    for r, order in enumerate(schedule(names, rounds)):
        live = [name for name in order if name not in errors]
        executed.append(live)
        # Skipped when this case has only one implementation at all --
        # see this function's own docstring above.
        if live and len(names) > 1:
            first = live[0]
            if nvtx_push:
                nvtx_push(f"{NVTX_PREFIX}/{first}/round{r}/discard")
            try:
                timer(calls[first], launches.get(first))
            except Exception:  # noqa: BLE001 - discarded on purpose, never recorded
                pass
            finally:
                if nvtx_pop:
                    nvtx_pop()
            discarded_calls += 1
        for name in live:
            if nvtx_push:
                nvtx_push(f"{NVTX_PREFIX}/{name}/round{r}")
            try:
                device, cpu = timer(calls[name], launches.get(name))
                ms[name].append(device)
                cpu_ms[name].append(cpu)
            except Exception as e:  # noqa: BLE001
                errors[name] = f"failed in timing round {r}: {e!r}"[:500]
            finally:
                if nvtx_pop:
                    nvtx_pop()
    return ms, cpu_ms, errors, discarded_calls, executed


def launch_bound(ms_rounds, cpu_rounds):
    """True when the host needed at least ``LAUNCH_BOUND_RATIO`` of the
    device time to issue a call (median over rounds), None when unknown."""
    from .stats import percentile

    cpu = [c for c in cpu_rounds if c is not None]
    if not ms_rounds or len(cpu) != len(ms_rounds):
        return None
    return percentile(cpu, 50) >= LAUNCH_BOUND_RATIO * percentile(ms_rounds, 50)
