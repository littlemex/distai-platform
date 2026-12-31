"""The compare mode: read records and compare implementations.

A ratio to the baseline is only taken inside one **unit**: the records of
one process on one device, which is one ``(run_id, replica, device,
toolchain.name, mode)``. Inside a unit, every implementation of a case was
timed interleaved with the baseline, round by round, so the ratio is taken
per round (the baseline's round ``r`` over the implementation's round ``r``)
and ``speedup`` > 1 means faster than the baseline. Records of different
units are never divided into each other.

The table has one row per (case, toolchain, mode, implementation). A case is
the op, shape, phase, mask, dtype, layout, input distribution, timer,
accelerator type and accelerator model (``accelerator.name``), so that
records of two GPU models never share a row; a run whose records come from
more than one model gets a warning. Per row:

- ``x base``: the median of the per-round ratios, pooled over the units,
  with their 10th and 90th percentile (how much the ratio moves from round
  to round), and the smallest and largest per-unit median ratio (how much it
  moves from device to device);
- ``device spread``: how far the implementation's own median differs
  between devices, ``(largest - smallest) / smallest``, which says how far
  one device's absolute number can be trusted for another;
- ``mean abs err``: the largest mean absolute error of the outputs against
  the float64 reference, marked when an output had NaN or infinite
  elements or the accuracy check failed;
- a ``launch-bound`` mark when the host needed about as long to issue a call
  as the device needed to run it (``timing.launch_bound``), so that the time
  is the issue rate and not the kernel's.

Records of ``profile`` mode were timed under a profiler and are left out
unless asked for. Two records of the same implementation in one unit are a
duplicate: the first is kept and a warning is printed.

``summarize``/``format_table`` above is comparison (B1) of RFC #169 section
4 (per-group ratios placed side by side, including other replicas and GPUs
of one run and other runs): a "unit" there is one ``interleave_group_id``
(falling back to the pre-RFC #169 tuple above when a record has none). The
RFC's own comparisons (A) and (B2) are ``compare_a`` and ``compare_b2``
below: (A) is one interleave group's own per-round ratios, not yet pooled
across groups; (B2) compares absolute times and TFLOPS directly, and is
the strictest -- it refuses a record whose ``clock_policy.mode`` is
``unknown`` (RFC #169 section 5), which every record this package writes
has until step 8a, so ``compare_b2`` today always returns an empty set of
rows and one warning per record it left out; its code is exercised with
records a test gives a non-``unknown`` ``clock_policy`` directly.
Comparisons (C) (``sustained``) and (D) (the sampler check) are RFC #169
steps 8c/8d and are not implemented here.

Imports nothing beyond the standard library.
"""

import json

from .stats import percentile

# Default baseline per (accelerator type, op). Records of another
# accelerator type need --baseline.
DEFAULT_BASELINE = {
    ("nvidia-gpu", "gemm"): "cublas",
    ("nvidia-gpu", "attention"): "sdpa-cudnn",
}


def accelerator_type(rec):
    return (rec.get("accelerator") or {}).get("type")


def device_key(rec):
    acc = rec.get("accelerator") or {}
    details = acc.get("details") or {}
    return details.get("uuid") or f"replica-{rec.get('replica')}"


def accelerator_name(rec):
    return (rec.get("accelerator") or {}).get("name")


def toolchain_name(rec):
    return (rec.get("toolchain") or {}).get("name")


def unit_key(rec):
    """One process on one device in one attempt, following one schedule:
    accelbench/v1alpha1's ``interleave_group_id`` (RFC #169 section 4) --
    the only scope inside which comparison (A) divides records into each
    other. Falls back to the pre-RFC #169 tuple (run_id, replica, device,
    toolchain, mode) for a record that somehow has no group id."""
    return rec.get("interleave_group_id") or (
        rec.get("run_id"), rec.get("replica"), device_key(rec), toolchain_name(rec), rec.get("mode"))


def case_key(rec):
    s = rec["shape"]
    layout = rec.get("layout") or {}
    stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
    timer = (rec.get("timing") or {}).get("method")
    return (
        rec["op"], s["id"], json.dumps(s.get("dims"), sort_keys=True), s.get("phase"), s.get("causal"),
        rec["dtype"], stored, json.dumps(rec["input"], sort_keys=True), timer, accelerator_type(rec),
        accelerator_name(rec),
    )


