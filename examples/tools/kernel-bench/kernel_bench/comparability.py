"""One machine-readable comparability table, read from the record schema's
own ``x-compare`` annotations (RFC #169 section 4), that comparisons (A),
(B1) and (B2) all read instead of each hand-writing its own set of key and
warn fields.

``ROW_PATHS`` is derived by walking ``record.SCHEMA`` itself, so it cannot
drift out of step with a schema that grows: ``schema_version``'s ``major``
and ``minor`` carry different annotations and so are two separate paths,
not one, and every leaf the schema declares (including
``profile.ncu_set``/``timing.l2``) is listed without a hand-typed list to
keep in step by hand. A node with declared ``properties``
recurses into each *child*'s own path, since a child's own annotation can
differ from its container's (``shape`` is a whole-object ``key``, but its
own ``table``/``source`` children are ``info`` -- RFC #169 section 4) --
*unless* every one of those children is ``info``/``result``-only (no
token the engine reads at all), in which case recursing would lose the
container's own signal for no gain, so the container's own path is used
instead and the container, hashed or warned on as a whole, becomes the
comparability unit (``accuracy`` is one: its own ``warn_if_error`` for (A)
would otherwise be lost to recursing into children -- ``reference``,
``outputs``, ... -- that are all ``info``/``result``-only). A node with no
declared ``properties`` at all (a true leaf, or an extension point such as
``layout``/``accelerator.details`` whose content is not individually
declared) always contributes its own path.

Token vocabulary, read from the schema's own annotation values and shared
across every field. Three fields carry an extra token alongside their
literal RFC-table value, because the RFC's own table prints them in prose
rather than as one of the four values ``x-compare`` defines, precisely
because a literal ``key``/``warn``/``result``/``info`` cannot say what
they mean on its own -- the extra token is what the engine actually reads
to do the thing the prose describes, the same way ``warn_if_false`` et al.
already refine plain ``warn``:

- ``item``: this comparison's one "compared item" (RFC #169 section 4,
  ``impl``, "the compared item" for (A)): the dimension every comparison
  varies over, one row or one scope per distinct value, so it can never
  gate group membership the way an ordinary ``key`` field does, however
  its own literal token reads. ``group_key`` excludes every ``item`` path
  from the group tuple regardless of its literal token, and
  ``differing_warnings`` scopes its own per-field disagreement check to
  one ``item`` value at a time instead of across the whole group (two
  implementations legitimately choosing a different ``config.source``,
  for example, is not a disagreement to warn about).
- ``unit``: this comparison's finer unit identity within one group (RFC
  #169 section 4, ``interleave_group_id``, "ratios per group" for (B1)):
  a group still pools every unit (grouping ignores this token entirely,
  same as ``info``), but ``comparability.unit_key`` reads every ``unit``
  path to tell two different processes/devices apart *inside* one group,
  for ratio pairing and the unit-spread diagnostic.
- ``exclude_error`` / ``exclude_skipped``: a record whose value here is
  not ``null`` is excluded from this comparison outright, before grouping,
  and bucketed as an "error" or "skipped" record respectively (RFC #169
  section 4, ``error``: "a record with an error is never compared", same
  for ``skipped``) -- read through ``exclusion_category``.
- ``key``: the record is grouped with others only when this field's value
  (JSON-canonicalised for a list or object) is equal.
- ``warn``: does not split the group; a warning names the field when the
  group's members disagree on it (scoped to one ``item`` value at a time,
  above, when the comparison has one).
- ``warn_if_false`` / ``warn_if_true`` / ``warn_if_unknown``: a per-record
  warning when the field's own value is that one value, regardless of
  whether other group members agree.
- ``refuse_if_unknown``: a record whose value for this field is literally
  ``"unknown"`` is excluded from the comparison outright, with a warning,
  before grouping; also participates in the key for the records that remain.
- ``refuse_unless_true``: a record whose value for this field is not
  literally ``True`` is excluded from the comparison outright, with a
  warning (RFC #169 section 4, ``timing.interleaved``: "key (true)").
- ``warn_if_error``: a per-record warning when the field (``accuracy``)
  reports a failure, next to its own value, not because of a cross-record
  disagreement.

``layout`` is read through ``record._layout_for_case`` (``_CANONICAL_PATHS``)
rather than its raw value, since its own children are an extension point
the schema does not declare and so cannot exclude from hashing on its own.
"""

import json
from collections import Counter

from . import record

# Tokens the comparison engine never reads (group_key, differing_warnings,
# per_record_warnings and refusal all ignore them): display-only.
_INERT_TOKENS = {"info", "result"}


def _tokens_of(xc):
    """Every token ``xc`` (one ``x-compare`` value, already one "which"
    column) names, as a set; ``xc`` is a single token or a list of them."""
    return set(xc if isinstance(xc, list) else [xc])


