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
        problems = record.validate(rec)
        if problems:
            raise AssertionError(f"invalid record for {rec.get('impl')}: {problems}")
        line = record.dumps(rec)
        if self.stdout:
            print(line, flush=True)
        if self.path:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        self.records.append(rec)


def _err(e):
    return f"{type(e).__name__}: {e}"[:500] or type(e).__name__


class Context:
    """What every record of a process shares."""

    def __init__(self, opts):
        self.opts = opts
        self.accelerator = envinfo.accelerator_info(0)
        self.toolchain = envinfo.toolchain_info()
        self.cc = envinfo.capability(0)

    def base(self, impl, shape, layout, dist):
        o = self.opts
        return dict(
            run_id=o.run_id, mode=o.record_mode, replica=o.replica, time_utc=record.utc_now(),
            accelerator=self.accelerator, toolchain=self.toolchain, impl=impl.name, impl_source=None,
            op=o.op, shape=shape_record(shape), dtype=o.dtype, layout=layout,
            input=input_record(dist, o.seed),
            config={"source": impl.config_source, "values": None},
            flops=None, tflops=None, flops_convention=(GEMM_FLOPS_CONVENTION if o.op == "gemm"
                                                       else ATTENTION_FLOPS_CONVENTION),
            profile=o.profile_info,
        )

    def error(self, impl, shape, layout, message, dist=None, **extra):
        values = self.base(impl, shape, layout, dist or self.opts.dists[0])
        values.update(extra)
        values["error"] = message
        return record.new_record(**values)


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


def run(opts, writer):
    """Run every (distribution, shape) of ``opts`` with the selected
    implementations and write one record per (implementation, case)."""
    ctx = Context(opts)
    chosen = select(opts.op, opts.impls, opts.mode, ctx.cc)
    if not chosen:
        print("kernel-bench: no implementation is available for this op on this GPU and toolchain",
              file=sys.stderr)
        return
    with_candidates = opts.mode == "tune"
    for dist, shape in ((d, s) for d in opts.dists for s in opts.shapes):
        run_case(ctx, opts, writer, chosen, with_candidates, dist, shape)


def run_case(ctx, opts, writer, chosen, with_candidates, dist, shape):
    """One case: every chosen implementation on one shape and distribution."""
    import torch

    try:
        case = _make_case(opts, shape, dist)
        layout = case.layout()
    except Exception as e:  # noqa: BLE001
        for impl in chosen:
            writer.write(ctx.error(impl, shape, _requested_layout(opts), "case: " + _err(e), dist))
        torch.cuda.empty_cache()
        return
    prepared, outputs, first_errors = {}, {}, {}
    for impl in chosen:
        reason = impl.available(ctx.cc)
        if reason is None and opts.mode == "tune" and not impl.tunable:
            reason = "has no autotuner; tune runs implementations that have one"
        if reason is not None:
            writer.write(ctx.error(impl, shape, layout, reason, dist))
            continue
        try:
            p = impl.prepare(case)
            result, first_errors[impl.name] = timing.warmup(p.call, opts.warmup)
            outputs[impl.name] = p.outputs(result)
            prepared[impl.name] = p
            del result
        except Exception as e:  # noqa: BLE001
            writer.write(ctx.error(impl, shape, layout, _err(e), dist))
            torch.cuda.empty_cache()
    acc = {}
    if opts.accuracy == "fp64" and outputs:
        try:
            acc = (accuracy.gemm if opts.op == "gemm" else accuracy.attention)(case, outputs)
        except Exception as e:  # noqa: BLE001
            acc = {name: {"reference": "float64", "error": _err(e)} for name in outputs}
    outputs.clear()
    gc.collect()
    torch.cuda.empty_cache()

    configs, launches = {}, {}
    for name, p in list(prepared.items()):
        try:
            configs[name] = p.config(with_candidates)
            launches[name] = (opts.launches if opts.timer == "events" and opts.launches
                              else timing.launches_for(p.call, opts.target_ms) if opts.timer == "events"
                              else None)
        except Exception as e:  # noqa: BLE001
            impl = impls.by_name(opts.op, name)
            writer.write(ctx.error(impl, shape, layout, _err(e), dist))
            del prepared[name]
    calls = {name: p.call for name, p in prepared.items()}
    if opts.profile_capture:
        torch.cuda.profiler.start()
    ms, timing_errors = timing.interleaved(calls, opts.rounds, opts.timer, launches, nvtx=opts.profile_capture)
    if opts.profile_capture:
        torch.cuda.profiler.stop()

    for name, p in prepared.items():
        impl = impls.by_name(opts.op, name)
        values = ctx.base(impl, shape, layout, dist)
        t = {
            "method": opts.timer,
            "rounds": opts.rounds,
            "rounds_completed": len(ms[name]),
            "order": "rotated by one position per round, all implementations of the case in one process",
            "launches_per_round": launches.get(name),
            "warmup_calls": opts.warmup,
            "l2": L2_NOTE[opts.timer],
            "ms_rounds": ms[name],
        }
        values.update(impl_source=p.impl_source, config=configs[name], timing=t,
                      accuracy=acc.get(name),
                      warmup={"calls": opts.warmup, "first_call_error": first_errors.get(name)})
        flops = shape.flops()
        values["flops"] = flops
        if name in timing_errors or not ms[name]:
            values["error"] = timing_errors.get(name, "no timing")
        else:
            s = summarize(ms[name])
            t["ms_min"], t["ms_max"] = s["ms_min"], s["ms_max"]
            values.update(ms_median=s["ms_median"], ms_p10=s["ms_p10"], ms_p90=s["ms_p90"],
                          tflops=flops / s["ms_median"] * 1e-9, error=None)
        writer.write(record.new_record(**values))
    del prepared, calls, case
    gc.collect()
    torch.cuda.empty_cache()
