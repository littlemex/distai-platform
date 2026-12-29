"""The bench and tune modes (cuda backend): one process, one GPU, all
implementations of a case interleaved round by round."""

import gc
import sys

from . import accuracy, envinfo, impls, record, timing
from .inputs import input_record
from .shapes import ATTENTION_FLOPS_CONVENTION, GEMM_FLOPS_CONVENTION, shape_record
from .stats import summarize

DTYPES = ("bf16", "fp16")
L2_NOTE = {
    "events": "warm: the same inputs back to back, L2 not cleared",
    "do_bench": "cold: triton.testing.do_bench clears L2 before every call",
}


def torch_dtype(name):
    import torch

    return {"bf16": torch.bfloat16, "fp16": torch.float16}[name]


class Writer:
    """Writes each record to stdout (unless quiet) and appends it to a file."""

    def __init__(self, path=None, stdout=True):
        self.path, self.stdout = path, stdout
        self.records = []

    def write(self, rec):
        line = record.dumps(rec)
        if self.stdout:
            print(line, flush=True)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        self.records.append(rec)


# The longest error a record keeps; long enough for both errors of a
# timing.WarmupFailed.
ERROR_CHARS = 1000


def _err(e):
    return f"{type(e).__name__}: {e}"[:ERROR_CHARS] or type(e).__name__


