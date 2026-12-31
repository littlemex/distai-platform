"""Public export (RFC #169 section 9): scrub a record or a ``derived/``
file of internal information before it leaves this repository, driven only
by the ``x-public`` annotation every field of
``kernel_bench/schemas/accelbench-v1alpha1.json`` and
``kernel_bench/schemas/derived-v1alpha1.json`` already carries -- never
from a second, hand-maintained list of "sensitive fields" (RFC #169
section 9).

Publication limits never restrict what can be recorded: ``record_mod.SCHEMA``
accepts any value this module might later choose to redact, and this
module never adds a ``type``/``enum``/``pattern``/``propertyNames``
restriction of its own to the recording schema to make a field easier to
export. A field's own ``x-public`` says what happens to it:

- ``"keep"``: the value crosses unchanged -- recursed into, for an object
  or an array, so a declared child with its own ``"drop"``/``"replace"``
  still gets its own treatment, and an *undeclared* key of a declared
  object -- one this module's schema does not expect at all -- is always
  dropped, whether or not that object's own ``additionalProperties`` says
  ``true``. An *open* "keep" object or array (no declared ``properties``/
  ``additionalProperties``-as-schema/``items`` at all, for example
  ``shape.dims`` or ``layout``) crosses whole, unchanged: its keys and
  values come only from this package's own code (a shape's own dimension
  names, a package's own version string), never from a person typing a
  team or host name into a free field, so there is nothing there for a
  publication limit to bound. A "keep" *scalar* whose own schema node also
  carries an ``"x-public-allow"`` annotation (a small object with its own
  ``enum``, the export-only allow list this field's real, closed set of
  values is grounded in -- ``impl``, ``toolchain.name`` and every
  ``details_schema``) crosses raw only when the value is one of that
  list's members; otherwise it degrades to the same opaque substitute a
  "replace" field gets. Every other "keep" scalar (one with no
  ``"x-public-allow"`` at all) crosses unchanged too: the pattern scanner
  (``find_internal_leaks``) and the known-value check are this module's
  real defence for free text, not a front-door schema shape.
- ``"drop"``: the key is left out of the exported object entirely, checked
  before anything else -- including before an ``overrides`` entry prepared
  for the same path.
- ``"replace"``: the key survives with a substitute that is the same every
  time this export sees the same original value, within one export
  (``ExportState``'s own per-export random nonce keeps two separate
  exports from ever sharing a substitute -- see ``ExportState.opaque``):
  a run-local, 0-based index for ``replica`` and for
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
  with its query string and fragment dropped even then; the local part of
  a ``toolchain.versions`` version string (after a literal ``+``) replaced
  unconditionally, whatever the rest of the string is; and a generic
  opaque token, scoped to the field's own path, for everything else
  (``run_id``, ``attempt``, ``config.cache.store``, ``artifacts[].path``,
  and any ``"replace"`` field a future minor schema version adds that this
  module does not yet know the mechanics of -- the safe default is still a
  substitute, never the raw value). ``record_id`` (and a ``derived/``
  file's own ``record_id``) is not substituted on its own; it is rebuilt
  from the already-replaced ``run_id``/``replica``/``attempt`` (RFC #169
  section 9: "record_id is rebuilt from the replaced values"), and
  ``export_record`` refuses a record whose own ``record_id`` does not
  already agree with its own ``run_id``/``replica``/``attempt`` before
  export even begins.

Every schema node reached by ``_walk`` (and by the known-value collector,
``_collect_sensitive_values``) must carry an explicit ``x-public``; there
is no silent default to ``"keep"`` for a node that omits it, and an
unrecognized value (a typo such as ``"dropp"``) is refused the same way --
a field no one actually annotated is never assumed safe to keep.

``export_record``/``export_derived`` refuse their input outright, before
scrubbing a single field, when it is not valid to begin with -- a record
shaped nothing like this schema (an undeclared key, a string where an
object was required) must never be scrubbed and published, since every
mismatch would otherwise degrade to "drop" or "pass through" rather than
to a refusal. A record goes through ``record_mod.check`` (``InvalidRecord``,
already a ``ValueError``); a ``derived/`` envelope goes through this
module's own ``_check_derived`` (``InvalidDerivedFile``), since there is no
``record_mod.check`` equivalent for it to call into.

Also implements the environment-variable allow list of RFC #169 section 9
(``ALLOWED_CONTEXT_ENV_VARS``/``safe_context_env``) and the "a field
annotated keep but holding an internal value never survives" safety net
the Issue asks a test to prove (``find_internal_leaks``, plus the
known-value check in ``_check_no_leaks``): every ``export_record``/
``export_derived`` call runs its own output back through both before
returning, so a field this module's own code let through unchanged, but
which should not have, is still caught.

Covers records (``accelbench/v1alpha1``) and ``derived/`` files
(``accelbench/derived/v1alpha1``, RFC #169 section 8); refuses (raises
``UnknownSchemaVersion``) a record whose ``schema_version.major`` is not
the one major version this module's annotations were read from, or a
``derived/`` file whose ``schema`` is not the one envelope identifier this
module knows -- never a best-effort scrub of a shape it has not seen (RFC
#169 section 9).

Imports nothing beyond the standard library (and this package's own
``ids``/``record``/``shapes`` -- the last only for ``shapes.OPS``/
``shapes.PHASES``, two small closed vocabularies the known-value check
exempts; see ``_PUBLIC_TAXONOMY_WORDS``).
"""

import hashlib
import json
import os
import re
import urllib.parse

