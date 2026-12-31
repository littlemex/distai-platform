"""The engine (core): one process, one device, all implementations of a
case interleaved round by round (RFC #169 section 12, "Method ... Common").
Every device-, timer- and implementation-specific thing it needs comes from
a ``backend.Backend`` (RFC #169 sections 1 and 3) -- including the shaped
accelerator/toolchain records, the clock policy, the timer and whether it
needs launch calibration, and tuned-configuration reuse (review finding 2,
round 2: these last two used to be read/called directly from the CUDA-only
``impls`` module). This module itself still never writes an
accelerator-package import of its own, nor an implementation-module import
(``impls``, ``triton_kernels``, ...); ``tests/unit/test_core_imports.py``
checks both statically.
"""

import sys

from . import ids, record, schedule, timing, tuned_store
from .inputs import DEFAULT as DEFAULT_DIST
from .inputs import input_record
from .shapes import ATTENTION_FLOPS_CONVENTION, GEMM_FLOPS_CONVENTION, shape_record
from .sink import Writer  # noqa: F401 -- re-exported for callers that did ``from .runner import Writer``
from .stats import summarize

# accelbench/v1alpha1's timing.method_version (RFC #169 section 4): the
# measurement method's own version, separate from harness.version so the
# method can be fixed without a harness release. Review finding 1: bumped
# because the discarded measurement at the start of every round after the
# first is new behaviour a reader comparing two runs needs to know about.
TIMING_METHOD_VERSION = "2"

# The longest error a record keeps; long enough for both errors of a
# timing.WarmupFailed.
ERROR_CHARS = 1000


def _err(e):
    return f"{type(e).__name__}: {e}"[:ERROR_CHARS] or type(e).__name__


