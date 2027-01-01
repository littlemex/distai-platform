"""The result record: one JSON object per line (JSON Lines), schema
``accelbench/v1alpha1`` (RFC #169 sections 2, 4, 5, 6, 7).

Every mode writes the same record, one per (implementation, case), where a
case is one shape with one dtype, layout and input distribution. Each line
starts with ``{"record": "accelbench/v1alpha1"`` so that records can be
picked out of a container log that also holds other output.

The schema itself ships inside this package, at ``kernel_bench/schemas/
accelbench-v1alpha1.json`` (RFC #169 section 2: "a JSON Schema file from
which the Python validator is generated"); ``validate`` walks that file
rather than keeping a second, hand-written description of the record's
shape. ``validate`` also checks the handful of cross-field business rules
the JSON Schema subset implemented here cannot express on its own
(percentiles in order, a record is either measured, failed or skipped, and
so on).

The schema is package data, not a path relative to the repository: it is
read with ``importlib.resources`` so that a container image built from only
``kernel_bench/`` (no sibling directory) or a wheel built from this package
still has it, and ``import kernel_bench.record`` works regardless of the
current working directory; ``tests/unit/test_schema_packaging.py`` proves
this from a copy of the package directory alone.

``record``, ``case_id``, ``shape_key``, ``record_id``, ``attempt`` and
``interleave_group_id`` are never absent, also on a record with ``error``
set, so that no record can be read, grouped or compared without them.
``has_error`` is true for a record with ``error`` set and for one whose
accuracy check failed (``accuracy.error``).
"""

import hashlib
import json
import re
from importlib import resources

from . import ids

SCHEMA_ID = "accelbench/v1alpha1"
SCHEMA_VERSION = {"major": 1, "minor": 0}

# #168's identifier (draft PR #168, RFC #169's own starting point); read only
# through ``migrate`` (RFC #169 "Impact & Scope", breaking changes).
LEGACY_SCHEMA_ID = "kernel-bench/v1"

SCHEMA_PACKAGE = "kernel_bench.schemas"


def _load_schema(name="accelbench-v1alpha1.json", package=SCHEMA_PACKAGE):
    """Read a schema JSON file as package data (not a filesystem path
    relative to this file), so it is present wherever ``kernel_bench`` is
    importable -- a Docker image that copies only ``kernel_bench/``, a
    wheel, or a different working directory."""
    data = resources.files(package).joinpath(name).read_text(encoding="utf-8")
    return json.loads(data)


SCHEMA = _load_schema()
# Top-level field names, in the schema's own order; kept as a tuple (not the
# raw schema dict) because several call sites only need ``set(FIELDS)`` or
# iteration, and a tuple cannot be mistaken for "the schema" itself.
FIELDS = tuple(SCHEMA["properties"])

# Closed vocabularies have exactly one definition: the schema's own
# enums, read directly rather than hand-duplicated here, so there is no
# way for this tuple to drift out of sync with the schema it mirrors.
MODES = tuple(SCHEMA["properties"]["mode"]["enum"])
CONFIG_SOURCES = tuple(SCHEMA["properties"]["config"]["properties"]["source"]["enum"])
CLOCK_MODES = tuple(SCHEMA["properties"]["clock_policy"]["properties"]["mode"]["enum"])

TIMING_RESULT = ("ms_median", "ms_p10", "ms_p90", "tflops")

_PY_TYPES = {
    "null": type(None), "boolean": bool, "integer": int, "number": (int, float),
    "string": str, "array": list, "object": dict,
}


def _type_names(schema):
    t = schema.get("type")
    if t is None:
        return None
    return [t] if isinstance(t, str) else list(t)


def _type_ok(value, schema):
    names = _type_names(schema)
    if names is None:
        return True
    # bool is an int in Python; "integer"/"number" never accept a bool,
    # "boolean" is listed on its own when that is what is meant.
    if isinstance(value, bool) and "boolean" not in names:
        return False
    for name in names:
        py = _PY_TYPES[name]
        if name in ("integer", "number") and isinstance(value, bool):
            continue
        if isinstance(value, py):
            return True
    return False