class Context:
    """What every record of a process shares. ``accelerator``, ``toolchain``
    and ``cc`` are read from the device unless given (the unit tests give
    them)."""

    def __init__(self, opts, accelerator=None, toolchain=None, cc=None):
        self.opts = opts
        self.accelerator = accelerator if accelerator is not None else envinfo.accelerator_info(0)
        self.toolchain = toolchain if toolchain is not None else envinfo.toolchain_info()
        self.cc = cc if cc is not None else envinfo.capability(0)

    def base(self, impl, shape, layout, dist):
        o = self.opts
        return dict(
            run_id=o.run_id, mode=o.record_mode, replica=o.replica, time_utc=record.utc_now(),
            accelerator=self.accelerator, toolchain=self.toolchain, impl=impl.name, impl_source=None,
            op=o.op, shape=shape_record(shape), dtype=o.dtype, layout=layout,
            input=input_record(dist, o.seed),
            config={"source": impl.config_source, "values": None},
            timing={"method": o.timer, "rounds": o.rounds, "warmup_calls": o.warmup, "ms_rounds": []},
            flops=None, tflops=None, flops_convention=(GEMM_FLOPS_CONVENTION if o.op == "gemm"
                                                       else ATTENTION_FLOPS_CONVENTION),
            profile=o.profile_info,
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


class CudaDevice:
    """The device operations the runner needs; a Neuron backend, or a unit
    test, passes its own object with the same methods."""

    def sync(self):
        timing.sync()

    def free(self):
        import torch

        gc.collect()
        torch.cuda.empty_cache()

    def profiler_start(self):
        import torch

        torch.cuda.profiler.start()

    def profiler_stop(self):
        import torch

        torch.cuda.profiler.stop()


def select(op, names, mode, cc):
    """The implementations to run: the named ones, or every available one
    (only tunable ones in tune mode)."""
    if names:
        return [impls.by_name(op, n) for n in names]
    chosen = [i for i in impls.for_op(op) if i.available(cc) is None]
    if mode == "tune":
        chosen = [i for i in chosen if i.tunable]
    return chosen


def _make_case(opts, shape, dist):
    dtype = torch_dtype(opts.dtype)
    if opts.op == "gemm":
        return impls.GemmCase(shape, dtype, opts.layout, dist, opts.seed)
    return impls.AttentionCase(shape, dtype, opts.attn_layout, dist, opts.seed)


def _requested_layout(opts):
    return {"requested": opts.layout if opts.op == "gemm" else opts.attn_layout}


def _tensor_layout(t):
    try:
        return {"shape": list(t.shape), "stride": list(t.stride())}
    except Exception:  # noqa: BLE001 - not a tensor; nothing to record
        return None


def run(opts, writer, device=None):
    """Run every (distribution, shape) of ``opts`` with the selected
    implementations and write one record per (implementation, case)."""
    ctx = Context(opts)
    chosen = select(opts.op, opts.impls, opts.mode, ctx.cc)
    if not chosen:
        print("kernel-bench: no implementation is available for this op on this GPU and toolchain",
              file=sys.stderr)
        return
    device = device or CudaDevice()
    for dist, shape in ((d, s) for d in opts.dists for s in opts.shapes):
        try:
            case = _make_case(opts, shape, dist)
            layout = case.layout()
        except Exception as e:  # noqa: BLE001
            for impl in chosen:
                writer.write(ctx.error(impl, shape, _requested_layout(opts), "case: " + _err(e), dist))
            device.free()
            continue
        run_case(ctx, opts, writer, chosen, case, layout, dist, shape, device)
        del case
        device.free()


def warm_up_case(ctx, opts, writer, chosen, case, layout, dist, shape, device):
    """Reset the autotuners, then warm up every implementation of the case
    and read its configuration right after its own warm-up.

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
    for impl in usable:
        try:
            impls.reset_autotuner(impl.autotuner())
        except Exception:  # noqa: BLE001 - prepare() below reports the same failure
            pass
    prepared, outputs, first_errors, configs, out_layouts = {}, {}, {}, {}, {}
    for impl in usable:
        try:
            p, result, first_errors[impl.name] = timing.warmup(lambda impl=impl: impl.prepare(case),
                                                                opts.warmup, device.sync)
            cfg = p.config(with_candidates)
            if cfg.get("source") == "autotune":
                cfg["tuned_on"] = {"shape": shape.id, "distribution": dist}
            outs = p.outputs(result)
            configs[impl.name], outputs[impl.name], prepared[impl.name] = cfg, outs, p
            out_layouts[impl.name] = {k: _tensor_layout(v) for k, v in outs.items()}
            del result
        except Exception as e:  # noqa: BLE001
            first_errors.pop(impl.name, None)
            writer.write(ctx.error(impl, shape, layout, _err(e), dist))
            device.free()
    return prepared, outputs, first_errors, configs, out_layouts


def run_case(ctx, opts, writer, chosen, case, layout, dist, shape, device):
    """One case: every chosen implementation on one shape and distribution."""
    prepared, outputs, first_errors, configs, out_layouts = warm_up_case(
        ctx, opts, writer, chosen, case, layout, dist, shape, device)
    acc = {}
    if opts.accuracy == "fp64" and outputs:
        try:
            acc = (accuracy.gemm if opts.op == "gemm" else accuracy.attention)(case, outputs)
        except Exception as e:  # noqa: BLE001
            acc = {name: {"reference": "float64", "outputs": {}, "error": "reference: " + _err(e)}
                   for name in outputs}
    outputs.clear()
    device.free()

    by_name = {impl.name: impl for impl in chosen}
    launches = {}
    for name, p in list(prepared.items()):
        try:
            if opts.timer == "events":
                launches[name] = opts.launches or timing.launches_for(p.call, opts.target_ms)
        except Exception as e:  # noqa: BLE001
            # The same context as a record that failed in the timed rounds:
            # what the warm-up, the configuration and the accuracy check found.
            writer.write(ctx.error(by_name[name], shape, dict(layout, outputs=out_layouts[name]), _err(e), dist,
                                   impl_source=p.impl_source, config=configs[name], accuracy=acc.get(name),
                                   warmup={"calls": opts.warmup, "first_call_error": first_errors.get(name)}))
            del prepared[name]
    calls = {name: p.call for name, p in prepared.items()}
    if opts.profile_capture:
        device.profiler_start()
    ms, cpu_ms, timing_errors = timing.interleaved(calls, opts.rounds, opts.timer, launches,
                                                   nvtx=opts.profile_capture)
    if opts.profile_capture:
        device.profiler_stop()

    for name, p in prepared.items():
        impl = by_name[name]
        impl_layout = dict(layout, outputs=out_layouts[name])
        writer.write(result_record(ctx, opts, impl, shape, impl_layout, dist, p, configs[name], acc.get(name),
                                   first_errors.get(name), launches.get(name), ms[name], cpu_ms[name],
                                   timing_errors.get(name)))
    del prepared, calls


def result_record(ctx, opts, impl, shape, layout, dist, p, config, acc, first_error, launches,
                  ms_rounds, cpu_rounds, timing_error):
    """The record of one implementation of a case after its rounds."""
    values = ctx.base(impl, shape, layout, dist)
    t = {
        "method": opts.timer,
        "rounds": opts.rounds,
        "rounds_completed": len(ms_rounds),
        "order": "rotated by one position per round, all implementations of the case in one process",
        "launches_per_round": launches,
        "warmup_calls": opts.warmup,
        "l2": L2_NOTE[opts.timer],
        "ms_rounds": ms_rounds,
        "cpu_issue_ms_rounds": cpu_rounds if any(c is not None for c in cpu_rounds) else None,
        "launch_bound": timing.launch_bound(ms_rounds, cpu_rounds),
    }
    values.update(impl_source=p.impl_source, config=config, timing=t, accuracy=acc,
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