class Context:
    """What every record of a process shares. ``accelerator``, ``toolchain``,
    ``cc`` and ``clock_policy`` all come from ``backend`` -- a ``Backend``
    is required (review finding 2, round 2: a ``Context`` built with no
    backend at all used to fall back on this module's own CUDA-shaped
    reshaping defaults; every test that wants one now builds a small stub
    ``Backend``, in ``tests/unit/backend_stub.py``, instead). ``attempt``
    and ``interleave_group_id`` come from ``opts`` when the CLI set them
    (RFC #169 section 4/7), else one is made here, once, for every record
    this process writes."""

    def __init__(self, opts, backend):
        self.opts = opts
        self.backend = backend
        self.accelerator = backend.accelerator_record(0)
        self.toolchain = backend.toolchain_record()
        self.cc = backend.capability(0)
        # Qualified by this process's own distributed rank (RANK), so two
        # ranks of one Pod that inherited the *same* ACCELBENCH_ATTEMPT
        # from their shared environment do not end up writing the same
        # record_id -- a no-op when RANK is not set, which keeps every
        # single-process run's record_id exactly as before.
        base_attempt = ids.validate_run_id(getattr(opts, "attempt", None) or ids.default_attempt())
        self.attempt = ids.rank_qualified_attempt(base_attempt)
        self.interleave_group_id = getattr(opts, "interleave_group_id", None) or ids.new_interleave_group_id()
        self.clock_policy = backend.clock_policy(self.accelerator)
        self.telemetry = {"sampler": {"enabled": False, "interval_ms": None}, "source": None, "data": None}
        # "harness, timing.order and provenance are always recorded" (RFC
        # #169 section 4) -- this package's own version is known at
        # import time even before cluster glue (section 5/7) can add a
        # commit or plugin list.
        from . import __version__

        self.harness = {"version": __version__, "commit": None, "plugins": []}
        self.context = {"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}}
        origin_run_id = getattr(opts, "origin_run_id", None)
        self.origin = {"run_id": origin_run_id} if origin_run_id else None
        self._n = 0

    def _l2_note(self):
        """How the timed calls treat L2 (RFC #169 section 1's timer row is
        per backend): a note the backend provides per timer method, in
        ``backend.extra["l2_notes"]`` (CUDA: ``clocks``/do_bench's own
        wording); a generic placeholder when the backend has none (a fake
        backend, or a method it does not describe)."""
        notes = self.backend.extra.get("l2_notes") or {}
        return notes.get(self.opts.timer, "not recorded by this backend")

    def next_record_id(self):
        n = self._n
        self._n += 1
        return ids.record_id(self.opts.run_id, self.opts.replica, self.attempt, n)

    def _origin_for(self, shape):
        """This case's own ``origin`` (RFC #169 section 4/14): ``--origin``
        always wins (already resolved into ``self.origin`` and validated
        before any case ran, section 14's one-case rule); otherwise a
        suite entry's own origin (``shape.origin``, section 13 step 4;
        the same ``{run_id, replica, attempt, rank, step, phase,
        kernel_name, profile_sha256}`` shape the record itself uses --
        review finding 5, round 2: this used to be a bare run_id string)
        outranks the environment-sourced value already resolved into
        ``self.origin``, because a suite entry is per case already and the
        environment is not. ``shape.origin`` is already known valid: the
        suite loader checks every row's ``origin.run_id`` when the file is
        read (review finding 4, round 2), not here, so a bad one can
        never make a case spend GPU time before failing."""
        if getattr(self.opts, "origin", None) is not None:
            return self.origin
        shape_origin = getattr(shape, "origin", None)
        if shape_origin:
            return shape_origin
        return self.origin

    def base(self, impl, shape, layout, dist):
        o = self.opts
        shape_rec = shape_record(shape)
        case_input = input_record(dist, o.seed)
        from . import suites

        return dict(
            record_id=self.next_record_id(), run_id=o.run_id, replica=o.replica, attempt=self.attempt,
            interleave_group_id=self.interleave_group_id, mode=o.record_mode, time_utc=record.utc_now(),
            accelerator=self.accelerator, toolchain=self.toolchain, impl=impl.name, impl_source=None,
            op=o.op, shape=shape_rec,
            shape_key=record.compute_shape_key(o.op, shape_rec, o.dtype, layout),
            case_id=record.compute_case_id(o.op, shape_rec, o.dtype, layout, case_input),
            dtype=o.dtype, layout=layout, input=case_input, suite=suites.provenance(o.op, shape_rec.get("table")),
            config={"source": impl.config_source, "values": None},
            implementation={"provenance": None},
            timing={
                "method": o.timer, "method_version": TIMING_METHOD_VERSION, "interleaved": True,
                "rounds_requested": o.rounds, "rounds": o.rounds, "rounds_completed": 0,
                "launches_per_round": None,
                "warmup_calls": o.warmup, "discarded_calls": 0, "l2": self._l2_note(),
                # Review finding 17, round 2: an implementation that fails
                # before result_record ever computes a real
                # schedule.order_record for the case (warm-up, the
                # launches_for probe) keeps this default, never reaching
                # a single timed round -- "balanced" used to default to
                # True here, which is backwards: nothing was measured, so
                # nothing was balanced either.
                "order": {"design": "carry-over-balanced", "seed": None, "sets": None, "balanced": False,
                          "positions": {}, "predecessors": {}},
                "ms_rounds": [], "ms_min": None, "ms_max": None, "cpu_issue_ms_rounds": None,
                "launch_bound": None, "sm_clock": None,
            },
            flops=None, tflops=None, ms_median=None, ms_p10=None, ms_p90=None,
            flops_convention=(GEMM_FLOPS_CONVENTION if o.op == "gemm" else ATTENTION_FLOPS_CONVENTION),
            accuracy=None, warmup=None,
            clock_policy=self.clock_policy, telemetry=self.telemetry, window=[],
            profile=o.profile_info, artifacts=[], harness=self.harness, context=self.context,
            origin=self._origin_for(shape),
        )

    def error(self, impl, shape, layout, message, dist=None, **extra):
        values = self.base(impl, shape, layout, dist or self.opts.dists[0])
        values.update(extra)
        values["error"] = message
        return record.new_record(**values)

    def skipped(self, impl, shape, layout, reason, dist=None):
        """A record for an implementation that was not run because it cannot
        run here: the GPU, the toolchain or the mode does not support it."""
        values = self.base(impl, shape, layout, dist or self.opts.dists[0])
        values["skipped"] = reason
        return record.new_record(**values)


def select(backend, op, names, mode, cc):
    """The implementations to run: the named ones, or every available one
    that is selected by default (only tunable ones in tune mode). Pure
    policy over whatever ``backend`` hands back (RFC #169 section 12:
    common across backends)."""
    if names:
        return [backend.by_name(op, n) for n in names]
    chosen = [i for i in backend.implementations_for(op) if i.selected_by_default and i.available(cc) is None]
    if mode == "tune":
        chosen = [i for i in chosen if i.tunable]
    return chosen


def _requested_layout(opts):
    return {"requested": opts.layout if opts.op == "gemm" else opts.attn_layout}


def _tensor_layout(t):
    try:
        return {"shape": list(t.shape), "stride": list(t.stride())}
    except Exception:  # noqa: BLE001 - not a tensor; nothing to record
        return None


def run(opts, writer, device=None, backend=None):
    """Run every (distribution, shape) of ``opts`` with the selected
    implementations and write one record per (implementation, case)."""
    from . import backend as backend_mod

    backend = backend or backend_mod.get_backend(getattr(opts, "backend", None) or "cuda")
    ctx = Context(opts, backend)
    chosen = select(backend, opts.op, opts.impls, opts.mode, ctx.cc)
    if not chosen:
        print("kernel-bench: no implementation is available for this op on this GPU and toolchain",
              file=sys.stderr)
        return
    device = device or backend.device()
    for dist, shape in ((d, s) for d in opts.dists for s in opts.shapes):
        try:
            case = backend.make_case(opts.op, shape, opts.dtype, _requested_layout(opts)["requested"], dist,
                                      opts.seed)
            layout = case.layout()
        except Exception as e:  # noqa: BLE001
            for impl in chosen:
                writer.write(ctx.error(impl, shape, _requested_layout(opts), "case: " + _err(e), dist))
            device.free()
            continue
        run_case(ctx, opts, writer, chosen, case, layout, dist, shape, device)
        del case
        device.free()


def _entry_compatible(entry, ctx):
    """Whether a tuned-store entry can be replayed under this backend's
    current toolchain: it must have a config, and when the backend names a
    compatibility key (``ctx.backend.tuning.compatibility_key``, e.g.
    Triton's own module version for ``cuda``) the entry must carry a
    matching one (the config's meta-parameters can look identical while
    meaning something else under a different compiler). Returns ``(ok,
    reason)``; ``reason`` is only set when not ``ok``.

    An entry with no ``compat`` at all is a miss, not an automatic hit,
    whenever the backend has a compatibility key to check (review finding
    3, round 2): the key used to be named ``triton_module_version``
    (pre-RFC #169 section 13), so an old entry still on disk under that
    name gives ``entry.get("compat") is None`` -- treating that as
    "nothing to disagree with" replayed an old, possibly-incompatible
    config as a silent hit. Only when the backend itself has no
    compatibility key at all (``current is None``, e.g. a backend that
    does not version its compiler this way) does a missing ``compat``
    stay a non-issue."""
    if not isinstance(entry, dict) or entry.get("config") is None:
        return False, "the entry has no usable config"
    stored = entry.get("compat")
    current = ctx.backend.tuning.compatibility_key(ctx.toolchain) if ctx.backend.tuning is not None else None
    if current is not None and stored is None:
        return False, "entry predates compatibility-key tracking (no 'compat'); cannot confirm it is still valid"
    if stored is not None and current is not None and stored != current:
        return False, f"entry was tuned under {stored!r}, this run has {current!r}"
    return True, None


def _setup_autotuner(ctx, opts, at, impl, shape, dist, layout_token):
    """Reset ``impl``'s autotuner (``at``, already fetched by the caller)
    through ``ctx.backend.tuning`` (review finding 2, round 2: the engine
    used to call the CUDA-only ``impls`` module directly here, so a second
    backend's own autotuner would have a Triton-shaped cache operation
    applied to it), then (bench mode only) try the tuned-config store or
    the backend's own on-disk autotune cache for it. Returns the
    ``config.cache`` info to attach to this implementation's record, or
    ``None`` when neither applies, including when this backend has no
    tuning support at all (``ctx.backend.tuning is None``). Always leaves
    the autotuner in a well-defined state, even when the lookup itself
    raises: reset again and report a miss, so a broken lookup can never
    silently replay a previous case's or implementation's config on a
    shared autotuner object."""
    tuning = ctx.backend.tuning
    try:
        if tuning is None:
            return None
        tuning.reset(at)
        if not (impl.tunable and at is not None):
            return None
        cache_info = None
        if getattr(opts, "tuned_store_use", None):
            key = tuned_store.shape_key(opts.op, shape, opts.dtype, layout_token)
            entry, path = tuned_store.lookup(opts.tuned_store_use, opts.op, impl.name,
                                              ctx.accelerator.get("name"), key,
                                              toolchain=ctx.toolchain.get("name"))
            if entry is None:
                cache_info = {"store": path, "key": key, "hit": False,
                              "reason": "no entry for this device, shape, dtype and layout"}
            else:
                ok, reason = _entry_compatible(entry, ctx)
                if ok and tuning.use_cached_config(at, entry["config"]):
                    # A store hit replays that config directly; the
                    # backend's own disk cache (below) would have nothing
                    # left to add.
                    return {"store": path, "key": key, "hit": True}
                tuning.reset(at)
                cache_info = {"store": path, "key": key, "hit": False,
                              "reason": reason or "stored config is not in the current search space"}
        if getattr(opts, "allow_triton_disk_cache", False):
            # Falls through here on a tuned-store miss too (or when
            # --use-tuned-configs was not given at all), so the two flags
            # combine instead of the disk cache going unused whenever the
            # store does not have this case.
            tuning.enable_disk_cache(at)
        return cache_info
    except Exception as e:  # noqa: BLE001 - never leave the autotuner half set up
        try:
            if tuning is not None:
                tuning.reset(at)
        except Exception:  # noqa: BLE001
            pass
        if getattr(opts, "tuned_store_use", None):
            return {"store": None, "key": None, "hit": False, "reason": f"tuned-store lookup failed: {_err(e)}"}
        return None


def _save_tuned_config(ctx, opts, rec, shape, name, dist):
    """Write ``rec``'s chosen config into the tuned-config store
    (``--save-tuned-configs``), only for a record that genuinely autotuned
    (not a cache replay or a fallback that still errored), that measured
    cleanly (no error, no failed accuracy check, not skipped), and that
    used the default input distribution -- the store has no distribution
    axis (Triton's own autotune key does not either), so saving only one,
    fixed distribution keeps "the last `--dist` written wins" from silently
    picking between distributions that happened to tune differently (see
    README, Known issues). A write failure (a full or read-only disk) is
    reported on stderr and does not fail the run; the measurement already
    succeeded and was written."""
    store = getattr(opts, "tuned_store_save", None)
    if not store or rec["config"].get("source") != "autotune" or rec["config"].get("values") is None:
        return
    if dist != DEFAULT_DIST or record.has_error(rec) or rec["skipped"] is not None:
        return
    layout_token = _requested_layout(opts)["requested"]
    key = tuned_store.shape_key(opts.op, shape, opts.dtype, layout_token)
    entry = {
        "config": rec["config"]["values"],
        "shape": rec["shape"],
        "dtype": rec["dtype"],
        "layout": layout_token,
        "compat": ctx.backend.tuning.compatibility_key(ctx.toolchain) if ctx.backend.tuning is not None else None,
        "measured": {"run_id": rec["run_id"], "distribution": dist, "ms_median": rec["ms_median"],
                    "tflops": rec["tflops"]},
        "updated": record.utc_now(),
    }
    try:
        tuned_store.save_entry(store, opts.op, name, ctx.accelerator.get("name"), key, entry,
                               toolchain=ctx.toolchain.get("name"))
    except (OSError, ValueError) as e:
        print(f"kernel-bench: could not save the tuned config of {name!r} to {store!r}: {e}", file=sys.stderr)


def warm_up_case(ctx, opts, writer, chosen, case, layout, dist, shape, device):
    """Warm up every implementation of the case and read its configuration
    right after its own warm-up. Each implementation's autotuner is set up
    (reset, or a tuned-config/disk-cache lookup) immediately before that
    same implementation's own warm-up, never in a pass over every
    implementation first, so two implementations that share one autotuner
    object never see a setup queued ahead of either one's warm-up.

    Fetching ``impl.autotuner()`` is guarded on its own, separately from
    the rest of warm-up: a lazy import or an env-var override that
    raises there must give *this* implementation a clean error record,
    not abort the whole case for every implementation.

    Each tunable implementation's own ``call`` is then wrapped
    (``ctx.backend.tuning.pin``) to re-narrow its (possibly shared)
    autotuner to this implementation's chosen config before every future
    invocation, including the later, interleaved timed rounds across
    implementations.

    Returns ``(prepared, outputs, first_errors, configs, out_layouts)``, each
    keyed by implementation name; implementations that are not available or
    fail get an error record here and are left out."""
    with_candidates = opts.mode == "tune"
    usable = []
    for impl in chosen:
        reason = impl.available(ctx.cc)
        if reason is None and opts.mode == "tune" and not impl.tunable:
            reason = "has no autotuner; tune runs implementations that have one"
        if reason is not None:
            writer.write(ctx.skipped(impl, shape, layout, reason, dist))
        else:
            usable.append(impl)
    layout_token = _requested_layout(opts)["requested"]
    prepared, outputs, first_errors, configs, out_layouts = {}, {}, {}, {}, {}
    for impl in usable:
        try:
            at = impl.autotuner()
        except Exception as e:  # noqa: BLE001
            writer.write(ctx.error(impl, shape, layout, _err(e), dist))
            device.free()
            continue
        cache_info = _setup_autotuner(ctx, opts, at, impl, shape, dist, layout_token)
        try:
            p, result, first_errors[impl.name] = timing.warmup(lambda impl=impl: impl.prepare(case),
                                                                opts.warmup, device.sync)
            cfg = p.config(with_candidates)
            if cache_info is not None:
                cfg["cache"] = cache_info
                if cache_info["hit"]:
                    cfg["source"] = "cache"
            disk_hit = ctx.backend.tuning.last_disk_cache_hit(at) if (impl.tunable and
                                                                       ctx.backend.tuning is not None) else None
            if disk_hit is not None:
                cfg["triton_disk_cache"] = {"hit": bool(disk_hit)}
            if cfg.get("source") == "autotune" and not disk_hit:
                cfg["tuned_on"] = {"shape": shape.id, "distribution": dist}
            outs = p.outputs(result)
            configs[impl.name], outputs[impl.name], prepared[impl.name] = cfg, outs, p
            out_layouts[impl.name] = {k: _tensor_layout(v) for k, v in outs.items()}
            if impl.tunable and at is not None and ctx.backend.tuning is not None:
                # review finding 5, round 2: ``pin(autotuner, call)``, not
                # three arguments -- the engine never reads inside the
                # autotuner itself (``implementation.py``'s own contract);
                # each backend's own ``pin`` reads its own autotuner's
                # choice under whatever attribute name it actually uses.
                p.call = ctx.backend.tuning.pin(at, p.call)
            del result
        except Exception as e:  # noqa: BLE001
            first_errors.pop(impl.name, None)
            extra = {}
            if cache_info is not None:
                # A hit means warm-up was about to replay a stored config
                # with no benchmarking (``source: "cache"``), same as the
                # success path above; a miss leaves the usual autotune
                # source, so the two paths agree on what almost ran.
                source = "cache" if cache_info["hit"] else impl.config_source
                extra["config"] = {"source": source, "values": None, "cache": cache_info}
            writer.write(ctx.error(impl, shape, layout, _err(e), dist, **extra))
            device.free()
    return prepared, outputs, first_errors, configs, out_layouts


def run_case(ctx, opts, writer, chosen, case, layout, dist, shape, device):
    """One case: every chosen implementation on one shape and distribution."""
    prepared, outputs, first_errors, configs, out_layouts = warm_up_case(
        ctx, opts, writer, chosen, case, layout, dist, shape, device)
    acc = {}
    if opts.accuracy == "fp64" and outputs:
        check = ctx.backend.accuracy_check(opts.op)
        if check is None:
            # Review finding 18, round 2: a backend with no fp64 reference
            # for this op (``accuracy_check`` returns None) used to leave
            # every implementation's ``accuracy`` silently at ``{}``,
            # indistinguishable from "not checked because --accuracy was
            # never passed". ``error`` stays ``None`` here (review finding
            # 6, round 2, second strict round): "not supported" is not a
            # failed check -- ``record.has_error``/``comparability.
            # accuracy_error`` read only ``accuracy.error`` to decide
            # that, and a truthy value there used to make an otherwise
            # clean run exit non-zero (the README's own rule for a
            # genuinely *failed* check) and made ``_save_tuned_config``
            # skip a record that autotuned perfectly well. ``unsupported``
            # is the separate, non-error marker that carries the reason
            # (``additionalProperties: true`` on this object, RFC #169
            # section 3's extension-point convention).
            acc = {name: {"reference": None, "outputs": {}, "error": None,
                          "unsupported": "not supported by this backend"}
                   for name in outputs}
        else:
            try:
                acc = check(case, outputs)
            except Exception as e:  # noqa: BLE001
                acc = {name: {"reference": "float64", "outputs": {}, "error": "reference: " + _err(e)}
                       for name in outputs}
    outputs.clear()
    device.free()

    by_name = {impl.name: impl for impl in chosen}
    launches = {}
    timer_fn = ctx.backend.timer(opts.timer)
    for name, p in list(prepared.items()):
        try:
            if opts.timer in ctx.backend.calibrated_timers:
                # Review finding 7, round 2: this used to special-case the
                # literal method name "events" (CUDA's own), so a second
                # backend's own launch-bound timer would silently get no
                # calibration at all; ``calibrated_timers`` is the set of
                # this backend's own timer methods that need the number of
                # back-to-back calls worked out first (``launches_for``),
                # declared by the backend, never hardcoded here.
                launches[name] = opts.launches or timing.launches_for(p.call, opts.target_ms, timer_fn)
        except Exception as e:  # noqa: BLE001
            # The same context as a record that failed in the timed rounds:
            # what the warm-up, the configuration and the accuracy check found.
            writer.write(ctx.error(by_name[name], shape, dict(layout, outputs=out_layouts[name]), _err(e), dist,
                                   impl_source=p.impl_source, config=configs[name], accuracy=acc.get(name),
                                   warmup={"calls": opts.warmup, "first_call_error": first_errors.get(name)}))
            del prepared[name]
    calls = {name: p.call for name, p in prepared.items()}
    # RFC #169 section 6, step 3: --rounds is rounded up to a whole number
    # of carry-over-balanced sets for however many implementations
    # survived warm-up (not the number originally requested on the
    # command line), and the rounding is recorded in timing.rounds (sets
    # below).
    rounds_to_run = schedule.rounded_rounds(len(calls), opts.rounds) if calls else opts.rounds
    sets = rounds_to_run // schedule.set_size(len(calls)) if calls else None
    sampler = None
    if (getattr(opts, "clock_samples", False) and not opts.profile_capture and calls
            and hasattr(device, "clock_sampler")):
        sampler = device.clock_sampler(ctx.accelerator).start()
    if opts.profile_capture:
        device.profiler_start()
    push, pop = (ctx.backend.nvtx_push, ctx.backend.nvtx_pop) if opts.profile_capture else (None, None)
    try:
        ms, cpu_ms, timing_errors, discarded_calls, executed_order = timing.interleaved(
            calls, rounds_to_run, timer_fn, launches, nvtx_push=push, nvtx_pop=pop)
    finally:
        if opts.profile_capture:
            device.profiler_stop()
        sm_clock = sampler.stop() if sampler is not None else None

    # Review finding 10, round 2: ``executed_order`` is the per-round list
    # of implementations timing.interleaved actually attempted, shorter
    # for an implementation after the round it failed in -- order_record
    # computes "balanced"/"positions"/"predecessors" from that, not from
    # the plan every surviving implementation was given at the start,
    # so a mid-run failure in one implementation is reflected for all of
    # them without this function needing its own override for it.
    order = schedule.order_record(list(calls), rounds_to_run, sets=sets, executed=executed_order)
    if any(timing_errors.values()):
        # Review finding 4, round 2 (second strict round): a failure in
        # the *last* round an implementation is attempted still appears
        # in ``executed_order`` -- "attempted" does not mean "succeeded",
        # and there is no later, shorter round left to make the row
        # count differ from the plan's -- so ``_is_balanced_over`` alone
        # can still read as balanced even though one implementation's
        # measurement is incomplete. Any timing error anywhere in this
        # case forces ``balanced: False`` regardless of what the executed
        # rows happen to look like (RFC #169 section 6 and the README's
        # own definition: "completed every planned round").
        order = dict(order, balanced=False)
    for name, p in prepared.items():
        impl = by_name[name]
        impl_layout = dict(layout, outputs=out_layouts[name])
        rec = result_record(ctx, opts, impl, shape, impl_layout, dist, p, configs[name], acc.get(name),
                            first_errors.get(name), launches.get(name), ms[name], cpu_ms[name],
                            timing_errors.get(name), order, rounds_to_run, discarded_calls, sm_clock)
        writer.write(rec)
        _save_tuned_config(ctx, opts, rec, shape, name, dist)
    del prepared, calls


def result_record(ctx, opts, impl, shape, layout, dist, p, config, acc, first_error, launches,
                  ms_rounds, cpu_rounds, timing_error, order, rounds, discarded_calls=0, sm_clock=None):
    """The record of one implementation of a case after its rounds. ``order``
    is ``schedule.order_record`` for this case's implementations, the same
    for every one of them (RFC #169 sections 4 and 6). ``rounds`` is the
    rounded-up round count this case actually ran (``run_case``), which
    may differ from ``opts.rounds``, the one originally requested (kept,
    unrounded, as ``timing.rounds_requested`` -- review finding 15, round
    2). ``discarded_calls`` is ``timing.interleaved``'s own count of the
    per-round discard it now makes (review finding 1, round 2)."""
    values = ctx.base(impl, shape, layout, dist)
    t = values["timing"]
    t.update(
        rounds=rounds,
        rounds_completed=len(ms_rounds),
        discarded_calls=discarded_calls,
        order=order,
        launches_per_round=launches,
        ms_rounds=ms_rounds,
        cpu_issue_ms_rounds=cpu_rounds if any(c is not None for c in cpu_rounds) else None,
        launch_bound=timing.launch_bound(ms_rounds, cpu_rounds),
        sm_clock=sm_clock,
    )
    values.update(impl_source=p.impl_source, config=config, accuracy=acc,
                  warmup={"calls": opts.warmup, "first_call_error": first_error})
    flops = shape.flops()
    values["flops"] = flops
    if timing_error or not ms_rounds:
        values["error"] = timing_error or "no timing"
    else:
        s = summarize(ms_rounds)
        t["ms_min"], t["ms_max"] = s["ms_min"], s["ms_max"]
        values.update(ms_median=s["ms_median"], ms_p10=s["ms_p10"], ms_p90=s["ms_p90"],
                      tflops=flops / s["ms_median"] * 1e-9, error=None)
    return record.new_record(**values)