def _actionable(xc):
    """True when some "which" column of ``xc`` (a field's whole
    ``x-compare`` dict) carries a token the engine reads."""
    return bool(xc) and any(_tokens_of(v) - _INERT_TOKENS for v in xc.values())


def _iter_paths(node, path=()):
    """Every path this comparability table should know about, under
    ``node`` (``record.SCHEMA`` at the top). A container with declared
    ``properties`` recurses into its children, each contributing its *own*
    annotation (``shape`` is a whole-object ``key``, but its own
    ``table``/``source`` children are ``info`` -- RFC #169 section 4)
    -- *unless* none of those children carry a token the engine reads at
    all, in which case recursing would lose the container's own signal
    for no gain, and the container itself, hashed as a whole, is the
    comparability unit instead (``config.cache``'s own ``warn`` would
    otherwise vanish, because every one of its declared children --
    ``store``, ``key``, ``hit``, ``reason`` -- is ``info``). A node with
    no declared ``properties`` at all (a true leaf, or an extension point
    such as ``layout``/``accelerator.details`` whose content is not
    individually declared) is always the comparability unit."""
    props = node.get("properties")
    if props:
        if path and not any(_actionable(child.get("x-compare")) for child in props.values()):
            yield path
        else:
            for key, child in props.items():
                yield from _iter_paths(child, path + (key,))
    elif path:
        yield path


ROW_PATHS = tuple(_iter_paths(record.SCHEMA))

# ``layout``'s own children (op-dependent tensor storage, plus each
# implementation's own ``outputs``) are not individually declared in the
# schema at all (RFC #169 section 3's extension-point convention), so
# walking to leaves cannot exclude ``outputs`` the way it naturally excludes
# ``shape.table``/``shape.source`` (both individually declared, ``info``).
# This is the one remaining hand-written canonicalisation; it is read
# here, not duplicated, from ``record._layout_for_case``.
_CANONICAL_PATHS = {("layout",): record._layout_for_case}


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


def item_path(which):
    """The one path ``ROW_PATHS`` carries the ``item`` token on for
    comparison ``which`` -- RFC #169 section 4's "compared item"
    (``impl`` today) -- or ``None`` when no path carries it. There is at
    most one: every comparison varies over exactly one dimension."""
    for path in ROW_PATHS:
        if "item" in annotation(path, which):
            return path
    return None


def group_key(rec, which):
    """The tuple of ``(path, value)`` pairs this record must match another
    record on to be placed in the same comparability group for comparison
    ``which`` -- every path annotated ``key`` or ``refuse_if_unknown``,
    excluding whichever path carries ``item`` (the compared item, never
    part of the group regardless of its own literal token: its "key" for
    B1/B2 instead scopes ``differing_warnings``, below)."""
    key = []
    for path in ROW_PATHS:
        tokens = annotation(path, which)
        if "item" in tokens:
            continue
        if "key" in tokens or "refuse_if_unknown" in tokens:
            key.append((path, _hashable(get(rec, path))))
    return tuple(key)


def differing_warnings(records_in_group, which):
    """One warning per path annotated ``warn`` for ``which`` whose value
    differs, scoped to one ``item`` value at a time when this comparison
    has one (RFC #169 section 4: ``impl`` carries ``item`` and is "key"
    for B1/B2, so a ``warn`` field is compared only among records of the
    *same* implementation, never across different ones -- two
    implementations naturally choosing a different ``config.source`` is
    not a real disagreement). Each warning names the case (its shape id),
    the item's own value and the field, so a warning that names only the
    field cannot be mistaken for the same warning on a different case."""
    path = item_path(which)
    by_item = {}
    for r in records_in_group:
        by_item.setdefault(get(r, path) if path else None, []).append(r)
    warnings = []
    for item, members in sorted(by_item.items(), key=str):
        shape_id = (members[0].get("shape") or {}).get("id")
        for p in ROW_PATHS:
            if "warn" not in annotation(p, which):
                continue
            values = {_hashable(get(r, p)) for r in members}
            if len(values) > 1:
                warnings.append(f"{shape_id} impl {item}: {'.'.join(p)} differs: "
                                + ", ".join(str(v) for v in sorted(values, key=str)))
    return warnings


def unit_key(rec, which="B1"):
    """The finer-grained identity of ``rec`` *within* one ``which`` group
    (RFC #169 section 4, ``interleave_group_id``, "ratios per group" for
    (B1)): the value of every path annotated ``unit`` for ``which`` --
    today exactly one, ``interleave_group_id`` -- so that two different
    processes or devices pooled into the same group are still told apart
    for ratio pairing and the unit-spread diagnostic, without that field
    ever gating which records the group pools in the first place (grouping
    itself ignores ``unit`` the same way it ignores ``info``). Falls back
    to ``(run_id, replica, toolchain.name, mode)`` when every ``unit`` path
    is empty -- the pre-RFC #169 identity, kept for a record that somehow
    predates ``interleave_group_id``."""
    values = [get(rec, path) for path in ROW_PATHS if "unit" in annotation(path, which)]
    if any(values):
        return values[0] if len(values) == 1 else tuple(values)
    return (rec.get("run_id"), rec.get("replica"), (rec.get("toolchain") or {}).get("name"), rec.get("mode"))


