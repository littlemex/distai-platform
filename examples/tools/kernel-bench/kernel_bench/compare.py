"""The compare mode: read records and compare implementations.

A ratio to the baseline is only taken inside one **unit**: the records of
one process on one device, which is one ``interleave_group_id`` (RFC #169
section 4) -- falling back to the pre-RFC #169 tuple ``(run_id, replica,
device, toolchain.name, mode)`` for a record that somehow has none. Inside
a unit, every implementation of a case was timed interleaved with the
baseline, round by round, so the ratio is taken per round (the baseline's
round ``r`` over the implementation's round ``r``) and ``speedup`` > 1 means
faster than the baseline. Records of different units are never divided into
each other.

Grouping, which fields are a group's identity and which are only worth a
warning when they differ, comes from one place: ``comparability.py``, read
from the record schema's own ``x-compare`` annotations (RFC #169 section 4;
review finding 17). This module itself never lists a field by name to
decide whether two records belong together -- it asks ``comparability`` for
the key and for the warnings, for whichever of the RFC's comparisons it is
computing. It also never reads inside ``accelerator.details`` or
``toolchain.details`` (RFC #169 section 3, "the core checks the tag, never
the content"; review finding 18): device identity for ``summarize``'s own
"unit spread" is ``unit_key`` -- the finding's own suggested fix
("use common fields or interleave_group_id") -- never a lookup inside
``accelerator.details``, so a backend's own device-id field name (``uuid``,
``serial``, or none at all) never matters here. This package's own Jobs give
every replica its own GPU (README, "Known issues"), so one unit is one
device in practice; two records that genuinely ran on one physical device
share one ``interleave_group_id`` only when the caller reused it, which
this package's own writers never do across two process starts. The "timed
with the clock held down" diagnostic reads ``clock_policy.limits`` (a
common field the backend writes into, see ``runner.Context._clock_policy``),
not ``accelerator.details``.

``summarize``/``format_table`` is comparison (B1) of RFC #169 section 4
(per-group ratios placed side by side, including other replicas and GPUs of
one run and other runs): records are pooled into one *group* per the
schema's own B1 key fields (case-defining fields, accelerator type and
model, mode -- but, per the RFC's own table, *not* toolchain name or
version, which are B1 ``warn`` fields: a run mixing toolchains is one group
with a warning, not several, review finding 17 -- kept PROVISIONAL per
REPORT.md and confirmed against RFC row 148/section 4). One group can still
produce more than one *row*, though: the RFC's own words for (B1) are
"placing per-group ratios side by side", not "merging them into one
median" (section 4), so a group's rows are split one per toolchain actually
used by each implementation there (review finding 8, round 2) -- the
group-level warning naming the mixed toolchains and the one-row-per-
toolchain split are not in tension, they answer two different questions
("does this run mix toolchains" vs. "what is each toolchain's own ratio").
Within one row, records are pooled into units by ``interleave_group_id``.
``compare_a`` is comparison (A): one interleave group's own per-round
ratios, not yet pooled across groups. ``compare_b2`` compares absolute
times and TFLOPS directly across groups, the strictest comparison; it
refuses a record whose ``clock_policy.mode`` is ``unknown`` (RFC #169
section 5) outright, rather than placing it with a warning as (A) and (B1)
do, and needs no configured baseline at all -- every implementation's own
absolute numbers are reported, including one on an accelerator type
``--baseline`` was never given for (review finding 2). Comparisons (C)
(``sustained``) and (D) (the sampler check) are RFC #169 steps 8c/8d and
are not implemented here. Nsight Compute's own times never enter any of
these three (RFC #169 section 8: it locks clocks to boost by default),
regardless of ``--include-profile`` (review finding 17, round 2).

Imports nothing beyond the standard library.
"""

import csv
import io

from . import comparability
from . import export as export_mod
from .stats import percentile

# Default baseline per (accelerator type, op). Records of another
# accelerator type need --baseline for (B1) and (A); (B2) reports every
# implementation's own numbers either way (review finding 2).
DEFAULT_BASELINE = {
    ("nvidia-gpu", "gemm"): "cublas",
    ("nvidia-gpu", "attention"): "sdpa-cudnn",
}


def accelerator_type(rec):
    return (rec.get("accelerator") or {}).get("type")


def accelerator_name(rec):
    return (rec.get("accelerator") or {}).get("name")