def accuracy_summary(rec):
    """``(mean_abs, nonfinite, error)`` of a record: the largest mean absolute
    error over its outputs (None when none was computed or none was finite),
    the number of NaN or infinite elements over its outputs, and the error of
    its accuracy check."""
    acc = rec.get("accuracy") or {}
    outs = acc.get("outputs") or {}
    means = [o.get("mean_abs") for o in outs.values() if o.get("mean_abs") is not None]
    nonfinite = sum(int(o.get("nonfinite") or 0) for o in outs.values())
    if outs and len(means) < len(outs):
        nonfinite = max(nonfinite, 1)
    return (max(means) if means else None), nonfinite, acc.get("error")


def paired_ratios(base, rec):
    """Per-round ratios baseline / implementation of two records of one unit,
    or None when their rounds cannot be paired (different counts)."""
    b = (base.get("timing") or {}).get("ms_rounds") or []
    r = (rec.get("timing") or {}).get("ms_rounds") or []
    if not b or len(b) != len(r):
        return None
    return [x / y for x, y in zip(b, r) if y > 0]


def _baseline_for(acc_type, op, baseline):
    if baseline:
        return baseline
    base = DEFAULT_BASELINE.get((acc_type, op))
    if base is None:
        raise ValueError(f"no default baseline for {op} on accelerator type {acc_type!r}; pass --baseline")
    return base


# A case counts as measured below the maximum clock when the median SM clock
# of its rounds was below this fraction of the GPU's maximum SM clock.
CLOCK_FRACTION = 0.9


def clock_below_max(rec):
    """``(median MHz, max MHz, slowdown reasons)`` when ``rec`` was timed with
    the SM clock held down (a slowdown reason was active, or the median was
    below CLOCK_FRACTION of the maximum), otherwise None."""
    c = (rec.get("timing") or {}).get("sm_clock") or {}
    median = c.get("sm_mhz_median")
    if median is None:
        return None
    top = ((rec.get("accelerator") or {}).get("details") or {}).get("clocks_max_sm_mhz")
    slowdown = c.get("slowdown") or []
    if slowdown or (top and median < CLOCK_FRACTION * top):
        return median, top, slowdown
    return None


def _clock_warnings(records):
    by_device = {}
    for rec in records:
        low = clock_below_max(rec)
        if low is None:
            continue
        d = by_device.setdefault((str(rec.get("run_id")), str(device_key(rec))),
                                 {"cases": set(), "lowest": None, "top": low[1], "reasons": set()})
        d["cases"].add(case_key(rec))
        d["lowest"] = low[0] if d["lowest"] is None else min(d["lowest"], low[0])
        d["reasons"].update(low[2])
    out = []
    for (run_id, device), d in sorted(by_device.items()):
        top = f" of {d['top']:.0f} MHz" if d["top"] else ""
        reasons = f"; slowdown reasons: {', '.join(sorted(d['reasons']))}" if d["reasons"] else ""
        out.append(f"run {run_id} device {device}: {len(d['cases'])} case(s) were timed with the SM clock "
                   f"held down (median as low as {d['lowest']:.0f} MHz{top}{reasons}); compare them only "
                   "with records measured at a similar clock (timing.sm_clock)")
    return out


