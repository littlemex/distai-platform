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

import hashlib
import re

from . import backend as backend_mod
from . import ids, record

# kernel-bench/v1 (#168) predates both the backend concept and this
# module's replacement for its own reshaping (``runner.to_record_
# accelerator``/``to_record_toolchain``, removed -- review finding 11,
# round 2: every backend now shapes its own accelerator/toolchain record
# and names its own schema tag, with no core-side default for any of
# them). #168 was always, and only, CUDA (there was no other backend to
# be), so every record it ever wrote carries CUDA's own schema tag --
# hardcoded here as the fixed fact of what that old data actually is, not
# imported from ``backends.cuda`` (migrate.py stays a core module; it
# does not come to depend on today's CUDA backend's code to describe
# yesterday's CUDA-only data).
_LEGACY_ACCELERATOR_DETAILS_SCHEMA = "cuda-accelerator/1"
_LEGACY_TOOLCHAIN_DETAILS_SCHEMA = "cuda-toolchain/1"
_LEGACY_TOOLCHAIN_VERSION_KEYS = ("python", "torch_cuda", "cudnn", "triton_module_version")


class MigrationError(ValueError):
    """An old record ``migrate_records`` cannot convert: not a
    ``kernel-bench/v1`` record, or missing a field it has no fallback for."""


_UNSAFE_RUN_ID_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_run_id(run_id):
    """``run_id`` made Pod-label-safe (section 9), mapped deterministically
    when it is not one already (review finding 11): ``kernel-bench/v1``
    never validated ``run_id``, so an old value such as ``"team/run"``
    would otherwise produce the ambiguous ``record_id``
    ``"team/run/0/<attempt>/0"`` -- indistinguishable from a run named
    ``"team"`` with replica ``"run/0"`` -- instead of being rejected or
    rewritten. Characters outside the Pod-label-safe set become ``-``,
    then an 8-character hex digest of the *original* value is appended
    (review finding 2, round 2: "two unsafe IDs that map to the same safe
    one still do not collide" was not actually true -- ``"a/b"`` and
    ``"a.b"`` both sanitise to ``"a-b"`` -- so the digest, not the
    sanitised text alone, is what makes the result unique per distinct
    input). The digest is appended *after* truncating the sanitised part
    to leave room for it, and that truncated part is stripped again
    (review finding 3, round 2: truncating first and stripping first, in
    that order, could leave a trailing ``-`` the original ``.strip()``
    never saw, which ``validate_run_id`` then rejected). An old run_id
    that was *already* safe is returned unchanged, with no digest."""
    try:
        return ids.validate_run_id(run_id)
    except ids.RunIdentityError:
        pass
    digest = hashlib.sha256(str(run_id).encode("utf-8")).hexdigest()[:8]
    base = _UNSAFE_RUN_ID_CHARS.sub("-", str(run_id)).strip("-._")
    base = base[:63 - len(digest) - 1].strip("-._") or "legacy-run"
    return ids.validate_run_id(f"{base}-{digest}")


def _group_key(old, run_id):
    accelerator = old.get("accelerator") or {}
    toolchain = old.get("toolchain") or {}
    return (run_id, old.get("replica"), accelerator.get("uuid"), toolchain.get("name"), old.get("mode"))


def _migrated_limits(old_accelerator):
    """``clock_policy.limits`` from an old flat ``accelerator`` dict
    (review finding 12): #168 never had ``clock_policy`` at all, but it
    did record ``power_limit_w`` and, on some backends, ``clocks_max_sm_mhz``
    directly on ``accelerator`` -- the same two quantities
    ``runner.Context._clock_policy`` turns into ``limits`` entries for a
    record measured today, so a migrated record carries them the same way
    instead of always reporting ``limits: []``."""
    limits = []
    if old_accelerator.get("power_limit_w") is not None:
        limits.append({"name": "power_limit_w", "value": old_accelerator["power_limit_w"], "unit": "W"})
    if old_accelerator.get("clocks_max_sm_mhz") is not None:
        limits.append({"name": "clocks_max_sm_mhz", "value": old_accelerator["clocks_max_sm_mhz"], "unit": "MHz"})
    return limits


