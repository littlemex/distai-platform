"""The engine (core): one process, one device, all implementations of a
case interleaved round by round (RFC #169 section 12, "Method ... Common").
Every device-, timer- and implementation-specific thing it needs comes from
a ``backend.Backend`` (RFC #169 sections 1 and 3). The tuned-config store
and the Triton autotuner-cache management stay direct calls into
``impls``/``tuned_store`` instead (see the note below); this module itself
still never writes an accelerator-package import of its own
(``tests/unit/test_core_imports.py``).
"""

import sys

from . import ids, impls, record, schedule, timing, tuned_store
from .inputs import DEFAULT as DEFAULT_DIST
from .inputs import input_record
from .shapes import ATTENTION_FLOPS_CONVENTION, GEMM_FLOPS_CONVENTION, shape_record
from .sink import Writer  # noqa: F401 -- re-exported for callers that did ``from .runner import Writer``
from .stats import summarize

# The tuned-config store and the Triton autotuner-cache management below
# (``_entry_compatible``/``_setup_autotuner``/``_save_tuned_config``) call
# ``impls``/``tuned_store`` directly, not through ``backend.Backend``: both
# modules are themselves backend-agnostic (duck-typed over whatever
# ``impl.autotuner()`` returns, no accelerator import at module scope, RFC
# #169 section 12's "common across backends"), and every existing unit test
# that exercises them builds a ``Context`` with no backend object at all.
# PROVISIONAL -- see REPORT.md.

# accelbench/v1alpha1's timing.method_version (RFC #169 section 4): the
# measurement method's own version, separate from harness.version so the
# method can be fixed without a harness release.
TIMING_METHOD_VERSION = "1"

# Common accelerator/toolchain fields (RFC #169 section 3); everything else
# a backend's info dict carries moves to accelerator.details /
# toolchain.details. These helpers are generic reshaping, not an
# accelerator import, so they stay in the engine; the *defaults* below are
# the one backend this package ships with (``cuda``), kept so every
# existing caller that reshapes a flat dict with no backend object at all
# (every unit test that builds a ``Context`` directly) keeps the schema
# and promoted version keys it always got. A backend passes its own
# values explicitly (``Context.__init__`` does, below, when it has one).
_ACCELERATOR_COMMON = ("type", "name", "driver", "index")

# The one accelerator.type to_record_accelerator ever tags cuda-accelerator/1
# on its own (review finding 19, round 2: "accelerator.type: 'neuron' is
# tagged cuda-accelerator/1" -- an accelerator info dict of any other type,
# built by hand or by a future non-CUDA backend reusing this CUDA-specific
# shaper by mistake, must fail the schema's own required details_schema
# instead of being silently mislabeled CUDA).
CUDA_ACCELERATOR_TYPE = "nvidia-gpu"

# Review finding 9: every package version the core's comparisons key or
# warn on (RFC #169 section 4's table) belongs in toolchain.versions, not
# toolchain.details -- "whatever the core compares, the backend writes into
# common fields". The CUDA backend's own choice of which flat keys those
# are; kept here only as this helper's default for a caller with no
# backend object (see above).
CUDA_ACCELERATOR_DETAILS_SCHEMA = "cuda-accelerator/1"
CUDA_TOOLCHAIN_DETAILS_SCHEMA = "cuda-toolchain/1"
_TOOLCHAIN_VERSION_KEYS = ("python", "torch_cuda", "cudnn", "triton_module_version")


def _is_record_accelerator(info):
    return "details" in info and "index" in info