def toolchain_name(rec):
    return (rec.get("toolchain") or {}).get("name")


def unit_key(rec):
    """One process on one device in one attempt, following one schedule:
    accelbench/v1alpha1's ``interleave_group_id`` (RFC #169 section 4) --
    the only scope inside which comparison (A) divides records into each
    other, and (review finding 18) the device identity ``summarize``'s own
    "device spread" groups by, never a lookup inside
    ``accelerator.details``. Falls back to the pre-RFC #169 tuple (run_id,
    replica, toolchain, mode) for a record that somehow has no group id."""
    return rec.get("interleave_group_id") or (
        rec.get("run_id"), rec.get("replica"), toolchain_name(rec), rec.get("mode"))


def case_key(rec):
    """A case's identity for display purposes (not grouping -- grouping is
    ``comparability.group_key``): op, shape, dtype, layout and input, the
    same fields ``record.compute_case_id`` hashes."""
    s = rec["shape"]
    layout = rec.get("layout") or {}
    stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
    return rec["op"], s["id"], s.get("phase"), s.get("causal"), rec["dtype"], stored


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


def clock_below_max(rec):
    """``(median MHz, max MHz, slowdown reasons)`` when ``rec`` was timed with
    the SM clock held down (a slowdown reason was active, or the median was
    below ``CLOCK_FRACTION`` of the maximum), otherwise None. Reads the
    maximum SM clock from ``clock_policy.limits`` (a common field every
    backend writes into, RFC #169 section 3), never ``accelerator.details``
    (review finding 18)."""
    c = (rec.get("timing") or {}).get("sm_clock") or {}
    median = c.get("sm_mhz_median")
    if median is None:
        return None
    top = None
    for entry in (rec.get("clock_policy") or {}).get("limits") or []:
        if isinstance(entry, dict) and entry.get("name") == "clocks_max_sm_mhz":
            top = entry.get("value")
            break
    slowdown = c.get("slowdown") or []
    if slowdown or (top and median < CLOCK_FRACTION * top):
        return median, top, slowdown
    return None


# A case counts as measured below the maximum clock when the median SM clock
# of its rounds was below this fraction of the GPU's maximum SM clock.
CLOCK_FRACTION = 0.9


def _clock_warnings(records):
    by_unit = {}
    for rec in records:
        low = clock_below_max(rec)
        if low is None:
            continue
        d = by_unit.setdefault((str(rec.get("run_id")), str(unit_key(rec))),
                               {"cases": set(), "lowest": None, "top": low[1], "reasons": set()})
        d["cases"].add(case_key(rec))
        d["lowest"] = low[0] if d["lowest"] is None else min(d["lowest"], low[0])
        d["reasons"].update(low[2])
    out = []
    for (run_id, unit), d in sorted(by_unit.items()):
        top = f" of {d['top']:.0f} MHz" if d["top"] else ""
        reasons = f"; slowdown reasons: {', '.join(sorted(d['reasons']))}" if d["reasons"] else ""
        out.append(f"run {run_id} unit {unit}: {len(d['cases'])} case(s) were timed with the SM clock "
                   f"held down (median as low as {d['lowest']:.0f} MHz{top}{reasons}); compare them only "
                   "with records measured at a similar clock (timing.sm_clock)")
    return out


def _is_ncu(rec):
    """RFC #169 section 8: Nsight Compute locks clocks to boost by default,
    so its times never enter compare, regardless of --include-profile
    (review finding 17, round 2)."""
    return (rec.get("profile") or {}).get("tool") == "ncu"