def summarize(records, baseline=None, include_profile=False):
    """Compare records. Returns a dict with ``rows`` (one per case,
    toolchain, mode and implementation), ``errors`` (records with an error),
    ``skipped`` (records of implementations that cannot run there),
    ``accuracy_failures`` (records whose accuracy check failed), ``warnings``
    and ``excluded_profile`` (the number of profile records left out).
    Raises ValueError when an accelerator type has no default baseline and
    none was given."""
    groups = {}
    errors, skipped, accuracy_failures, warnings = [], [], [], []
    excluded = 0
    models = {}
    for rec in records:
        if rec.get("mode") == "profile" and not include_profile:
            excluded += 1
            continue
        if rec.get("error") is not None:
            errors.append(rec)
            continue
        if rec.get("skipped") is not None:
            skipped.append(rec)
            continue
        if accuracy_summary(rec)[2]:
            accuracy_failures.append(rec)
        models.setdefault(rec.get("run_id"), set()).add(accelerator_name(rec))
        key = case_key(rec) + (toolchain_name(rec), rec.get("mode"))
        unit = groups.setdefault(key, {}).setdefault(unit_key(rec), {})
        if rec["impl"] in unit:
            warnings.append(f"duplicate record of {rec['impl']} on {rec['shape']['id']} in run {rec.get('run_id')} "
                            f"replica {rec.get('replica')} device {device_key(rec)}; the first one is kept")
            continue
        unit[rec["impl"]] = rec
    warnings.extend(_clock_warnings(r for unit in groups.values() for u in unit.values() for r in u.values()))
    for run_id, names in sorted(models.items(), key=str):
        if len(names) > 1:
            warnings.append(f"run {run_id} has records from {len(names)} accelerator models "
                            f"({', '.join(sorted(map(str, names)))}); each model has rows of its own")
    rows = []
    for key in sorted(groups, key=str):
        units = groups[key]
        op, acc_type = key[0], key[9]
        base = _baseline_for(acc_type, op, baseline)
        for name in sorted({n for unit in units.values() for n in unit}):
            rows.append(_row(key, base, name, units, warnings))
    return {"rows": rows, "errors": errors, "skipped": skipped, "accuracy_failures": accuracy_failures,
            "warnings": warnings, "excluded_profile": excluded}


def _row(key, base, name, units, warnings):
    medians_by_device, pooled, unit_ratios, tflops = {}, [], [], []
    p10s, p90s, errs = [], [], []
    nonfinite, acc_failed, launch_bound, n_units = 0, False, False, 0
    for ukey, unit in units.items():
        rec = unit.get(name)
        if rec is None:
            continue
        n_units += 1
        # ``ukey`` (``unit_key(rec)``) is an opaque interleave_group_id
        # string for a new-format record, not the pre-RFC #169 tuple it used
        # to be; the run, replica and device this unit belongs to are read
        # from ``rec`` itself instead of unpacked from ``ukey``.
        medians_by_device.setdefault(device_key(rec), []).append(rec["ms_median"])
        tflops.append(rec["tflops"])
        p10s.append(rec["ms_p10"])
        p90s.append(rec["ms_p90"])
        mean_abs, bad, acc_error = accuracy_summary(rec)
        if mean_abs is not None:
            errs.append(mean_abs)
        nonfinite += bad
        acc_failed = acc_failed or bool(acc_error)
        launch_bound = launch_bound or (rec.get("timing") or {}).get("launch_bound") is True
        if base in unit and name != base:
            ratios = paired_ratios(unit[base], rec)
            if ratios is None:
                warnings.append(f"{name} and {base} on {key[1]} in run {rec.get('run_id')} "
                                f"replica {rec.get('replica')} completed different numbers of rounds; "
                                "no ratio for that unit")
            elif ratios:
                pooled.extend(ratios)
                unit_ratios.append(percentile(ratios, 50))
        elif base in unit:
            pooled.append(1.0)
            unit_ratios.append(1.0)
    device_medians = [percentile(v, 50) for v in medians_by_device.values()]
    all_medians = [m for v in medians_by_device.values() for m in v]
    return {
        "op": key[0], "shape": key[1], "phase": key[3], "causal": key[4], "dtype": key[5],
        "layout": key[6], "input": json.loads(key[7]), "timer": key[8], "accelerator_type": key[9],
        "accelerator": key[10], "toolchain": key[11], "mode": key[12],
        "impl": name, "baseline": base, "units": n_units, "devices": len(device_medians),
        "ms_median": percentile(all_medians, 50),
        "ms_p10": percentile(p10s, 50),
        "ms_p90": percentile(p90s, 50),
        "tflops_median": percentile(tflops, 50),
        "device_spread": ((max(device_medians) - min(device_medians)) / min(device_medians)
                          if len(device_medians) > 1 else 0.0),
        "speedup_median": percentile(pooled, 50) if pooled else None,
        "speedup_round_p10": percentile(pooled, 10) if pooled else None,
        "speedup_round_p90": percentile(pooled, 90) if pooled else None,
        "speedup_unit_min": min(unit_ratios) if unit_ratios else None,
        "speedup_unit_max": max(unit_ratios) if unit_ratios else None,
        "mean_abs_error": max(errs) if errs else None,
        "nonfinite": nonfinite,
        "accuracy_failed": acc_failed,
        "launch_bound": launch_bound,
    }