def to_record_accelerator(info, details_schema=None):
    """A backend's flat ``accelerator_info()`` dict, reshaped into
    accelbench/v1alpha1's ``accelerator`` (common fields only, everything
    else under ``details``, which always carries ``details_schema``);
    idempotent on a dict already in that shape (``details_schema`` is
    added even then, when missing, so a caller that built ``details`` by
    hand -- a test, or a backend reusing this helper by mistake on an
    already-shaped dict -- cannot silently skip it). A backend that knows
    its own schema (``Backend.details_schema_accelerator``) passes it
    explicitly and it is always used, whatever ``type`` says -- that is
    how the fake CPU backend's own ``fake-cpu-accelerator/1`` gets applied
    to ``accelerator.type == "cpu"``. With no explicit schema (every
    legacy caller that builds a ``Context`` with no backend object at
    all), the ``cuda-accelerator/1`` default is only ever added for
    ``accelerator.type == "nvidia-gpu"`` (review finding 19, round 2); a
    record of any other type with no ``details_schema`` of its own, and
    no backend to say otherwise, is left exactly as it was handed in, so
    the schema's own ``required: [details_schema]`` rejects it instead of
    this function silently mislabeling it CUDA."""

    def _default_for(type_):
        if details_schema is not None:
            return details_schema
        return CUDA_ACCELERATOR_DETAILS_SCHEMA if type_ == CUDA_ACCELERATOR_TYPE else None

    if _is_record_accelerator(info):
        details = dict(info.get("details") or {})
        schema = _default_for(info.get("type"))
        if schema is not None:
            details.setdefault("details_schema", schema)
        return {**info, "details": details}
    common = {k: info.get(k) for k in _ACCELERATOR_COMMON}
    details = {k: v for k, v in info.items() if k not in _ACCELERATOR_COMMON}
    schema = _default_for(common.get("type"))
    if schema is not None:
        details.setdefault("details_schema", schema)
    common["details"] = details
    return common


def _is_record_toolchain(info):
    return "versions" in info and "packages" not in info


def to_record_toolchain(info, details_schema=CUDA_TOOLCHAIN_DETAILS_SCHEMA, version_keys=_TOOLCHAIN_VERSION_KEYS):
    """A backend's flat ``toolchain_info()`` dict, reshaped into
    accelbench/v1alpha1's ``toolchain`` (``name``, ``versions`` -- every
    package version this backend wants a comparison to key or warn on --
    and ``details`` for everything else, which always carries
    ``details_schema``); idempotent on a dict already in that shape, the
    same as ``to_record_accelerator``. ``version_keys`` names which flat
    keys move into ``versions`` instead of ``details`` -- the backend's
    own choice (RFC #169 section 3: "the backend chooses the names, the
    core only tests equality")."""
    if _is_record_toolchain(info):
        details = dict(info.get("details") or {})
        details.setdefault("details_schema", details_schema)
        return {**info, "details": details}
    versions = dict(info.get("packages") or {})
    versions.update({k: info[k] for k in version_keys if k in info})
    details = {k: v for k, v in info.items() if k not in ("name", "packages") and k not in version_keys}
    details.setdefault("details_schema", details_schema)
    return {
        "name": info.get("name"),
        "versions": versions,
        "details": details,
    }


# The longest error a record keeps; long enough for both errors of a
# timing.WarmupFailed.
ERROR_CHARS = 1000


def _err(e):
    return f"{type(e).__name__}: {e}"[:ERROR_CHARS] or type(e).__name__