def _migrated_profile_and_artifacts(old_profile):
    """``(profile, artifacts)`` from #168's flat ``profile`` block (review
    finding 12): #168 carried ``profiler``, ``version``, ``report``,
    ``report_sha256`` and ``report_bytes`` directly on ``profile``, never
    mapping the report itself into ``artifacts[]`` (RFC #169 section 8) or
    the tool name/version into the new ``profile.tool``/``tool_version``.
    Returns ``(None, [])`` when there was no profile block to migrate."""
    if not old_profile:
        return None, []
    profiler = old_profile.get("profiler")
    new_profile = {
        "tool": profiler, "tool_version": old_profile.get("version"),
        "capture": old_profile.get("capture"), "clock_control": old_profile.get("clock_control"),
        "command": old_profile.get("command"), "returncode": old_profile.get("returncode"),
        "coexistence": old_profile.get("coexistence"),
    }
    if profiler in ("nsys", "ncu"):
        new_profile["ncu_set"] = old_profile.get("ncu_set") if profiler == "ncu" else None
        new_profile["ncu_launch_count"] = old_profile.get("ncu_launch_count") if profiler == "ncu" else None
    artifacts = []
    # Review finding 3, round 2: #168 set profile.report before the run and
    # added report_sha256/report_bytes only once a report was actually
    # written -- an artifact with report set but sha256/bytes still None
    # (the run errored before the report finished) is not an artifact the
    # schema accepts at all (both are required once "artifacts" has an
    # entry), so one is only emitted once every field it needs is present.
    if old_profile.get("report") and old_profile.get("report_sha256") is not None \
            and old_profile.get("report_bytes") is not None:
        artifacts.append({
            "path": old_profile["report"], "sha256": old_profile["report_sha256"],
            "bytes": old_profile["report_bytes"], "kind": "profile-report",
            "tool": profiler, "tool_version": old_profile.get("version"),
        })
    return new_profile, artifacts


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
        # kernel-bench/v1 kept one rounds field, already the rounded-up
        # count it actually ran (its own rotate-one order had no separate
        # notion of "requested before rounding"; review finding 15, round
        # 2 -- accelbench/v1alpha1 splits the two, but a migrated record
        # cannot recover a distinction its source never made).
        "rounds_requested": old_timing.get("rounds"),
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
    new_profile, artifacts = _migrated_profile_and_artifacts(old.get("profile"))
    # Review finding 13, round 2: a legacy record with replica: null (or no
    # replica field at all) used to migrate to run/None/<attempt>/0 --
    # replica is non-null everywhere in accelbench/v1alpha1 (review finding
    # 15), and 0 is the same single-replica default the CLI itself falls
    # back to.
    replica = old.get("replica")
    replica = 0 if replica is None else replica
    values = dict(
        record_id=ids.record_id(run_id, replica, attempt, n),
        run_id=run_id, replica=replica, attempt=attempt,
        interleave_group_id=interleave_group_id, mode=old["mode"], time_utc=old.get("time_utc"),
        accelerator=backend_mod.shape_accelerator(old["accelerator"], _LEGACY_ACCELERATOR_DETAILS_SCHEMA),
        toolchain=backend_mod.shape_toolchain(old["toolchain"], _LEGACY_TOOLCHAIN_DETAILS_SCHEMA,
                                              _LEGACY_TOOLCHAIN_VERSION_KEYS),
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
            "requested": [], "limits": _migrated_limits(old["accelerator"]),
        },
        telemetry=None, window=[], profile=new_profile, artifacts=artifacts,
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=old.get("error"), skipped=old.get("skipped"),
    )
    return record.new_record(**values)


def migrate_records(records, attempt=None):
    """Every ``accelbench/v1alpha1`` record of the given ``kernel-bench/v1``
    records, as one migration attempt (default: a fresh one, shared by
    every record returned). Raises ``MigrationError`` on the first record
    that is not ``kernel-bench/v1``, lacks a field with no fallback, or
    whose ``attempt`` (when given) is not Pod-label-safe (review finding 3,
    round 2 -- ``ids.RunIdentityError`` used to propagate past this
    module's own boundary uncaught). An old ``run_id`` that is not
    Pod-label-safe (section 9) -- #168 never validated it -- is mapped to
    one that is (review finding 11, ``_safe_run_id``); every record is
    grouped and numbered by its *own original* ``run_id`` (review finding
    2, round 2: grouping and numbering by the *mapped* id meant two
    differently-unsafe old ids that happened to map to the same safe
    string were merged into one interleave group and one record_id
    sequence -- grouping by the id #168 itself actually wrote keeps them
    apart regardless of what they sanitise to; ``_safe_run_id``'s own
    digest suffix, above, is a second, independent guard against the same
    collision)."""
    try:
        attempt = ids.validate_run_id(attempt) if attempt else ids.default_attempt()
    except ids.RunIdentityError as e:
        raise MigrationError(str(e)) from e
    group_ids, counters, safe_run_ids, out = {}, {}, {}, []
    for old in records:
        old_run_id = old.get("run_id")
        try:
            run_id = safe_run_ids.setdefault(old_run_id, _safe_run_id(old_run_id))
        except ids.RunIdentityError as e:
            raise MigrationError(str(e)) from e
        key = _group_key(old, run_id)
        group_id = group_ids.setdefault(key, ids.new_interleave_group_id())
        n = counters.get(old_run_id, 0)
        counters[old_run_id] = n + 1
        out.append(migrate_one(old, run_id, attempt, group_id, n))
    return out
