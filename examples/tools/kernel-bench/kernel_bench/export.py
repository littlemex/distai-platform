"""Public export (RFC #169 section 9): scrub a record or a ``derived/``
file of internal information before it leaves this repository, driven only
by the ``x-public`` annotation every field of
``kernel_bench/schemas/accelbench-v1alpha1.json`` and
``kernel_bench/schemas/derived-v1alpha1.json`` already carries -- never
from a second, hand-maintained list of "sensitive
fields" (RFC #169 section 9; COMMON.md, "No hard-coded vocabularies spread
across files: one definition per closed list").

Export fails closed (adversarial review: "a field may be keep only if its
schema bounds its content"): a field whose own schema node is not
*bounded* -- a scalar type, a string with an ``enum`` or a ``pattern``, a
declared object whose every child is itself annotated and (if that child is
itself "keep") itself bounded, or an array whose ``items`` are bounded --
is never trusted raw just because its annotation happens to say "keep".
``is_bounded`` is the one function that decides this, for one schema node;
both the runtime scrubber (``_walk``, below) and the schema-annotation test
(``tests/unit/test_export.py::test_every_keep_field_is_bounded``) call it,
so a future field that is annotated "keep" without being bounded fails the
test before it can regress export at all, and ``_walk`` itself never trusts
an unbounded "keep" field even if that test is somehow skipped. A "keep"
field that fails this check (or whose actual value does not match the
bound its own schema node claims -- ``_value_matches``, the companion
value-level check) degrades to the same opaque, per-export-consistent
substitute a "replace" field with no specific mechanics gets, never to the
raw value. ``find_internal_leaks``'s regex scan is the second line of
defence underneath both of these, not the first (review): it still runs on
every export's final output, but a value a bounded schema node already
proved safe (its own ``enum``/``pattern``) is not re-scanned, so a value
that merely *looks* like a leak pattern (a four-part version string that
happens to parse like an IPv4 address) is not misidentified as one.

Three outcomes per field, from the schema's own ``x-public`` value:

- ``"keep"``: the value crosses unchanged when (and only when) the field is
  bounded, per the above; recursed into, for an object or an array, so a
  declared child with its own ``"drop"``/``"replace"`` still gets its own
  treatment, and an *undeclared* key of a declared object -- one this
  module's schema does not expect at all -- is always dropped, whether or
  not that object's own ``additionalProperties`` says ``true`` (review
  finding 1: ``additionalProperties: true`` used to mean "pass an
  undeclared key through raw"; it no longer does -- only
  ``additionalProperties`` written as a schema, not a bare ``true``, lets
  an undeclared key through, and then only through that one shared
  sub-schema's own rules, recursively).
- ``"drop"``: the key is left out of the exported object entirely, checked
  before anything else -- including before an ``overrides`` entry prepared
  for the same path (review finding 17: an override used to win over a
  schema's own "drop", so flipping a field's annotation to "drop" did not
  actually drop it if this module also happened to override that path).
- ``"replace"``: the key survives with a substitute that is the same every
  time this export sees the same original value (RFC #169 section 9: "a
  per-export consistent substitute, so comparisons inside one export still
  work"): a run-local, 0-based index for ``replica`` and for
  ``accelerator.index``/the GPU UUID inside ``accelerator.details`` (two
  different "which device/replica of this run" axes, each indexed on its
  own); the exception type name only for ``error``, ``accuracy.error``,
  ``accuracy.outputs.*.error``, ``timing.sm_clock.error`` and
  ``warmup.first_call_error`` (every one of them holds a Python
  ``"TypeName: message"`` string this package itself writes, optionally
  behind one lowercase-word prefix such as ``"reference: "`` or
  ``"case: "``, and the message half is where a path or a tensor value
  would be -- matched by field *name* (``exception_type_only``), not by a
  hand-maintained list of dotted paths, so a future per-output error field
  under any key name is covered automatically);
  ``implementation.provenance.source_uri`` kept unchanged only on an
  allow-listed public host, over ``https``, with no embedded userinfo and
  with its query string and fragment dropped even then (review finding 4);
  and a generic opaque token, scoped to the field's own path, for
  everything else (``run_id``, ``attempt``, ``config.cache.store``,
  ``artifacts[].path``, and any ``"replace"`` field a future minor schema
  version adds that this module does not yet know the mechanics of -- the
  safe default is still a substitute, never the raw value). ``record_id``
  (and a ``derived/`` file's own ``record_id``) is not substituted on its
  own; it is rebuilt from the already-replaced ``run_id``/``replica``/
  ``attempt`` (RFC #169 section 9: "record_id is rebuilt from the replaced
  values"), and ``export_record`` refuses a record whose own ``record_id``
  does not already agree with its own ``run_id``/``replica``/``attempt``
  before export even begins (review finding 7).

``export_record``/``export_derived`` refuse their input outright, before
scrubbing a single field, when it is not valid to begin with (review
finding 9: validating only *after* scrubbing meant a record shaped nothing
like this schema -- an undeclared key, a string where an object was
required -- could still be scrubbed and published, since every mismatch
degraded to "drop" or "pass through" rather than to a refusal). A record
goes through ``record_mod.check`` (``InvalidRecord``, already a
``ValueError``); a ``derived/`` envelope goes through this module's own
``_check_derived`` (``InvalidDerivedFile``), since there is no
``record_mod.check`` equivalent for it to call into.

Also implements the environment-variable allow list of RFC #169 section 9
(``ALLOWED_CONTEXT_ENV_VARS``/``safe_context_env``) and the "a field
annotated keep but holding an internal value never survives" safety net
the Issue asks a test to prove (``find_internal_leaks``): every
``export_record``/``export_derived`` call runs its own output back through
it before returning, so a field this module's own code let through
unchanged, but which should not have, is still caught.

Covers records (``accelbench/v1alpha1``) and ``derived/`` files
(``accelbench/derived/v1alpha1``, RFC #169 section 8); refuses (raises
``UnknownSchemaVersion``) a record whose ``schema_version.major`` is not
the one major version this module's annotations were read from, or a
``derived/`` file whose ``schema`` is not the one envelope identifier this
module knows -- never a best-effort scrub of a shape it has not seen (RFC
#169 section 9).

Imports nothing beyond the standard library (and this package's own
``ids``/``record``).
"""

import hashlib
import json
import os
import re
import urllib.parse

from . import ids
from . import record as record_mod

# The derived/ schema ships as package data next to the record schema
# (``record_mod.SCHEMA_PACKAGE``); reuse record.py's own loader rather than
# defining a second way to find it (COMMON.md, "one definition per closed
# list" -- here, one definition of where a schema file lives).
DERIVED_SCHEMA = record_mod._load_schema(name="derived-v1alpha1.json")  # noqa: SLF001
DERIVED_SCHEMA_ID = DERIVED_SCHEMA["properties"]["schema"]["const"]


class UnknownSchemaVersion(ValueError):
    """``export_record``/``export_derived`` refuses: the input's schema
    (major) version is not the one this module's ``x-public`` reading was
    taken from, so scrubbing it would be a guess (RFC #169 section 9)."""