from . import ids
from . import record as record_mod
from . import shapes

# The derived/ schema ships as package data next to the record schema
# (``record_mod.SCHEMA_PACKAGE``); reuse record.py's own loader rather than
# defining a second way to find it -- one definition of where a schema
# file lives.
DERIVED_SCHEMA = record_mod._load_schema(name="derived-v1alpha1.json")  # noqa: SLF001
DERIVED_SCHEMA_ID = DERIVED_SCHEMA["properties"]["schema"]["const"]


class UnknownSchemaVersion(ValueError):
    """``export_record``/``export_derived`` refuses: the input's schema
    (major) version is not the one this module's ``x-public`` reading was
    taken from, so scrubbing it would be a guess (RFC #169 section 9)."""


class InvalidDerivedFile(ValueError):
    """``export_derived`` refuses: the input does not conform to
    ``derived-v1alpha1.json`` (validate before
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
# packages from -- extend this if a future implementation's provenance
# names a public host not already here.
ALLOWED_PUBLIC_PROVENANCE_HOSTS = ("github.com", "raw.githubusercontent.com", "pypi.org",
                                   "files.pythonhosted.org")

# RFC #169 section 9: "Environment variables are recorded from an allow
# list only." Nothing in this package populates a record's context.env yet
# (runner.Context.context is always {}; left for cluster glue, RFC #169
# steps 5/7): this is the one place a future writer of that field must go
# through, so an unlisted variable (a credential, a home directory, a
# token) can never reach a record just by adding a new caller instead of
# a new entry in this one list.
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


def _xpublic(schema_node, path):
    """The explicit ``x-public`` of ``schema_node``, or a refusal: there is
    no silent default to ``"keep"`` for a node that omits the key
    entirely, and an unrecognized value (a typo such as ``"dropp"``) is
    refused the same way -- a field no one actually annotated, or
    misspelled the annotation of, is never assumed safe to keep."""
    if "x-public" not in schema_node:
        raise ValueError(f"{path}: this schema node has no x-public annotation at all")
    xpublic = schema_node["x-public"]
    if xpublic not in ("keep", "drop", "replace"):
        raise ValueError(f"{path}: x-public is {xpublic!r}, not one of 'keep'/'drop'/'replace'")
    return xpublic


def _allow_matches(value, allow):
    """True when ``value`` is a member of ``allow``'s own ``enum``, or
    matches its own ``pattern`` -- the export-only allow list an
    ``"x-public-allow"``/``"x-public-allow-keys"`` annotation carries
    next to a "keep" field's own ``x-public`` (``impl``,
    ``toolchain.name``, every ``details_schema`` by ``enum``;
    ``timing.order.positions``/``predecessors`` keys by ``pattern``,
    since implementation names are open-ended): a value outside this
    list degrades to the generic opaque substitute (a scalar) or is
    dropped outright (a dict key), never kept raw, however the schema's
    own recording-side type/pattern for the same field reads --
    publication limits live only here, never in ``record.SCHEMA``
    itself."""
    if not isinstance(value, str):
        return False
    if "enum" in allow:
        return value in allow["enum"]
    if "pattern" in allow:
        return re.fullmatch(allow["pattern"], value) is not None
    return False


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

    Only those two literal prefixes are ever stripped (a loose ``[a-z][a-z_]*: `` pattern also stripped an
    arbitrary made-up lowercase word in front of a real exception name,
    for example ``"svc_kernelbench: OSError: x"``, keeping
    ``"svc_kernelbench: OSError"`` whole as though that prefix were part
    of the type name); anything else ahead of the match is never treated
    as a prefix to discard.

    The returned name is only the segment *after* the last ``.`` of
    whatever the exception-shaped pattern matched, never the whole match
    (the pattern still allows
    embedded dots, the same as before, so that it still recognises a
    match at all when one is present, but a dotted prefix in front of
    the real type name -- for example a hostname spliced directly onto
    it with no separator, ``"gpu07.corp.internal.ConnectError: x"`` --
    is never kept as though it were part of a legitimately qualified
    name; ``type(e).__name__`` (``runner._err``'s own source) is always a
    bare, dot-free identifier, so a genuine type name never loses
    anything by this truncation, and an adversarial value gains nothing
    from prepending a dotted-looking prefix to one. Text with no
    exception-shaped suffix at the start (a bare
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
    # Octet-validated: an un-validated \d{1,3} match
    # misidentified an ordinary four-part version string (e.g. a driver
    # version "9.5.1.17") as an IPv4 address just because it had the same
    # dotted-quad shape; each part must actually be 0-255.
    "IPv4 address": re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"),
    "EC2-style node name": re.compile(r"\bip-\d+-\d+-\d+-\d+\b"),
    "e-mail address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    # A GPU UUID, the one shape nvidia-smi/NVML print it in.
    "GPU UUID": re.compile(r"\bGPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
                            r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"),
    # An s3:// URI -- the bucket name alone can already name a team.
    "s3 URI": re.compile(r"\bs3://[\w.-]+(?:/[\w./-]*)?"),
    # A plain internal hostname or domain: three or more dot-separated
    # labels. A two-label string ("artifact-0.nsys-rep", "p5.48xlarge")
    # is this module's own generated name or a real EC2 instance type far
    # more often than it is a real hostname, so this category only ever
    # fires past that length; a genuinely short internal hostname written
    # into a field with no other declared shape is still caught by the
    # "absolute filesystem path"/other categories, or the known-value
    # check, if it appears anywhere else in the record too. Whether at
    # least one label has a letter is checked in _leak_matches, not here,
    # the same way the IPv4 octet range is -- this excludes an all-numeric
    # dotted string (a version like "9.5.1.17" or "2.16.0") without
    # needing a second pattern for it.
    "internal hostname": re.compile(
        r"\b(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.){2,}"
        r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)\b"),
    # A leading "/" not itself preceded by a word character, ":" or
    # another "/" -- a bare filesystem path ("/home/user/secret"), never
    # the internal slashes of a URL ("https://github.com/org/repo") or of
    # free text ("kernel-bench/v1"), both of which this module's own
    # legitimately "keep" fields carry. A single path component with no
    # further "/" at all ("/shapes-alice.json") is matched too.
    "absolute filesystem path": re.compile(r"(?<![:/\w])/(?:[\w.-]+/)*[\w.-]+"),
    # A local-filesystem URI scheme: unlike "https"/"github.com/org/repo",
    # which are a public, intentionally "keep" host, "file:" and "cache:"
    # never name a host at all, only a path on whatever machine wrote the
    # record -- the scheme name alone is internal regardless of what the
    # path half contains.
    "local-filesystem URI": re.compile(r"\b(?:file|cache):/{1,3}[\w./-]+"),
}


def _leak_matches(value):
    """Every ``_LEAK_PATTERNS`` category found anywhere in ``value``, not
    only the first: ``finditer``, not ``search`` -- an earlier match that
    the IPv4 octet check rejects (``"300.1.1.1"``) must never hide a later
    one that passes (``"300.1.1.1 192.0.2.9"``)."""
    for label, pattern in _LEAK_PATTERNS.items():
        for m in pattern.finditer(value):
            if label == "IPv4 address" and not _ipv4_octets_ok(m.group(0)):
                continue
            if label == "internal hostname":
                # An all-numeric dotted string ("9.5.1.17", "2.16.0") is a
                # version, not a hostname -- the IPv4 pattern above is
                # responsible for the subset of those that are also
                # IPv4-shaped, and plain dotted versions are not a leak at
                # all, so this label only ever fires on a label with a
                # letter in it.
                if not re.search(r"[A-Za-z]", m.group(0)):
                    continue
                # The only way a real hostname reaches final output at all
                # is implementation.provenance.source_uri kept raw on one
                # of ALLOWED_PUBLIC_PROVENANCE_HOSTS (_replace_source_uri);
                # that host is intentionally public, not a leak.
                if m.group(0).lower() in ALLOWED_PUBLIC_PROVENANCE_HOSTS:
                    continue
            yield label, m.group(0)


def scan_text_for_leaks(text, exempt=frozenset()):
    """Every ``_LEAK_PATTERNS`` category found in one free-text string, as
    ``"label: match"`` strings; empty when nothing matched. Unlike
    ``find_internal_leaks``, this takes no schema and grants no per-field
    IPv4 exemption by itself -- for a caller with no schema path of its
    own to match against a field name (``kernel_bench.compare``'s own
    finished, already-rendered md/csv table cells, its own last-resort
    net over the whole rendered text, after every record that built it
    already went through ``export_record``). ``exempt`` lets such a
    caller grant the same per-cell exemption ``find_internal_leaks``
    grants by field name (item 9: a cell the caller already knows is a
    validated package version, not a field path this function could
    check itself) -- never a blanket exemption for the whole call, only
    for the one cell the caller can vouch for."""
    return [f"{label}: {match}" for label, match in _leak_matches(text) if label not in exempt]


# The only field names this scanner ever exempts from the IPv4-address
# leak category specifically -- never from the other leak categories, and
# never merely because the field happens to have a pattern: every
# genuinely version-shaped free-text field this schema declares --
# profile.tool_version/artifacts[].tool_version (both x-public: replace,
# so they never reach this scanner raw in practice),
# implementation.provenance.compiler_version, harness.plugins[].version
# and the derived/ envelope's own extractor_version -- each a
# version/package-token string with no fixed number of dot-separated
# parts, so a real value with exactly four numeric parts (for example a
# compiler_version of "12.4.1.2") parses exactly like an IPv4 address.
# harness.version is not in this set: its own pattern (^\d+\.\d+\.\d+$)
# fixes the part count at three, so it can never structurally match the
# four-part IPv4 shape in the first place, exempt or not. accelerator.
# driver is deliberately *not* in this set either, even though it is also
# version-shaped free text: a real NVIDIA driver version's first segment
# is a release year/series number (for example "550", "570"), always
# above 255, so it was never going to pass the octet check and collide
# with this exemption in practice -- exempting it anyway only hid a real
# IPv4 address written into that same field instead.
_VERSION_EXEMPT_LEAF_NAMES = frozenset(
    {"tool_version", "version", "compiler_version", "extractor_version"})

# The one property name whose own additionalProperties scope holds
# nothing but version strings keyed by package name (toolchain.versions):
# every value reached through it is IPv4-exempt the same way, without
# needing to know any backend's own package names.
_VERSION_DICT_NAMES = frozenset({"versions"})

def _scan_for_leaks(value, schema_node, path, exempt, found):
    """``find_internal_leaks``'s own recursion, walking ``value`` and
    ``schema_node`` together the same way ``_walk`` does: a real key
    containing a literal ``.`` (``toolchain.versions``' own package names
    can) breaks a dotted path *string* reconstructed and compared against
    a template, since the path encoding cannot tell that dot apart from
    its own separator; walking the schema alongside sidesteps the whole
    class of "a key can contain a character the path string assumed it
    wouldn't" bugs. ``schema_node`` is ``{}`` once the real schema no
    longer declares anything at this position (an undeclared key, a value
    past where the schema's own shape ends); scanning continues
    regardless -- a pattern on a field never disables scanning, and
    neither does having no declared shape at all. ``exempt`` is a
    frozenset of leak-category labels this one field is exempt from (for
    example ``{"IPv4 address"}`` for a version field), decided only by
    ``_VERSION_EXEMPT_LEAF_NAMES``/``_VERSION_DICT_NAMES`` by field name
    -- never "this field has a pattern". The "internal hostname" category
    has no such field-name exemption: whether a dotted string is a real
    hostname or this module's own generated text (an EC2 instance type, a
    generated artifact name) is decided by the value's own shape, in
    ``_leak_matches``, not by which field it sits in."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    if isinstance(value, dict):
        props = schema_node.get("properties") or {}
        addl = schema_node.get("additionalProperties")
        for key, sub in value.items():
            # The key itself, not only the value under it: a pattern on
            # the *field* must never stop a key from being scanned.
            for label, match in _leak_matches(key):
                found.append(f"{path}: {label} (key): {match}")
            sub_path = f"{path}.{key}" if path else key
            if key in props:
                child_schema = props[key]
                child_exempt = (frozenset({"IPv4 address"})
                                 if key in _VERSION_EXEMPT_LEAF_NAMES or key in _VERSION_DICT_NAMES
                                 else frozenset())
            else:
                # An undeclared key, reached either through this
                # object's own additionalProperties-as-schema or through
                # a bare additionalProperties: true: an exemption already
                # granted to the *enclosing* object (for example
                # toolchain.versions itself, matched by name just above
                # one level up) still applies to every one of its own
                # free-form children, whether or not they have a
                # declared sub-schema of their own.
                child_schema = addl if isinstance(addl, dict) else {}
                child_exempt = exempt
            _scan_for_leaks(sub, child_schema, sub_path, child_exempt, found)
    elif isinstance(value, list):
        items_schema = schema_node.get("items") or {}
        for i, v in enumerate(value):
            _scan_for_leaks(v, items_schema, f"{path}[{i}]", exempt, found)
    elif isinstance(value, str):
        for label, match in _leak_matches(value):
            if label in exempt:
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
    narrow IPv4-only exemption this scanner still grants: a schema
    *pattern* alone does not exempt a field from being scanned at all --
    a dict key is always scanned, whatever its enclosing field's own
    annotation says, and every leak category but IPv4 is checked on
    every string unconditionally; see ``_scan_for_leaks``."""
    schema = record_mod.SCHEMA if schema is None else schema
    found = []
    _scan_for_leaks(obj, schema, "", frozenset(), found)
    return found


def _collect_sensitive_values(value, schema_node, found, min_len=6, path=""):
    """Every string (key or value) anywhere under a field this schema
    annotates ``"drop"`` or ``"replace"`` in ``value``: a value this module
    itself decided was internal, collected from the *original* record
    before scrubbing, should never reappear verbatim in the *exported*
    result, whether or not it happens to match one of ``_LEAK_PATTERNS``'
    own shapes (a bare team name like ``"team-shadow-ops"`` matches none
    of them). Strings shorter than ``min_len`` are skipped -- a one- or
    two-character dropped value is too common to mean anything found
    verbatim elsewhere is actually the same information.

    A ``"replace"`` object or array that *also* declares its own
    ``properties``/``additionalProperties``/``items`` (``accelerator.
    details``, the one field this module hands to
    ``_walk_declared_object`` instead of opaquing wholesale; an array
    whose own ``items`` are declared, for example
    ``implementation.provenance.compiler_flags``) is recursed into per
    child instead of collected whole -- a declared ``"keep"`` child of
    that object genuinely survives export unchanged (``details_schema``),
    so its own value is not "a known internal value" at all; only a field
    with no further declared shape to recurse into is ever
    wholesale-opaqued in the real export path, and only those are
    collected whole here. Every schema node this walk reaches must carry
    its own explicit ``x-public`` (``_xpublic`` raises otherwise) -- a
    ``"keep"`` array's own ``items`` left unannotated used to default to
    "keep" silently and so be skipped here even when the array itself is
    "drop"/"replace" (an evidence-shaped array holding the very value a
    sibling "replace" field should have scrubbed); every array-``items``
    node in this package's own schemas now carries the same ``x-public``
    its parent array does, so this can never happen unnoticed again.

    A field with a dedicated entry in ``_REPLACERS`` (today,
    ``implementation.provenance.source_uri``) is skipped entirely rather
    than collected, and so is any field ``_replacer_for`` maps to
    ``_replace_error_text`` (every ``error``/``first_call_error`` leaf):
    each of those replacers' own value-dependent logic already decides,
    per value, whether the original survives unchanged (an allow-listed
    provenance host) or is replaced with something that can legitimately
    equal the original (``exception_type_only`` of an error with no
    prefix to strip, for example ``"KeyboardInterrupt"``) -- treating
    every "replace"-annotated field as unconditionally sensitive
    regardless of its own replacer would make the known-value check
    contradict this field's own intentional, idempotent-on-some-inputs
    behaviour and abort an export whose correctly-reduced output happens
    to equal its input."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    # path == "" is the top-level record/derived-envelope document itself
    # -- a structural container, not a field with its own x-public, the
    # same exception _walk's own root call makes.
    xpublic = "keep" if path == "" else _xpublic(schema_node, path)
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    items_schema = schema_node.get("items")
    has_declared_shape = bool(props) or isinstance(addl, dict) or bool(items_schema)
    if path in _REPLACERS or _replacer_for(path) is _replace_error_text:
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
        for i, v in enumerate(value):
            _collect_sensitive_values(v, items_schema or {}, found, min_len, f"{path}[{i}]" if items_schema
                                       else f"{path}[]")
    elif isinstance(value, str) and xpublic == "keep" and has_declared_shape:
        # A "keep" scalar reached only because a parent array/dict
        # recursed into it generically (schema_node itself still "keep");
        # nothing to collect, kept raw on purpose.
        pass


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


