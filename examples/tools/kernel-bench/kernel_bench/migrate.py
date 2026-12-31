"""Convert #168's ``kernel-bench/v1`` records into ``accelbench/v1alpha1``
(RFC #169 section 2; "Impact & Scope", "Migration needed"; "Left to the PR
that touches it": *how migrate fills required fields #168's records do not
have* is decided here, in this PR).

``kernel-bench/v1`` (draft PR #168) never recorded ``attempt``,
``interleave_group_id``, ``case_id``, ``shape_key``, ``clock_policy``,
``telemetry``, ``window``, ``harness``, ``context`` or ``origin``, and its
``accelerator``/``toolchain`` are flat (RFC #169 section 3 moves
family-specific content into ``details``). Every choice below for a field
#168 has no equivalent of is PROVISIONAL (see REPORT.md):

- ``attempt``: one migration run (one call to ``migrate_records``) is one
  attempt, because #168 predates the attempt concept and every one of its
  records already came from a single container run; the caller may pass a
  fixed one (for reproducible tests), otherwise one is made once.
- ``interleave_group_id``: made fresh per distinct (``run_id``, ``replica``,
  accelerator UUID, ``toolchain.name``, ``mode``) -- the exact scope #168's
  own ``compare.py`` used (``unit_key``) before this RFC added ``attempt``
  to it (RFC #169 section 4).
- ``clock_policy``: always ``mode: unknown``, with ``evidence`` naming the
  migration as the reason (#168 never read NVML's clock-lock state).
- ``telemetry``, ``window``, ``harness``, ``context``, ``origin``,
  ``implementation.provenance``, ``suite``: left at "nothing known"
  (``null``/empty), since #168 recorded none of them.
- ``timing.order.balanced``: ``False`` for every migrated record. #168 used
  the rotate-by-one order RFC #169 section 6 names as F8 (not carry-over
  balanced for three or more implementations); rather than guess from how
  many implementations happen to appear in one old run, every migrated
  record takes the stricter reading and is marked unbalanced.
- ``timing.method_version``: ``"0"`` (before RFC #169's own method
  versioning existed).
"""

from . import ids, record
from .runner import to_record_accelerator, to_record_toolchain


class MigrationError(ValueError):
    """An old record ``migrate_records`` cannot convert: not a
    ``kernel-bench/v1`` record, or missing a field it has no fallback for."""


def _group_key(old):
    accelerator = old.get("accelerator") or {}
    toolchain = old.get("toolchain") or {}
    return (old.get("run_id"), old.get("replica"), accelerator.get("uuid"), toolchain.get("name"), old.get("mode"))


def migrate_one(old, run_id, attempt, interleave_group_id, n):
    """One ``accelbench/v1alpha1`` record from one ``kernel-bench/v1``
    record; ``run_id``, ``attempt``, ``interleave_group_id`` and ``n`` (the
    0-based position of this record in the new ``record_id``) are assigned
    by the caller (``migrate_records``), not derived here, so that every
    record of one migrated group shares the identifiers it should."""
    if not isinstance(old, dict) or old.get("record") != record.LEGACY_SCHEMA_ID:
        raise MigrationError(f"not a {record.LEGACY_SCHEMA_ID} record: {old.get('record')!r}")
    for key in ("accelerator", "toolchain", "op", "shape", "dtype", "layout", "input", "mode", "impl"):
        if old.get(key) is None:
            raise MigrationError(f"kernel-bench/v1 record has no {key!r} to migrate")
    shape, dtype, layout, case_input = old["shape"], old["dtype"], old["layout"], old["input"]
    old_timing = old.get("timing") or {}
    new_timing = {
        "method": old_timing.get("method"),
        "method_version": "0",
        "interleaved": True,
        "rounds": old_timing.get("rounds"),
        "rounds_completed": len(old_timing.get("ms_rounds") or []),
        "launches_per_round": old_timing.get("launches_per_round"),
        "warmup_calls": old_timing.get("warmup_calls"),
        "discarded_calls": 0,
        "l2": old_timing.get("l2") or "unknown (kernel-bench/v1 did not record l2 for every method)",
        "order": {
            "design": "rotate-one", "seed": None, "sets": None,
            # PROVISIONAL (module docstring): never claimed balanced for a
            # migrated record.
            "balanced": False, "positions": {}, "predecessors": {},
        },
        "ms_rounds": old_timing.get("ms_rounds") or [],
        "ms_min": old_timing.get("ms_min"), "ms_max": old_timing.get("ms_max"),
        "cpu_issue_ms_rounds": old_timing.get("cpu_issue_ms_rounds"),
        "launch_bound": old_timing.get("launch_bound"),
        "sm_clock": old_timing.get("sm_clock"),
    }
    values = dict(
        record_id=ids.record_id(run_id, old.get("replica"), attempt, n),
        run_id=run_id, replica=old.get("replica"), attempt=attempt,
        interleave_group_id=interleave_group_id, mode=old["mode"], time_utc=old.get("time_utc"),
        accelerator=to_record_accelerator(old["accelerator"]), toolchain=to_record_toolchain(old["toolchain"]),
        impl=old["impl"], impl_source=old.get("impl_source"),
        op=old["op"], shape=shape,
        shape_key=record.compute_shape_key(old["op"], shape, dtype, layout),
        case_id=record.compute_case_id(old["op"], shape, dtype, layout, case_input),
        dtype=dtype, layout=layout, input=case_input, suite=None,
        config=old.get("config") or {"source": "internal", "values": None},
        implementation={"provenance": None},
        timing=new_timing,
        flops=old.get("flops"), tflops=old.get("tflops"),
        ms_median=old.get("ms_median"), ms_p10=old.get("ms_p10"), ms_p90=old.get("ms_p90"),
        flops_convention=old.get("flops_convention"),
        accuracy=old.get("accuracy"), warmup=old.get("warmup"),
        clock_policy={
            "mode": "unknown", "set_by": None,
            "evidence": [f"migrated from {record.LEGACY_SCHEMA_ID} (#168), which predates clock_policy"],
            "requested": [], "limits": [],
        },
        telemetry=None, window=[], profile=old.get("profile"), artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=old.get("error"), skipped=old.get("skipped"),
    )
    return record.new_record(**values)


def migrate_records(records, attempt=None):
    """Every ``accelbench/v1alpha1`` record of the given ``kernel-bench/v1``
    records, as one migration attempt (default: a fresh one, shared by
    every record returned). Raises ``MigrationError`` on the first record
    that is not ``kernel-bench/v1`` or lacks a field with no fallback."""
    attempt = ids.validate_run_id(attempt) if attempt else ids.default_attempt()
    group_ids, counters, out = {}, {}, []
    for old in records:
        key = _group_key(old)
        group_id = group_ids.setdefault(key, ids.new_interleave_group_id())
        run_id = old.get("run_id")
        n = counters.get(run_id, 0)
        counters[run_id] = n + 1
        out.append(migrate_one(old, run_id, attempt, group_id, n))
    return out