class InvalidDerivedFile(ValueError):
    """``export_derived`` refuses: the input does not conform to
    ``derived-v1alpha1.json`` (review finding 9 -- validate before
    scrubbing, the same reason ``export_record`` calls
    ``record_mod.check`` first; there is no ``record_mod.check``
    equivalent for a ``derived/`` envelope, so this module checks it
    directly against ``DERIVED_SCHEMA``)."""


class PublicExportLeak(ValueError):
    """``find_internal_leaks`` found something that looks internal in
    already-scrubbed output -- a bug in this module's own substitution, or
    a field whose ``x-public`` is wrongly ``"keep"`` (RFC #169 section 9:
    "a test fails when a field is annotated keep but holds an internal
    value pattern"). Raised by ``export_record``/``export_derived``
    themselves, as the last step before they return."""


# RFC #169 section 9: "a source URI is kept only on an allow-listed public
# host (for example github.com) and replaced otherwise." The RFC names one
# example; the others are the public hosts this package's own Dockerfile
# and third_party.py already fetch pinned third-party code and Python
# packages from (PROVISIONAL -- see REPORT.md; extend this if a future
# implementation's provenance names a public host not already here).
ALLOWED_PUBLIC_PROVENANCE_HOSTS = ("github.com", "raw.githubusercontent.com", "pypi.org",
                                   "files.pythonhosted.org")

# RFC #169 section 9: "Environment variables are recorded from an allow
# list only." Nothing in this package populates a record's context.env yet
# (runner.Context.context is always {}; left for cluster glue, RFC #169
# steps 5/7 -- see REPORT.md): this is the one place a future writer of
# that field must go through, so an unlisted variable (a credential, a
# home directory, a token) can never reach a record just by adding a new
# caller instead of a new entry in this one list.
ALLOWED_CONTEXT_ENV_VARS = frozenset({
    ids.ENV_RUN_ID, ids.ENV_RUN_KIND, ids.ENV_REPLICA, ids.ENV_ATTEMPT, ids.ENV_ORIGIN_RUN_ID,
    "CI", "GITHUB_ACTIONS",
})


def safe_context_env(environ):
    """``environ`` filtered down to ``ALLOWED_CONTEXT_ENV_VARS``. Today
    ``context.env`` is ``x-public: drop`` wholesale (section 9), so export
    never needs to call this; it exists so a future writer of that field
    has exactly one place to go through instead of reinventing the list."""
    return {k: v for k, v in environ.items() if k in ALLOWED_CONTEXT_ENV_VARS}


_PY_TYPES = {"string": str, "integer": int, "number": (int, float), "boolean": bool,
             "null": type(None), "object": dict, "array": list}


def _non_null_types(schema_node):
    types = schema_node.get("type")
    types = [types] if isinstance(types, str) else list(types or [])
    return [t for t in types if t != "null"]


def is_bounded(schema_node):
    """True when ``schema_node``'s own declared shape proves every value
    it can hold is safe to publish raw (review: "export fails closed" --
    a field may be ``x-public: keep`` only if its schema bounds its
    content): a scalar type with no free-text content (number, integer,
    boolean -- ``null`` alone or alongside any of these does not change
    the answer), a string with an ``enum`` or a ``pattern``, an object
    whose every declared child is itself annotated (``x-public`` present)
    and, when that child is itself ``"keep"``, itself bounded -- and whose
    own ``additionalProperties``, if it lets an undeclared key through at
    all, does so only through a bounded sub-schema of its own, never a
    bare ``true`` with no constraint, and only when the same object also
    declares a bounded ``propertyNames`` of its own (review round 2
    finding 2: a dict's *values* being bounded says nothing about its
    *keys*) -- or an array whose own ``items`` schema is bounded. A free
    string with neither ``enum`` nor ``pattern``, and an object or array
    with no declared shape at all, are never bounded, and so are never
    ``"keep"``; this is the one function the runtime scrubber (``_walk``)
    and the schema-annotation test both call, so neither can regress on
    its own.

    A ``type`` written as a list (for example ``["string", "object"]``) is
    bounded only when *every* non-null member of that list is itself
    bounded on its own terms (review round 2 finding 5: checking only one
    branch of a union -- for example "it's an object, and the object
    branch is bounded" -- says nothing about a value that instead arrives
    as a free string, which the same schema node just as validly
    describes)."""
    if "const" in schema_node or "enum" in schema_node:
        return True  # a fixed value or a closed set, whatever "type" says (or omits).
    types = schema_node.get("type")
    if types is None:
        # No declared type at all: only a pattern still bounds this (a
        # value here must be a string shaped to match it); anything else
        # with no type and no pattern is a pure, unconstrained extension
        # point, the same as an object/array with nothing declared.
        return "pattern" in schema_node
    non_null = _non_null_types(schema_node)
    if not non_null:
        return True  # the type list names only "null" (or is empty): nothing to leak.
    for one_type in non_null:
        if one_type in ("number", "integer", "boolean"):
            continue
        if one_type == "string":
            if "pattern" not in schema_node:
                return False
        elif one_type == "object":
            if not _object_bounded(schema_node):
                return False
        elif one_type == "array":
            items = schema_node.get("items")
            if not (items and is_bounded(items)):
                return False
        else:
            return False  # an unknown type name: never assume it is safe.
    return True


def _object_bounded(schema_node):
    """The "object" half of ``is_bounded``, split out so a type union
    (``["string", "object"]``) can require it as just one of several
    conditions that must *all* hold, rather than being the single
    deciding branch (review round 2 finding 5)."""
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    if not props and not isinstance(addl, dict):
        return False  # a pure extension point: nothing declared at all.
    for child in props.values():
        if child.get("x-public") not in ("keep", "drop", "replace"):
            return False  # missing or misspelled (review round 2 finding 5): never assume safe.
        if child.get("x-public") == "keep" and not is_bounded(child):
            return False
    if isinstance(addl, dict):
        if addl.get("x-public") not in ("keep", "drop", "replace"):
            return False
        if addl.get("x-public") == "keep" and not is_bounded(addl):
            return False
        prop_names = schema_node.get("propertyNames")
        if not (prop_names and is_bounded(prop_names)):
            return False  # the values are bounded; the keys are not (finding 2).
    return True


def _value_matches(value, schema_node):
    """True when ``value`` itself actually conforms to the bound
    ``schema_node`` declares (type, enum, pattern) -- the value-level half
    of "export fails closed": a schema node can *claim* to be bounded
    while the actual value handed to ``_walk`` does not match that claim
    (for example, a type-confused value written straight into a field
    ``record_mod.validate_against_schema`` does not recurse into, such as
    an ``additionalProperties``-as-schema child); this is checked
    independently of that validator so a smuggled value still falls back
    to the opaque substitute instead of being trusted on the schema's
    word alone."""
    if "const" in schema_node and value != schema_node["const"]:
        return False
    non_null = _non_null_types(schema_node)
    if non_null and not any(isinstance(value, _PY_TYPES[t]) for t in non_null if t in _PY_TYPES):
        return False
    if isinstance(value, bool) and non_null and "boolean" not in non_null:
        return False  # bool is an int in Python; it never satisfies integer/number alone.
    if "enum" in schema_node and value not in schema_node["enum"]:
        return False
    if isinstance(value, str) and "pattern" in schema_node and re.fullmatch(schema_node["pattern"], value) is None:
        return False
    return True


