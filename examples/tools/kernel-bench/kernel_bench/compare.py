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

Grouping -- which fields are a group's identity, which are only worth a
warning when they differ, which record is excluded outright before
grouping, and which field is the one every comparison varies over -- comes
from one place: ``comparability.py``, read from the record schema's own
``x-compare`` annotations (RFC #169 section 4). This module itself never
lists a field by name to make any of those decisions: ``unit_key`` asks
``comparability.unit_key`` for the schema's own ``unit``-annotated paths
instead of reading ``interleave_group_id`` directly; ``summarize``,
``compare_a`` and ``compare_b2`` ask ``comparability.exclusion_category``
for an "errors"/"skipped"/``None`` verdict instead of checking ``error``
or ``skipped`` by name; and ``comparability.group_key``/``differing_warnings``
exclude and scope by whichever path the schema marks ``item`` (``impl``
today) instead of a hardcoded path comparison. It also never reads inside
``accelerator.details`` or ``toolchain.details`` (RFC #169 section 3, "the
core checks the tag, never the content"): device identity for
``summarize``'s own "unit spread" is ``unit_key`` -- common fields or
``interleave_group_id`` -- never a lookup inside ``accelerator.details``,
so a backend's own device-id field name (``uuid``, ``serial``, or none at
all) never matters here. This package's own Jobs give
every replica its own GPU (README, "Known issues"), so one unit is one
device in practice; two records that genuinely ran on one physical device
share one ``interleave_group_id`` only when the caller reused it, which
this package's own writers never do across two process starts. The "timed
with the clock held down" diagnostic reads ``clock_policy.limits`` (a
common field every backend writes the same shape into -- ``backend.py``'s
``Backend.clock_policy``, called once per run in ``runner.Context.__init__``
-- so this module never needs a backend-specific method name here),
not ``accelerator.details``.

