"""The compare mode: read records and compare implementations per GPU.

Records of one case (op, shape, phase, mask, dtype, layout, input
distribution, timer) are grouped by the GPU that measured them
(``accelerator.uuid``, else the replica index). On each GPU, every
implementation's median is divided into the baseline's median of the same
process, so ``speedup`` > 1 means faster than the baseline on that GPU. The
table then shows, per implementation, the smallest, median and largest of
these per-GPU ratios, and the spread of the implementation's own median
across GPUs ((largest - smallest) / smallest), which says how far one GPU's
absolute number can be trusted for another GPU.

Imports nothing beyond the standard library.
"""

import json

from .stats import percentile

DEFAULT_BASELINE = {"gemm": "cublas", "attention": "sdpa-cudnn"}


def case_key(rec):
    s = rec["shape"]
    layout = rec.get("layout") or {}
    stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
    timer = (rec.get("timing") or {}).get("method")
    return (
        rec["op"], s["id"], json.dumps(s.get("dims"), sort_keys=True), s.get("phase"), s.get("causal"),
        rec["dtype"], stored, json.dumps(rec["input"], sort_keys=True), timer,
    )


def gpu_key(rec):
    acc = rec.get("accelerator") or {}
    return acc.get("uuid") or f"replica-{rec.get('replica')}"


def _main_output(rec):
    acc = rec.get("accuracy") or {}
    outs = acc.get("outputs") or {}
    if not outs:
        return None
    worst = max(outs.values(), key=lambda o: o.get("mean_abs") or 0.0)
    return worst.get("mean_abs")


def summarize(records, baseline=None):
    """Rows of the comparison, one per (case, implementation), and the
    records that carry an error."""
    cases = {}
    errors = []
    for rec in records:
        if rec.get("error") is not None:
            errors.append(rec)
            continue
        cases.setdefault(case_key(rec), {}).setdefault(gpu_key(rec), {})[rec["impl"]] = rec
    rows = []
    for key in sorted(cases, key=str):
        by_gpu = cases[key]
        op = key[0]
        base = baseline or DEFAULT_BASELINE.get(op)
        impl_names = sorted({name for gpu in by_gpu.values() for name in gpu})
        for name in impl_names:
            medians, speedups, tflops, errs = [], [], [], []
            for gpu in by_gpu.values():
                rec = gpu.get(name)
                if rec is None:
                    continue
                medians.append(rec["ms_median"])
                tflops.append(rec["tflops"])
                e = _main_output(rec)
                if e is not None:
                    errs.append(e)
                if base in gpu:
                    speedups.append(gpu[base]["ms_median"] / rec["ms_median"])
            row = {
                "op": op, "shape": key[1], "phase": key[3], "causal": key[4], "dtype": key[5],
                "layout": key[6], "input": json.loads(key[7]), "timer": key[8],
                "impl": name, "baseline": base, "gpus": len(medians),
                "ms_median": percentile(medians, 50),
                "tflops_median": percentile(tflops, 50),
                "gpu_spread": (max(medians) - min(medians)) / min(medians) if len(medians) > 1 else 0.0,
                "speedup_min": min(speedups) if speedups else None,
                "speedup_median": percentile(speedups, 50) if speedups else None,
                "speedup_max": max(speedups) if speedups else None,
                "mean_abs_error": max(errs) if errs else None,
            }
            rows.append(row)
    return rows, errors


def _fmt(value, spec):
    return "-" if value is None else format(value, spec)


def format_table(rows):
    header = ["shape", "phase", "mask", "dtype", "layout", "input", "impl", "gpus", "ms", "TFLOPS",
              "x base (min/med/max)", "GPU spread", "mean abs err"]
    lines = [header]
    for r in rows:
        inp = r["input"]
        params = ",".join(f"{v}" for v in inp.get("params", {}).values())
        lines.append([
            r["shape"], r["phase"] or "-", "-" if r["causal"] is None else ("causal" if r["causal"] else "full"),
            r["dtype"], r["layout"] or "-", inp["distribution"] + (f"({params})" if params else ""),
            r["impl"] + (" (base)" if r["impl"] == r["baseline"] else ""), str(r["gpus"]),
            _fmt(r["ms_median"], ".4f"), _fmt(r["tflops_median"], ".0f"),
            "/".join(_fmt(r[k], ".3f") for k in ("speedup_min", "speedup_median", "speedup_max")),
            _fmt(r["gpu_spread"] * 100, ".1f") + "%", _fmt(r["mean_abs_error"], ".2e"),
        ])
    widths = [max(len(row[i]) for row in lines) for i in range(len(header))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in lines)


def format_errors(errors):
    return "\n".join(f"{e['shape']['id']} {e['impl']} ({gpu_key(e)}): {e['error']}" for e in errors)