def _fmt(value, spec):
    return "-" if value is None else format(value, spec)


def _error_cell(r):
    if r["accuracy_failed"]:
        return "failed"
    text = _fmt(r["mean_abs_error"], ".2e")
    if r["nonfinite"]:
        text += f" !nonfinite={r['nonfinite']}"
    return text


def format_table(rows):
    header = ["accelerator", "shape", "phase", "mask", "dtype", "layout", "input", "toolchain", "impl",
              "devices", "ms (p10-p90)", "TFLOPS", "x base med (round p10-p90) [unit min-max]", "device spread",
              "mean abs err"]
    lines = [header]
    for r in rows:
        inp = r["input"]
        params = ",".join(f"{v}" for v in inp.get("params", {}).values())
        speed = (f"{_fmt(r['speedup_median'], '.3f')} ({_fmt(r['speedup_round_p10'], '.3f')}-"
                 f"{_fmt(r['speedup_round_p90'], '.3f')}) [{_fmt(r['speedup_unit_min'], '.3f')}-"
                 f"{_fmt(r['speedup_unit_max'], '.3f')}]")
        impl = r["impl"] + (" (base)" if r["impl"] == r["baseline"] else "") + (
            " launch-bound" if r["launch_bound"] else "")
        lines.append([
            str(r["accelerator"]), r["shape"], r["phase"] or "-",
            "-" if r["causal"] is None else ("causal" if r["causal"] else "full"),
            r["dtype"], r["layout"] or "-", inp["distribution"] + (f"({params})" if params else ""),
            str(r["toolchain"]), impl, str(r["devices"]),
            f"{_fmt(r['ms_median'], '.4f')} ({_fmt(r['ms_p10'], '.4f')}-{_fmt(r['ms_p90'], '.4f')})",
            _fmt(r["tflops_median"], ".0f"), speed,
            _fmt(r["device_spread"] * 100, ".1f") + "%", _error_cell(r),
        ])
    widths = [max(len(row[i]) for row in lines) for i in range(len(header))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in lines)


def _where(rec):
    return f"{rec['shape']['id']} {rec['impl']} ({toolchain_name(rec)}, {device_key(rec)})"


def format_errors(errors):
    return "\n".join(f"{_where(e)}: {e['error']}" for e in errors)


def format_report(summary):
    """The table followed by the errors, accuracy failures and warnings."""
    notes = format_notes(summary)
    return format_table(summary["rows"]) + ("\n" + notes if notes else "")


def format_notes(summary):
    """The errors, accuracy failures, warnings and the number of profile
    records left out, as text; empty when there is none."""
    parts = []
    if summary["excluded_profile"]:
        parts.append(f"\n{summary['excluded_profile']} profile record(s) left out (--include-profile compares them)")
    if summary["errors"]:
        parts.append(f"\n{len(summary['errors'])} record(s) with an error:")
        parts.append(format_errors(summary["errors"]))
    if summary.get("skipped"):
        parts.append(f"\n{len(summary['skipped'])} record(s) skipped (not an error):")
        parts.append("\n".join(f"{_where(r)}: {r['skipped']}" for r in summary["skipped"]))
    if summary["accuracy_failures"]:
        parts.append(f"\n{len(summary['accuracy_failures'])} record(s) whose accuracy check failed:")
        parts.append("\n".join(f"{_where(r)}: {r['accuracy']['error']}" for r in summary["accuracy_failures"]))
    if summary["warnings"]:
        parts.append(f"\n{len(summary['warnings'])} warning(s):")
        parts.append("\n".join(summary["warnings"]))
    return "\n".join(parts)


def _excluded(rec):
    return rec.get("error") is not None or rec.get("skipped") is not None or rec.get("mode") == "profile"