def _schema_declared_strings(schema_node, found=None):
    """Every property/key name this schema declares anywhere, plus every
    literal string in any ``enum``/``const`` it declares anywhere: these
    are the vocabulary of the schema itself (a field name like
    ``"config"``, a closed value like one of ``mode``'s own four
    choices), never a real operator's internal data, so the known-value
    check must never flag one of them just because it also happens to be
    a dropped/replaced field's real value in one particular record (for
    example ``suite.name`` set to the same word as the record's own,
    legitimately public ``mode``)."""
    found = set() if found is None else found
    if not isinstance(schema_node, dict):
        return found
    for key in ("properties", "$defs"):
        for name, child in (schema_node.get(key) or {}).items():
            found.add(name)
            _schema_declared_strings(child, found)
    for value in schema_node.get("enum") or ():
        if isinstance(value, str):
            found.add(value)
    const = schema_node.get("const")
    if isinstance(const, str):
        found.add(const)
    addl = schema_node.get("additionalProperties")
    if isinstance(addl, dict):
        _schema_declared_strings(addl, found)
    items = schema_node.get("items")
    if isinstance(items, dict):
        _schema_declared_strings(items, found)
    for allow_key in ("x-public-allow", "x-public-allow-keys"):
        allow = schema_node.get(allow_key)
        if isinstance(allow, dict):
            for value in allow.get("enum") or ():
                if isinstance(value, str):
                    found.add(value)
    return found