def _resolve_ref(ref, root):
    """``#/a/b/c`` resolved against ``root`` (the document ``ref`` is
    written relative to): JSON Pointer, the only form this subset's own
    schema files use (``$defs``)."""
    if not ref.startswith("#/"):
        raise ValueError(f"only a same-document JSON Pointer $ref is supported, got {ref!r}")
    node = root
    for part in ref[2:].split("/"):
        node = node[part]
    return node


def _walk(value, schema, path, problems, root=None, reveal=True):
    """Generic JSON Schema conformance for the subset this schema uses:
    ``type`` (string or list, ``null`` included), ``const``, ``enum``,
    ``pattern``, ``$ref``/``$defs`` and ``oneOf``: without handling these
    two, ``_walk({"x": 1}, STEPS, ...)`` -- the top-level schema of
    steps-v1alpha1.json, which is nothing but a ``oneOf`` of two
    ``$ref``s -- would report no problems at all, valid or not. For
    objects, this also handles ``required``/``properties``/
    ``additionalProperties`` (only ever ``true`` or ``false`` in any
    schema file this package ships -- ``false`` meaning no undeclared key
    at all, ``true`` meaning any undeclared key's value passes
    unchecked), and for arrays ``items``. Anything the schema does not
    constrain (no ``type``, e.g. ``config.values``) passes. This
    recording-side validator supports neither ``additionalProperties``
    as a sub-schema nor ``propertyNames``: no schema file this package
    ships (``accelbench-v1alpha1.json``, ``derived-v1alpha1.json``,
    ``steps-v1alpha1.json``) needs either one, and publication limits
    live only in export's own ``x-public``/``x-public-allow``/
    ``x-public-allow-keys`` annotations, read by ``export.py``, never in
    ``record.SCHEMA`` itself. Adding either feature here would let a
    future schema edit bound a field's *recording* shape instead of its
    *publication* shape -- the one mistake this module must never make,
    since ``export.py``'s own annotations exist precisely so publication
    limits never need to live here.
    ``root`` is the document a ``$ref`` here resolves against; it defaults to
    ``schema`` itself, which is correct for every call site in this
    package (no schema file this subset reads splits ``$ref`` and the
    ``$defs`` it points into across two different root documents).
    ``reveal`` (default ``True``, the right default for every one of
    this module's own callers, which validate the caller's *own* local
    record and want to see exactly what is wrong) gates every message
    below that would otherwise print a real, operator-controlled value:
    the undeclared-key message (the key itself, not a value this schema
    declared or governed in any way, so there is nothing else about it
    to check), and the ``const``/``enum``/``pattern`` mismatch messages
    (the value itself, which can be anything from a malformed
    ``run_id`` to a value an attacker chose specifically to appear in an
    error message). With ``reveal=False`` none of these print the raw
    text, since it is the one thing a caller crossing a public boundary
    (``export.py``, with ``--show-secrets`` as its own gate) must not put
    in an error message by default. Only the type-mismatch message is
    never gated: a type name is never identity-revealing the way an
    arbitrary value is, whatever field it names. The minimum-check
    message is gated the same way as const/enum/pattern above: a
    measurement this schema's own minimum bounds is ordinarily not
    identity-revealing, but a hand-edited or malformed record can put
    any number at all in a field this check runs against, and nothing
    here can tell that apart from one that is."""
    root = schema if root is None else root
    if "$ref" in schema:
        schema = _resolve_ref(schema["$ref"], root)
    if "oneOf" in schema:
        branches = [[] for _ in schema["oneOf"]]
        for branch, branch_problems in zip(schema["oneOf"], branches):
            _walk(value, branch, path, branch_problems, root, reveal)
        if not any(not bp for bp in branches):
            problems.append(f"{path}: matches none of the {len(branches)} oneOf alternatives; "
                            + "; or ".join(f"as alternative {i}: {', '.join(bp)}"
                                          for i, bp in enumerate(branches)))
        return
    if not _type_ok(value, schema):
        problems.append(f"{path}: expected type {schema.get('type')!r}, got {type(value).__name__}")
        return
    if "const" in schema and value != schema["const"]:
        if reveal:
            problems.append(f"{path}: expected {schema['const']!r}, got {value!r}")
        else:
            problems.append(f"{path}: does not match the expected constant "
                            "(pass --show-secrets to see it)")
    if "enum" in schema and value is not None and value not in schema["enum"]:
        if reveal:
            problems.append(f"{path}: {value!r} is not one of {schema['enum']}")
        else:
            problems.append(f"{path}: is not one of this field's allowed values "
                            "(pass --show-secrets to see it)")
    if isinstance(value, str) and "pattern" in schema and not re.fullmatch(schema["pattern"], value):
        # fullmatch, not match: match only anchors the start, so "$" in a
        # pattern would match right before a trailing newline and a
        # value like "<64 hex chars>\n" would pass.
        if reveal:
            problems.append(f"{path}: {value!r} does not match {schema['pattern']!r}")
        else:
            problems.append(f"{path}: does not match this field's required pattern "
                            "(pass --show-secrets to see it)")
    if isinstance(value, (int, float)) and not isinstance(value, bool) and "minimum" in schema \
            and value < schema["minimum"]:
        if reveal:
            problems.append(f"{path}: {value!r} is below the minimum {schema['minimum']!r}")
        else:
            problems.append(f"{path}: is below this field's required minimum "
                            "(pass --show-secrets to see it)")
    if isinstance(value, dict) and schema.get("type") in ("object", ["object", "null"], ["object"]):
        for key in schema.get("required", ()):
            if key not in value:
                problems.append(f"{path}.{key}: missing")
        props = schema.get("properties", {})
        addl = schema.get("additionalProperties")
        if addl is False:
            for key in value:
                if key not in props:
                    if reveal:
                        problems.append(f"{path}.{key}: not a field of this schema")
                    else:
                        problems.append(f"{path}.<key>: not a field of this schema "
                                        "(pass --show-secrets to see it)")
        for key, sub in props.items():
            if key in value:
                _walk(value[key], sub, f"{path}.{key}", problems, root, reveal)
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _walk(item, schema["items"], f"{path}[{i}]", problems, root, reveal)