_KNOWN_PREFIXES = ("reference: ", "case: ")
_EXCEPTION_SUFFIX_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit))(?::|$)")


def exception_type_only(text):
    """RFC #169 section 9: "error keeps only the exception type name."
    Every error field this package writes is built as ``"TypeName:
    message"`` (``runner._err``), optionally behind one lowercase-word
    prefix such as ``"reference: "`` (a per-output accuracy error) or
    ``"case: "`` (the top-level ``error`` of ``warm_up_case``) --
    ``kernel_bench.compare`` calls this directly too, for the same
    reason, when publishing (``--format md``/``csv``: "publish only what
    export would publish").

    Only those two literal prefixes are ever stripped (review round 2
    finding 4: a loose ``[a-z][a-z_]*: `` pattern also stripped an
    arbitrary made-up lowercase word in front of a real exception name,
    for example ``"svc_kernelbench: OSError: x"``, keeping
    ``"svc_kernelbench: OSError"`` whole as though that prefix were part
    of the type name); anything else ahead of the match is never treated
    as a prefix to discard.

    The returned name is only the segment *after* the last ``.`` of
    whatever the exception-shaped pattern matched, never the whole match
    (review round 2 finding 4's second half): the pattern still allows
    embedded dots, the same as before, so that it still recognises a
    match at all when one is present, but a dotted prefix in front of
    the real type name -- for example a hostname spliced directly onto
    it with no separator, ``"gpu07.corp.internal.ConnectError: x"`` --
    is never kept as though it were part of a legitimately qualified
    name; ``type(e).__name__`` (``runner._err``'s own source) is always a
    bare, dot-free identifier, so a genuine type name never loses
    anything by this truncation, and an adversarial value gains nothing
    from prepending a dotted-looking prefix to one. Text with no
    exception-shaped suffix at the start (review finding 3: a bare
    capitalised word with no ``Error``/``Exception``/``Interrupt``/
    ``Exit`` suffix, for example ``"TeamShadowOps"``) is replaced outright
    rather than passed through unexamined."""
    if text is None:
        return None
    prefix, rest = "", text
    for known in _KNOWN_PREFIXES:
        if text.startswith(known):
            prefix, rest = known, text[len(known):]
            break
    m = _EXCEPTION_SUFFIX_RE.match(rest)
    if m:
        return prefix + m.group(1).rsplit(".", 1)[-1]
    return "(redacted error text)"


def _ipv4_octets_ok(text):
    return all(0 <= int(part) <= 255 for part in text.split("."))


_LEAK_PATTERNS = {
    "12-digit account id": re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])"),
    # Octet-validated (review finding 20): an un-validated \d{1,3} match
    # misidentified an ordinary four-part version string (e.g. a driver
    # version "9.5.1.17") as an IPv4 address just because it had the same
    # dotted-quad shape; each part must actually be 0-255.
    "IPv4 address": re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"),
    "EC2-style node name": re.compile(r"\bip-\d+-\d+-\d+-\d+\b"),
    "e-mail address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    # A leading "/" not itself preceded by a word character, ":" or
    # another "/" -- a bare filesystem path ("/home/user/secret"), never
    # the internal slashes of a URL ("https://github.com/org/repo") or of
    # free text ("kernel-bench/v1"), both of which this module's own
    # legitimately "keep" fields carry. A single path component with no
    # further "/" at all ("/shapes-alice.json", review finding 8) is
    # matched too.
    "absolute filesystem path": re.compile(r"(?<![:/\w])/(?:[\w.-]+/)*[\w.-]+"),
    # A local-filesystem URI scheme (review finding 8): unlike "https"/
    # "github.com/org/repo", which are a public, intentionally "keep"
    # host, "file:" and "cache:" never name a host at all, only a path on
    # whatever machine wrote the record -- the scheme name alone is
    # internal regardless of what the path half contains.
    "local-filesystem URI": re.compile(r"\b(?:file|cache):/{1,3}[\w./-]+"),
}


def _leak_matches(value):
    for label, pattern in _LEAK_PATTERNS.items():
        m = pattern.search(value)
        if not m:
            continue
        if label == "IPv4 address" and not _ipv4_octets_ok(m.group(0)):
            continue
        yield label, m.group(0)


def scan_text_for_leaks(text):
    """Every ``_LEAK_PATTERNS`` category found in one free-text string, as
    ``"label: match"`` strings; empty when nothing matched. Unlike
    ``find_internal_leaks``, this takes no schema and grants no IPv4
    exemption -- for a caller with no schema path of its own to match
    against a field name (``kernel_bench.compare``'s own finished, already-
    rendered md/csv table cells, review round 2 finding 3's "then scan the
    finished cells": a last-resort net over the whole rendered text, after
    every record that built it already went through ``export_record``)."""
    return [f"{label}: {match}" for label, match in _leak_matches(text)]


# The only field names this scanner ever exempts from the IPv4-address
# leak category specifically (review round 2 finding 1's own suggested
# fix: "exempt only enum/const fields, plus version fields for the IPv4
# rule alone" -- never from the other leak categories, and never merely
# because the field happens to have a pattern): every genuinely
# version-shaped free-text "keep" field this schema declares --
# accelerator.driver, profile.tool_version/artifacts[].tool_version
# (free text, though both are x-public: replace and so never reach this
# scanner raw in practice), implementation.provenance.compiler_version,
# harness.plugins[].version and the derived/ envelope's own
# extractor_version -- each bounded only by a version/package-token
# pattern with no fixed number of dot-separated parts, so a real value
# with exactly four numeric parts (for example a compiler_version of
# "12.4.1.2") parses exactly like an IPv4 address. harness.version is
# not in this set: its own pattern (^\d+\.\d+\.\d+$) fixes the part
# count at three, so it can never structurally match the four-part IPv4
# shape in the first place, exempt or not.
_VERSION_EXEMPT_LEAF_NAMES = frozenset(
    {"driver", "tool_version", "version", "compiler_version", "extractor_version"})

# The one property name whose own additionalProperties scope holds
# nothing but version strings keyed by package name (toolchain.versions):
# every value reached through it is IPv4-exempt the same way, without
# needing to know any backend's own package names (those are instead
# bounded as *keys* by that object's own propertyNames, round 2 finding
# 2 -- the two fixes are independent of each other).
_VERSION_DICT_NAMES = frozenset({"versions"})