# The two smallest closed vocabularies this package's own code defines
# that are not (and must not become) a schema enum, because record.check
# must accept any value here forever (step 3's own "fake-cpu", RFC
# section 6's own "sustained" accelerator/timing-method values prove the
# *opposite* kind of field is never closed) -- op and shape.phase are
# closed today (shapes.OPS/shapes.PHASES) but kept out of the recording
# schema on purpose. A value that happens to equal one of these four
# words is never "a known internal value" just because some unrelated
# "replace" field of the same record happens to hold it too (suite.name
# set to "attention" on an attention record): these words are already
# legitimately public, through op/shape.phase themselves.
_PUBLIC_TAXONOMY_WORDS = frozenset(shapes.OPS) | frozenset(shapes.PHASES)


def _find_known_values(exported, known):
    patterns = {kv: re.compile(r"\b" + re.escape(kv) + r"\b") for kv in known}
    found = []

    def _scan(value, path):
        if isinstance(value, dict):
            for key, v in value.items():
                for kv, pattern in patterns.items():
                    if pattern.search(key):
                        found.append(f"{path}.{key} (key): contains a known internal value {kv!r}")
                _scan(v, f"{path}.{key}" if path else key)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                _scan(v, f"{path}[{i}]")
        elif isinstance(value, str):
            for kv, pattern in patterns.items():
                if pattern.search(value):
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


