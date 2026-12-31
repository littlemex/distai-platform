"""One machine-readable comparability table, read from the record schema's
own ``x-compare`` annotations (RFC #169 section 4), that comparisons (A),
(B1) and (B2) all read instead of each hand-writing its own set of key and
warn fields (review finding 17: "Comparability lives in both x-compare and
hand-written keys in compare.py. Nothing reads x-compare, and the two
already disagree").

``ROW_PATHS`` names the record paths this table treats as one comparability
unit -- one per row of the RFC's own table in section 4 -- and is the one
place a path is added when a later PR adds a field whose comparability
matters; the *values* for every path always come from
``record.SCHEMA``'s own ``x-compare`` annotation, never a second, hand-typed
copy. A field whose comparability does not matter to A, B1 or B2 (``info``,
``result``) simply never appears in a group key or a warning; it does not
need to be listed here to be valid, because the schema's own annotation
completeness is checked separately by ``test_schema_annotations.py``, not
by this module.

Token vocabulary (shared across every field; no field name is special-cased
in the comparison engine itself, only in this table of paths and in the
schema's own annotation values):

- ``key``: the record is grouped with others only when this field's value
  (JSON-canonicalised for a list or object) is equal.
- ``warn``: does not split the group; a warning names the field when the
  group's members disagree on it.
- ``compared_item``: excluded from the group key; this is the dimension the
  comparison varies over (one row per distinct value), used only for
  ``impl``. The RFC calls this "the compared item" for (A) and "key" for
  (B1)/(B2); both mean the same thing operationally (never part of the
  group, always the per-row dimension), so this table normalises both
  spellings to one token (PROVISIONAL, stated in REPORT.md).
- ``warn_if_false`` / ``warn_if_true`` / ``warn_if_unknown``: a per-record
  warning when the field's own value is that one value, regardless of
  whether other group members agree.
- ``refuse_if_unknown``: a record whose value for this field is literally
  ``"unknown"`` is excluded from the comparison outright, with a warning,
  before grouping; also participates in the key for the records that remain.
- ``warn_if_error``: a per-record warning when the field (``accuracy``)
  reports a failure, next to its own value, not because of a cross-record
  disagreement.
"""

import json

from . import record

ROW_PATHS = (
    ("schema",), ("schema_version",),
    ("record_id",), ("run_id",), ("replica",), ("attempt",), ("time_utc",),
    ("interleave_group_id",),
    ("mode",),
    ("op",), ("shape",), ("dtype",), ("layout",),
    ("input",), ("case_id",),
    ("suite",),
    ("impl",), ("impl_source",),
    ("config",),
    ("implementation", "provenance"),
    ("timing", "method"), ("timing", "method_version"),
    ("timing", "interleaved"),
    ("timing", "rounds"), ("timing", "launches_per_round"), ("timing", "warmup_calls"),
    ("timing", "discarded_calls"),
    ("timing", "order", "design"), ("timing", "order", "seed"), ("timing", "order", "sets"),
    ("timing", "order", "balanced"),
    ("timing", "order", "positions"), ("timing", "order", "predecessors"),
    ("timing", "ms_rounds",),
    ("ms_median",), ("ms_p10",), ("ms_p90",), ("tflops",),
    ("timing", "cpu_issue_ms_rounds"), ("timing", "launch_bound"),
    ("flops",), ("flops_convention",),
    ("accuracy",),
    ("warmup",),
    ("accelerator", "type"), ("accelerator", "name"),
    ("accelerator", "driver"),
    ("accelerator", "index"), ("accelerator", "details"),
    ("toolchain", "name"), ("toolchain", "versions"),
    ("toolchain", "details"),
    ("clock_policy", "mode"),
    ("clock_policy", "requested"), ("clock_policy", "limits"),
    ("clock_policy", "set_by"), ("clock_policy", "evidence"),
    ("telemetry", "sampler"),
    ("telemetry", "source"), ("telemetry", "data"),
    ("window",),
    ("profile", "tool"), ("profile", "tool_version"), ("profile", "capture"),
    ("profile", "clock_control"),
    ("profile", "command"), ("profile", "returncode"), ("profile", "coexistence"),
    ("artifacts",), ("harness",), ("context",), ("origin",),
    ("error",), ("skipped",),
)