def summarize(records, baseline=None, include_profile=False):
    """Compare records. Returns a dict with ``rows`` (one per case,
    toolchain, mode and implementation), ``errors`` (records with an error),
    ``skipped`` (records of implementations that cannot run there),
    ``accuracy_failures`` (records whose accuracy check failed), ``warnings``
    and ``excluded_profile`` (the number of profile records left out).
    Raises ValueError when an accelerator type has no default baseline and
    none was given.

    Grouping is (B1) (RFC #169 section 4, ``comparability.group_key(rec,
    "B1")``): every field the schema marks a B1 ``key``, which does *not*
    include toolchain name or version -- a run that mixes toolchains is one
    *group* with a warning naming them, not split into one group per
    toolchain (review finding 17; a deliberate change from this module's
    own previous behaviour, see REPORT.md). One group still becomes one row
    per toolchain actually used there (review finding 8, round 2): the
    warning says the run mixes toolchains, the rows say what each
    toolchain's own ratio was, and the two are not the same question."""
    groups = {}
    errors, skipped, accuracy_failures, warnings = [], [], [], []
    excluded = 0
    models = {}
    for rec in records:
        if rec.get("mode") == "profile" and (not include_profile or _is_ncu(rec)):
            # Review finding 17, round 2: --include-profile must not let an
            # ncu record's clock-locked times in either -- RFC #169 section
            # 8 says they never enter compare, with no --include-profile
            # exception.
            excluded += 1
            continue
        if rec.get("error") is not None:
            errors.append(rec)
            continue
        if rec.get("skipped") is not None:
            skipped.append(rec)
            continue
        reason = comparability.refusal(rec, "B1")
        if reason is not None:
            warnings.append(f"{_where(rec)}: {reason}; left out of comparison (B1)")
            continue
        if accuracy_summary(rec)[2]:
            accuracy_failures.append(rec)
        models.setdefault(rec.get("run_id"), set()).add(accelerator_name(rec))
        key = comparability.group_key(rec, "B1")
        unit = groups.setdefault(key, {}).setdefault(unit_key(rec), {})
        if rec["impl"] in unit:
            warnings.append(f"duplicate record of {rec['impl']} on {rec['shape']['id']} in run {rec.get('run_id')} "
                            f"replica {rec.get('replica')} unit {unit_key(rec)}; the first one is kept")
            continue
        unit[rec["impl"]] = rec
    for units in groups.values():
        members = [r for u in units.values() for r in u.values()]
        warnings.extend(comparability.differing_warnings(members, "B1"))
        for rec in members:
            warnings.extend(comparability.per_record_warnings(rec, "B1"))
    warnings.extend(_clock_warnings(r for unit in groups.values() for u in unit.values() for r in u.values()))
    for run_id, names in sorted(models.items(), key=str):
        if len(names) > 1:
            warnings.append(f"run {run_id} has records from {len(names)} accelerator models "
                            f"({', '.join(sorted(map(str, names)))}); each model has rows of its own")
    rows = []
    for key in sorted(groups, key=str):
        units = groups[key]
        sample = next(iter(next(iter(units.values())).values()))
        base = _baseline_for(accelerator_type(sample), sample["op"], baseline)
        for name in sorted({n for unit in units.values() for n in unit}):
            # Review finding 8, round 2: pooling every unit's ratio for
            # "name" into one row blended toolchains that disagree (Triton
            # 0.5x on an upstream build, 1.0x on a fork, averaged into a
            # meaningless 0.75x) -- the RFC's own words for (B1) are
            # "placing per-group ratios side by side", never "merging them
            # into one median" (section 4). The group (this case, these
            # units) stays the one the toolchain-mixing warning above is
            # about; only the *rows* this group produces are now split one
            # per toolchain actually used by "name" here.
            by_toolchain = {}
            for ukey, unit in units.items():
                rec = unit.get(name)
                if rec is not None:
                    by_toolchain.setdefault(toolchain_name(rec), {})[ukey] = unit
            for tc in sorted(by_toolchain, key=str):
                rows.append(_row(sample, base, name, by_toolchain[tc], warnings))
    return {"rows": rows, "errors": errors, "skipped": skipped, "accuracy_failures": accuracy_failures,
            "warnings": comparability.dedupe_counted(warnings), "excluded_profile": excluded}


