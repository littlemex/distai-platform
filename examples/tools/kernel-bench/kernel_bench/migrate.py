"""Convert #168's ``kernel-bench/v1`` records into ``accelbench/v1alpha1``
(RFC #169 section 2; "Impact & Scope", "Migration needed"; "Left to the PR
that touches it": *how migrate fills required fields #168's records do not
have* is decided here, in this PR).

``kernel-bench/v1`` (draft PR #168) never recorded ``attempt``,
``interleave_group_id``, ``case_id``, ``shape_key``, ``clock_policy``,
``telemetry``, ``window``, ``harness``, ``context`` or ``origin``, and its
``accelerator``/``toolchain`` are flat (RFC #169 section 3 moves
family-specific content into ``details``). Every choice below for a field
#168 has no equivalent of is a deliberate decision this module makes on
#168's behalf, not something the old record ever recorded:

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
import os
import re
import tempfile

from . import backend as backend_mod
from . import ids, record

# kernel-bench/v1 (#168) predates both the backend concept and this
# module's replacement for its own reshaping (``backend.shape_
# accelerator``/``shape_toolchain``: every backend shapes
# its own accelerator/toolchain record and names its own schema tag, with
# no core-side default for any of them). #168 was always, and only, CUDA
# (there was no other backend to
# be), so every record it ever wrote carries CUDA's own schema tag --
# hardcoded here as the fixed fact of what that old data actually is, not
# imported from ``backends.cuda`` (migrate.py stays a core module; it
# does not come to depend on today's CUDA backend's code to describe
# yesterday's CUDA-only data).
_LEGACY_ACCELERATOR_DETAILS_SCHEMA = "cuda-accelerator/1"
_LEGACY_TOOLCHAIN_DETAILS_SCHEMA = "cuda-toolchain/1"


def _normalize_legacy_visible_devices(accelerator):
    """``accelerator`` (#168's own flat dict) with its ``visible_devices``
    key, if present, turned from the raw ``CUDA_VISIBLE_DEVICES``/
    ``NVIDIA_VISIBLE_DEVICES`` string #168's own, unfixed envinfo.py wrote
    into an array or null (same representation and splitting rule as
    today's ``backends.cuda.envinfo.normalize_visible_devices`` -- kept as
    its own copy here, not imported, for the same reason this module
    hardcodes ``_LEGACY_ACCELERATOR_DETAILS_SCHEMA`` instead of asking
    ``backends.cuda`` what CUDA's schema tag is today: #168's data is a
    fixed historical fact, not something that should drift if the CUDA
    backend's own representation ever changes). A value that is already
    ``None`` or a list (a record already migrated once) is returned
    unchanged."""
    if "visible_devices" not in accelerator:
        return accelerator
    raw = accelerator["visible_devices"]
    if raw is None or isinstance(raw, list):
        return accelerator
    out = dict(accelerator)
    out["visible_devices"] = raw.split(",") if raw else []
    return out
_LEGACY_TOOLCHAIN_VERSION_KEYS = ("python", "torch_cuda", "cudnn", "triton_module_version")


class MigrationError(ValueError):
    """An old record ``migrate_records`` cannot convert: not a
    ``kernel-bench/v1`` record, or missing a field it has no fallback for."""


_UNSAFE_RUN_ID_CHARS = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_run_id(run_id):
    """``run_id`` made Pod-label-safe (section 9), mapped deterministically
    when it is not one already: ``kernel-bench/v1`` never validated
    ``run_id``, so an old value such as ``"team/run"`` would otherwise
    produce the ambiguous ``record_id`` ``"team/run/0/<attempt>/0"`` --
    indistinguishable from a run named ``"team"`` with replica ``"run/0"``
    -- instead of being rejected or rewritten. Characters outside the
    Pod-label-safe set become ``-``, then an 8-character hex digest of the
    *original* value is appended, since the sanitised text alone is not
    unique: ``"a/b"`` and ``"a.b"`` both sanitise to ``"a-b"``, so without
    the digest two unsafe ids that map to the same safe one would
    collide. The digest is appended *after* truncating the sanitised part
    to leave room for it, and that truncated part is stripped again, so
    that truncating first and stripping second, in that order, cannot
    leave a trailing ``-`` the final ``.strip()`` never saw, which
    ``validate_run_id`` would then reject. An old run_id that was
    *already* safe is returned unchanged, with no digest."""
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
    """``clock_policy.limits`` from an old flat ``accelerator`` dict.
    #168 never had ``clock_policy`` at all, but it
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
    """``(profile, artifacts)`` from #168's flat ``profile`` block. #168
    carried ``profiler``, ``version``, ``report``,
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
    # #168 set profile.report before the run and added
    # report_sha256/report_bytes only once a report was actually written
    # -- an artifact with report set but sha256/bytes still None (the run
    # errored before the report finished) is not an artifact the schema
    # accepts at all (both are required once "artifacts" has an entry),
    # so one is only emitted once every field it needs is present.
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
        # notion of "requested before rounding"; accelbench/v1alpha1
        # splits the two, but a migrated record cannot recover a
        # distinction its source never made).
        "rounds_requested": old_timing.get("rounds"),
        "rounds": old_timing.get("rounds"),
        "rounds_completed": len(old_timing.get("ms_rounds") or []),
        "launches_per_round": old_timing.get("launches_per_round"),
        "warmup_calls": old_timing.get("warmup_calls"),
        "discarded_calls": 0,
        "l2": old_timing.get("l2") or "unknown (kernel-bench/v1 did not record l2 for every method)",
        "order": {
            "design": "rotate-one", "seed": None, "sets": None,
            # Never claimed balanced for a migrated record (see the
            # module docstring's timing.order.balanced entry).
            "balanced": False, "positions": {}, "predecessors": {},
        },
        "ms_rounds": old_timing.get("ms_rounds") or [],
        "ms_min": old_timing.get("ms_min"), "ms_max": old_timing.get("ms_max"),
        "cpu_issue_ms_rounds": old_timing.get("cpu_issue_ms_rounds"),
        "launch_bound": old_timing.get("launch_bound"),
        "sm_clock": old_timing.get("sm_clock"),
    }
    new_profile, artifacts = _migrated_profile_and_artifacts(old.get("profile"))
    # A legacy record with replica: null (or no replica field at all)
    # must not migrate to run/None/<attempt>/0: replica is non-null
    # everywhere in accelbench/v1alpha1, and 0 is the same single-replica
    # default the CLI itself falls back to.
    replica = old.get("replica")
    replica = 0 if replica is None else replica
    values = dict(
        record_id=ids.record_id(run_id, replica, attempt, n),
        run_id=run_id, replica=replica, attempt=attempt,
        interleave_group_id=interleave_group_id, mode=old["mode"], time_utc=old.get("time_utc"),
        accelerator=backend_mod.shape_accelerator(
            _normalize_legacy_visible_devices(old["accelerator"]), _LEGACY_ACCELERATOR_DETAILS_SCHEMA),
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


def _source(sources, i, old_run_id):
    """A prefix naming where a failing record came from, for
    ``MigrationError``: ``sources[i]`` (a
    ``"path:line"`` string, when the caller tracked one -- see
    ``record.read_legacy_jsonl``'s own ``sources`` argument) and the
    record's own (old, not yet remapped) ``run_id``, which ``migrate``'s
    own JSONL input generally has even when unreadable as anything else.
    Never raises; produces the best available description, down to
    nothing when neither is known."""
    where = sources[i] if sources is not None and i < len(sources) else None
    parts = [p for p in (where, f"run_id {old_run_id!r}" if old_run_id is not None else None) if p]
    return f"{', '.join(parts)}: " if parts else ""


def migrate_records(records, attempt=None, sources=None):
    """Every ``accelbench/v1alpha1`` record of the given ``kernel-bench/v1``
    records, as one migration attempt (default: a fresh one, shared by
    every record returned). Raises ``MigrationError`` (never a bare
    ``ids.RunIdentityError``, which stays inside this module's own
    boundary) on the first record that is not ``kernel-bench/v1``, lacks
    a field with no fallback, or whose ``attempt`` (when given) is not
    Pod-label-safe. An old ``run_id`` that is not Pod-label-safe
    (section 9) -- #168 never validated it -- is mapped to one that is
    (``_safe_run_id``); every record is grouped and numbered by its *own
    original* ``run_id``, not by the mapped id: grouping and numbering by
    the mapped id would merge two differently-unsafe old ids that happen
    to map to the same safe string into one interleave group and one
    record_id sequence, while grouping by the id #168 itself actually
    wrote keeps them apart regardless of what they sanitise to
    (``_safe_run_id``'s own digest suffix, above, is a second,
    independent guard against the same collision). ``sources``, when
    given, is a list of ``"path:line"`` strings positionally matching
    ``records`` (``cli.py`` builds one from
    ``record.read_legacy_jsonl``'s own ``sources`` argument); every error
    this function raises is then prefixed with the file, line and
    original run_id of the record that failed, e.g. "kernel-bench/v1
    record has no 'layout' to migrate" names all three, in a file that
    can hold thousands of records."""
    try:
        attempt = ids.validate_run_id(attempt) if attempt else ids.default_attempt()
    except ids.RunIdentityError as e:
        raise MigrationError(str(e)) from e
    group_ids, counters, safe_run_ids, out = {}, {}, {}, []
    for i, old in enumerate(records):
        old_run_id = old.get("run_id") if isinstance(old, dict) else None
        where = _source(sources, i, old_run_id)
        try:
            run_id = safe_run_ids.setdefault(old_run_id, _safe_run_id(old_run_id))
        except ids.RunIdentityError as e:
            raise MigrationError(f"{where}{e}") from e
        key = _group_key(old, run_id)
        group_id = group_ids.setdefault(key, ids.new_interleave_group_id())
        n = counters.get(old_run_id, 0)
        counters[old_run_id] = n + 1
        try:
            out.append(migrate_one(old, run_id, attempt, group_id, n))
        except MigrationError as e:
            raise MigrationError(f"{where}{e}") from e
    return out


def render_lines(records):
    """Every migrated record, each dumped (and so validated against the
    accelbench/v1alpha1 schema) in memory, as a list of JSON lines -- before
    a single byte of any output file is touched.

    ``record.dumps`` raises ``record.InvalidRecord`` on the first record that
    fails the schema (for example, a legacy #168 record whose
    ``accelerator.details.visible_devices`` was not normalized --
    see ``_normalize_legacy_visible_devices`` above). Calling this before
    any file is opened for writing means that failure, mid-batch, never
    leaves a partially written or zero-byte ``--out`` file behind."""
    return [record.dumps(rec) for rec in records]


def write_atomically(out_path, lines):
    """Write ``lines`` (already validated by ``render_lines``) to ``out_path``,
    refusing to touch an existing file at that path.

    The file is written under a temporary name in the same directory as
    ``out_path`` and only given its final name by ``os.link``, which fails
    with ``FileExistsError`` if ``out_path`` already exists -- the same
    exclusive-create contract ``migrate``'s CLI already promised, but now
    reached without ever creating ``out_path`` itself before every line is
    known to be valid (RFC #169 section 5 documents this same
    temporary-name-then-link pattern for the run store)."""
    directory = os.path.dirname(os.path.abspath(out_path)) or "."
    fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=".migrate-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for line in lines:
                f.write(line + "\n")
        os.link(tmp_path, out_path)
    finally:
        os.remove(tmp_path)