def _schema_at(path):
    node = record.SCHEMA
    for key in path:
        node = node["properties"][key]
    return node


def annotation(path, which):
    """The list of tokens ``record.SCHEMA`` assigns ``path`` for comparison
    ``which`` ("A", "B1" or "B2"); always a list, even for one token."""
    val = _schema_at(path)["x-compare"][which]
    return val if isinstance(val, list) else [val]


# ``shape`` and ``layout`` are each annotated ``key`` as one whole object
# (RFC #169 section 4's own table), but each also carries per-record noise
# the schema itself marks ``info`` on their own children -- ``shape.table``/
# ``shape.source`` (provenance, review finding 7) and ``layout.outputs``
# (each implementation's own output tensor layout, never shared by the
# other implementations of one case). Using the raw dict as a group key
# would put every implementation of a case, or every record under a
# renamed suite table, into a group of its own; canonicalising first here
# keeps the group key's actual values exactly what ``record.py``'s own
# ``shape_key``/``case_id`` hashes already agree are the problem-defining
# members, instead of a second, independently-maintained notion of which
# children matter.
_CANONICAL_PATHS = {("shape",): record._shape_for_case, ("layout",): record._layout_for_case}


def get(rec, path):
    v = rec
    for key in path:
        if not isinstance(v, dict):
            return None
        v = v.get(key)
    canon = _CANONICAL_PATHS.get(path)
    return canon(v) if canon is not None else v


def _hashable(v):
    return json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v


def group_key(rec, which):
    """The tuple of ``(path, value)`` pairs this record must match another
    record on to be placed in the same comparability group for comparison
    ``which`` -- every path annotated ``key`` or ``refuse_if_unknown``,
    excluding ``impl`` (the compared item, never part of the group)."""
    key = []
    for path in ROW_PATHS:
        if path == ("impl",):
            continue
        tokens = annotation(path, which)
        if "key" in tokens or "refuse_if_unknown" in tokens:
            key.append((path, _hashable(get(rec, path))))
    return tuple(key)


def differing_warnings(records_in_group, which):
    """One warning per path annotated ``warn`` for ``which`` whose value
    differs across ``records_in_group``."""
    warnings = []
    for path in ROW_PATHS:
        if "warn" not in annotation(path, which):
            continue
        values = {_hashable(get(r, path)) for r in records_in_group}
        if len(values) > 1:
            warnings.append(f"{'.'.join(path)} differs: " + ", ".join(str(v) for v in sorted(values, key=str)))
    return warnings


def accuracy_error(acc):
    acc = acc or {}
    if acc.get("error"):
        return acc["error"]
    for out in (acc.get("outputs") or {}).values():
        if isinstance(out, dict) and out.get("error"):
            return out["error"]
    return None


def per_record_warnings(rec, which):
    """Warnings about ``rec`` on its own (not a disagreement with another
    record): ``warn_if_false``, ``warn_if_true``, ``warn_if_unknown`` and
    ``warn_if_error``."""
    warnings = []
    for path in ROW_PATHS:
        tokens = annotation(path, which)
        value = get(rec, path)
        name = ".".join(path)
        if "warn_if_false" in tokens and value is False:
            warnings.append(f"{name} is false")
        if "warn_if_true" in tokens and value is True:
            warnings.append(f"{name} is true")
        if "warn_if_unknown" in tokens and value == "unknown":
            warnings.append(f"{name} is unknown")
        if "warn_if_error" in tokens:
            err = accuracy_error(value)
            if err:
                warnings.append(f"{name}: {err}")
    return warnings


def refusal(rec, which):
    """Why ``rec`` must be excluded from comparison ``which`` outright
    (``refuse_if_unknown``), or ``None``."""
    for path in ROW_PATHS:
        if "refuse_if_unknown" in annotation(path, which) and get(rec, path) == "unknown":
            return f"{'.'.join(path)} is unknown"
    return None