def collect_sensitive_values(original, schema, min_len=6):
    """``_collect_sensitive_values``'s own result for one record/derived
    file, as a plain set a caller outside this module can use (item 4):
    ``cli.py``'s own export subcommand calls this once per input,
    *before* any record in the batch is scrubbed, and unions every
    result into one combined set passed as every single export call's
    own ``extra_known`` -- so a value that only leaks from a *different*
    record of the same batch is caught the same way a value this record
    's own ``"drop"``/``"replace"`` fields hold already is. ``schema`` is
    ``record.SCHEMA`` for a record, ``export.DERIVED_SCHEMA`` for a
    derived file -- the same one the caller is about to pass to
    ``export_record``/``export_derived`` itself."""
    known = set()
    _collect_sensitive_values(original, schema, known, min_len=min_len, path="")
    return known


def _check_no_leaks(original, exported, schema, state, extra_known=()):
    """``exported`` passes both of this module's independent safety nets
    before ``export_record``/``export_derived`` return it: the pattern
    scanner (``find_internal_leaks``) and the known-value check -- every
    string ``original`` held under a ``"drop"``/``"replace"`` field,
    collected before scrubbing, must not reappear verbatim anywhere in
    ``exported``, whether or not it happens to match one of the pattern
    scanner's own shapes. ``extra_known`` is collected across the rest of
    the batch this record is exported alongside (by the caller, before
    any record in the batch is scrubbed) plus an operator-supplied deny
    list of team/customer names (``--deny-file``) -- a name that leaked
    from a *different* record of the same batch, or one the operator
    knows about but this record's own schema has no field for, is just as
    much a leak here as a value this module collected from this record's
    own ``"drop"``/``"replace"`` fields.

    Three kinds of string are excluded from the known-value set before it
    is searched for, each for a different reason a real match there would
    be a false positive, not a leak:

    - ``state``'s own opaque substitutes (``ExportState.opaque``'s own
      tokens, for example ``"attempt-0"``): a dropped/replaced field of
      ``original`` that happens to hold that exact, independently-
      generated text is not evidence the *original* value crossed over,
      since the substitute's own text was never derived from that
      unrelated field's value in the first place.
    - every property/key name and every ``enum``/``const`` value this
      schema declares anywhere (``_schema_declared_strings``): the
      schema's own vocabulary, for example the key ``"config"`` inside a
      free-form ``candidates`` entry, is not a real operator's data.
    - ``_PUBLIC_TAXONOMY_WORDS`` (``shapes.OPS``/``shapes.PHASES``): a
      dropped/replaced field that happens to hold the same word as the
      record's own, legitimately public ``op``/``shape.phase`` (for
      example ``suite.name`` set to ``"attention"`` on an attention
      record) is not evidence of a leak either."""
    leaks = find_internal_leaks(exported, schema)
    known = set()
    _collect_sensitive_values(original, schema, known, path="")
    known |= set(extra_known)
    generated = {token for table in state._opaque.values() for token in table.values()}  # noqa: SLF001
    known -= generated
    known -= _schema_declared_strings(schema)
    known -= _PUBLIC_TAXONOMY_WORDS
    leaks += _find_known_values(exported, known)
    if leaks:
        raise PublicExportLeak("; ".join(leaks))
    return exported