def _scan_for_leaks(value, schema_node, path, version_scope, found):
    """``find_internal_leaks``'s own recursion, walking ``value`` and
    ``schema_node`` together the same way ``_walk`` does (review round 2
    finding 12: reconstructing a dotted path *string* and comparing it
    against a reconstructed template broke on a real key containing a
    literal ``.`` -- ``toolchain.versions``' own package names can --
    since the path encoding could not tell that dot apart from its own
    separator; walking the schema alongside sidesteps the whole class of
    "a key can contain a character the path string assumed it wouldn't"
    bugs). ``schema_node`` is ``{}`` once the real schema no longer
    declares anything at this position (an undeclared key, a value past
    where the schema's own shape ends); scanning continues regardless --
    review round 2 finding 1's "a pattern never disables it" applies to
    "no declared shape at all" exactly as much as it does to a loose
    pattern. ``version_scope`` is only ever used to skip the IPv4-address
    category specifically, never any other leak category, and only for
    ``_VERSION_EXEMPT_LEAF_NAMES``/``_VERSION_DICT_NAMES`` by name -- not
    "this field has a pattern", which is exactly the defect finding 1
    reports."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    if isinstance(value, dict):
        props = schema_node.get("properties") or {}
        addl = schema_node.get("additionalProperties")
        for key, sub in value.items():
            # The key itself, not only the value under it (review finding
            # 8, sharpened by round 2 finding 1: a pattern on the
            # *field* must never stop a key from being scanned either).
            for label, match in _leak_matches(key):
                found.append(f"{path}: {label} (key): {match}")
            sub_path = f"{path}.{key}" if path else key
            if key in props:
                child_schema = props[key]
                child_version_scope = key in _VERSION_EXEMPT_LEAF_NAMES or key in _VERSION_DICT_NAMES
            elif isinstance(addl, dict):
                child_schema = addl
                child_version_scope = version_scope
            else:
                child_schema = {}
                child_version_scope = False
            _scan_for_leaks(sub, child_schema, sub_path, child_version_scope, found)
    elif isinstance(value, list):
        items_schema = schema_node.get("items") or {}
        for i, v in enumerate(value):
            _scan_for_leaks(v, items_schema, f"{path}[{i}]", version_scope, found)
    elif isinstance(value, str):
        for label, match in _leak_matches(value):
            if label == "IPv4 address" and version_scope:
                continue
            found.append(f"{path}: {label}: {match}")


def find_internal_leaks(obj, schema=None):
    """Every suspicious value still in ``obj`` (the result of
    ``export_record``/``export_derived``) that looks like one of the
    internal-value shapes RFC #169 section 9 lists -- an account id, an IP
    address, an EC2-style node name, an e-mail address or a filesystem
    path -- as a list of ``"path: label: match"`` strings; empty when
    nothing matched. ``schema`` (default ``record_mod.SCHEMA``; pass
    ``DERIVED_SCHEMA`` for a ``derived/`` envelope) drives the one
    narrow IPv4-only exemption this scanner still grants (review round 2
    finding 1: a schema *pattern* alone no longer exempts a field from
    being scanned at all -- a dict key is always scanned, whatever its
    enclosing field's own annotation says, and every leak category but
    IPv4 is checked on every string unconditionally; see
    ``_scan_for_leaks``)."""
    schema = record_mod.SCHEMA if schema is None else schema
    found = []
    _scan_for_leaks(obj, schema, "", False, found)
    return found


def _collect_sensitive_values(value, schema_node, found, min_len=6, path=""):
    """Every string (key or value) anywhere under a field this schema
    annotates ``"drop"`` or ``"replace"`` in ``value`` -- the "known-value"
    check review round 2 finding 1 asks for and round 1's own report
    named but never implemented: a value this module itself decided was
    internal, collected from the *original* record before scrubbing,
    should never reappear verbatim in the *exported* result, whether or
    not it happens to match one of ``_LEAK_PATTERNS``' own shapes (a bare
    team name like ``"team-shadow-ops"`` matches none of them). Strings
    shorter than ``min_len`` are skipped -- a one- or two-character
    dropped value is too common to mean anything found verbatim
    elsewhere is actually the same information.

    A ``"replace"`` object or array that *also* declares its own
    ``properties``/``additionalProperties`` (``accelerator.details``, the
    one field this module hands to ``_walk_declared_object`` instead of
    opaquing wholesale) is recursed into per child instead of collected
    whole -- a declared ``"keep"`` child of that object genuinely survives
    export unchanged (``details_schema``), so its own value is not
    "a known internal value" at all; only a field with no further
    declared shape to recurse into is ever wholesale-opaqued in the real
    export path, and only those are collected whole here.

    A field with a dedicated entry in ``_REPLACERS`` (today, only
    ``implementation.provenance.source_uri``) is skipped entirely rather
    than collected: that replacer's own value-dependent logic (RFC #169
    section 9, "kept only on an allow-listed host") already decides, per
    value, whether the original survives unchanged or is replaced, and
    the dedicated tests for that logic (``test_source_uri_on_an_
    allowlisted_host_survives`` and its neighbours) are its real safety
    net -- treating every "replace"-annotated field as unconditionally
    sensitive regardless of its own replacer would make the known-value
    check contradict this field's own already-reviewed, intentional
    pass-through and abort every export of a record naming an
    allow-listed host."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    xpublic = schema_node.get("x-public", "keep")
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    items_schema = schema_node.get("items")
    has_declared_shape = bool(props) or isinstance(addl, dict) or bool(items_schema)
    if path in _REPLACERS:
        return
    if xpublic in ("drop", "replace") and not has_declared_shape:
        _collect_all_strings(value, found, min_len)
        return
    if isinstance(value, dict):
        for key, sub in value.items():
            child_path = f"{path}.{key}" if path else key
            if key in props:
                _collect_sensitive_values(sub, props[key], found, min_len, child_path)
            elif isinstance(addl, dict):
                _collect_sensitive_values(sub, addl, found, min_len, child_path)
            elif xpublic in ("drop", "replace"):
                # An undeclared key under a "drop"/"replace" object with
                # no additionalProperties schema of its own: this exact
                # key would never survive export either way, so treat it
                # (and everything under it) the same as the wholesale
                # case above.
                _collect_all_strings(sub, found, min_len)
    elif isinstance(value, list):
        for v in value:
            _collect_sensitive_values(v, items_schema or {}, found, min_len, f"{path}[]")


def _collect_all_strings(value, found, min_len):
    if isinstance(value, str):
        if len(value) >= min_len:
            found.add(value)
    elif isinstance(value, dict):
        for key, v in value.items():
            if len(key) >= min_len:
                found.add(key)
            _collect_all_strings(v, found, min_len)
    elif isinstance(value, list):
        for v in value:
            _collect_all_strings(v, found, min_len)


def _find_known_values(exported, known):
    found = []

    def _scan(value, path):
        if isinstance(value, dict):
            for key, v in value.items():
                for kv in known:
                    if kv in key:
                        found.append(f"{path}.{key} (key): contains a known internal value {kv!r}")
                _scan(v, f"{path}.{key}" if path else key)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                _scan(v, f"{path}[{i}]")
        elif isinstance(value, str):
            for kv in known:
                if kv in value:
                    found.append(f"{path}: contains a known internal value {kv!r}")

    _scan(exported, "")
    return found


def _restore_required_drops(value, schema_node):
    """Puts back, as ``null`` or ``{}``, a key ``_walk`` left out of
    ``value`` entirely because its own ``x-public`` is ``"drop"`` while
    its parent's schema still lists it as required (``origin``,
    ``impl_source`` and ``context.namespace``/``pod``/``node``/``env`` in
    the record schema; ``data`` in the derived envelope): an export that
    does not itself satisfy the schema it claims to be is not a safe
    publication contract, whatever the RFC says about substitutes
    existing "so comparisons ... still work". The substitute is always
    ``null`` (when the field's own type allows it) or an empty object
    (when it does not, but the field's own schema node has no required
    child of its own and so accepts one) -- exactly as much information
    as the key's own absence already carried, never more; every
    required-and-dropped field in both schemas today takes one or the
    other, checked directly against each schema file rather than assumed."""
    if not isinstance(value, dict):
        return value
    props = schema_node.get("properties") or {}
    required = schema_node.get("required") or ()
    for key, child in props.items():
        if key in value:
            value[key] = _restore_required_drops(value[key], child)
            continue
        if key not in required or child.get("x-public") != "drop":
            continue
        if "null" in (child.get("type") if isinstance(child.get("type"), list) else [child.get("type")]):
            value[key] = None
        elif "object" in _non_null_types(child) and not child.get("required"):
            value[key] = {}
        # Else: neither placeholder satisfies this field's own schema node;
        # left out, the same as before, rather than writing a value the
        # schema does not actually allow.
    return value