def validate_against_schema(rec, reveal=True):
    """Problems of ``rec`` against ``SCHEMA`` alone (type, required,
    unknown-field and enum/pattern checks); does not check the business
    rules ``validate`` adds on top. ``_walk`` already handles an object's
    own ``required``/``properties``/``additionalProperties`` generically,
    including at this top level, so this is the one call that needed --
    no separate hand-written required/unknown-field loop duplicating it.
    ``reveal`` is ``_walk``'s own -- see its docstring."""
    problems = []
    _walk(rec, SCHEMA, "$", problems, reveal=reveal)
    return problems


def _canonical(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_of(obj):
    return hashlib.sha256(_canonical(obj).encode("utf-8")).hexdigest()


def _layout_for_case(layout):
    """``layout`` without the per-implementation ``outputs`` key, so that
    every implementation of one case computes the same ``shape_key`` and
    ``case_id`` (RFC #169 section 4) even though each writes its own output
    tensor layout into its own record."""
    return {k: v for k, v in (layout or {}).items() if k != "outputs"}


# ``shape``'s own members the schema marks ``x-compare: info`` (provenance
# only, RFC #169 section 4): hashed out of shape_key/case_id the same way
# _layout_for_case hashes "outputs" out of layout, so that renaming a
# shape table or a row's own id does not change the identity of an
# existing case under it. ``id`` belongs on this list for the same
# reason: it is the shape's own display label inside its table, not one
# of the dims/phase/causal that actually define the case, and two rows
# that differ only in id (e.g. a renumbered table) must still produce
# the same shape_key/case_id.
_SHAPE_PROVENANCE_KEYS = ("table", "source", "id")


def _shape_for_case(shape):
    """``shape`` without its provenance-only members (``table``, ``source``,
    ``id``; RFC #169 section 4 says the suite's SHA-256 is "provenance only,
    so adding a row does not make existing cases incomparable" -- the same
    reasoning applies to the table name, the source, and the row's own id
    inside that table)."""
    return {k: v for k, v in (shape or {}).items() if k not in _SHAPE_PROVENANCE_KEYS}


def compute_shape_key(op, shape, dtype, layout):
    """SHA-256 of a canonical JSON of {op, shape, dtype, layout}, the same
    without the input distribution and seed (RFC #169 section 4). ``shape``
    and ``layout`` are each reduced to their problem-defining members
    first (``_shape_for_case``/``_layout_for_case`` above)."""
    return _sha256_of({"op": op, "shape": _shape_for_case(shape), "dtype": dtype,
                       "layout": _layout_for_case(layout)})


def compute_case_id(op, shape, dtype, layout, dist_input):
    """SHA-256 of a canonical JSON of op, shape, dtype, layout, input
    distribution with its parameters, and seed (RFC #169 section 4)."""
    return _sha256_of({"op": op, "shape": _shape_for_case(shape), "dtype": dtype,
                       "layout": _layout_for_case(layout), "input": dist_input})


def utc_now():
    import datetime

    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Re-exported so a caller can still import this from ``record``
# (RFC #169 section 14 places the rule itself in ``ids``).
make_run_id = ids.make_run_id


def new_record(**values):
    """A record with every field present, ``record`` and ``schema_version``
    stamped by this function itself (not something every caller should have
    to pass), unknown keys refused."""
    unknown = set(values) - set(FIELDS)
    if unknown:
        raise KeyError(f"unknown record fields: {sorted(unknown)}")
    rec = {name: None for name in FIELDS}
    rec["record"] = SCHEMA_ID
    rec["schema_version"] = dict(SCHEMA_VERSION)
    rec.update(values)
    rec["record"] = SCHEMA_ID
    if rec["schema_version"] is None:
        rec["schema_version"] = dict(SCHEMA_VERSION)
    return rec


def validate(rec, reveal=True):
    """Problems with a record, as a list of strings; empty when it is
    valid. First checks ``rec`` against the JSON Schema file, then the
    business rules it cannot express (a record either has a timing result,
    an error or a skip reason, never more than one of those; percentiles in
    order; identity fields that are empty strings instead of missing).
    ``reveal`` is ``_walk``'s own -- see its docstring."""
    problems = validate_against_schema(rec, reveal)
    if problems:
        return problems
    if rec["record"] != SCHEMA_ID:
        if reveal:
            problems.append(f"record is {rec['record']!r}, expected {SCHEMA_ID!r}")
        else:
            problems.append("record does not match the expected schema identifier "
                            "(pass --show-secrets to see it)")
    for name in ("run_id", "attempt"):
        try:
            ids.validate_run_id(rec[name])
        except ids.RunIdentityError as e:
            # run_id and attempt being non-empty strings is not enough:
            # they must also be Pod-label-safe (section 9), the way
            # ids.validate_run_id itself requires of every CLI- or
            # environment-supplied value. ids.RunIdentityError's own
            # message embeds the raw value unconditionally (ids.py has
            # no reveal gate of its own); every other business-rule
            # message below that could otherwise print a real value is
            # gated by reveal the same way validate_against_schema's
            # own const/enum/pattern/minimum messages already are, so
            # this one -- coming from a different module -- must not
            # quietly bypass that gate.
            if reveal:
                problems.append(f"{name}: {e}")
            else:
                problems.append(f"{name} is not a valid accelbench id (pass --show-secrets to see it)")
    for name, value in (("run_id", rec["run_id"]),
                        ("attempt", rec["attempt"]),
                        ("interleave_group_id", rec["interleave_group_id"]),
                        ("case_id", rec["case_id"]),
                        ("shape_key", rec["shape_key"]),
                        ("input.distribution", rec["input"].get("distribution")),
                        ("timing.method", rec["timing"].get("method"))):
        if not isinstance(value, str) or not value.strip():
            problems.append(f"{name} is missing or empty")
    if rec["error"] is not None and rec["skipped"] is not None:
        problems.append("error and skipped are both set; a record is either measured, failed or skipped")
    if rec["skipped"] is not None:
        if rec["skipped"] == "":
            problems.append("skipped is an empty string; use null for a record that was not skipped")
        for key in TIMING_RESULT:
            if rec[key] is not None:
                problems.append(f"{key} is set in a skipped record; a skipped record has no timing result")
    elif rec["error"] is None:
        for key in ("ms_median", "ms_p10", "ms_p90", "tflops", "flops"):
            if rec[key] is None:
                problems.append(f"{key} is null in a record without error")
        if not problems:
            if not rec["ms_p10"] <= rec["ms_median"] <= rec["ms_p90"]:
                problems.append("ms_p10 <= ms_median <= ms_p90 does not hold")
            if rec["ms_median"] <= 0:
                problems.append("ms_median is not positive")
    else:
        if rec["error"] == "":
            problems.append("error is an empty string; use null for no error")
        for key in TIMING_RESULT:
            if rec[key] is not None:
                problems.append(f"{key} is set in a record with an error; a record with an error has no timing result")
    return problems


def has_error(rec):
    """True when the record failed or its accuracy check failed. A skipped
    record is not an error."""
    return rec.get("error") is not None or bool((rec.get("accuracy") or {}).get("error"))


def is_skipped(rec):
    """True when the implementation was not run for this case because it
    cannot run here (see ``skipped``), as opposed to having failed."""
    return rec.get("skipped") is not None


class InvalidRecord(ValueError):
    """A record that ``validate`` rejects."""


def check(rec, reveal=True):
    """Raise ``InvalidRecord`` (a ``ValueError``) when ``validate`` finds
    problems. ``reveal`` is ``_walk``'s own -- see its docstring."""
    problems = validate(rec, reveal)
    if problems:
        raise InvalidRecord("; ".join(problems))


def dumps(rec):
    """One line of JSON, ``record`` first, no NaN or Infinity; raises
    ``InvalidRecord`` for a record that ``validate`` rejects."""
    check(rec)
    return json.dumps(rec, allow_nan=False, separators=(", ", ": "))


def is_record_line(line):
    return line.startswith('{"record": "' + SCHEMA_ID + '"')


def is_legacy_record_line(line):
    return line.startswith('{"record": "' + LEGACY_SCHEMA_ID + '"')


def _unknown_schema_fields(value, schema, path):
    """Every dotted path under ``value`` whose key is not one of ``schema``'s
    declared ``properties`` where that object's own ``additionalProperties``
    is ``False`` -- the same rule ``_walk`` (``validate_against_schema``)
    already applies, but walked here purely to collect names, not to fail
    a strict validation. ``schema_warnings`` needs this recursion: looking
    only at ``rec``'s own top-level keys would mean
    ``timing: {"future": 1}`` produces no warning at all."""
    found = []
    if isinstance(value, dict) and schema.get("type") in ("object", ["object", "null"], ["object"]):
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            found.extend(f"{path}.{key}" for key in value if key not in props)
        for key, sub in props.items():
            if key in value:
                found.extend(_unknown_schema_fields(value[key], sub, f"{path}.{key}"))
    elif isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            found.extend(_unknown_schema_fields(item, schema["items"], f"{path}[{i}]"))
    return found


def schema_major_refusal(rec):
    """Why a reader refuses ``rec`` outright, or ``None``: its own
    ``schema_version`` description is explicit -- "major changes the
    record's meaning (a reader refuses an unknown major)" -- which
    ``schema_warnings`` alone does not act on: without this, an
    unexpected major would only be *warned* about and read anyway, with
    no reader actually refusing it as the schema's own text promises."""
    version = rec.get("schema_version") or {}
    major = version.get("major")
    if major != SCHEMA_VERSION["major"]:
        where = rec.get("record_id") or rec.get("run_id") or "<unknown record>"
        return (f"{where}: schema_version.major is {major!r}, this package reads major "
                f"{SCHEMA_VERSION['major']!r}; refused and dropped, not merely doubtful -- install a "
                "kernel-bench release that reads this schema_version.major, or re-export the record "
                "with one that does")
    return None


def schema_warnings(rec):
    """Warnings about ``rec``'s schema version and fields, for a reader
    rather than a writer (RFC #169 section 2: readers "accept unknown
    fields within the same major version and report them as warnings").
    An unexpected major
    version is named here too (``schema_major_refusal`` decides whether the
    record is also excluded from reading -- see ``parse_lines``; this list
    is purely informational). Returns a list of strings naming ``rec``'s
    ``record_id`` (or ``run_id`` when that is missing too); empty when
    there is nothing to report."""
    warnings = []
    where = rec.get("record_id") or rec.get("run_id") or "<unknown record>"
    version = rec.get("schema_version") or {}
    major, minor = version.get("major"), version.get("minor")
    if major != SCHEMA_VERSION["major"]:
        warnings.append(f"{where}: schema_version.major is {major!r}, this package reads major "
                        f"{SCHEMA_VERSION['major']!r}; fields may be missing or mean something different")
    unknown = sorted(set(rec) - set(FIELDS))
    nested_unknown = []
    for key, sub in SCHEMA["properties"].items():
        if key in rec:
            nested_unknown.extend(_unknown_schema_fields(rec[key], sub, key))
    unknown = sorted(set(unknown) | set(nested_unknown))
    if unknown:
        warnings.append(f"{where}: unknown field(s) {', '.join(unknown)} (schema_version {major}.{minor}); "
                        "ignored")
    return warnings


def parse_lines(lines, unreadable=None, warnings=None, legacy=None):
    """Records among text lines (a JSONL file or a container log); other
    lines are skipped. A line that starts like a record but is not a JSON
    object (for example cut off when a log stream stopped) is skipped too,
    and its 1-based line number is appended to ``unreadable`` when given.
    When ``warnings`` is given, ``schema_warnings`` of every record parsed
    (an unexpected major version, or unknown fields) is appended to it. A
    record whose ``schema_version.major`` this package does not read is
    refused outright (``schema_major_refusal``, RFC #169 section 2's own
    ``schema_version`` description, "a reader refuses an unknown major"):
    it is left out of the returned list, and ``warnings`` gets only
    ``schema_major_refusal``'s own message (which says the record was
    *dropped*), not ``schema_warnings``' softer "fields may be missing"
    wording, since that would read as doubt about a record this reader
    does not read at all. When ``legacy`` is given, the 1-based line
    number of every ``kernel-bench/v1`` line (#168,
    ``is_legacy_record_line``) is appended to it, so a caller can tell the
    difference between "no records of any kind" and "records, but of the
    schema this version of ``migrate`` exists for"."""
    out = []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not is_record_line(line):
            if legacy is not None and is_legacy_record_line(line):
                legacy.append(n)
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        if isinstance(rec, dict):
            refusal = schema_major_refusal(rec)
            if refusal is not None:
                if warnings is not None:
                    warnings.append(refusal)
                continue
            if warnings is not None:
                warnings.extend(schema_warnings(rec))
            out.append(rec)
        elif unreadable is not None:
            unreadable.append(n)
    return out


def read_jsonl(path, notes=None, warnings=None, legacy=None):
    """The records of a file. When ``notes`` is given and record lines could
    not be read, one message naming the file, their count and their line
    numbers is appended to it. When ``warnings`` is given, each record's
    ``schema_warnings`` are appended to it. When ``legacy`` is given,
    ``(path, count)`` is appended to it when the file held one or more
    ``kernel-bench/v1`` lines."""
    unreadable = []
    legacy_lines = [] if legacy is not None else None
    with open(path, encoding="utf-8") as f:
        records = parse_lines(f, unreadable, warnings, legacy_lines)
    if unreadable and notes is not None:
        shown = ", ".join(str(n) for n in unreadable[:10]) + (", ..." if len(unreadable) > 10 else "")
        notes.append(f"{path}: {len(unreadable)} record line(s) could not be read and were skipped "
                     f"(line {shown})")
    if legacy_lines and legacy is not None:
        legacy.append((path, len(legacy_lines)))
    return records


def parse_legacy_lines(lines, problems=None, line_numbers=None):
    """Like ``parse_lines``, but for #168's ``kernel-bench/v1`` lines (for
    ``migrate``). When ``line_numbers`` is given, the 1-based line number
    of each returned record is appended to it, positionally matching the
    returned list -- so a caller can later say exactly which line of
    which file a record came from, for ``migrate``'s own error
    messages.

    No non-blank line is ever dropped with nothing to show for it: when
    ``problems`` is given, one ``(line_number, reason)`` pair is appended
    for every line that is not migrated, through the one path below
    (``problems.append``) regardless of which of the three reasons
    applies, so a caller reports all three the same way. ``reason`` is
    one of ``"already in the new format"`` (the line is a valid
    ``accelbench/v1alpha1`` record -- most likely this file was migrated
    once already, and is being passed to ``migrate`` again by mistake),
    ``"not a kernel-bench record"`` (anything else that does not start
    like a #168 line -- garbage input, a comment, a line copied from an
    unrelated file), or ``"unreadable"`` (the line starts like a #168
    record but is not valid JSON, or not a JSON object -- for example cut
    off when a log stream stopped). A blank line is the only line this
    function skips silently, with no entry in ``problems`` at all, since
    it carries no information to report."""
    out = []
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line:
            continue
        if not is_legacy_record_line(line):
            if problems is not None:
                reason = "already in the new format" if is_record_line(line) else "not a kernel-bench record"
                problems.append((n, reason))
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            rec = None
        if isinstance(rec, dict):
            out.append(rec)
            if line_numbers is not None:
                line_numbers.append(n)
        elif problems is not None:
            problems.append((n, "unreadable"))
    return out


def read_legacy_jsonl(path, notes=None, sources=None):
    """Like ``read_jsonl``, but for #168's ``kernel-bench/v1`` lines. When
    ``sources`` is given, one ``"path:line"`` string is appended to it per
    record returned, positionally matching the returned list -- pass it
    straight through to ``migrate.migrate_records``, which prefixes every
    error with the one that names the failing record.

    When ``notes`` is given, one ready-to-print ``"path:line: reason"``
    string is appended for every line ``parse_legacy_lines`` reports a
    problem for (see its own docstring for the three reasons) -- one line
    of input, one line of output, so a long run does not hide how many
    lines, or which ones, were not migrated."""
    problems = [] if notes is not None else None
    line_numbers = [] if sources is not None else None
    with open(path, encoding="utf-8") as f:
        records = parse_legacy_lines(f, problems, line_numbers)
    if problems:
        notes.extend(f"{path}:{n}: {reason}" for n, reason in problems)
    if sources is not None:
        sources.extend(f"{path}:{n}" for n in line_numbers)
    return records