``summarize``/``format_table`` is comparison (B1) of RFC #169 section 4
(per-group ratios placed side by side, including other replicas and GPUs of
one run and other runs): records are pooled into one *group* per the
schema's own B1 key fields (case-defining fields, accelerator type and
model, mode -- but, per the RFC's own table, *not* toolchain name or
version, which are B1 ``warn`` fields: a run mixing toolchains is one group
with a warning, not several (RFC row 148/section 4). One group can still
produce more than one *row*, though: the RFC's own words for (B1) are
"placing per-group ratios side by side", not "merging them into one
median" (section 4), so a group's rows are split one per toolchain
actually used by each implementation there -- the group-level warning
naming the mixed toolchains and the one-row-per-toolchain split are not
in tension, they answer two different questions ("does this run mix
toolchains" vs. "what is each toolchain's own ratio").
Within one row, records are pooled into units by ``interleave_group_id``.
``compare_a`` is comparison (A): one interleave group's own per-round
ratios, not yet pooled across groups. ``compare_b2`` compares absolute
times and TFLOPS directly across groups, the strictest comparison; it
refuses a record whose ``clock_policy.mode`` is ``unknown`` (RFC #169
section 5) outright, rather than placing it with a warning as (A) and (B1)
do, and needs no configured baseline at all -- every implementation's own
absolute numbers are reported, including one on an accelerator type
``--baseline`` was never given for. Comparison (C) (``sustained``) is RFC
#169 step 8c and comparison (D) (the sampler check) is step 8b; neither
is implemented here. Nsight Compute's own times never enter any of these
three (RFC
#169 section 8: it locks clocks to boost by default), regardless of
``--include-profile``.

A published (``--format md``/``csv``) table never carries more than
``export --public`` would publish for a field it has its own rule for:
``run_id``, ``replica`` and ``layout`` are opaqued the same way
``export.ExportState``/each field's own ``x-public`` already decide
(``export --public`` substitutes them too), and a
free-text accuracy error or per-row warning is reduced the same way
``export.exception_type_only`` reduces one -- read from ``export`` directly
(``_opaque_run_ids``, ``_opaque_layout_cell``, ``_publish_error_cell``,
``_publish_warnings_cell``, below), never restated as a second copy of its
rules. ``--format text``/``--json`` are unchanged by any of this: both are
for this run's own operator, not for publishing. ``_csv_safe_cell``/
``_md_safe_cell`` then protect every cell of a published table against
formula injection (a cell opened by ``=``/``+``/``-``/``@``/tab/CR, which a
spreadsheet reads as a formula, not text) and markdown cell/table-breakout
injection (pipe, angle bracket, backtick, newline), regardless of which
field the cell came from -- a future column needs no escaping code of its
own.

Imports nothing beyond the standard library and this package's own
``comparability``, ``stats`` and ``export`` (for the publish-time rules
above).
"""

import csv
import io
import math

from . import comparability
from . import export as export_mod
from . import record as record_mod
from .stats import percentile

# Default baseline per (accelerator type, op). Records of another
# accelerator type need --baseline for (B1) and (A); (B2) reports every
# implementation's own numbers either way.
DEFAULT_BASELINE = {
    ("nvidia-gpu", "gemm"): "cublas",
    ("nvidia-gpu", "attention"): "sdpa-cudnn",
    ("nvidia-gpu", "paged_attention"): "vllm-flash-varlen",
}


def accelerator_type(rec):
    return (rec.get("accelerator") or {}).get("type")


def accelerator_name(rec):
    return (rec.get("accelerator") or {}).get("name")


def toolchain_name(rec):
    return (rec.get("toolchain") or {}).get("name")


def unit_key(rec):
    """One process on one device in one attempt, following one schedule:
    ``comparability.unit_key(rec, "B1")``, itself every path the schema
    annotates ``unit`` for (B1) (``interleave_group_id``, RFC #169
    section 4) -- the only scope inside which comparison (A) divides
    records into each other, and the device identity ``summarize``'s own
    "unit spread" groups by, never a lookup inside
    ``accelerator.details``. This module no longer reads
    ``interleave_group_id`` by name itself; it only asks ``comparability``
    for the unit a record belongs to, the same as it asks for a group's
    own key."""
    return comparability.unit_key(rec, "B1")


def _nonfinite_count(value):
    """``value`` as a non-negative element count, or ``0`` for anything
    that is not actually a whole number: ``accuracy.outputs`` has no
    declared shape at the schema level (free-form per implementation),
    so a malformed or hand-edited record's own ``nonfinite`` entry could
    be a string, a dict, a negative number or a fractional one -- never
    trusted as a count without checking first, and never raised on
    either (``int("whatever")`` would crash the whole comparison on one
    bad record), the same "a cell printed in a published table must
    actually be the type it claims to be" rule ``export.py``'s own
    numeric-output check applies."""
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return value if value >= 0 else 0
    if isinstance(value, float) and value.is_integer() and math.isfinite(value):
        return int(value) if value >= 0 else 0
    return 0


def accuracy_summary(rec):
    """``(mean_abs, nonfinite, error)`` of a record: the largest mean absolute
    error over its outputs (None when none was computed or none was finite),
    the number of NaN or infinite elements over its outputs, and the error of
    its accuracy check -- the same single source ``comparability.accuracy_error``
    is, not a second, separately hand-written extraction of it. ``accuracy.outputs``
    has no declared shape at the schema level (free-form per implementation), so
    an entry that is not itself an object (a malformed or hand-edited record) is
    skipped here rather than crashing the moment ``.get`` is called on it, and a
    ``mean_abs`` that is present but not a finite number is skipped the same way
    -- never trusted as a real error magnitude without checking first. An
    integer too large for a C ``double`` to represent at all (``math.isfinite``
    converts an ``int`` through one internally, and raises ``OverflowError``
    rather than returning ``False`` once the value is too big for that
    conversion) is skipped the same way, not left to crash this function: a
    malformed or hand-edited record's own ``mean_abs`` can hold any integer at
    all, not only one a real accuracy check would ever produce.
    ``nonfinite`` is always a genuine non-negative integer (``_nonfinite_count``),
    whatever shape the input record's own ``nonfinite`` entry actually has."""
    acc = rec.get("accuracy") or {}
    outs = acc.get("outputs") or {}
    objs = [o for o in outs.values() if isinstance(o, dict)]
    means = []
    for m in (o.get("mean_abs") for o in objs):
        if isinstance(m, bool) or not isinstance(m, (int, float)):
            continue
        try:
            finite = math.isfinite(m)
        except OverflowError:
            continue
        if finite:
            means.append(m)
    nonfinite = sum(_nonfinite_count(o.get("nonfinite")) for o in objs)
    if outs and len(means) < len(outs):
        nonfinite = max(nonfinite, 1)
    return (max(means) if means else None), nonfinite, comparability.accuracy_error(acc)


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
    backend writes into, RFC #169 section 3), never ``accelerator.details``."""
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
    """One warning per (run, unit) that had any record timed with the SM
    clock held down, naming the run_id and replica (not only the opaque
    ``interleave_group_id``) and the number of distinct *cases* affected
    -- counted by ``rec["case_id"]``, the same hash ``record.compute_case_id``
    produces, so e.g. three distributions of one shape, all throttled,
    count as "3 case(s)", not "1 case(s)" from a key that drops the input
    distribution and timer method."""
    by_unit = {}
    for rec in records:
        low = clock_below_max(rec)
        if low is None:
            continue
        d = by_unit.setdefault((str(rec.get("run_id")), str(unit_key(rec))),
                               {"cases": set(), "lowest": None, "top": low[1], "reasons": set(),
                                "replica": rec.get("replica")})
        d["cases"].add(rec.get("case_id"))
        d["lowest"] = low[0] if d["lowest"] is None else min(d["lowest"], low[0])
        d["reasons"].update(low[2])
    out = []
    for (run_id, unit), d in sorted(by_unit.items()):
        top = f" of {d['top']:.0f} MHz" if d["top"] else ""
        reasons = f"; slowdown reasons: {', '.join(sorted(d['reasons']))}" if d["reasons"] else ""
        out.append(f"run {run_id} replica {d['replica']} unit {unit}: {len(d['cases'])} case(s) were "
                   f"timed with the SM clock held down (median as low as {d['lowest']:.0f} MHz{top}"
                   f"{reasons}); compare them only with records measured at a similar clock "
                   "(timing.sm_clock)")
    return out


def _is_ncu(rec):
    """RFC #169 section 8: Nsight Compute locks clocks to boost by default,
    so its times never enter compare, regardless of --include-profile."""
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
    toolchain. One group still becomes one row per toolchain actually
    used there: the warning says the run mixes toolchains, the rows say
    what each toolchain's own ratio was, and the two are not the same
    question."""
    groups = {}
    errors, skipped, accuracy_failures, warnings = [], [], [], []
    excluded = 0
    models = {}
    collisions = {}
    for rec in records:
        if rec.get("mode") == "profile" and (not include_profile or _is_ncu(rec)):
            # --include-profile must not let an ncu record's clock-locked
            # times in either -- RFC #169 section 8 says they never enter
            # compare, with no --include-profile exception.
            excluded += 1
            continue
        category = comparability.exclusion_category(rec, "B1")
        if category == "errors":
            errors.append(rec)
            continue
        if category == "skipped":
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
            kept_id, new_id = unit[rec["impl"]]["shape"]["id"], rec["shape"]["id"]
            if kept_id == new_id:
                warnings.append(f"duplicate record of {rec['impl']} on {rec['shape']['id']} in run "
                                f"{rec.get('run_id')} replica {rec.get('replica')} unit {unit_key(rec)}; "
                                "the first one is kept")
            else:
                # group_key does not key on shape.id (deliberately: it
                # must not affect shape_key/case_id), so two shapes with
                # different ids but identical case-defining fields (dims,
                # dtype, layout, input) can land in the same group and
                # unit as this implementation's own second record. That
                # is not a duplicate -- it is two distinct shape table
                # rows that happen to collide -- so both ids are kept, on
                # the row, rather than one being dropped.
                collisions.setdefault((key, unit_key(rec), rec["impl"]), []).append(new_id)
                warnings.append(f"{kept_id} and {new_id} on {rec['impl']} in run {rec.get('run_id')} "
                                f"replica {rec.get('replica')} unit {unit_key(rec)} have identical "
                                "case-defining fields (dims, dtype, layout, input) but different shape "
                                "ids; both ids are named on the one row this produces")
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
        group_collisions = {(ukey, impl): ids for (k, ukey, impl), ids in collisions.items() if k == key}
        for name in sorted({n for unit in units.values() for n in unit}):
            # Pooling every unit's ratio for "name" into one row would
            # blend toolchains that disagree (Triton 0.5x on an upstream
            # build, 1.0x on a fork, averaged into a meaningless 0.75x)
            # -- the RFC's own words for (B1) are "placing per-group
            # ratios side by side", never "merging them into one median"
            # (section 4). The group (this case, these
            # units) stays the one the toolchain-mixing warning above is
            # about; only the *rows* this group produces are now split one
            # per toolchain actually used by "name" here.
            by_toolchain = {}
            for ukey, unit in units.items():
                rec = unit.get(name)
                if rec is not None:
                    by_toolchain.setdefault(toolchain_name(rec), {})[ukey] = unit
            for tc in sorted(by_toolchain, key=str):
                rows.append(_row(sample, base, name, by_toolchain[tc], warnings, toolchain=tc,
                                 collisions=group_collisions))
    return {"rows": rows, "errors": errors, "skipped": skipped, "accuracy_failures": accuracy_failures,
            "warnings": comparability.dedupe_counted(warnings), "excluded_profile": excluded}


def _row(sample, base, name, units, warnings, toolchain, collisions=None):
    """One table row: one case, one implementation, one toolchain (the
    caller already filtered ``units`` to the records of ``toolchain``).
    ``sample`` is only a representative of the *group* (B1 does not key
    on toolchain, and groups every impl/toolchain of one case together),
    so the row's own toolchain column must be the caller's ``toolchain``
    argument, not anything read off ``sample`` -- and ``sample`` itself
    is not necessarily one of this row's own contributing records
    either, only some record of the same case;
    publishing reads its identity cells from the first entry of
    ``contributing`` (every unit's own record for ``name``, collected
    below) instead, and validates every other one through
    ``_export_sample``'s own "_units" path. ``collisions``, when given,
    maps ``(unit_key, impl)`` to the extra shape ids a shape.id collision
    found for that unit and implementation (``group_key`` does not key on
    shape.id, so two shapes with different ids but identical
    case-defining fields can land in the same group and unit) -- every id
    involved is then named on this one row's own ``shape`` field, instead
    of only the one that happened to be kept."""
    medians_by_device, pooled, unit_ratios, tflops = {}, [], [], []
    p10s, p90s, errs = [], [], []
    nonfinite, acc_failed, launch_bound, n_units = 0, False, False, 0
    collided_ids, run_ids, contributing = [], set(), []
    for ukey, unit in units.items():
        rec = unit.get(name)
        if rec is None:
            continue
        n_units += 1
        run_ids.add(str(rec.get("run_id")))
        contributing.append(rec)
        collided_ids.extend((collisions or {}).get((ukey, name), []))
        # ``ukey`` is the same interleave-group-based unit identity
        # comparison (A) groups by. Keyed by ``ukey`` for exactly the
        # same reason "units" itself is counted this way below: a count
        # of distinct interleave_group_ids seen in this same loop is not
        # a count of physical devices, so this is "unit_spread" below,
        # not "device_spread".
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
    shape_label = "+".join(dict.fromkeys([s["id"], *collided_ids]))
    return {
        "op": sample["op"], "shape": shape_label, "phase": s.get("phase"), "causal": s.get("causal"),
        "dtype": sample["dtype"], "layout": stored, "input": sample["input"],
        "timer": (sample.get("timing") or {}).get("method"), "accelerator_type": accelerator_type(sample),
        "accelerator": accelerator_name(sample), "toolchain": toolchain,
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
        # Every real record actually pooled into this row (not the
        # group-wide "sample" above, which can be any record of the
        # case -- including one of a *different* impl/toolchain than
        # this row's own -- since one case produces several rows). A
        # published table reads "shape"/"input"/"accelerator"/
        # "toolchain" off the first one's own export_record, and every
        # other one is still run through export_record for its leak
        # check and schema validation alone, so 'kernel-bench compare
        # --format md/csv' really can promise every record behind a row
        # passed 'export --public', not only the one record it happened
        # to read cells from. Never read by anything that is not
        # publishing (format_table's own "text"/"json" paths already use
        # the plain cells above, built from "sample").
        "_units": contributing, "_collided_ids": collided_ids,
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


# -- publishing (--format md/csv): never more than export --public would --

def _opaque_run_ids(values, state):
    """Every run_id in ``values``, replaced with its per-call-consistent
    opaque substitute (``kernel_bench.export.ExportState.opaque``, the
    same rule ``export_record`` applies to a record's own ``run_id`` on
    export, RFC #169 section 9). A published (md/csv) table never
    carries the raw run_id text itself, so this reuses that rule
    directly instead of restating it; ``state`` is one ``ExportState``
    per ``format_table*`` call, so two rows of the same run get the same
    substitute within that call, and a different call never produces
    the same substitute for the same value."""
    seen = sorted({str(v) for v in values if v is not None})
    return ", ".join(state.opaque("run_id", v) for v in seen) or "-"


def _opaque_replica_cell(run_id, replica, state):
    """``replica`` is replaced with a run-local index the same way
    ``export_record`` replaces it (``ExportState.run_local_index``,
    scoped by the already-opaqued ``run_id`` -- never the raw replica
    number, which is as much a run identity as ``run_id`` itself)."""
    if replica is None:
        return "-"
    new_run_id = state.opaque("run_id", run_id)
    return str(state.run_local_index(new_run_id, "replica", replica))


def _opaque_layout_cell(value, state):
    """``layout`` (``kernel_bench/schemas/accelbench-v1alpha1.json``) is
    ``x-public: "replace"``; a published table does not keep it raw
    either -- the one derived string this module reads out of it
    (``stored``) gets the same opaque substitution as a run_id, under its
    own field name so it can never collide with one."""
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


def _export_sample(row, state, batch_known=(), extra_known=(), reveal=False):
    """The real record(s) a row's own ``"_units"``/``"_sample"``/
    ``"_record"`` name (``_row``'s own ``contributing`` list for (B1),
    ``compare_a``/``compare_b2``'s single record for (A)/(B2)), scrubbed
    through ``export.export_record`` with the caller's shared ``state``
    -- the same rule every other publishing helper in this module
    already applies to a run_id or a layout cell, extended to every
    column a published table builds (``shape``, ``input``, ``accelerator``,
    ``toolchain``, ``impl``, ``dtype``, ``phase``, ``timer``, the
    differing-versions column): a published table reads every one of
    those straight off the *first* exported record instead of off the
    raw record, so it can never carry more than ``export --public``
    would. Returns that one export_record result for the caller's own
    cell-building; every further record in ``"_units"`` -- (B1) pools
    more than one record into a row, and every one of them, not only the
    first, must itself pass export -- is also run through export_record
    here, for its own leak check and schema validation alone, so
    'kernel-bench compare --format md/csv' can promise every record
    behind a row passed 'export --public', not only the one record it
    reads cells from. ``batch_known``/``extra_known``/``reveal`` are
    passed straight through to every one of those ``export_record``
    calls, the same as ``export``'s own batch-collected values/
    ``--deny-file``/``--show-secrets``. Raises the same exceptions
    export_record does
    (``UnknownSchemaVersion``, ``PublicExportLeak``, ``record.InvalidRecord``)
    for any one of them; the caller (``cli.py``) turns those into a clean
    error instead of a published row built from a record that export
    itself would have refused."""
    units = row.get("_units")
    if units is not None:
        exported, *rest = units
        out = export_mod.export_record(exported, state, batch_known, extra_known, reveal)
        for rec in rest:
            export_mod.export_record(rec, state, batch_known, extra_known, reveal)
        return out
    sample = row.get("_sample") or row.get("_record")
    return export_mod.export_record(sample, state, batch_known, extra_known, reveal)


_SHAPE_ID_SCHEMA = record_mod.SCHEMA["properties"]["shape"]["properties"]["id"]


def _published_collided_shape_id(value, state):
    """One *collided* shape id, published the exact way ``export_record``
    would publish it under ``shape.id``'s own schema node: raw when it
    is one of shapes.py's built-in rows (``_SHAPE_ID_SCHEMA``'s own
    "x-public-allow" list), opaqued otherwise. The sample's own id
    needs no such helper -- it already went through exactly this rule
    inside ``_export_sample``'s own call to ``export_record`` -- but a
    shape.id collision's *extra* ids (``_row``'s own ``collided_ids``)
    are raw values straight off the comparison, never exported, so they
    need the same rule applied directly here."""
    allow = _SHAPE_ID_SCHEMA.get("x-public-allow")
    if allow is not None and export_mod._allow_matches(value, allow):  # noqa: SLF001 - same rule, one schema node
        return value
    return state.opaque("shape.id", value)


def _published_shape_cell(exported_sample, collided_ids, state):
    """``shape`` the same way ``format_table*`` already built it from the
    raw sample (the sample's own id, already published by
    ``_export_sample``, plus any shape.id collision this row also names,
    each published by ``_published_collided_shape_id``, deduplicated and
    joined with "+") -- plus, when the exported sample still carries
    ``shape.dims`` (``x-public: "keep"``), every dimension
    name/value next to the id(s) so a published table still says what
    was measured (RFC #169 finding F4), not only an opaque or built-in
    label with no numbers behind it."""
    ids_ = [exported_sample["shape"]["id"]] + \
        [_published_collided_shape_id(cid, state) for cid in (collided_ids or [])]
    label = "+".join(dict.fromkeys(ids_))
    dims = exported_sample["shape"].get("dims") or {}
    dims_text = ",".join(f"{k}={v}" for k, v in dims.items())
    return f"{label}({dims_text})" if dims_text else label




_CSV_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe_cell(cell):
    """One CSV cell, safe against formula injection (a cell opened by
    ``=``, ``+``, ``-``, ``@``, a tab or a carriage return is a formula to
    Excel/Sheets/LibreOffice, not text, regardless of what RFC 4180 says)
    -- prefixed with an apostrophe, which every one of those readers
    treats as "force text" and drops from the display. Left alone when
    the whole cell is the literal ``-`` placeholder or a plain number
    that does *not* start with ``+`` (a negative number like "-3.14" is
    never a formula on its own and the apostrophe would otherwise
    corrupt a numeric column; a leading ``+`` gets no such exception --
    every one of those readers evaluates it as a formula regardless of
    whether the rest happens to parse as a number, e.g. "+1").

    ``;`` immediately followed by a formula-start character is also
    neutralised the same way, wherever it sits in the cell, not only at
    the start: ``_render_rows``'s own QUOTE_ALL stops a comma-delimited
    reader from ever splitting a quoted cell apart, but a reader
    configured for ``;`` as its field separator decides where one quoted
    field ends by the same doubled-``"`` rule this writer already uses --
    a reader that gets that rule wrong still treats the text right after
    an in-cell ``;`` as the start of the *next* field, which must not be
    allowed to read as a formula either."""
    if cell == "-":
        return cell
    if not cell.startswith("+"):
        try:
            float(cell)
            return cell
        except ValueError:
            pass
    if cell.startswith(_CSV_FORMULA_START):
        cell = "'" + cell
    for start in _CSV_FORMULA_START:
        cell = cell.replace(";" + start, ";'" + start)
    return cell


_MD_CELL_ESCAPE = str.maketrans({
    "\\": "\\\\", "|": "\\|", "<": "&lt;", ">": "&gt;",
    "&": "&amp;", "`": "\\`", "[": "\\[", "]": "\\]",
    # GFM's own emphasis/strikethrough markers, so a cell like "*impl*" or
    # "a_b_c" never changes how the surrounding cells of the same row
    # render.
    "*": "\\*", "_": "\\_", "~": "\\~",
})

# GFM autolinks a bare "www." prefix, a "scheme://" and an "@" the same
# way it autolinks "https://...", with no
# "[...]" of its own to escape -- a cell starting a sentence this way
# becomes a clickable link (and, on GitHub specifically, "@name" becomes
# an issue/PR mention) even though the table itself is plain data, never
# markdown source. Each trigger is broken with a zero-width space (U+200B,
# invisible once rendered) immediately after its first character, which
# keeps the cell's own text unchanged to a reader while the substring GFM
# matches no longer appears.
_MD_AUTOLINK_TRIGGERS = ("www.", "://", "@")


def _md_break_autolinks(cell):
    for trigger in _MD_AUTOLINK_TRIGGERS:
        cell = cell.replace(trigger, trigger[0] + "\u200b" + trigger[1:])
    return cell


def _md_safe_cell(cell):
    """One cell, safe inside a GitHub-flavoured markdown table: a carriage
    return or newline inside a cell ends the table row and renders
    whatever follows as its own markdown, not as table data (collapsed to
    a space first). Backslash, pipe, angle brackets, ampersand, backtick,
    square brackets and the emphasis/strikethrough markers are then
    escaped so a cell can never close the table cell, open an HTML tag,
    or start a markdown link/image/emphasis; "www.", "://" and "@" are
    separately broken (not escaped -- GFM's autolink rule has no marker
    character of its own to put a backslash in front of) so none of them
    autolinks on its own."""
    cell = cell.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    cell = _md_break_autolinks(cell)
    return cell.translate(_MD_CELL_ESCAPE)


def _scan_rendered_cells_for_leaks(header, body, version_columns=frozenset(), reveal=False):
    """A last-resort net over every cell of a published table, after
    every record that built it already went through ``export_record``
    (``cli.py``'s own compare path). Catches a leak this module's own
    aggregation introduces that no single record field carries on its own
    -- a warning string built from several fields' text, for example --
    not just a leak carried straight through from one record.

    ``version_columns`` names header cells (for example
    ``format_table_b2``'s own "versions (differing only)") whose own
    body column is known, by construction, to hold nothing but
    "pkg=version" pairs built from already-*exported* ``toolchain.
    versions`` maps -- never anything this scanner has not already seen
    through ``export_record``'s own ``_replace_version_local_part``. A
    four-part version like "nvidia-cudnn-cu13=9.15.1.9" parses exactly
    like an IPv4 address the same way ``export.py``'s own
    ``_four_part_version_exempt`` already grants that exact (package,
    major.minor) pair an IPv4-shape exemption inside
    ``_replace_version_local_part``, and a pre-release or dev-dated one
    ("triton=3.3.0rc1") parses exactly like a three-label hostname the
    same way export's own per-value exemption does for
    ``toolchain.versions`` -- but this
    scanner has no field name or per-value check to run, only a
    rendered cell, so the caller grants both exemptions by column
    instead, the narrowest grain this function can check (every value
    in it already crossed export's own type/shape checks, so nothing
    unsafe can be hiding behind either shape). Every other leak category
    still applies to that same column."""
    found = []
    for h_i, cell in enumerate(header):
        for leak in export_mod.scan_text_for_leaks(cell, reveal=reveal):
            prefix = f"{cell!r}" if reveal else f"header column {h_i}"
            found.append(f"{prefix}: {leak}")
    version_idx = {i for i, h in enumerate(header) if h in version_columns}
    for r_i, row in enumerate(body):
        for i, cell in enumerate(row):
            exempt = frozenset({"IPv4 address", "internal hostname"}) if i in version_idx else frozenset()
            for leak in export_mod.scan_text_for_leaks(cell, exempt=exempt, reveal=reveal):
                prefix = f"{cell!r}" if reveal else f"row {r_i} column {i}"
                found.append(f"{prefix}: {leak}")
    return found


def _render_rows(header, body, fmt, version_columns=frozenset(), reveal=False):
    """``body`` (a list of lists of already-formatted cell strings) as a
    GitHub-flavoured markdown table (``fmt="md"``) or as RFC 4180 CSV
    (``fmt="csv"``, via the standard library's own writer -- quoting is
    its job, not a hand-rolled join); ``fmt="text"`` (the default) is the
    pre-existing, fixed-width-column rendering. Every cell of a published
    (md/csv) table is escaped here, in one place, rather than by each
    caller, so a future column needs no escaping code of its own. Scanned
    for a leak (``_scan_rendered_cells_for_leaks``) before escaping, since
    the published formats below only change how a cell renders, never
    what it says. ``version_columns``/``reveal`` are passed straight
    through to that scan -- see its own docstring."""
    if fmt in ("md", "csv"):
        leaks = _scan_rendered_cells_for_leaks(header, body, version_columns=version_columns, reveal=reveal)
        if leaks:
            raise export_mod.PublicExportLeak("; ".join(leaks))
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
        # An unquoted field is only a formula risk in a comma-delimited
        # reader when it starts with one of _CSV_FORMULA_START (handled
        # by _csv_safe_cell's own prefix check), but a semicolon-locale
        # reader (Excel configured for ";" as the field separator) treats
        # the *comma* itself as plain text and instead splits on a
        # literal ";". QUOTE_ALL always quotes every field, which a
        # reader correctly implementing RFC 4180's doubled-quote escaping
        # treats as one opaque text value regardless of separator -- but
        # _csv_safe_cell's own in-cell ";" neutralising is still what
        # protects a reader that gets that escaping wrong and splits the
        # quoted field apart anyway.
        writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_ALL)
        writer.writerow(header)
        writer.writerows(body)
        return buf.getvalue().rstrip("\n")
    return _table(header, body)


def format_table(rows, fmt="text", batch_known=(), extra_known=(), reveal=False):
    header = ["accelerator", "shape", "phase", "mask", "dtype", "layout", "input", "toolchain", "impl",
              "units", "ms (p10-p90)", "TFLOPS", "x base med (round p10-p90) [unit min-max]", "unit spread",
              "mean abs err"]
    # md and csv are meant to be published (RFC #169 section 4, finding
    # F4); they carry one more column, the row's own source run_id(s),
    # opaqued the same way export.py would, and the layout cell is
    # likewise opaqued rather than shown raw (layout is x-public:
    # "replace"; applied here to what compare publishes, not only to
    # what export writes).
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    if publish:
        header = header + ["source_run_ids"]
    body = []
    for r in rows:
        exported = _export_sample(r, state, batch_known, extra_known, reveal) if publish else None
        shape_cell = r["shape"] if not publish else _published_shape_cell(exported, r.get("_collided_ids"), state)
        accelerator_cell = str(r["accelerator"]) if not publish else accelerator_name(exported)
        toolchain_cell = str(r["toolchain"]) if not publish else toolchain_name(exported)
        input_cell = _input_cell(r["input"]) if not publish else _input_cell(exported["input"])
        pub = _published_identity_cells(exported) if publish else None
        impl_value = pub["impl"] if publish else r["impl"]
        dtype_value = pub["dtype"] if publish else r["dtype"]
        phase_value = pub["phase"] if publish else r["phase"]
        causal_value = pub["causal"] if publish else r["causal"]
        speed = (f"{_fmt(r['speedup_median'], '.3f')} ({_fmt(r['speedup_round_p10'], '.3f')}-"
                 f"{_fmt(r['speedup_round_p90'], '.3f')}) [{_fmt(r['speedup_unit_min'], '.3f')}-"
                 f"{_fmt(r['speedup_unit_max'], '.3f')}]")
        # Compared against the row's own *raw* impl/baseline, never the
        # published impl_value: an unlisted implementation's own name is
        # opaqued to a per-export token when publishing, so
        # impl_value == r["baseline"] (comparing a token against the raw
        # baseline name) can never be true even when this row's real
        # implementation genuinely is its own run's baseline, silently
        # dropping the "(base)" annotation the moment the name is not on
        # the allow list. The *displayed* text is still impl_value.
        impl = impl_value + (" (base)" if r["impl"] == r["baseline"] else "") + (
            " launch-bound" if r["launch_bound"] else "")
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        row = [
            accelerator_cell, shape_cell, phase_value or "-",
            "-" if causal_value is None else ("causal" if causal_value else "full"),
            dtype_value, layout_cell, input_cell,
            toolchain_cell, impl, str(r["units"]),
            f"{_fmt(r['ms_median'], '.4f')} ({_fmt(r['ms_p10'], '.4f')}-{_fmt(r['ms_p90'], '.4f')})",
            _fmt(r["tflops_median"], ".0f"), speed,
            _fmt(r["unit_spread"] * 100, ".1f") + "%", _error_cell(r),
        ]
        if publish:
            row.append(_opaque_run_ids(r["run_ids"], state))
        body.append(row)
    return _render_rows(header, body, fmt, reveal=reveal)


def _where(rec):
    """Names a record for an error, warning or skip message: the case, the
    implementation, the toolchain, and the run_id and replica -- ``unit
    ig3f9a...`` alone does not say which Pod or GPU produced the record;
    the interleave group id is kept too, for anyone cross-referencing the
    raw records."""
    return (f"{rec['shape']['id']} {rec['impl']} ({toolchain_name(rec)}, run {rec.get('run_id')} "
            f"replica {rec.get('replica')}, unit {unit_key(rec)})")


def format_errors(errors):
    return "\n".join(f"{_where(e)}: {e['error']}" for e in errors)


def format_report(summary):
    """The table followed by the errors, accuracy failures and warnings,
    always in "text" form: this function always appends ``format_notes``'
    own unredacted notes straight onto the table, including a real
    run_id and replica on every error/skip/accuracy-failure line
    (``_where``) -- safe only for "text", never meant for publishing in
    the first place. A published (md/csv) table's notes are not table
    data at all, and need the redacted form instead (``format_notes_
    redacted``), so the CLI builds an md/csv table through ``format_table``
    directly and sends its own notes to standard error separately,
    rather than ever calling this function with anything but the
    implicit "text" (RFC #169 section 4, finding F4). This function takes
    no ``fmt`` parameter for a caller to request md/csv directly: accepting
    one here would let a caller get a published table with raw,
    unredacted notes appended -- exactly the leak this module's own CLI
    path takes two separate steps to avoid."""
    notes = format_notes(summary)
    return format_table(summary["rows"], "text") + ("\n" + notes if notes else "")


def format_report_a(result):
    """Like ``format_report``, for (A)'s own table: ``compare_a``'s
    ``errors``, ``skipped``, ``accuracy_failures`` and
    ``excluded_profile`` are the same four extra keys ``summarize``
    returns, so one shared ``format_notes`` reports all three the same
    way. Always "text", for the same reason ``format_report`` is -- see
    its own docstring."""
    notes = format_notes(result)
    return format_table_a(result["rows"], "text") + ("\n" + notes if notes else "")


def format_report_b2(result):
    """Like ``format_report``, for (B2)'s own table. Always "text", for
    the same reason ``format_report`` is -- see its own docstring."""
    notes = format_notes(result)
    return format_table_b2(result["rows"], "text") + ("\n" + notes if notes else "")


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


def format_notes_redacted(summary):
    """The same four counts ``format_notes`` reports, with none of its
    own identity-bearing text: ``format_notes`` names a real run_id and
    replica (``_where``) on every error/skip/accuracy-failure line, and
    prints a warning's own free text (which can itself embed either) and
    an accuracy error's own raw message -- none of that belongs on
    standard error next to a ``--format md``/``csv`` table a pipeline may
    capture as part of the published artifact. Used there instead of
    ``format_notes`` unless an operator explicitly passed
    ``--show-secrets``, the same gate every other identity-revealing
    message in this module and ``export.py`` already observes."""
    parts = []
    if summary["excluded_profile"]:
        parts.append(f"\n{summary['excluded_profile']} profile record(s) left out (--include-profile compares them)")
    if summary["errors"]:
        parts.append(f"\n{len(summary['errors'])} record(s) with an error (pass --show-secrets to see them)")
    if summary.get("skipped"):
        parts.append(f"\n{len(summary['skipped'])} record(s) skipped, not an error "
                      "(pass --show-secrets to see them)")
    if summary["accuracy_failures"]:
        parts.append(f"\n{len(summary['accuracy_failures'])} record(s) whose accuracy check failed "
                      "(pass --show-secrets to see them)")
    if summary["warnings"]:
        parts.append(f"\n{len(summary['warnings'])} warning(s) (pass --show-secrets to see them)")
    return "\n".join(parts)


def _table(header, body_rows):
    lines = [header] + body_rows
    widths = [max(len(row[i]) for row in lines) for i in range(len(header))]
    return "\n".join("  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in lines)


def _input_cell(inp):
    inp = inp or {}
    params = ",".join(f"{v}" for v in (inp.get("params") or {}).values())
    return (inp.get("distribution") or "-") + (f"({params})" if params else "")


def _published_identity_cells(exported):
    """``impl``/``dtype``/``shape.phase``/``shape.causal``/``timing.method``
    read off ``exported`` (an already-published record), for the handful
    of table columns every ``format_table*`` function builds straight
    from these fields: a published table must never show more than
    ``export --public`` would, so these come from here, never from the
    raw row dict, the same rule this module already applies to
    ``shape``/``accelerator``/``toolchain``/``input``."""
    shape = exported.get("shape") or {}
    timing = exported.get("timing") or {}
    return {
        "impl": exported.get("impl"),
        "dtype": exported.get("dtype"),
        "phase": shape.get("phase"),
        "causal": shape.get("causal"),
        "timer": timing.get("method"),
    }


def format_table_a(rows, fmt="text", batch_known=(), extra_known=(), reveal=False):
    """``compare_a``'s rows as text (``kernel-bench compare --comparison
    per-group``). Each row names its run, replica, accelerator model,
    toolchain and case (dtype, layout, phase, input distribution and
    timing method, so three rows of the same shape and impl, one per
    ``--dist``, are told apart, and two replicas on two different GPU
    models print as two distinguishable sets of rows, not two identical-
    looking ones). The ratio column is the median of this row's own
    per-round ratios, in parentheses the 10th/90th percentile (not every
    round printed raw -- ``--json`` still has every one of them, in
    ``ratios``), labelled the same way as ``format_table``'s (B1) column:
    a number above 1 means faster than the baseline.

    md and csv are meant to be published (RFC #169 section 4, finding F4):
    ``run``/``replica`` are opaqued the same way ``export`` would, the
    unbounded ``layout`` cell likewise, ``accuracy error`` is reduced to
    just the exception type, and ``warnings`` (free prose this module
    writes, which can embed a raw run_id or replica number) is reduced to
    a count -- the full text of all four stays in ``--format text``/
    ``--json``."""
    header = ["run", "replica", "accelerator", "toolchain", "shape", "dtype", "layout", "phase", "input",
              "timer", "impl", "x base med (round p10-p90), >1 is faster", "launch-bound", "accuracy error",
              "warnings"]
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    body = []
    for r in rows:
        if r["ratios"]:
            ratio_cell = (f"{_fmt(percentile(r['ratios'], 50), '.3f')} "
                          f"({_fmt(percentile(r['ratios'], 10), '.3f')}-"
                          f"{_fmt(percentile(r['ratios'], 90), '.3f')})")
        else:
            ratio_cell = "-"
        run_cell = state.opaque("run_id", r["run_id"]) if publish else str(r["run_id"])
        replica_cell = _opaque_replica_cell(r["run_id"], r["replica"], state) if publish else str(r["replica"])
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        acc_error_cell = _publish_error_cell(r["accuracy_error"]) if publish else (r["accuracy_error"] or "-")
        warnings_cell = _publish_warnings_cell(r["warnings"]) if publish else ("; ".join(r["warnings"]) or "-")
        exported = _export_sample(r, state, batch_known, extra_known, reveal) if publish else None
        shape_cell = r["shape"] if not publish else _published_shape_cell(exported, r.get("_collided_ids"), state)
        accelerator_cell = str(r["accelerator"]) if not publish else accelerator_name(exported)
        toolchain_cell = str(r["toolchain"]) if not publish else toolchain_name(exported)
        input_cell = _input_cell(r["input"]) if not publish else _input_cell(exported["input"])
        pub = _published_identity_cells(exported) if publish else None
        impl_value = pub["impl"] if publish else r["impl"]
        dtype_value = pub["dtype"] if publish else r["dtype"]
        phase_value = pub["phase"] if publish else r["phase"]
        causal_value = pub["causal"] if publish else r["causal"]
        timer_value = pub["timer"] if publish else r["timer"]
        # Raw impl vs. raw baseline, not the published impl_value -- see
        # format_table's own comment; an opaqued, unlisted implementation
        # name serving as its own run's baseline must still show "(base)".
        body.append([run_cell, replica_cell, accelerator_cell, toolchain_cell,
                     shape_cell, dtype_value or "-", layout_cell,
                     ("-" if phase_value is None else phase_value) + ("" if causal_value is None else
                      ("/causal" if causal_value else "/full")),
                     input_cell, timer_value or "-",
                     impl_value + (" (base)" if r["impl"] == r["baseline"] else ""),
                     ratio_cell, "yes" if r["launch_bound"] else "-", acc_error_cell, warnings_cell])
    return _render_rows(header, body, fmt, reveal=reveal)


def _differing_version_keys(case_versions):
    """The package names a list of ``toolchain.versions`` maps (one per
    row of the same case, different implementations or toolchains)
    disagrees on, so ``versions`` prints only what actually differs --
    torch and triton and flash-attn-4 and cuDNN and the rest are not
    worth repeating on every row when most of it is identical. For a
    published table, ``case_versions`` must be the *exported* maps, not
    the raw ones: a replaced version's local part, or a package name
    outside ``toolchain.versions``' own allow list, each get a
    consistent per-export substitute rather than being deleted or merged
    away (``export.py``'s own ``_replace_version_local_part``/
    ``_KEY_SUBSTITUTE_PATHS``), so two toolchains whose real versions
    genuinely differed still differ here too -- comparing the raw maps
    instead would let export's own scrubbing quietly erase the one
    detail that told two different toolchains apart, pooling their
    absolute times into what looks like one row."""
    keys = set()
    for versions in case_versions:
        keys |= set(versions.keys())
    return {k for k in keys if len({repr(versions.get(k)) for versions in case_versions}) > 1}


def format_table_b2(rows, fmt="text", batch_known=(), extra_known=(), reveal=False):
    """``compare_b2``'s rows as text (``kernel-bench compare --comparison
    absolute``). Each row also names its case, since otherwise two rows
    with the same impl/accelerator/toolchain but different cases would be
    indistinguishable, and its accuracy error and nonfinite count, so a
    kernel returning NaNs very fast does not print its TFLOPS looking like
    any correct result. ``versions`` only names the packages that actually
    differ from the other rows of the same case; identical packages are not
    repeated on every row.

    md and csv are meant to be published (RFC #169 section 4): ``run_ids``
    is opaqued the same way ``export`` would, the unbounded ``layout`` cell
    likewise, and ``accuracy error`` is reduced to just the exception type
    -- the full text stays in ``--format text``/``--json``."""
    header = ["accelerator", "shape", "dtype", "layout", "phase", "input", "toolchain",
              "versions (differing only)", "impl", "n", "run_ids", "ms (median)", "TFLOPS (median)",
              "accuracy error", "nonfinite"]
    publish = fmt in ("md", "csv")
    state = export_mod.ExportState() if publish else None
    # Exported once per row, up front, and reused both for the
    # differing-versions grouping below and for every cell this row
    # itself builds -- never exported twice, and the "versions
    # (differing only)" column is computed from these same exported
    # maps, never from the raw ones (see _differing_version_keys).
    exported_by_id = {id(r): _export_sample(r, state, batch_known, extra_known, reveal) for r in rows} \
        if publish else {}
    by_case = {}
    for r in rows:
        by_case.setdefault(r["case_id"], []).append(r)
    differing = {}
    for case_rows in by_case.values():
        if publish:
            case_versions = [(exported_by_id[id(r)].get("toolchain") or {}).get("versions") or {}
                              for r in case_rows]
        else:
            case_versions = [r.get("toolchain_versions") or {} for r in case_rows]
        diff_keys = _differing_version_keys(case_versions)
        for r in case_rows:
            differing[id(r)] = diff_keys
    body = []
    for r in rows:
        exported = exported_by_id.get(id(r))
        versions = ((exported.get("toolchain") or {}).get("versions") or {}) if publish \
            else (r.get("toolchain_versions") or {})
        diff_keys = sorted(differing.get(id(r)) or ())
        versions_cell = ", ".join(f"{k}={versions.get(k)}" for k in diff_keys) or "-"
        layout_cell = _opaque_layout_cell(r["layout"], state) if publish else (r["layout"] or "-")
        run_ids_cell = _opaque_run_ids(r["run_ids"], state) if publish else (",".join(r["run_ids"]) or "-")
        acc_error_cell = _publish_error_cell(r.get("accuracy_error")) if publish \
            else (r.get("accuracy_error") or "-")
        shape_cell = r["shape"] if not publish else _published_shape_cell(exported, r.get("_collided_ids"), state)
        accelerator_cell = str(r["accelerator"]) if not publish else accelerator_name(exported)
        toolchain_cell = str(r["toolchain"]) if not publish else toolchain_name(exported)
        input_cell = _input_cell(r["input"]) if not publish else _input_cell(exported["input"])
        pub = _published_identity_cells(exported) if publish else None
        impl_value = pub["impl"] if publish else r["impl"]
        dtype_value = pub["dtype"] if publish else r["dtype"]
        phase_value = pub["phase"] if publish else r["phase"]
        causal_value = pub["causal"] if publish else r["causal"]
        # Raw impl vs. raw baseline, not the published impl_value -- see
        # format_table's own comment.
        body.append([accelerator_cell, shape_cell, dtype_value or "-", layout_cell,
                     ("-" if phase_value is None else phase_value) + ("" if causal_value is None else
                      ("/causal" if causal_value else "/full")),
                     input_cell, toolchain_cell, versions_cell,
                     impl_value + (" (base)" if r["impl"] == r["baseline"] else ""), str(r["n"]),
                     run_ids_cell, _fmt(r["ms_median"], ".4f"), _fmt(r["tflops_median"], ".0f"),
                     acc_error_cell, str(r.get("nonfinite") or "-")])
    return _render_rows(header, body, fmt, version_columns={"versions (differing only)"}, reveal=reveal)


def compare_a(records, baseline=None):
    """Comparison (A) (RFC #169 section 4): the per-round ratios between
    each implementation and the baseline, inside one interleave group (one
    process, one device, one attempt, one schedule) and one case -- not
    yet pooled across groups, which is comparison (B1) (``summarize``
    above). Grouping is ``comparability.group_key(rec, "A")``, which
    includes ``interleave_group_id`` itself (an (A) key, unlike (B1),
    which excludes it from its own group_key so a case can still pool
    several units -- see ``unit_key`` and ``summarize`` above), so no
    separate unit lookup is needed. Returns
    ``{"rows": [...], "warnings": [...]}``: a row's own ``ratios`` are the
    paired per-round values themselves (``[1.0] * rounds`` for the
    baseline against itself), ``launch_bound`` and ``accuracy_error`` are
    this record's own result (RFC #169 section 4), and ``warnings`` on a
    row names an ``unknown`` ``clock_policy.mode`` (placed with a warning
    for (A), RFC #169 section 5), an unbalanced schedule
    (``timing.order.balanced``), a failed accuracy check and a
    ``launch_bound`` record -- the top-level ``warnings`` instead name a
    kept duplicate, a group with no configured baseline, a group whose
    baseline implementation itself has no usable record and every record
    left out because of an error or a skip, tracked the same way
    ``summarize`` does (``errors``, ``skipped``, ``accuracy_failures``
    and ``excluded_profile`` -- the same four counts on every one of (A),
    (B1) and (B2), so the CLI's exit status and reporting can read any of
    the three results the same way instead of a and b2 looking only at
    ``rows``)."""
    groups, warnings, errors, skipped, accuracy_failures = {}, [], [], [], []
    excluded_profile = 0
    collisions = {}
    for rec in records:
        category = comparability.exclusion_category(rec, "A")
        if category == "errors":
            errors.append(rec)
            continue
        if category == "skipped":
            skipped.append(rec)
            continue
        if rec.get("mode") == "profile":
            excluded_profile += 1
            continue
        reason = comparability.refusal(rec, "A")
        if reason is not None:
            warnings.append(f"{_where(rec)}: {reason}; left out of comparison (A)")
            continue
        if accuracy_summary(rec)[2]:
            accuracy_failures.append(rec)
        key = comparability.group_key(rec, "A")
        unit = groups.setdefault(key, {})
        if rec["impl"] in unit:
            kept_id, new_id = unit[rec["impl"]]["shape"]["id"], rec["shape"]["id"]
            if kept_id == new_id:
                warnings.append(f"duplicate record of {rec['impl']} on {rec['shape']['id']} in run "
                                f"{rec.get('run_id')} replica {rec.get('replica')} unit {unit_key(rec)}; "
                                "the first one is kept")
            else:
                # The same shape.id-collision handling as summarize/(B1)
                # above -- group_key(rec, "A") does not key on shape.id
                # either, so two shapes with different ids but identical
                # case-defining fields collide here the same way; both
                # ids are named on the row instead of one of them
                # silently vanishing.
                collisions.setdefault((key, rec["impl"]), []).append(new_id)
                warnings.append(f"{kept_id} and {new_id} on {rec['impl']} in run {rec.get('run_id')} "
                                f"replica {rec.get('replica')} unit {unit_key(rec)} have identical "
                                "case-defining fields (dims, dtype, layout, input) but different shape "
                                "ids; both ids are named on the one row this produces")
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
            # Without this warning the whole group would be dropped with
            # no diagnostic at all -- e.g. cuBLAS errored out and Triton
            # alone survived, and the group would simply vanish.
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
            shape_label = "+".join(dict.fromkeys([s["id"], *collisions.get((key, name), [])]))
            rows.append({
                "interleave_group_id": rec.get("interleave_group_id"), "op": op, "shape": shape_label,
                "case_id": rec.get("case_id"), "phase": s.get("phase"), "causal": s.get("causal"),
                "dtype": rec.get("dtype"), "layout": stored, "input": rec.get("input"),
                "timer": (rec.get("timing") or {}).get("method"),
                "run_id": rec.get("run_id"), "replica": rec.get("replica"),
                "accelerator": accelerator_name(rec), "toolchain": toolchain_name(rec),
                "impl": name, "baseline": base, "ratios": ratios,
                "launch_bound": (rec.get("timing") or {}).get("launch_bound"),
                "accuracy_error": comparability.accuracy_error(rec.get("accuracy")),
                "warnings": row_warnings,
                # (A) pools nothing -- one row is one real record, unlike
                # (B1)'s own "_units" list -- so _export_sample's
                # "_sample"/"_record" fallback runs export_record on this
                # one record directly; no second record to validate.
                "_sample": rec, "_collided_ids": collisions.get((key, name), []),
            })
    return {"rows": rows, "warnings": comparability.dedupe_counted(warnings), "errors": errors,
            "skipped": skipped, "accuracy_failures": accuracy_failures, "excluded_profile": excluded_profile}


def compare_b2(records, baseline=None):
    """Comparison (B2) (RFC #169 section 4): absolute times and TFLOPS
    across interleave groups, the strictest comparison. A record whose
    ``clock_policy.mode`` is ``unknown`` refuses this comparison outright
    (RFC #169 section 5, ``comparability.refusal``) rather than being
    placed with a warning as in (A) or (B1); every record this package
    writes has ``mode: unknown`` until step 8a, so this returns no rows
    and one warning per record left out until then. Needs no configured
    baseline: every implementation's own absolute numbers are reported,
    whatever accelerator type they came from; ``baseline`` is carried on a
    row only as the name ``--baseline`` or the default table would pick,
    for display. Grouping is ``comparability.group_key(rec, "B2")``, so,
    unlike (B1), implementations on *different* toolchain names or
    versions never merge (both are (B2) keys). Two copies of one record
    (the same ``record_id``, e.g. a log and its JSONL re-export) are
    counted once, not twice -- identified by content, not by ``record_id``
    alone: a writer that assigns ``record_id`` before every implementation
    of one run has been accounted for could, in principle, reuse a
    sequence number, and content identity never depends on that being
    right. Each record's own ``per_record_warnings`` (``warn_if_false`` on
    ``timing.order.balanced``, among others) is also raised here. A row
    also carries ``accuracy_error`` and ``nonfinite``: a kernel returning
    NaNs very fast would otherwise print its TFLOPS like any correct
    result, with nothing in the row or the table saying its accuracy
    check failed -- masked today only because every record refuses this
    comparison until step 8a. Returns
    ``{"rows": [...], "warnings": [...], "errors": [...], "skipped": [...],
    "accuracy_failures": [...], "excluded_profile": N}`` -- the same four
    extra keys (A) and (B1) return."""
    groups, warnings, errors, skipped, accuracy_failures = {}, [], [], [], []
    excluded_profile = 0
    seen = set()
    for rec in records:
        category = comparability.exclusion_category(rec, "B2")
        if category == "errors":
            errors.append(rec)
            continue
        if category == "skipped":
            skipped.append(rec)
            continue
        if rec.get("mode") == "profile":
            excluded_profile += 1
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
        if accuracy_summary(rec)[2]:
            accuracy_failures.append(rec)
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
            nonfinite = sum(accuracy_summary(r)[1] for r in items)
            acc_errors = sorted({accuracy_summary(r)[2] for r in items if accuracy_summary(r)[2]})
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
                "accuracy_error": "; ".join(acc_errors) or None, "nonfinite": nonfinite,
                # Same as (B1): "items" is every record pooled
                # into this row for this impl, not only "sample" (the
                # whole group's first record, which may be a different
                # impl than this row's own); _export_sample's "_units"
                # path validates every one of them through export_record,
                # not only the first. (B2) tracks no shape.id collision
                # of its own.
                "_units": items, "_collided_ids": [],
            })
    return {"rows": rows, "warnings": comparability.dedupe_counted(warnings), "errors": errors,
            "skipped": skipped, "accuracy_failures": accuracy_failures, "excluded_profile": excluded_profile}