def _check_no_leaks(original, exported, schema, state):
    """``exported`` passes both of this module's independent safety nets
    before ``export_record``/``export_derived`` return it: the pattern
    scanner (``find_internal_leaks``) and the known-value check (review
    round 2 finding 1's own suggested fix, never implemented in round 1)
    -- every string ``original`` held under a ``"drop"``/``"replace"``
    field, collected before scrubbing, must not reappear verbatim
    anywhere in ``exported``, whether or not it happens to match one of
    the pattern scanner's own shapes.

    ``state``'s own opaque substitutes (``ExportState.opaque``'s own
    ``f"{field}-{index}"`` tokens, for example ``"attempt-0"``) are
    excluded from the known-value set first: a dropped/replaced field of
    ``original`` that happens to hold that exact, independently-generated
    text (a realistic shape -- this is the same naming convention every
    test fixture and this RFC's own examples use for a real attempt or
    run id) is not evidence the *original* value crossed over, since the
    substitute's own text was never derived from that unrelated field's
    value in the first place -- without this, every export whose
    dropped/replaced content happened to look like one of this run's own
    freshly-assigned substitute tokens would abort on a coincidence."""
    leaks = find_internal_leaks(exported, schema)
    known = set()
    _collect_sensitive_values(original, schema, known, path="")
    generated = {token for table in state._opaque.values() for token in table.values()}  # noqa: SLF001
    known -= generated
    leaks += _find_known_values(exported, known)
    if leaks:
        raise PublicExportLeak("; ".join(leaks))
    return exported


class ExportState:
    """Per-export mutable state: every ``"replace"`` substitute is
    consistent for the lifetime of one ``ExportState`` (RFC #169 section
    9), never across two separate instances. Share one instance across
    every record and ``derived/`` file of one export call so a record and
    the ``derived/`` file that summarizes it get the same substituted
    ``run_id``/``replica``/``attempt`` (and so their ``record_id``s --
    rebuilt from those -- still match each other after export)."""

    def __init__(self):
        self._opaque = {}
        self._index = {}

    def opaque(self, field, value):
        """A substitute for ``value`` that is the same every time this
        export sees this exact ``value`` under this ``field`` name (a
        dotted schema path, or any other string a caller uses
        consistently), and differs between two different original values
        under that name. ``value`` need not be hashable (a dict/list
        "replace" field is keyed by its canonical JSON form instead).
        ``field``'s own array indices (``artifacts[0].tool_version`` vs
        ``artifacts[1].tool_version``) are collapsed to ``[]`` first
        (review round 2 finding 10): position inside an array carries no
        identity of its own, so the exact same real value at a different
        index must still get the exact same substitute, the same
        guarantee every other "replace" field already has -- keeping the
        literal index in the table key, or in the token text built from
        it, broke that guarantee purely because of array position."""
        if value is None:
            return None
        field = re.sub(r"\[\d+\]", "[]", field)
        key = value if isinstance(value, (str, int, float, bool)) else json.dumps(value, sort_keys=True,
                                                                                    default=str)
        table = self._opaque.setdefault(field, {})
        if key not in table:
            table[key] = f"{field.replace('.', '-').replace('[]', '')}-{len(table)}"
        return table[key]

    def run_local_index(self, scope, kind, identity):
        """A 0-based index for ``identity`` inside ``scope`` (the
        already-replaced ``run_id``) and ``kind`` (``"replica"`` or
        ``"device"``): two distinct identities of the same scope and kind
        get two different indices, the same identity always gets the same
        index, and identities of different scopes or kinds never collide
        (RFC #169 section 9: GPU UUIDs and ``accelerator.index``
        "replaced with run-local indices")."""
        if identity is None:
            return None
        table = self._index.setdefault((scope, kind), {})
        if identity not in table:
            table[identity] = len(table)
        return table[identity]


_DROP = object()