class Context:
    """What every record of a process shares. ``accelerator``, ``toolchain``
    and ``cc`` are read from ``backend`` unless given (the unit tests give
    them directly, with no backend at all, for a case that never touches
    accuracy or timer resolution). ``attempt`` and ``interleave_group_id``
    come from ``opts`` when the CLI set them (RFC #169 section 4/7), else
    one is made here, once, for every record this process writes."""

    def __init__(self, opts, backend=None, accelerator=None, toolchain=None, cc=None):
        self.opts = opts
        self.backend = backend
        raw_accelerator = accelerator if accelerator is not None else backend.accelerator_info(0)
        raw_toolchain = toolchain if toolchain is not None else backend.toolchain_info()
        if backend is not None:
            self.accelerator = to_record_accelerator(raw_accelerator, backend.details_schema_accelerator)
            self.toolchain = to_record_toolchain(raw_toolchain, backend.details_schema_toolchain)
        else:
            # No backend at all (every unit test that builds a Context
            # directly, with its own flat accelerator/toolchain dicts):
            # reshape with this helper's own defaults, exactly as before
            # backends existed.
            self.accelerator = to_record_accelerator(raw_accelerator)
            self.toolchain = to_record_toolchain(raw_toolchain)
        self.cc = cc if cc is not None else backend.capability(0)
        self.attempt = ids.validate_run_id(getattr(opts, "attempt", None) or ids.default_attempt())
        self.interleave_group_id = getattr(opts, "interleave_group_id", None) or ids.new_interleave_group_id()
        self.clock_policy = self._clock_policy()
        self.telemetry = {"sampler": {"enabled": False, "interval_ms": None}, "source": None, "data": None}
        # "harness, timing.order and provenance are always recorded" (RFC
        # #169 section 4); review finding 19 -- this package's own version
        # is known at import time even before cluster glue (section 5/7)
        # can add a commit or plugin list.
        from . import __version__

        self.harness = {"version": __version__, "commit": None, "plugins": []}
        self.context = {"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}}
        origin_run_id = getattr(opts, "origin_run_id", None)
        self.origin = {"run_id": origin_run_id} if origin_run_id else None
        self._n = 0

    def _clock_policy(self):
        """Always ``unknown`` until RFC #169 step 8a reads NVML's own
        clock-lock observations (section 5); the power limit a backend
        already reports at the start of the run becomes a ``limits``
        entry so a later step only has to add the request/observation
        pair."""
        details = self.accelerator.get("details") or {}
        evidence = ["no clock_policy declaration or NVML lock observation is read yet (RFC #169 step 8a)"]
        limits = []
        if details.get("power_limit_w") is not None:
            limits.append({"name": "power_limit_w", "value": details["power_limit_w"], "unit": "W"})
            evidence.append(f"observed power.limit = {details['power_limit_w']} W (nvidia-smi, start of run)")
        if details.get("clocks_max_sm_mhz") is not None:
            # A limits entry, not only evidence text, so the core can read
            # the GPU's maximum SM clock through a common field instead of
            # reaching into accelerator.details (review finding 18;
            # compare.clock_below_max reads this entry, not the details
            # dict, which the core never opens).
            limits.append({"name": "clocks_max_sm_mhz", "value": details["clocks_max_sm_mhz"], "unit": "MHz"})
            evidence.append(f"observed clocks.max.sm = {details['clocks_max_sm_mhz']} MHz (nvidia-smi, start of run)")
        return {"mode": "unknown", "set_by": None, "evidence": evidence, "requested": [], "limits": limits}

    def _l2_note(self):
        """How the timed calls treat L2 (RFC #169 section 1's timer row is
        per backend): a note the backend provides per timer method, in
        ``backend.extra["l2_notes"]`` (CUDA: ``clocks``/do_bench's own
        wording); a generic placeholder when the backend has none (a fake
        backend, or a method it does not describe)."""
        notes = (self.backend.extra.get("l2_notes") if self.backend is not None else None) or {}
        return notes.get(self.opts.timer, "not recorded by this backend")

    def next_record_id(self):
        n = self._n
        self._n += 1
        return ids.record_id(self.opts.run_id, self.opts.replica, self.attempt, n)

    def _origin_for(self, shape):
        """This case's own ``origin`` (RFC #169 section 4/14): ``--origin``
        always wins (already resolved into ``self.origin`` and validated
        before any case ran, section 14's one-case rule); otherwise a
        suite entry's own origin (``shape.origin``, section 13 step 4)
        outranks the environment-sourced value already resolved into
        ``self.origin``, because a suite entry is per case already and the
        environment is not."""
        if getattr(self.opts, "origin", None) is not None:
            return self.origin
        shape_origin = getattr(shape, "origin", None)
        if shape_origin:
            return {"run_id": ids.validate_run_id(shape_origin)}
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
                "rounds": o.rounds, "rounds_completed": 0, "launches_per_round": None,
                "warmup_calls": o.warmup, "discarded_calls": 0, "l2": self._l2_note(),
                "order": {"design": "carry-over-balanced", "seed": None, "sets": None, "balanced": True,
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
    """Whether a tuned-store entry can be replayed on this toolchain: it
    must have a config, and when both sides name a Triton module version
    they must agree (the config's meta-parameters can look identical while
    meaning something else under a different compiler). Returns
    ``(ok, reason)``; ``reason`` is only set when not ``ok``."""
    if not isinstance(entry, dict) or entry.get("config") is None:
        return False, "the entry has no usable config"
    stored = entry.get("triton_module_version")
    current = (ctx.toolchain.get("versions") or {}).get("triton_module_version")
    if stored is not None and current is not None and stored != current:
        return False, f"entry was tuned with triton {stored}, this run has {current}"
    return True, None


def _setup_autotuner(ctx, opts, at, impl, shape, dist, layout_token):
    """Reset ``impl``'s autotuner (``at``, already fetched by the caller),
    then (bench mode only) try the tuned-config store or Triton's own
    on-disk autotune cache for it. Returns the ``config.cache`` info to
    attach to this implementation's record, or ``None`` when neither
    applies. Always leaves the autotuner in a well-defined state, even when
    the lookup itself raises: reset again and report a miss, so a broken
    lookup can never silently replay a previous case's or implementation's
    config on a shared autotuner object."""
    try:
        impls.reset_autotuner(at)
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
                if ok and impls.use_cached_config(at, entry["config"]):
                    # A store hit replays that config directly; Triton's own
                    # disk cache (below) would have nothing left to add.
                    return {"store": path, "key": key, "hit": True}
                impls.reset_autotuner(at)
                cache_info = {"store": path, "key": key, "hit": False,
                              "reason": reason or "stored config is not in the current search space"}
        if getattr(opts, "allow_triton_disk_cache", False):
            # Falls through here on a tuned-store miss too (or when
            # --use-tuned-configs was not given at all), so the two flags
            # combine instead of the disk cache going unused whenever the
            # store does not have this case.
            impls.enable_triton_disk_cache(at)
        return cache_info
    except Exception as e:  # noqa: BLE001 - never leave the autotuner half set up
        try:
            impls.reset_autotuner(at)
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
        "triton_module_version": (ctx.toolchain.get("versions") or {}).get("triton_module_version"),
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
    (``impls.pin_config``) to re-narrow its (possibly shared)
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
            disk_hit = impls.last_disk_cache_hit(at) if impl.tunable else None
            if disk_hit is not None:
                cfg["triton_disk_cache"] = {"hit": bool(disk_hit)}
            if cfg.get("source") == "autotune" and not disk_hit:
                cfg["tuned_on"] = {"shape": shape.id, "distribution": dist}
            outs = p.outputs(result)
            configs[impl.name], outputs[impl.name], prepared[impl.name] = cfg, outs, p
            out_layouts[impl.name] = {k: _tensor_layout(v) for k, v in outs.items()}
            if impl.tunable and at is not None:
                p.call = impls.pin_config(at, getattr(at, "best_config", None), p.call)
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
        check = ctx.backend.accuracy_check(opts.op) if ctx.backend is not None else None
        try:
            acc = check(case, outputs) if check is not None else {}
        except Exception as e:  # noqa: BLE001
            acc = {name: {"reference": "float64", "outputs": {}, "error": "reference: " + _err(e)}
                   for name in outputs}
    outputs.clear()
    device.free()

    by_name = {impl.name: impl for impl in chosen}
    launches = {}
    timer_fn = ctx.backend.timer(opts.timer) if ctx.backend is not None else None
    for name, p in list(prepared.items()):
        try:
            if opts.timer == "events":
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
    push, pop = (ctx.backend.nvtx_push, ctx.backend.nvtx_pop) if (opts.profile_capture and ctx.backend is not None) \
        else (None, None)
    try:
        ms, cpu_ms, timing_errors = timing.interleaved(calls, rounds_to_run, timer_fn, launches,
                                                        nvtx_push=push, nvtx_pop=pop)
    finally:
        if opts.profile_capture:
            device.profiler_stop()
        sm_clock = sampler.stop() if sampler is not None else None

    order = schedule.order_record(list(calls), rounds_to_run, sets=sets)
    if any(timing_errors.values()):
        # An implementation failing mid-run breaks the balance the
        # schedule assumed for every *other* implementation too (RFC #169
        # section 6; review finding 5) -- schedule.order_record itself
        # only sees rounds_to_run and the full implementation list, not
        # which rounds a failure actually completed, so this case's own
        # records override its "balanced" the same way for all of them.
        order = dict(order, balanced=False)
    for name, p in prepared.items():
        impl = by_name[name]
        impl_layout = dict(layout, outputs=out_layouts[name])
        rec = result_record(ctx, opts, impl, shape, impl_layout, dist, p, configs[name], acc.get(name),
                            first_errors.get(name), launches.get(name), ms[name], cpu_ms[name],
                            timing_errors.get(name), order, rounds_to_run, sm_clock)
        writer.write(rec)
        _save_tuned_config(ctx, opts, rec, shape, name, dist)
    del prepared, calls


def result_record(ctx, opts, impl, shape, layout, dist, p, config, acc, first_error, launches,
                  ms_rounds, cpu_rounds, timing_error, order, rounds, sm_clock=None):
    """The record of one implementation of a case after its rounds. ``order``
    is ``schedule.order_record`` for this case's implementations, the same
    for every one of them (RFC #169 sections 4 and 6). ``rounds`` is the
    rounded-up round count this case actually ran (``run_case``), which
    may differ from ``opts.rounds``, the one originally requested."""
    values = ctx.base(impl, shape, layout, dist)
    t = values["timing"]
    t.update(
        rounds=rounds,
        rounds_completed=len(ms_rounds),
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