def accuracy_error(acc):
    """The one way a record's ``accuracy`` ever reports a failure:
    ``accuracy.error``, set by ``accuracy.py``'s own measurement code.
    ``accuracy.outputs`` is free-form (RFC #169 section 3's extension-point
    convention, ``additionalProperties: true``, no ``error`` key of its
    own declared anywhere), so there is nothing else to check here; this
    is the single place both ``per_record_warnings`` below and
    ``compare.accuracy_summary`` read a failure from."""
    return (acc or {}).get("error")


def per_record_warnings(rec, which):
    """Warnings about ``rec`` on its own (not a disagreement with another
    record): ``warn_if_false``, ``warn_if_true``, ``warn_if_unknown`` and
    ``warn_if_error``.

    ``warn_if_false``, ``warn_if_true`` and ``warn_if_error`` name the case
    (shape id and implementation, the same style ``differing_warnings``
    uses), so once ``dedupe_counted`` collapses repeats of the identical
    text into one line with a count, the cases are still named, not lost.
    ``timing.order.balanced`` also gets one actionable suggestion when the
    case ran exactly two implementations, since the current rotate-by-one
    schedule can only be balanced for two with an even ``--rounds``
    (never for three or more).

    ``warn_if_unknown`` is the opposite: it stays one fixed sentence that
    does not name the case, because every record says the same thing for
    the same reason (``clock_policy.mode`` is ``unknown`` on every record
    this version writes, RFC #169 section 5 step 8a). Naming the case
    would stop ``dedupe_counted`` from collapsing this always-identical
    warning into one line, and it would otherwise drown out the warnings
    that actually differ."""
    warnings = []
    shape_id = (rec.get("shape") or {}).get("id")
    impl = rec.get("impl")
    where = f"{shape_id} impl {impl}" if shape_id is not None else f"impl {impl}"
    for path in ROW_PATHS:
        tokens = annotation(path, which)
        value = get(rec, path)
        name = ".".join(path)
        if "warn_if_false" in tokens and value is False:
            msg = f"{where}: {name} is false"
            if path == ("timing", "order", "balanced"):
                positions = ((rec.get("timing") or {}).get("order") or {}).get("positions") or {}
                if len(positions) == 2:
                    msg += " (use an even --rounds)"
            warnings.append(msg)
        if "warn_if_true" in tokens and value is True:
            warnings.append(f"{where}: {name} is true")
        if "warn_if_unknown" in tokens and value == "unknown":
            warnings.append(f"{name} is unknown: not recorded by this version; nothing to do")
        if "warn_if_error" in tokens:
            err = accuracy_error(value)
            if err:
                warnings.append(f"{where}: {name}: {err}")
    return warnings


def refusal(rec, which):
    """Why ``rec`` must be excluded from comparison ``which`` outright
    (``refuse_if_unknown``, ``refuse_unless_true``), or ``None``."""
    for path in ROW_PATHS:
        tokens = annotation(path, which)
        value = get(rec, path)
        if "refuse_if_unknown" in tokens and value == "unknown":
            return f"{'.'.join(path)} is unknown"
        if "refuse_unless_true" in tokens and value is not True:
            return f"{'.'.join(path)} is {value!r}, not true"
    return None


# Which bucket a non-null value at an ``exclude_*``-annotated path sorts a
# record into, before grouping even starts (RFC #169 section 4, ``error``
# and ``skipped``: "a record with an error is never compared").
_EXCLUDE_TOKENS = {"exclude_error": "errors", "exclude_skipped": "skipped"}


def exclusion_category(rec, which):
    """``"errors"``, ``"skipped"``, or ``None``: which bucket ``rec``
    belongs in for comparison ``which`` before it is ever grouped, read
    from whichever path carries ``exclude_error`` or ``exclude_skipped``
    for ``which`` and is not ``null`` on this record. A record never
    carries both at once (``record.validate`` already enforces that
    ``error`` and ``skipped`` are not both set), so the first match found
    is unambiguous."""
    for path in ROW_PATHS:
        tokens = annotation(path, which)
        value = get(rec, path)
        if value is None:
            continue
        for token, category in _EXCLUDE_TOKENS.items():
            if token in tokens:
                return category
    return None


def dedupe_counted(messages):
    """``messages`` with identical strings collapsed into one, a count
    suffix added when it occurred more than once, first-seen order kept:
    a per-record warning such as "clock_policy.mode is unknown" would
    otherwise repeat once per record and hide the warnings that actually
    differ."""
    counts = Counter(messages)
    seen = set()
    out = []
    for m in messages:
        if m in seen:
            continue
        seen.add(m)
        out.append(m if counts[m] == 1 else f"{m} ({counts[m]} records)")
    return out