class ExportState:
    """Per-export mutable state: every ``"replace"`` substitute is
    consistent for the lifetime of one ``ExportState``, never across two
    separate instances -- not even two instances built from the exact
    same input, which is why ``opaque``'s own token text always includes
    this instance's own random ``nonce``: two separate ``export`` calls
    must never produce the same substitute for two actually-different
    real values, which a deterministic ``f"{field}-{index}"`` token
    (always starting at index 0) used to risk whenever two exports
    happened to assign the same field the same 0-based index -- the
    exact false-join ``compare --comparison per-group`` must never make.
    Share one instance across every record and ``derived/`` file of one
    export call so a record and the ``derived/`` file that summarizes it
    get the same substituted ``run_id``/``replica``/``attempt`` (and so
    their ``record_id``s -- rebuilt from those -- still match each other
    after export)."""

    def __init__(self):
        self._opaque = {}
        self._index = {}
        self.nonce = os.urandom(8).hex()

    def opaque(self, field, value):
        """A substitute for ``value`` that is the same every time this
        export sees this exact ``value`` under this ``field`` name (a
        dotted schema path, or any other string a caller uses
        consistently), and differs between two different original values
        under that name -- and, because the token text always includes
        this instance's own ``nonce``, between any two separate
        ``ExportState`` instances too, whatever value either one sees.
        ``value`` need not be hashable (a dict/list "replace" field is
        keyed by its canonical JSON form instead). ``field``'s own array
        indices (``artifacts[0].tool_version`` vs
        ``artifacts[1].tool_version``) are collapsed to ``[]`` first:
        position inside an array carries no identity of its own, so the
        exact same real value at a different index must still get the
        exact same substitute, the same guarantee every other "replace"
        field already has -- keeping the literal index in the table key,
        or in the token text built from it, broke that guarantee purely
        because of array position."""
        if value is None:
            return None
        field = re.sub(r"\[\d+\]", "[]", field)
        key = value if isinstance(value, (str, int, float, bool)) else json.dumps(value, sort_keys=True,
                                                                                    default=str)
        table = self._opaque.setdefault(field, {})
        if key not in table:
            table[key] = f"{field.replace('.', '-').replace('[]', '')}-{self.nonce}-{len(table)}"
        return table[key]

    def mapping(self):
        """``{field: {original_value_or_its_json_form: substitute}}`` for
        every substitute this instance has handed out so far -- the one
        thing ``--map-out`` writes, so an operator who ran the export can
        still trace a substitute back to the real value it stands for,
        without that mapping ever being written unless ``--map-out`` is
        passed explicitly (RFC #169 section 9's own substitutes are
        otherwise one-way: nothing in a published file or in this
        module's own default output lets a reader go the other way)."""
        return {field: dict(table) for field, table in self._opaque.items()}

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
    public host ... and replaced otherwise." Three more ways a URI on an
    allowed host could still leak something internal are also closed
    here: the scheme must be exactly ``https`` (not ``http``, ``s3``,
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
    """``shape_key``/``case_id``: each one's own schema still requires a
    64-character hex string, so the generic opaque substitute (a bare
    ``"shape_key-<nonce>-0"``-shaped token) would fail that same field's
    own ``pattern`` the moment it is not also "keep" -- the same
    type-mismatch problem ``_wrap_opaque_token`` fixes for object/array
    fields, just for a string field whose shape is narrower than "any
    string". SHA-256 of the *opaque token's own text*, never of ``value``
    itself or anything derived from it: hashing the original low-entropy
    input (a candidate layout guess) directly would be a weak,
    recomputable commitment, so the only thing fed to this hash is
    already a per-export-consistent, nonce-bearing, otherwise-meaningless
    token with no relation an outside reader could exploit."""
    token = state.opaque(path, value)
    return None if token is None else hashlib.sha256(token.encode("utf-8")).hexdigest()


def _replace_version_local_part(value, state, path):  # noqa: ARG001 - uniform replacer signature
    """A ``toolchain.versions`` entry (for example ``"2.6.0+team-shadow-
    ops"``) with the local part after a literal ``+`` replaced
    unconditionally, whatever the rest of the string is: a package's own
    official release version (``"2.6.0"``) is not internal and crosses
    raw -- that is the entire reason this dict stays ``x-public: keep``
    at the dict level, with no allow list gating its (code-controlled)
    key names -- but the local-version-segment PEP 440/semver build
    metadata convention exists specifically to carry build-host or
    organisation detail, so it never crosses raw on its own say-so."""
    if not isinstance(value, str):
        return value
    return value.split("+", 1)[0]


# Per-field substitution mechanics for a "replace" field this module knows
# something specific about; every other "replace" field (``layout``,
# ``config.values``, ``config.candidates`` among them) falls back to
# ExportState.opaque, keyed by its own path, wrapped to match this
# field's own declared type by ``_wrap_opaque_token`` (a bare opaque
# *string* substitute for a field whose own schema type is "object" or
# "array" does not satisfy that field's own schema, the same problem
# ``_restore_required_drops`` fixes for a dropped-but-required key;
# chosen generically from the field's own declared type here, rather
# than one hand-picked function per field). ``implementation.provenance.
# source_uri`` still needs its own entry because its substitute depends
# on the value itself (kept unchanged on an allow-listed host);
# ``shape_key``/``case_id`` need the hex-digest wrapper above because
# their own pattern is narrower than "any string"; ``toolchain.versions``
# entries are reached through ``additionalProperties`` (no fixed dotted
# path of their own), so they are applied by field *name* inside ``_walk``
# instead of through this table; replica, accelerator.index and
# accelerator.details are also "replace" with a non-string type, but each
# already gets a type-correct substitute through ``overrides`` instead,
# computed from other fields of the same record, so they never reach this
# table at all.
_REPLACERS = {
    "implementation.provenance.source_uri": _replace_source_uri,
    "shape_key": _replace_as_hex_digest,
    "case_id": _replace_as_hex_digest,
}

# Path(s) whose open-dict content gets one value transform applied before
# the generic opaque fallback would otherwise run, keyed by the dotted
# path of the *dict itself* (not of each key, which is dynamic) -- see
# ``_replace_version_local_part``.
_VALUE_TRANSFORMS = {
    "toolchain.versions": _replace_version_local_part,
}


def _wrap_opaque_token(token, schema_node):
    """The generic "replace" substitute for a field with no specific
    replacer, shaped to match ``schema_node``'s own declared type: a bare
    opaque *string* token fails this field's own schema when its type is
    "object" (``layout``) or "array" -- wrapped in a single-key object or
    a one-element list instead, still just the one opaque token
    underneath, never any part of the original value. A field with no
    declared type at all (``config.values``/``config.candidates`` among
    them -- free-form per implementation, so this package's own schema
    never narrows their type at all, matching record.check accepting
    anything there too), or whose type is already string/number/boolean/
    null, gets the bare token unchanged; a bare string substitute is
    schema-valid there regardless, since nothing declares a type to
    satisfy in the first place."""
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
    # output key is covered automatically.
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
    duplicating it."""
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    out = {}
    for key, sub in value.items():
        if key in props:
            sub_schema, sub_path = props[key], f"{path}.{key}" if path else key
        elif isinstance(addl, dict):
            sub_schema, sub_path = addl, f"{path}.{key}" if path else key
        else:
            # An undeclared key under a declared object is always
            # dropped, whether or not additionalProperties says true.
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
    checked first; ``overrides`` (a ``{path: value}`` mapping) lets the
    caller hand in an already-decided value for a handful of fields whose
    correct substitute needs information from *other* fields of the same
    record (``run_id``, ``replica``, ``attempt``, ``record_id``,
    ``accelerator.index``, ``accelerator.details``, ``artifacts``) --
    checked next, so it still wins over the generic "keep"/"replace"
    handling below it, just never over a schema's own "drop". Returns
    ``_DROP`` when the caller must leave this key out of the enclosing
    object entirely.

    ``path == ""`` is the top-level record or ``derived/`` envelope
    document itself -- a structural container, not a field with its own
    publication decision -- so it always recurses into its declared
    children the same way a "keep" object does, with no ``x-public`` of
    its own to check: ``record.SCHEMA``/``DERIVED_SCHEMA``'s root node is
    the one schema node item 11's "every node carries an explicit
    x-public" rule does not apply to, by definition, since it is never
    itself kept, replaced or dropped as a whole."""
    if path == "":
        return _walk_declared_object(value, schema_node, path, state, overrides)
    xpublic = _xpublic(schema_node, path)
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
    # "keep": the value crosses unchanged. An object/array with a
    # declared shape recurses into it structurally; an open object/array
    # (no declared properties/additionalProperties-as-schema/items at
    # all) crosses whole, unchanged -- its content comes only from this
    # package's own code, never from free text a person wrote (see the
    # module docstring), *except* a key an "x-public-allow-keys"
    # annotation does not list, which is dropped: record.check accepts
    # any key here (item 7 -- a future backend's own new package name is
    # never refused at recording time), but export only publishes the
    # keys this module's own code is known to ever write, the same
    # safety "keys are bounded by their own code" gives for free when
    # nothing adversarial reaches this field through the normal path, and
    # still gives when something does. A scalar with its own
    # "x-public-allow" crosses raw only when it is one of that allow
    # list's members, and degrades to the generic opaque substitute
    # otherwise; every other scalar crosses unchanged -- the pattern
    # scanner and the known-value check, not this function, are this
    # module's defence for free text.
    if isinstance(value, dict):
        props = schema_node.get("properties")
        addl = schema_node.get("additionalProperties")
        if props or isinstance(addl, dict):
            return _walk_declared_object(value, schema_node, path, state, overrides)
        allow_keys = schema_node.get("x-public-allow-keys")
        transform = _VALUE_TRANSFORMS.get(path)
        out = {k: v for k, v in value.items()
               if allow_keys is None or _allow_matches(k, allow_keys)}
        if transform is not None:
            out = {k: transform(v, state, f"{path}.{k}") for k, v in out.items()}
        return out
    if isinstance(value, list):
        items_schema = schema_node.get("items")
        if items_schema:
            exported = [_walk(v, items_schema, f"{path}[{i}]", state, overrides) for i, v in enumerate(value)]
            # items' own x-public can be "drop": every element becomes
            # _DROP, which must not land in the published list -- an
            # array of "drop" is an empty array, not a list of
            # unserializable sentinels.
            return [v for v in exported if v is not _DROP]
        return value
    # A scalar.
    allow = schema_node.get("x-public-allow")
    if allow is not None and not _allow_matches(value, allow):
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    return value


def _device_identity(rec):
    """The one value that tells this record's GPU apart from another GPU
    of the same run (RFC #169 section 9): the GPU UUID when one was
    recorded, else the composite of replica, attempt and
    ``accelerator.index`` (``accelerator.index``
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
    (a copy does not pick up a future schema edit to this object the way
    delegating to the one shared recursion does). ``uuid`` is the one
    child whose correct substitute needs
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
    treatment through ``_walk`` (copying every key of the raw dict
    wholesale and only replacing ``path`` on top would let an undeclared
    key this schema's own ``additionalProperties: false`` says an
    artifact entry may not have -- for example a ``host`` the writer
    accidentally included -- survive export anyway). The kept extension
    is matched against an explicit allow list instead of a generic "looks
    like a short suffix" character class (a fake "extension" built from
    an internal value, such as ``.gpu-b200-07`` or ``.team-shadow-ops``,
    would pass that generic check and survive in the generated name).

    ``state`` is the caller's own ``ExportState``, shared across the
    whole record, not a fresh instance created here: a fresh
    ``ExportState`` per call would restart its own opaque numbering at
    zero every time, so two *different* records'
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
    ``ValueError`` when it is not one (a non-integer
    tail used to be kept as a literal string instead, silently producing
    a malformed exported ``record_id``)."""
    tail = (record_id or "").rsplit("/", 1)[-1]
    return int(tail)


def _parse_record_id(record_id):
    """``(run_id, replica, attempt, n)`` of a ``<run_id>/<replica>/
    <attempt>/<n>`` ``record_id``; ``run_id`` and ``attempt`` are always
    Pod-label-safe (no ``/``, section 9), so the three right-most ``/``
    alone split it correctly. ``replica`` parses back to Python ``None``
    when it is the literal text ``"None"``:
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
    ``replica`` and ``attempt`` fields:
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


def export_record(rec, state, extra_known=()):
    """``rec`` (an ``accelbench/v1alpha1`` record) scrubbed for publishing
    (RFC #169 section 9). Raises ``UnknownSchemaVersion`` when
    ``rec["schema_version"]["major"]`` is not the one major version this
    module's ``x-public`` annotations were read from; ``record_mod.
    InvalidRecord`` when ``rec`` is not a valid record to begin with
    (validate before scrubbing, not after) or its ``record_id`` does not
    agree with its own identity fields; and ``PublicExportLeak`` when the
    result still looks internal somewhere (the safety net below,
    independent of every field's own annotation). ``extra_known`` is
    passed straight through to ``_check_no_leaks`` -- values the caller
    already collected across the rest of the batch this record is
    exported alongside, plus an operator deny list, so a name that leaked
    through a *different* record of the same export is still caught
    here."""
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
    return _check_no_leaks(rec, exported, record_mod.SCHEMA, state, extra_known)


def _check_derived(obj):
    """Structural check of a ``derived/`` envelope before scrubbing (the
    ``derived/`` counterpart of ``record_mod.check``): ``record_mod.
    _walk`` -- the same generic type/const/enum/pattern/required/
    properties/additionalProperties walk ``record_mod.
    validate_against_schema`` itself uses -- run directly against
    ``DERIVED_SCHEMA``, rather than a second, hand-written description of
    its shape. Raises ``InvalidDerivedFile`` (not ``UnknownSchemaVersion``,
    which is only for the wrong schema identifier/major version -- this
    is for input that already claims to be ``DERIVED_SCHEMA_ID`` but does
    not actually conform to it)."""
    if not isinstance(obj, dict):
        raise InvalidDerivedFile("derived file is not a JSON object")
    problems = []
    record_mod._walk(obj, DERIVED_SCHEMA, "", problems)  # noqa: SLF001
    if problems:
        raise InvalidDerivedFile("; ".join(problems))


def export_derived(obj, state, extra_known=()):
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
    conform to ``DERIVED_SCHEMA``, and ``PublicExportLeak`` the same as
    ``export_record``. ``extra_known`` is passed straight through to
    ``_check_no_leaks``, the same as ``export_record``'s own."""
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
    return _check_no_leaks(obj, exported, DERIVED_SCHEMA, state, extra_known)


def derived_output_path(exported_derived):
    """Where ``export_derived``'s own result belongs under an export's
    output directory: ``ids.derived_path``, rebuilt from the already-
    replaced ``record_id`` and the (always ``"keep"``) ``extractor``/
    ``extractor_version``, nested under the replaced ``run_id`` too:
    two different runs' derived files can otherwise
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