def compare_a(records, baseline=None):
    """Comparison (A) (RFC #169 section 4): the per-round ratios between
    each implementation and the baseline, inside one interleave group (one
    process, one device, one attempt, one schedule) and one case -- not
    yet pooled across groups, which is comparison (B1) (``summarize``
    above). Returns a list of rows, one per (interleave group, case,
    implementation): ``ratios`` are the paired per-round values themselves
    (``[1.0] * rounds`` for the baseline against itself); ``warnings`` on a
    row names an ``unknown`` ``clock_policy.mode`` (placed with a warning
    for (A), RFC #169 section 5) and an unbalanced schedule
    (``timing.order.balanced``)."""
    groups = {}
    for rec in records:
        if _excluded(rec):
            continue
        groups.setdefault((unit_key(rec), case_key(rec)), {})[rec["impl"]] = rec
    rows = []
    for (group, case), unit in sorted(groups.items(), key=lambda kv: str(kv[0])):
        acc_type, op = case[9], case[0]
        try:
            base = _baseline_for(acc_type, op, baseline)
        except ValueError:
            continue
        if base not in unit:
            continue
        for name, rec in sorted(unit.items()):
            warnings = []
            if (rec.get("clock_policy") or {}).get("mode") == "unknown":
                warnings.append(f"{_where(rec)}: clock_policy.mode is unknown; ratio placed with a warning")
            if ((rec.get("timing") or {}).get("order") or {}).get("balanced") is False:
                warnings.append(f"{_where(rec)}: timing.order.balanced is false")
            rounds = len((rec.get("timing") or {}).get("ms_rounds") or [])
            ratios = [1.0] * rounds if name == base else paired_ratios(unit[base], rec)
            rows.append({
                "interleave_group_id": group, "op": op, "shape": case[1], "impl": name, "baseline": base,
                "ratios": ratios, "warnings": warnings,
            })
    return rows


def _b2_key(rec):
    """Every field comparison (B2) treats as ``key`` (RFC #169 section 4):
    stricter than (B1) on ``toolchain.versions`` (equal, not just named
    when it differs) and on ``clock_policy`` (equal; callers filter out
    ``unknown`` before grouping, see ``compare_b2``)."""
    tc = rec.get("toolchain") or {}
    cp = rec.get("clock_policy") or {}
    return (
        case_key(rec),
        rec.get("flops_convention"),
        (rec.get("timing") or {}).get("method"), (rec.get("timing") or {}).get("method_version"),
        tc.get("name"), json.dumps(tc.get("versions") or {}, sort_keys=True),
        cp.get("mode"), json.dumps(cp.get("requested") or [], sort_keys=True),
        json.dumps(cp.get("limits") or [], sort_keys=True),
    )


def compare_b2(records, baseline=None):
    """Comparison (B2) (RFC #169 section 4): absolute times and TFLOPS
    across interleave groups, the strictest comparison. A record whose
    ``clock_policy.mode`` is ``unknown`` refuses this comparison outright
    (RFC #169 section 5) rather than being placed with a warning as in (A)
    or (B1); every record this package writes has ``mode: unknown`` until
    step 8a, so this returns no rows and one warning per record left out
    until then. Returns ``{"rows": [...], "warnings": [...]}``."""
    groups, warnings = {}, []
    for rec in records:
        if _excluded(rec):
            continue
        if (rec.get("clock_policy") or {}).get("mode") == "unknown":
            warnings.append(f"{_where(rec)}: clock_policy.mode is unknown; left out of comparison (B2)")
            continue
        groups.setdefault(_b2_key(rec), []).append(rec)
    rows = []
    for key, recs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        case, acc_type, op = key[0], key[0][9], key[0][0]
        try:
            base = _baseline_for(acc_type, op, baseline)
        except ValueError:
            continue
        by_impl = {}
        for rec in recs:
            by_impl.setdefault(rec["impl"], []).append(rec)
        for name, items in sorted(by_impl.items()):
            medians = [r["ms_median"] for r in items if r.get("ms_median") is not None]
            tflops = [r["tflops"] for r in items if r.get("tflops") is not None]
            rows.append({
                "op": op, "shape": case[1], "accelerator": case[10], "toolchain": key[4],
                "impl": name, "baseline": base, "n": len(items),
                "ms_median": percentile(medians, 50) if medians else None,
                "tflops_median": percentile(tflops, 50) if tflops else None,
            })
    return {"rows": rows, "warnings": warnings}