def _row(sample, base, name, units, warnings):
    medians_by_device, pooled, unit_ratios, tflops = {}, [], [], []
    p10s, p90s, errs = [], [], []
    nonfinite, acc_failed, launch_bound, n_units = 0, False, False, 0
    toolchains, run_ids = set(), set()
    for ukey, unit in units.items():
        rec = unit.get(name)
        if rec is None:
            continue
        n_units += 1
        toolchains.add(toolchain_name(rec))
        # RFC #169 section 4, finding F4 ("published tables were
        # assembled by hand ... with no way back to a run"): every row
        # keeps the run_id(s) of the records behind it, so
        # format_table(..., fmt="md"/"csv") can print them under the
        # table instead of a table a reader cannot trace back.
        run_ids.add(str(rec.get("run_id")))
        # ``ukey`` is the same interleave-group-based unit identity
        # comparison (A) groups by (review finding 18). Keyed by ``ukey``
        # for exactly the same reason "units" itself is counted this way
        # below -- review finding 8, round 2: a "devices" count that is
        # mathematically always equal to "units" (both count distinct
        # interleave_group_ids seen in this same loop) was not a count of
        # physical devices at all, so it is "unit_spread" below, not a
        # second, misleadingly-named copy of "units".
        medians_by_device.setdefault(ukey, []).append(rec["ms_median"])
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
                warnings.append(f"{name} and {base} on {sample['shape']['id']} in run {rec.get('run_id')} "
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
    s = sample["shape"]
    layout = sample.get("layout") or {}
    stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
    return {
        "op": sample["op"], "shape": s["id"], "phase": s.get("phase"), "causal": s.get("causal"),
        "dtype": sample["dtype"], "layout": stored, "input": sample["input"],
        "timer": (sample.get("timing") or {}).get("method"), "accelerator_type": accelerator_type(sample),
        "accelerator": accelerator_name(sample), "toolchain": "/".join(sorted(str(t) for t in toolchains)),
        "mode": sample.get("mode"),
        "impl": name, "baseline": base, "units": n_units,
        "ms_median": percentile(all_medians, 50),
        "ms_p10": percentile(p10s, 50),
        "ms_p90": percentile(p90s, 50),
        "tflops_median": percentile(tflops, 50),
        "unit_spread": ((max(device_medians) - min(device_medians)) / min(device_medians)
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
        "run_ids": sorted(run_ids),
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


def _opaque_run_ids(values, state):
    """Every run_id in ``values``, replaced with its per-call-consistent
    opaque substitute (``kernel_bench.export.ExportState.opaque``, the
    same rule ``export_record`` applies to a record's own ``run_id`` on
    export, RFC #169 section 9). A published (md/csv) table must never
    carry more than ``export`` would publish (review finding 6: these
    used to be the raw run_id text itself), so this reuses that rule
    directly instead of restating it; ``state`` is one ``ExportState``
    per ``format_table*`` call, so two rows of the same run get the same
    substitute and two different calls never collide (review finding 11)."""
    seen = sorted({str(v) for v in values if v is not None})
    return ", ".join(state.opaque("run_id", v) for v in seen) or "-"


def _opaque_layout_cell(value, state):
    """``layout`` (schemas/accelbench-v1alpha1.json) is an open extension
    point with no declared children (RFC #169 section 3, PROVISIONAL);
    ``export.is_bounded`` never keeps an open object's content raw on
    export (export fails closed), so a published table does not either --
    same opaque substitution as a run_id, under its own field name so it
    can never collide with one."""
    if not value or value == "-":
        return "-"
    return state.opaque("layout", str(value))


def _publish_error_cell(text):
    """The published form of free accuracy-error text: just the
    exception type (RFC #169 section 9's rule for ``accuracy.error`` and
    ``accuracy.outputs.*.error``), read from ``export`` rather than
    restated here."""
    return export_mod.exception_type_only(text) if text else "-"


def _publish_warnings_cell(warnings):
    """Per-row warning text is prose this module writes itself, not a
    record field ``export`` has a rule for, and can embed a raw run_id or
    replica number (e.g. "... completed in run 7 replica 0 ..."); a
    published table gets only the count, never the text. The full text
    stays available through ``--format text`` or ``--json``, neither of
    which is meant to be published as-is."""
    return f"{len(warnings)} warning(s)" if warnings else "-"


_CSV_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe_cell(cell):
    """One CSV cell, safe against formula injection (review finding 13's
    companion for CSV: a cell opened by ``=``, ``+``, ``-``, ``@``, a tab
    or a carriage return is a formula to Excel/Sheets/LibreOffice, not
    text, regardless of what RFC 4180 says) -- prefixed with an
    apostrophe, which every one of those readers treats as "force text"
    and drops from the display. Left alone when the whole cell is a
    plain number or the literal ``-`` placeholder, since neither can ever
    be a formula and the apostrophe would otherwise corrupt a numeric
    column (e.g. "-3.14" becoming the text "'-3.14")."""
    if cell == "-":
        return cell
    try:
        float(cell)
        return cell
    except ValueError:
        pass
    if cell.startswith(_CSV_FORMULA_START):
        return "'" + cell
    return cell


_MD_CELL_ESCAPE = str.maketrans({
    "\\": "\\\\", "|": "\\|", "<": "&lt;", ">": "&gt;",
    "&": "&amp;", "`": "\\`", "[": "\\[", "]": "\\]",
})


def _md_safe_cell(cell):
    """One cell, safe inside a GitHub-flavoured markdown table (review
    finding 12's companion: a carriage return or newline inside a cell
    ends the table row and renders whatever follows as its own markdown,
    not as table data -- collapsed to a space first). Backslash, pipe,
    angle brackets, ampersand, backtick and square brackets are then
    escaped so a cell can never close the table cell, open an HTML tag,
    or start a markdown link/image/autolink."""
    cell = cell.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return cell.translate(_MD_CELL_ESCAPE)


def _render_rows(header, body, fmt):
    """``body`` (a list of lists of already-formatted cell strings) as a
    GitHub-flavoured markdown table (``fmt="md"``) or as RFC 4180 CSV
    (``fmt="csv"``, via the standard library's own writer -- quoting is
    its job, not a hand-rolled join); ``fmt="text"`` is the pre-existing,
    fixed-width-column rendering (unchanged, so every caller that already
    checked its exact text keeps passing). Every cell of a published
    (md/csv) table is escaped here, in one place, rather than by each
    caller (review findings 14/15: cell/formula injection), so a future
    column needs no escaping code of its own."""
    if fmt == "md":
        header = [_md_safe_cell(c) for c in header]
        body = [[_md_safe_cell(c) for c in row] for row in body]
        lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
        lines += ["| " + " | ".join(row) + " |" for row in body]
        return "\n".join(lines)
    if fmt == "csv":
        header = [_csv_safe_cell(c) for c in header]
        body = [[_csv_safe_cell(c) for c in row] for row in body]
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(body)
        return buf.getvalue().rstrip("\n")
    return _table(header, body)


def format_table(rows, fmt="text"):
    header = ["accelerator", "shape", "phase", "mask", "dtype", "layout", "input", "toolchain", "impl",
              "units", "ms (p10-p90)", "TFLOPS", "x base med (round p10-p90) [unit min-max]", "unit spread",
              "mean abs err"]
    # md and csv are meant to be published (RFC #169 section 4, finding
    # F4); they carry one more column, the row's own source run_id(s),
    # opaqued the same way export.py would (review finding 6), and the
    # layout cell is likewise opaqued rather than shown raw (it has no
    # bounded schema -- review's "export fails closed" finding, applied
    # here to what compare publishes, not only to what export writes).
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    if publish:
        header = header + ["source_run_ids"]
    body = []
    for r in rows:
        inp = r["input"]
        params = ",".join(f"{v}" for v in inp.get("params", {}).values())
        speed = (f"{_fmt(r['speedup_median'], '.3f')} ({_fmt(r['speedup_round_p10'], '.3f')}-"
                 f"{_fmt(r['speedup_round_p90'], '.3f')}) [{_fmt(r['speedup_unit_min'], '.3f')}-"
                 f"{_fmt(r['speedup_unit_max'], '.3f')}]")
        impl = r["impl"] + (" (base)" if r["impl"] == r["baseline"] else "") + (
            " launch-bound" if r["launch_bound"] else "")
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        row = [
            str(r["accelerator"]), r["shape"], r["phase"] or "-",
            "-" if r["causal"] is None else ("causal" if r["causal"] else "full"),
            r["dtype"], layout_cell, inp["distribution"] + (f"({params})" if params else ""),
            str(r["toolchain"]), impl, str(r["units"]),
            f"{_fmt(r['ms_median'], '.4f')} ({_fmt(r['ms_p10'], '.4f')}-{_fmt(r['ms_p90'], '.4f')})",
            _fmt(r["tflops_median"], ".0f"), speed,
            _fmt(r["unit_spread"] * 100, ".1f") + "%", _error_cell(r),
        ]
        if publish:
            row.append(_opaque_run_ids(r["run_ids"], state))
        body.append(row)
    return _render_rows(header, body, fmt)


def _where(rec):
    return f"{rec['shape']['id']} {rec['impl']} ({toolchain_name(rec)}, unit {unit_key(rec)})"


def format_errors(errors):
    return "\n".join(f"{_where(e)}: {e['error']}" for e in errors)


def format_report(summary, fmt="text"):
    """The table followed by the errors, accuracy failures and warnings."""
    notes = format_notes(summary)
    return format_table(summary["rows"], fmt) + ("\n" + notes if notes else "")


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


def _table(header, body_rows):
    lines = [header] + body_rows
    widths = [max(len(row[i]) for row in lines) for i in range(len(header))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in lines)


def _input_cell(inp):
    inp = inp or {}
    params = ",".join(f"{v}" for v in (inp.get("params") or {}).values())
    return (inp.get("distribution") or "-") + (f"({params})" if params else "")


def format_table_a(rows, fmt="text"):
    """``compare_a``'s rows as text, markdown or CSV (``kernel-bench
    compare --comparison a``, review finding 2; ``--format``, finding F4).
    Each row also names its case (dtype, layout, phase, input distribution
    and timing method; review finding 9, round 2: three rows of the same
    shape and impl, one per ``--dist``, used to print as three identical-
    looking lines). Publishing (md/csv) never shows the layout cell, the
    accuracy error text or the per-row warning text raw -- the same "export
    fails closed" rule applied to what this table publishes, not only to
    what ``export`` writes (review findings 6/14/15); a column added later
    that corresponds to a record field with its own export rule should go
    through that rule here too, not be printed as-is."""
    header = ["shape", "dtype", "layout", "phase", "input", "timer", "impl", "ratios (round by round)",
              "launch-bound", "accuracy error", "warnings"]
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    if publish:
        header = header + ["source_run_ids"]
    body = []
    for r in rows:
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        error_cell = _publish_error_cell(r["accuracy_error"]) if publish else (r["accuracy_error"] or "-")
        warnings_cell = _publish_warnings_cell(r["warnings"]) if publish else ("; ".join(r["warnings"]) or "-")
        row = [r["shape"], r["dtype"] or "-", layout_cell,
               ("-" if r["phase"] is None else r["phase"]) + ("" if r["causal"] is None else
                ("/causal" if r["causal"] else "/full")),
               _input_cell(r["input"]), r["timer"] or "-",
               r["impl"] + (" (base)" if r["impl"] == r["baseline"] else ""),
               "-" if r["ratios"] is None else ", ".join(f"{x:.3f}" for x in r["ratios"]),
               "yes" if r["launch_bound"] else "-", error_cell, warnings_cell]
        if publish:
            row.append(_opaque_run_ids([r.get("run_id")], state))
        body.append(row)
    return _render_rows(header, body, fmt)


def format_table_b2(rows, fmt="text"):
    """``compare_b2``'s rows as text, markdown or CSV (``kernel-bench
    compare --comparison b2``, review finding 2; ``--format``, finding F4).
    Each row also names its case and toolchain versions (review finding 9,
    round 2). Publishing (md/csv) opaques ``run_ids`` and the layout cell
    the same way ``format_table``/``format_table_a`` do, instead of the
    raw text this format shows in ``text``/``--json`` (review finding 6)."""
    header = ["accelerator", "shape", "dtype", "layout", "phase", "input", "toolchain", "versions", "impl",
              "n", "run_ids", "ms (median)", "TFLOPS (median)"]
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    body = []
    for r in rows:
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        run_ids_cell = _opaque_run_ids(r["run_ids"], state) if publish else (",".join(r["run_ids"]) or "-")
        row = [str(r["accelerator"]), r["shape"], r["dtype"] or "-", layout_cell,
               ("-" if r["phase"] is None else r["phase"]) + ("" if r["causal"] is None else
                ("/causal" if r["causal"] else "/full")),
               _input_cell(r["input"]), str(r["toolchain"]), str(r["toolchain_versions"] or "-"),
               r["impl"] + (" (base)" if r["impl"] == r["baseline"] else ""), str(r["n"]),
               run_ids_cell, _fmt(r["ms_median"], ".4f"), _fmt(r["tflops_median"], ".0f")]
        body.append(row)
    return _render_rows(header, body, fmt)


def compare_a(records, baseline=None):
    """Comparison (A) (RFC #169 section 4): the per-round ratios between
    each implementation and the baseline, inside one interleave group (one
    process, one device, one attempt, one schedule) and one case -- not
    yet pooled across groups, which is comparison (B1) (``summarize``
    above). Grouping is ``comparability.group_key(rec, "A")``, which
    includes ``interleave_group_id`` itself (an (A) key, unlike (B1)'s
    ``ratios_per_group``), so no separate unit lookup is needed. Returns
    ``{"rows": [...], "warnings": [...]}``: a row's own ``ratios`` are the
    paired per-round values themselves (``[1.0] * rounds`` for the
    baseline against itself), ``launch_bound`` and ``accuracy_error`` are
    this record's own result (RFC #169 section 4), and ``warnings`` on a
    row names an ``unknown`` ``clock_policy.mode`` (placed with a warning
    for (A), RFC #169 section 5), an unbalanced schedule
    (``timing.order.balanced``), a failed accuracy check and a
    ``launch_bound`` record -- the top-level ``warnings`` instead name a
    kept duplicate, a group with no configured baseline, a group whose
    baseline implementation itself has no usable record and (review
    finding 5, round 2) every record left out because of an error or a
    skip, which this function now tracks the same way ``summarize`` does
    (``errors``, ``skipped``) instead of silently dropping them."""
    groups, warnings, errors, skipped = {}, [], [], []
    for rec in records:
        if rec.get("error") is not None:
            errors.append(rec)
            continue
        if rec.get("skipped") is not None:
            skipped.append(rec)
            continue
        if rec.get("mode") == "profile":
            continue
        reason = comparability.refusal(rec, "A")
        if reason is not None:
            warnings.append(f"{_where(rec)}: {reason}; left out of comparison (A)")
            continue
        key = comparability.group_key(rec, "A")
        unit = groups.setdefault(key, {})
        if rec["impl"] in unit:
            warnings.append(f"duplicate record of {rec['impl']} on {rec['shape']['id']} in run "
                            f"{rec.get('run_id')} replica {rec.get('replica')} unit {unit_key(rec)}; "
                            "the first one is kept")
            continue
        unit[rec["impl"]] = rec
    rows = []
    for key, unit in sorted(groups.items(), key=lambda kv: str(kv[0])):
        sample = next(iter(unit.values()))
        acc_type, op = accelerator_type(sample), sample["op"]
        try:
            base = _baseline_for(acc_type, op, baseline)
        except ValueError:
            warnings.append(f"{op} on accelerator type {acc_type!r}: no default baseline and none given; "
                            "left out of comparison (A)")
            continue
        if base not in unit:
            # Review finding 5, round 2: this used to drop the whole group
            # with no diagnostic at all -- e.g. cuBLAS errored out and
            # Triton alone survived, and the group simply vanished.
            warnings.append(f"{sample['shape']['id']} in run {sample.get('run_id')} replica "
                            f"{sample.get('replica')} unit {unit_key(sample)}: no record of the baseline "
                            f"{base!r} survived to compare the other implementation(s) against; left out "
                            "of comparison (A)")
            continue
        for name, rec in sorted(unit.items()):
            row_warnings = comparability.per_record_warnings(rec, "A")
            rounds = len((rec.get("timing") or {}).get("ms_rounds") or [])
            if name == base:
                ratios = [1.0] * rounds
            else:
                ratios = paired_ratios(unit[base], rec)
                if ratios is None:
                    row_warnings.append(f"{name} and {base} on {sample['shape']['id']} in run "
                                        f"{rec.get('run_id')} replica {rec.get('replica')} completed "
                                        "different numbers of rounds; no ratio for that unit")
            s = rec["shape"]
            layout = rec.get("layout") or {}
            stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
            rows.append({
                "interleave_group_id": rec.get("interleave_group_id"), "op": op, "shape": s["id"],
                "case_id": rec.get("case_id"), "phase": s.get("phase"), "causal": s.get("causal"),
                "dtype": rec.get("dtype"), "layout": stored, "input": rec.get("input"),
                "timer": (rec.get("timing") or {}).get("method"),
                "impl": name, "baseline": base, "ratios": ratios,
                "launch_bound": (rec.get("timing") or {}).get("launch_bound"),
                "accuracy_error": comparability.accuracy_error(rec.get("accuracy")),
                "warnings": row_warnings,
                # Finding F4: one unit is one run_id, so each (A) row names
                # its own, for format_table_a(..., fmt="md"/"csv").
                "run_id": str(rec.get("run_id")),
            })
    return {"rows": rows, "warnings": comparability.dedupe_counted(warnings), "errors": errors,
            "skipped": skipped}


def compare_b2(records, baseline=None):
    """Comparison (B2) (RFC #169 section 4): absolute times and TFLOPS
    across interleave groups, the strictest comparison. A record whose
    ``clock_policy.mode`` is ``unknown`` refuses this comparison outright
    (RFC #169 section 5, ``comparability.refusal``) rather than being
    placed with a warning as in (A) or (B1); every record this package
    writes has ``mode: unknown`` until step 8a, so this returns no rows
    and one warning per record left out until then. Needs no configured
    baseline (review finding 2): every implementation's own absolute
    numbers are reported, whatever accelerator type they came from;
    ``baseline`` is carried on a row only as the name ``--baseline`` or
    the default table would pick, for display. Grouping is
    ``comparability.group_key(rec, "B2")``, so, unlike (B1), implementations
    on *different* toolchain names or versions never merge (both are (B2)
    keys). Two copies of one record (the same ``record_id``, e.g. a log and
    its JSONL re-export) are counted once, not twice (review finding 6,
    round 2) -- identified by content, not by ``record_id`` alone: a writer
    that assigns ``record_id`` before every implementation of one run has
    been accounted for could, in principle, reuse a sequence number, and
    content identity never depends on that being right. Each record's own
    ``per_record_warnings`` (``warn_if_false`` on ``timing.order.balanced``,
    among others) is also raised here, which this function used to skip
    entirely. Returns ``{"rows": [...], "warnings": [...], "errors": [...],
    "skipped": [...]}``."""
    groups, warnings, errors, skipped = {}, [], [], []
    seen = set()
    for rec in records:
        if rec.get("error") is not None:
            errors.append(rec)
            continue
        if rec.get("skipped") is not None:
            skipped.append(rec)
            continue
        if rec.get("mode") == "profile":
            continue
        fingerprint = comparability._hashable(rec)
        if fingerprint in seen:
            warnings.append(f"{_where(rec)}: a byte-for-byte duplicate of a record already counted once "
                            "(e.g. a log and its JSONL re-export of the same record); left out of "
                            "comparison (B2)")
            continue
        seen.add(fingerprint)
        reason = comparability.refusal(rec, "B2")
        if reason is not None:
            warnings.append(f"{_where(rec)}: {reason}; left out of comparison (B2)")
            continue
        warnings.extend(comparability.per_record_warnings(rec, "B2"))
        groups.setdefault(comparability.group_key(rec, "B2"), []).append(rec)
    rows = []
    for key, recs in sorted(groups.items(), key=lambda kv: str(kv[0])):
        sample = recs[0]
        warnings.extend(comparability.differing_warnings(recs, "B2"))
        by_impl = {}
        for rec in recs:
            by_impl.setdefault(rec["impl"], []).append(rec)
        base = baseline or DEFAULT_BASELINE.get((accelerator_type(sample), sample["op"]))
        s = sample["shape"]
        layout = sample.get("layout") or {}
        stored = layout.get("storage") or (layout.get("b") or {}).get("stored") or layout.get("requested")
        for name, items in sorted(by_impl.items()):
            medians = [r["ms_median"] for r in items if r.get("ms_median") is not None]
            tflops = [r["tflops"] for r in items if r.get("tflops") is not None]
            rows.append({
                "op": sample["op"], "shape": s["id"], "case_id": sample.get("case_id"),
                "phase": s.get("phase"), "causal": s.get("causal"), "dtype": sample.get("dtype"),
                "layout": stored, "input": sample.get("input"),
                "timer": (sample.get("timing") or {}).get("method"),
                "accelerator": accelerator_name(sample), "toolchain": toolchain_name(sample),
                "toolchain_versions": (sample.get("toolchain") or {}).get("versions"),
                "run_ids": sorted({str(r.get("run_id")) for r in items}),
                "impl": name, "baseline": base, "n": len(items),
                "ms_median": percentile(medians, 50) if medians else None,
                "tflops_median": percentile(tflops, 50) if tflops else None,
                # Finding F4: every record this row pooled, named, for
                # format_table_b2(..., fmt="md"/"csv").
                "run_ids": sorted({str(r.get("run_id")) for r in items}),
            })
    return {"rows": rows, "warnings": comparability.dedupe_counted(warnings), "errors": errors,
            "skipped": skipped}