def _replace_source_uri(value, state, path):
    """RFC #169 section 9: "a source URI is kept only on an allow-listed
    public host ... and replaced otherwise." Review finding 4 tightens
    three more ways a URI on an allowed host could still leak something
    internal: the scheme must be exactly ``https`` (not ``http``, ``s3``,
    or anything else that reuses the host's name); any userinfo
    (``user:pass@host``) refuses the URI outright, even on an allowed
    host, since a credential there is internal regardless of where it
    points; and the kept value is rebuilt from scheme, host and path only
    -- the query string and fragment are dropped even on an allowed host,
    since either can carry a token (``?token=...``) or a signed URL
    parameter the host name alone says nothing about. The host itself is
    matched exactly against the allow list, not by subdomain suffix (a
    previous version accepted ``github.com.attacker.example`` because it
    merely *ended with* "github.com" as a literal string)."""
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return state.opaque(path, value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and not parsed.username and not parsed.password \
            and host in ALLOWED_PUBLIC_PROVENANCE_HOSTS:
        return f"https://{host}{parsed.path}"
    return state.opaque(path, value)


def _replace_error_text(value, state, path):  # noqa: ARG001 - uniform replacer signature
    return exception_type_only(value)


def _replace_as_hex_digest(value, state, path):
    """``shape_key``/``case_id`` (review round 2 finding 9): each one's
    own schema still requires a 64-character hex string, so the generic
    opaque substitute (a bare ``"shape_key-0"``-shaped token) would fail
    that same field's own ``pattern`` the moment it is not also "keep" --
    the same type-mismatch problem ``_wrap_opaque_token`` fixes for
    object/array fields, just for a string field whose shape is narrower
    than "any string". SHA-256 of the *opaque token's own text*, never of
    ``value`` itself or anything derived from it: hashing the original
    low-entropy input (a candidate layout guess) is exactly the weak,
    recomputable commitment finding 9 reports, so the only thing fed to
    this hash is already a per-export-consistent, otherwise-meaningless
    token with no relation an outside reader could exploit."""
    token = state.opaque(path, value)
    return None if token is None else hashlib.sha256(token.encode("utf-8")).hexdigest()


# Per-field substitution mechanics for a "replace" field this module knows
# something specific about; every other "replace" field (RFC #169 section
# 9's "replaced" leaves, minus the ones overridden wholesale below, for
# example config.cache.store, config.values, config.candidates,
# clock_policy.evidence, artifacts[].path's siblings that are not "path"
# itself) falls back to ExportState.opaque, keyed by its own path, wrapped
# to match this field's own declared type by ``_wrap_opaque_token``
# (review round 2 finding 8 -- a bare opaque *string* substitute for a
# field whose own schema type is "object" or "array" does not satisfy
# that field's own schema, the same problem ``_restore_required_drops``
# fixes for a dropped-but-required key; chosen generically from the
# field's own declared type here, rather than one hand-picked function
# per field the way ``layout``/``clock_policy.evidence`` used to need).
# ``implementation.provenance.source_uri`` still needs its own entry
# because its substitute depends on the value itself (kept unchanged on
# an allow-listed host); ``shape_key``/``case_id`` need the hex-digest
# wrapper above because their own pattern is narrower than "any string"
# (finding 9); replica, accelerator.index and accelerator.details are
# also "replace" with a non-string type, but each already gets a
# type-correct substitute through ``overrides`` instead, computed from
# other fields of the same record, so they never reach this table at all.
_REPLACERS = {
    "implementation.provenance.source_uri": _replace_source_uri,
    "shape_key": _replace_as_hex_digest,
    "case_id": _replace_as_hex_digest,
}


def _wrap_opaque_token(token, schema_node):
    """The generic "replace" substitute for a field with no specific
    replacer, shaped to match ``schema_node``'s own declared type (review
    round 2 finding 8): a bare opaque *string* token fails this field's
    own schema when its type is "object" (``layout``, ``config.values``)
    or "array" (``clock_policy.evidence``, ``config.candidates``) --
    wrapped in a single-key object or a one-element list instead, still
    just the one opaque token underneath, never any part of the original
    value. A field with no declared type at all (for example a future
    schema addition that never says), or whose type is already
    string/number/boolean/null, gets the bare token unchanged, which is
    what every field this mechanism already covered before finding 8
    needed."""
    if token is None:
        return None
    non_null = _non_null_types(schema_node)
    if "object" in non_null:
        return {"opaque": token}
    if "array" in non_null:
        return [token]
    return token


def _replacer_for(path):
    if path in _REPLACERS:
        return _REPLACERS[path]
    # Every error-shaped field this schema declares is named "error"
    # itself (top-level error, accuracy.error, accuracy.outputs.*.error,
    # timing.sm_clock.error), whatever object holds it and however deep;
    # matched by that one shared convention instead of one dotted-path
    # entry per field, so a per-output error field under a new op's own
    # output key is covered automatically (review finding 2).
    if path.rsplit(".", 1)[-1] == "error":
        return _replace_error_text
    if path.rsplit(".", 1)[-1] == "first_call_error":
        return _replace_error_text
    return None


def _walk_declared_object(value, schema_node, path, state, overrides):
    """``value`` (a dict), each of its keys scrubbed by ``schema_node``'s
    own declared ``properties``/``additionalProperties`` -- the "keep"
    dict recursion ``_walk`` itself uses, pulled out so a caller with a
    whole object annotated something other than "keep" (``accelerator.
    details`` is "replace" as a whole) can still delegate its *children*'s
    own individual annotations to this one shared recursion instead of
    duplicating it (review round 2 finding 5: ``_export_accelerator_
    details`` used to hand-rewrite this same props/additionalProperties
    loop, so a future schema edit to that object was not automatically
    covered by whatever this function changed to)."""
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    prop_names = schema_node.get("propertyNames")
    out = {}
    for key, sub in value.items():
        if key in props:
            sub_schema, sub_path = props[key], f"{path}.{key}" if path else key
        elif isinstance(addl, dict):
            # A key this object's own propertyNames does not bound is
            # never let through, whatever its value looks like (review
            # round 2 finding 2: bounding the values of an open dict
            # says nothing about its keys) -- dropped the same way an
            # undeclared key under additionalProperties: true already
            # is, just one level more specific than "no schema at all".
            if prop_names is not None and not (isinstance(key, str) and _value_matches(key, prop_names)):
                continue
            sub_schema, sub_path = addl, f"{path}.{key}" if path else key
        else:
            # An undeclared key under a declared object is always
            # dropped now, whether or not additionalProperties says
            # true (review finding 1: additionalProperties: true used
            # to pass an undeclared key through raw).
            continue
        exported = _walk(sub, sub_schema, sub_path, state, overrides)
        if exported is not _DROP:
            out[key] = exported
    return out


def _walk(value, schema_node, path, state, overrides):
    """``value`` scrubbed according to ``schema_node`` (one node of
    ``record.SCHEMA`` or ``DERIVED_SCHEMA``), recursively. ``path`` is a
    dotted string (``"accelerator.index"``, ``"artifacts[0].path"``) used
    only to find this one field's own substitute mechanics and to key the
    generic fallback. ``x-public: "drop"`` wins unconditionally and is
    checked first (review finding 17); ``overrides`` (a ``{path: value}``
    mapping) lets the caller hand in an already-decided value for a
    handful of fields whose correct substitute needs information from
    *other* fields of the same record (``run_id``, ``replica``,
    ``attempt``, ``record_id``, ``accelerator.index``,
    ``accelerator.details``, ``artifacts``) -- checked next, so it still
    wins over the generic "keep"/"replace" handling below it, just never
    over a schema's own "drop". Returns ``_DROP`` when the caller must
    leave this key out of the enclosing object entirely."""
    xpublic = schema_node.get("x-public", "keep")
    if xpublic not in ("keep", "drop", "replace"):
        # An unrecognized x-public -- most often a typo, for example
        # "dropp" -- silently defaulting to "keep"-shaped handling would
        # publish a field no one actually reviewed as safe to keep
        # (review round 2 finding 5): refuse rather than guess, the same
        # reasoning UnknownSchemaVersion already applies one level up.
        raise ValueError(f"{path}: x-public is {xpublic!r}, not one of 'keep'/'drop'/'replace'")
    if xpublic == "drop":
        return _DROP
    if path in overrides:
        return overrides[path]
    if value is None:
        return None
    if xpublic == "replace":
        special = _replacer_for(path)
        if special is not None:
            return special(value, state, path)
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    # "keep": never trusted raw unless this field is actually bounded
    # (review: "export fails closed" -- free text and an open object are
    # never keep). An object/array recurses structurally, which *is* the
    # bounded form for a container (each declared child gets its own
    # annotation; an undeclared one is dropped unless a shared
    # additionalProperties sub-schema says otherwise); a scalar needs
    # is_bounded/_value_matches to agree before it crosses raw.
    if isinstance(value, dict):
        props = schema_node.get("properties")
        addl = schema_node.get("additionalProperties")
        if props or isinstance(addl, dict):
            return _walk_declared_object(value, schema_node, path, state, overrides)
        # A pure extension point (layout, config.values, ...) with no
        # declared properties at all and no additionalProperties schema:
        # not bounded, so "keep" degrades to the same opaque substitute a
        # "replace" field with no specific mechanics gets, wrapped to
        # match this field's own declared type (review round 2 finding
        # 8, the same reasoning as the "replace" branch above).
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    if isinstance(value, list):
        items_schema = schema_node.get("items")
        if items_schema:
            exported = [_walk(v, items_schema, f"{path}[{i}]", state, overrides) for i, v in enumerate(value)]
            # items' own x-public can be "drop" (review round 2 finding
            # 5): every element becomes _DROP, which must not land in
            # the published list -- an array of "drop" is an empty
            # array, not a list of unserializable sentinels.
            return [v for v in exported if v is not _DROP]
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    # A scalar: crosses raw only when its schema node is bounded and the
    # value itself actually matches that bound (review's "second line of
    # defence" value scanner is find_internal_leaks below, not this check
    # -- a value that does not even match its own schema's enum/pattern
    # must never be trusted just because the schema node looks bounded).
    if is_bounded(schema_node) and _value_matches(value, schema_node):
        return value
    return _wrap_opaque_token(state.opaque(path, value), schema_node)


def _device_identity(rec):
    """The one value that tells this record's GPU apart from another GPU
    of the same run (RFC #169 section 9): the GPU UUID when one was
    recorded, else the composite of replica, attempt and
    ``accelerator.index`` (review finding 21 -- ``accelerator.index``
    alone used to be the fallback, so two different GPUs that each
    happened to be index 0 in two different replicas of one run, with
    neither reporting a UUID, collided into a single run-local device
    index instead of two)."""
    acc = rec.get("accelerator") or {}
    details = acc.get("details") or {}
    uuid = details.get("uuid")
    if uuid is not None:
        return uuid
    return (rec.get("replica"), rec.get("attempt"), acc.get("index"))


def _export_accelerator_details(details, new_index, state):
    """``accelerator.details`` (RFC #169 section 3's CUDA extension point,
    ``x-public: "replace"`` as a whole): every declared child gets its
    own ``x-public`` treatment through ``_walk_declared_object`` -- the
    same recursion ``_walk`` itself uses for a "keep" object -- rather
    than a hand-written copy of that same props/additionalProperties loop
    (review round 2 finding 5: a copy does not pick up a future schema
    edit to this object the way delegating to the one shared recursion
    does). ``uuid`` is the one child whose correct substitute needs
    information ``_walk`` alone does not have (the run-local device
    index ``accelerator.index`` itself gets, not a generic opaque token,
    so the two stay the same axis of "which device"); handed in through
    the same ``overrides`` mechanism every other such field already uses,
    keyed by ``uuid``'s own full path. Every other declared or undeclared
    child -- ``node``, ``visible_devices``, and anything this module has
    no backend-specific knowledge of -- is dropped by that same shared
    recursion, the safe default ``_walk`` applies everywhere else."""
    details = details or {}
    node = record_mod.SCHEMA["properties"]["accelerator"]["properties"]["details"]
    # uuid's own type is string/null, not integer, so the index is
    # written as its string form -- the same required-schema-type
    # problem as the missing-required-field and bare-opaque-string
    # cases elsewhere in this module, just for an integer substitute
    # where a string was declared.
    overrides = {"accelerator.details.uuid": None if new_index is None else str(new_index)}
    return _walk_declared_object(details, node, "accelerator.details", state, overrides)


_ARTIFACT_EXTENSIONS = (".nsys-rep", ".ncu-rep", ".ncu-repz", ".sqlite", ".json")


def _export_artifacts(artifacts, state, path="artifacts"):
    """``artifacts[]`` (RFC #169 section 9: "path is replaced with a
    generated name (for example artifact-<n>.<ext>), because the path
    holds the attempt and may hold the run_id and a host name"); every
    other declared field of one artifact entry gets its own ``x-public``
    treatment through ``_walk`` (review finding 5 -- this used to copy
    every key of the raw dict wholesale (``dict(art)``) and only replace
    ``path`` on top, so an undeclared key this schema's own
    ``additionalProperties: false`` says an artifact entry may not have
    (for example a ``host`` the writer accidentally included) survived
    export anyway). The kept extension is matched against an explicit
    allow list instead of a generic "looks like a short suffix" character
    class (review finding 5's second half: a fake "extension" built from
    an internal value, such as ``.gpu-b200-07`` or ``.team-shadow-ops``,
    used to pass that generic check and survive in the generated name).

    ``state`` is the caller's own ``ExportState``, shared across the
    whole record, not a fresh instance created here (review round 2
    finding 10): a fresh ``ExportState`` per call restarted its own
    opaque numbering at zero every time, so two *different* records'
    ``artifacts[0].tool_version`` collided into the identical substitute
    (``artifacts0-tool_version-0``) regardless of whether their real
    values agreed, while the same real value at a different array index
    got a different substitute -- opaquing tracked array position, not
    the actual value, the opposite of what ``ExportState.opaque`` is
    for. Sharing one ``ExportState`` across every artifact of every
    record of one export call makes two equal values (whatever record or
    index they come from) get the same substitute, and two different
    values never collide, the same guarantee every other "replace" field
    already has."""
    items_schema = (record_mod.SCHEMA["properties"].get("artifacts") or {}).get("items") or {}
    out = []
    for i, art in enumerate(artifacts or []):
        if not isinstance(art, dict):
            continue
        raw_path = art.get("path") or ""
        _, ext = os.path.splitext(raw_path)
        new_path = f"artifact-{i}" + (ext if ext in _ARTIFACT_EXTENSIONS else "")
        overrides = {f"{path}[{i}].path": new_path}
        out.append(_walk(art, items_schema, f"{path}[{i}]", state, overrides))
    return out


def _sequence_number(record_id):
    """The trailing ``<n>`` of a ``<run_id>/<replica>/<attempt>/<n>``
    ``record_id`` (RFC #169 section 4); never itself replaced -- a bare
    0-based sequence number carries no internal information. Raises
    ``ValueError`` when it is not one (review finding 7: a non-integer
    tail used to be kept as a literal string instead, silently producing
    a malformed exported ``record_id``)."""
    tail = (record_id or "").rsplit("/", 1)[-1]
    return int(tail)


def _parse_record_id(record_id):
    """``(run_id, replica, attempt, n)`` of a ``<run_id>/<replica>/
    <attempt>/<n>`` ``record_id``; ``run_id`` and ``attempt`` are always
    Pod-label-safe (no ``/``, section 9), so the three right-most ``/``
    alone split it correctly. ``replica`` parses back to Python ``None``
    when it is the literal text ``"None"`` (review finding 22):
    ``ids.record_id`` renders a null ``replica`` as that literal 4-
    character substring (an f-string's default ``str(None)``), so this
    is the only way ``export_record`` (whose own ``replica`` is Python
    ``None`` before replacement) and ``export_derived`` (which only ever
    sees the string form, baked into ``record_id``) agree on the same
    identity for ``ExportState.run_local_index``. Raises ``ValueError``
    for anything that is not exactly four ``/``-separated parts, or whose
    ``n`` is not a non-negative integer."""
    parts = (record_id or "").rsplit("/", 3)
    if len(parts) != 4:
        raise ValueError(f"record_id {record_id!r} is not <run_id>/<replica>/<attempt>/<n>")
    run_id, replica, attempt, n = parts
    if replica == "None":
        replica = None
    else:
        try:
            replica = int(replica)
        except ValueError:
            raise ValueError(f"record_id {record_id!r} has a non-integer, non-null replica {replica!r}")
    try:
        n = int(n)
    except ValueError:
        raise ValueError(f"record_id {record_id!r} has a non-integer sequence number {n!r}")
    if n < 0:
        raise ValueError(f"record_id {record_id!r} has a negative sequence number {n!r}")
    return run_id, replica, attempt, n


def _check_record_id_agrees(rec):
    """Refuses (``record_mod.InvalidRecord``) a record whose own
    ``record_id`` does not actually agree with its own ``run_id``,
    ``replica`` and ``attempt`` fields (review finding 7's second half):
    ``record_mod.validate`` checks that each of these fields is
    individually well-formed, but never that ``record_id`` -- a string
    this module parses apart to decide the exported identity -- was
    actually built from the very same values sitting next to it on the
    same record, which a hand-edited or migrated record could disagree
    with."""
    run_id, replica, attempt, _n = _parse_record_id(rec.get("record_id"))
    if (run_id, replica, attempt) != (rec.get("run_id"), rec.get("replica"), rec.get("attempt")):
        raise record_mod.InvalidRecord(
            f"record_id {rec.get('record_id')!r} does not match this record's own run_id "
            f"{rec.get('run_id')!r}, replica {rec.get('replica')!r} and attempt {rec.get('attempt')!r}")


def export_record(rec, state):
    """``rec`` (an ``accelbench/v1alpha1`` record) scrubbed for publishing
    (RFC #169 section 9). Raises ``UnknownSchemaVersion`` when
    ``rec["schema_version"]["major"]`` is not the one major version this
    module's ``x-public`` annotations were read from; ``record_mod.
    InvalidRecord`` when ``rec`` is not a valid record to begin with
    (review finding 9: validate before scrubbing, not after) or its
    ``record_id`` does not agree with its own identity fields (finding
    7); and ``PublicExportLeak`` when the result still looks internal
    somewhere (the safety net below, independent of every field's own
    annotation)."""
    major = (rec.get("schema_version") or {}).get("major")
    if major != record_mod.SCHEMA_VERSION["major"]:
        raise UnknownSchemaVersion(
            f"record {rec.get('record_id')!r} has schema_version.major {major!r}; this export only knows "
            f"major {record_mod.SCHEMA_VERSION['major']!r} (RFC #169 section 9: refuse rather than guess "
            "how an unknown shape should be scrubbed)")
    record_mod.check(rec)
    _check_record_id_agrees(rec)
    new_run_id = state.opaque("run_id", rec.get("run_id"))
    new_attempt = state.opaque("attempt", rec.get("attempt"))
    new_index = state.run_local_index(new_run_id, "device", _device_identity(rec))
    new_replica = state.run_local_index(new_run_id, "replica", rec.get("replica"))
    overrides = {
        "run_id": new_run_id,
        "attempt": new_attempt,
        "replica": new_replica,
        "record_id": ids.record_id(new_run_id, new_replica, new_attempt, _sequence_number(rec.get("record_id"))),
        "accelerator.index": new_index,
        "accelerator.details": _export_accelerator_details((rec.get("accelerator") or {}).get("details"),
                                                             new_index, state),
        "artifacts": _export_artifacts(rec.get("artifacts"), state),
    }
    exported = _walk(rec, record_mod.SCHEMA, "", state, overrides)
    exported = _restore_required_drops(exported, record_mod.SCHEMA)
    return _check_no_leaks(rec, exported, record_mod.SCHEMA, state)


def _check_derived(obj):
    """Minimal structural check of a ``derived/`` envelope before
    scrubbing (review finding 9, the ``derived/`` counterpart of
    ``record_mod.check``): every required field present, every field one
    ``DERIVED_SCHEMA`` actually declares, and each one's own type/enum/
    pattern honoured, read directly from ``DERIVED_SCHEMA`` rather than a
    second, hand-written description of its shape. Raises
    ``InvalidDerivedFile`` (not ``UnknownSchemaVersion``, which is only
    for the wrong schema identifier/major version -- this is for input
    that already claims to be ``DERIVED_SCHEMA_ID`` but does not actually
    conform to it)."""
    problems = []
    if not isinstance(obj, dict):
        raise InvalidDerivedFile("derived file is not a JSON object")
    for key in DERIVED_SCHEMA.get("required", ()):
        if key not in obj:
            problems.append(f"missing field {key!r}")
    for key in obj:
        if key not in DERIVED_SCHEMA["properties"]:
            problems.append(f"unknown field {key!r}")
    for key, sub in DERIVED_SCHEMA["properties"].items():
        if key not in obj:
            continue
        value = obj[key]
        if not _value_matches(value, sub):
            problems.append(f"{key}: {value!r} does not conform to {sub!r}")
    if problems:
        raise InvalidDerivedFile("; ".join(problems))


def export_derived(obj, state):
    """One ``accelbench/derived/v1alpha1`` envelope (RFC #169 section 8)
    scrubbed for publishing. ``data`` (the extractor's own free-form
    output) is always dropped wholesale (the schema's own ``x-public``);
    ``record_id`` is replaced the same way a record's own is, so a
    ``derived/`` file exported alongside the record it summarizes still
    names a ``record_id`` that matches after export, through the same
    ``state`` (RFC #169 section 9: "exported derived/ files get their
    record_id replaced the same way"). Raises ``UnknownSchemaVersion``
    when ``obj["schema"]`` is not this module's one known envelope
    identifier, ``InvalidDerivedFile`` when ``obj`` does not actually
    conform to ``DERIVED_SCHEMA`` (review finding 9), and
    ``PublicExportLeak`` the same as ``export_record``."""
    if not isinstance(obj, dict) or obj.get("schema") != DERIVED_SCHEMA_ID:
        raise UnknownSchemaVersion(
            f"derived file has schema {obj.get('schema') if isinstance(obj, dict) else None!r}; this "
            f"export only knows {DERIVED_SCHEMA_ID!r} (RFC #169 section 9: refuse rather than guess how "
            "an unknown shape should be scrubbed)")
    _check_derived(obj)
    run_id, replica, attempt, n = _parse_record_id(obj.get("record_id"))
    new_run_id = state.opaque("run_id", run_id)
    new_attempt = state.opaque("attempt", attempt)
    new_replica = state.run_local_index(new_run_id, "replica", replica)
    overrides = {"record_id": ids.record_id(new_run_id, new_replica, new_attempt, n)}
    exported = _walk(obj, DERIVED_SCHEMA, "", state, overrides)
    exported = _restore_required_drops(exported, DERIVED_SCHEMA)
    return _check_no_leaks(obj, exported, DERIVED_SCHEMA, state)


def derived_output_path(exported_derived):
    """Where ``export_derived``'s own result belongs under an export's
    output directory: ``ids.derived_path``, rebuilt from the already-
    replaced ``record_id`` and the (always ``"keep"``) ``extractor``/
    ``extractor_version``, nested under the replaced ``run_id`` too
    (review finding 10): two different runs' derived files can otherwise
    share one ``(replica, attempt, n, extractor, extractor_version)``
    path and silently overwrite each other, since none of those four
    values is run_id-specific on its own. ``extractor``/
    ``extractor_version`` are also checked for a path separator or ``..``
    before being handed to ``ids.derived_path`` at all, so neither can
    walk the generated path outside the directory a caller builds it
    under."""
    run_id, replica, attempt, n = _parse_record_id(exported_derived["record_id"])
    extractor = exported_derived["extractor"]
    extractor_version = exported_derived["extractor_version"]
    for name, value in (("extractor", extractor), ("extractor_version", extractor_version)):
        if not isinstance(value, str) or not value or "/" in value or ".." in value:
            raise InvalidDerivedFile(f"{name} {value!r} is not a safe path component")
    return os.path.join(run_id, ids.derived_path(replica, attempt, n, extractor, extractor_version))
