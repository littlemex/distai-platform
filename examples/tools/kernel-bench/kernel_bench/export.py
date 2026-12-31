"""Public export (RFC #169 section 9): scrub a record or a ``derived/``
file of internal information before it leaves this repository, driven only
by the ``x-public`` annotation every field of
``schemas/accelbench-v1alpha1.json`` and ``schemas/derived-v1alpha1.json``
already carries -- never from a second, hand-maintained list of "sensitive
fields" (RFC #169 section 9; COMMON.md, "No hard-coded vocabularies spread
across files: one definition per closed list").

Three outcomes per field, from the schema's own ``x-public`` value:

- ``"keep"``: the value crosses unchanged (recursed into, for an object or
  an array, so a declared child with its own ``"drop"``/``"replace"``
  still gets its own treatment, and so an *undeclared* key of a closed
  object -- one this module's schema does not expect at all -- is still
  dropped; see "drops undeclared children" below).
- ``"drop"``: the key is left out of the exported object entirely.
- ``"replace"``: the key survives with a substitute that is the same every
  time this export sees the same original value (RFC #169 section 9: "a
  per-export consistent substitute, so comparisons inside one export still
  work"): a run-local, 0-based index for ``replica`` and for
  ``accelerator.index``/the GPU UUID inside ``accelerator.details`` (two
  different "which device/replica of this run" axes, each indexed on its
  own); the exception type name only for ``error``,
  ``accuracy.error``, ``timing.sm_clock.error`` and
  ``warmup.first_call_error`` (every one of them holds a Python
  ``"TypeName: message"`` string this package itself writes, and the
  message half is where a path or a tensor value would be);
  ``implementation.provenance.source_uri`` kept unchanged only on an
  allow-listed public host; and a generic opaque token, scoped to the
  field's own path, for everything else (``run_id``, ``attempt``,
  ``config.cache.store``, ``artifacts[].path``, and any ``"replace"``
  field a future minor schema version adds that this module does not yet
  know the mechanics of -- the safe default is still a substitute, never
  the raw value). ``record_id`` (and a ``derived/`` file's own
  ``record_id``) is not substituted on its own; it is rebuilt from the
  already-replaced ``run_id``/``replica``/``attempt`` (RFC #169 section 9:
  "record_id is rebuilt from the replaced values").

"Drops undeclared children": an object whose own ``x-public`` is not
``"keep"`` (today, only ``accelerator.details``, RFC #169 section 3's one
backend extension point this schema also needs to scrub) is never walked
key by key for content the schema does not declare -- a declared child
still gets its own annotation (``accelerator.details.details_schema``/
``.node``), but anything else is dropped unless this module names it
explicitly (today: only the key literally named ``uuid``, which the
schema's own description of ``accelerator.details`` says is "replaced on
export the same as accelerator.index"). An object whose own ``x-public``
*is* ``"keep"`` and whose ``additionalProperties`` is true
(``toolchain.details``, ``toolchain.versions``, ``config.values``,
``layout``, ...) is passed through whole: that is genuinely public content
by the schema's own design (version strings, chosen kernel configuration),
and the schema has nothing more specific to say about its individual keys.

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

Imports nothing beyond the standard library.
"""

import json
import os
import re
import urllib.parse

from . import ids
from . import record as record_mod

_DERIVED_SCHEMA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                     "schemas", "derived-v1alpha1.json")


def _load_schema(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


DERIVED_SCHEMA = _load_schema(_DERIVED_SCHEMA_PATH)
DERIVED_SCHEMA_ID = DERIVED_SCHEMA["properties"]["schema"]["const"]


class UnknownSchemaVersion(ValueError):
    """``export_record``/``export_derived`` refuses: the input's schema
    (major) version is not the one this module's ``x-public`` reading was
    taken from, so scrubbing it would be a guess (RFC #169 section 9)."""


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


_TYPE_NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9_]*$")


def _exception_type_only(text):
    """RFC #169 section 9: "error keeps only the exception type name."
    Every error field this package writes is built as ``"TypeName:
    message"`` (``runner._err``), optionally prefixed ``"reference: "``
    for a case-level accuracy error (``runner.run_case``); this keeps
    everything up to and including the first part that looks like an
    exception class name (an identifier starting with an upper-case
    letter) and drops everything after it, which is where a path or a
    tensor value would be. Text with no such part at all is replaced
    outright rather than passed through unexamined."""
    if text is None:
        return None
    parts = text.split(": ")
    kept = []
    for part in parts:
        kept.append(part)
        if _TYPE_NAME_RE.fullmatch(part):
            return ": ".join(kept)
    return "(redacted error text)"


_LEAK_PATTERNS = {
    "12-digit account id": re.compile(r"(?<![0-9A-Za-z])[0-9]{12}(?![0-9A-Za-z])"),
    "IPv4 address": re.compile(r"\b(?:[0-9]{1,3}\.){3}[0-9]{1,3}\b"),
    "EC2-style node name": re.compile(r"\bip-\d+-\d+-\d+-\d+\b"),
    "e-mail address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    # A leading "/" not itself preceded by a word character, ":" or
    # another "/" -- a bare filesystem path ("/home/user/secret"), never
    # the internal slashes of a URL ("https://github.com/org/repo") or of
    # free text ("kernel-bench/v1"), both of which this module's own
    # legitimately "keep" fields carry.
    "absolute filesystem path": re.compile(r"(?<![:/\w])/(?:[\w.-]+/)+[\w.-]+"),
}


def find_internal_leaks(obj):
    """Every suspicious value still in ``obj`` (the result of
    ``export_record``/``export_derived``) that looks like one of the
    internal-value shapes RFC #169 section 9 lists -- an account id, an IP
    address, an EC2-style node name, an e-mail address or a filesystem
    path -- as a list of ``"path: label: match"`` strings; empty when
    nothing matched."""
    found = []

    def _scan(value, path):
        if isinstance(value, dict):
            for k, v in value.items():
                _scan(v, f"{path}.{k}" if path else k)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                _scan(v, f"{path}[{i}]")
        elif isinstance(value, str):
            for label, pattern in _LEAK_PATTERNS.items():
                m = pattern.search(value)
                if m:
                    found.append(f"{path}: {label}: {m.group(0)}")

    _scan(obj, "")
    return found


def _check_no_leaks(obj):
    leaks = find_internal_leaks(obj)
    if leaks:
        raise PublicExportLeak("; ".join(leaks))
    return obj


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
        "replace" field is keyed by its canonical JSON form instead)."""
        if value is None:
            return None
        key = value if isinstance(value, (str, int, float, bool)) else json.dumps(value, sort_keys=True,
                                                                                    default=str)
        table = self._opaque.setdefault(field, {})
        if key not in table:
            table[key] = f"{field.replace('.', '-').replace('[', '').replace(']', '')}-{len(table)}"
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
    try:
        host = (urllib.parse.urlparse(value).hostname or "").lower()
    except ValueError:
        host = ""
    if any(host == h or host.endswith("." + h) for h in ALLOWED_PUBLIC_PROVENANCE_HOSTS):
        return value
    return state.opaque(path, value)


def _replace_error_text(value, state, path):  # noqa: ARG001 - uniform replacer signature
    return _exception_type_only(value)


# Per-field substitution mechanics for a "replace" field this module knows
# something specific about; every other "replace" field (RFC #169 section
# 9's "replaced" leaves, minus the ones overridden wholesale below, for
# example config.cache.store, artifacts[].path's siblings that are not
# "path" itself) falls back to ExportState.opaque, keyed by its own path,
# inside _walk.
_REPLACERS = {
    "implementation.provenance.source_uri": _replace_source_uri,
    "error": _replace_error_text,
    "accuracy.error": _replace_error_text,
    "timing.sm_clock.error": _replace_error_text,
    "warmup.first_call_error": _replace_error_text,
}


def _walk(value, schema_node, path, state, overrides):
    """``value`` scrubbed according to ``schema_node`` (one node of
    ``record.SCHEMA`` or ``DERIVED_SCHEMA``), recursively. ``path`` is a
    dotted string (``"accelerator.index"``, ``"artifacts[0].path"``) used
    only to find this one field's own substitute mechanics and to key the
    generic fallback; ``overrides`` (a ``{path: value}`` mapping) lets the
    caller hand in an already-decided value for a handful of fields whose
    correct substitute needs information from *other* fields of the same
    record (``run_id``, ``replica``, ``attempt``, ``record_id``,
    ``accelerator.index``, ``accelerator.details``, ``artifacts``) --
    checked before anything else, so it wins over whatever ``x-public``
    alone would have done. Returns ``_DROP`` when the caller must leave
    this key out of the enclosing object entirely."""
    if path in overrides:
        return overrides[path]
    xpublic = schema_node.get("x-public", "keep")
    if xpublic == "drop":
        return _DROP
    if value is None:
        return None
    if xpublic == "replace":
        special = _REPLACERS.get(path)
        return special(value, state, path) if special is not None else state.opaque(path, value)
    # "keep".
    if isinstance(value, dict):
        props = schema_node.get("properties")
        if props:
            out = {}
            for key, sub in value.items():
                if key in props:
                    exported = _walk(sub, props[key], f"{path}.{key}" if path else key, state, overrides)
                    if exported is not _DROP:
                        out[key] = exported
                elif schema_node.get("additionalProperties") is True:
                    out[key] = sub  # a "keep" extension point: pass through whole.
                # additionalProperties false (or unspecified): an
                # undeclared key under a closed object is dropped -- a
                # field this schema does not expect at all, the safety
                # net this module's own tests exercise.
            return out
        return value  # a pure extension point (layout, config.values,
        # toolchain.versions, ...) with no declared properties at all,
        # under a "keep" container: public by the schema's own design.
    if isinstance(value, list):
        items_schema = schema_node.get("items")
        if items_schema:
            return [_walk(v, items_schema, f"{path}[{i}]", state, overrides) for i, v in enumerate(value)]
        return value
    return value


def _device_identity(rec):
    """The one value that tells this record's GPU apart from another GPU
    of the same run (RFC #169 section 9): the GPU UUID when one was
    recorded, else ``accelerator.index`` itself."""
    acc = rec.get("accelerator") or {}
    details = acc.get("details") or {}
    uuid = details.get("uuid")
    return uuid if uuid is not None else acc.get("index")


def _export_accelerator_details(details, new_index):
    """``accelerator.details`` (RFC #169 section 3's CUDA extension point,
    ``x-public: "replace"`` as a whole): a declared child keeps its own
    annotation (``details_schema`` kept, ``node`` dropped); the one
    undeclared key this module names explicitly is ``uuid``, which this
    schema's own description says is "replaced on export the same as
    accelerator.index" -- so it gets the identical run-local index.
    Every other undeclared key (``compute_capability``,
    ``multiprocessor_count``, ``memory_bytes``, ``visible_devices``,
    ``power_limit_w``, ``clocks_max_sm_mhz``, ...) is dropped: this
    module has no backend-specific knowledge of whether any of them is
    safe, and "drops undeclared children" is the safe default."""
    details = details or {}
    node = record_mod.SCHEMA["properties"]["accelerator"]["properties"]["details"]
    declared = node.get("properties", {})
    out = {}
    for key, value in details.items():
        if key in declared:
            if declared[key].get("x-public") == "keep":
                out[key] = value
            # "drop" declared children (node) are simply left out.
        elif key == "uuid":
            out["uuid"] = new_index
    return out


def _export_artifacts(artifacts):
    """``artifacts[].path`` (RFC #169 section 9: "replaced with a
    generated name (for example artifact-<n>.<ext>), because the path
    holds the attempt and may hold the run_id and a host name"); every
    other field of one artifact entry is ``x-public: "keep"`` already and
    crosses unchanged."""
    out = []
    for i, art in enumerate(artifacts or []):
        art = dict(art)
        _, ext = os.path.splitext(art.get("path") or "")
        # The real report extensions this package writes have a hyphen in
        # them (.nsys-rep, .ncu-rep, .ncu-repz, README "Profile one case
        # with Nsight Systems"), so the "is this a short, safe suffix"
        # check below allows one, next to letters and digits.
        art["path"] = f"artifact-{i}" + (ext if re.fullmatch(r"\.[A-Za-z0-9-]{1,20}", ext) else "")
        out.append(art)
    return out


def _sequence_number(record_id):
    """The trailing ``<n>`` of a ``<run_id>/<replica>/<attempt>/<n>``
    ``record_id`` (RFC #169 section 4); never itself replaced -- a bare
    0-based sequence number carries no internal information."""
    tail = (record_id or "").rsplit("/", 1)[-1]
    try:
        return int(tail)
    except ValueError:
        return tail


def _parse_record_id(record_id):
    """``(run_id, replica, attempt, n)`` of a ``<run_id>/<replica>/
    <attempt>/<n>`` ``record_id``; ``run_id`` and ``attempt`` are always
    Pod-label-safe (no ``/``, section 9), so the three right-most ``/``
    alone split it correctly."""
    parts = (record_id or "").rsplit("/", 3)
    if len(parts) != 4:
        raise ValueError(f"record_id {record_id!r} is not <run_id>/<replica>/<attempt>/<n>")
    run_id, replica, attempt, n = parts
    try:
        replica = int(replica)
    except ValueError:
        pass
    try:
        n = int(n)
    except ValueError:
        pass
    return run_id, replica, attempt, n


def export_record(rec, state):
    """``rec`` (an ``accelbench/v1alpha1`` record) scrubbed for publishing
    (RFC #169 section 9). Raises ``UnknownSchemaVersion`` when
    ``rec["schema_version"]["major"]`` is not the one major version this
    module's ``x-public`` annotations were read from, and
    ``PublicExportLeak`` when the result still looks internal somewhere
    (the safety net below, independent of every field's own annotation)."""
    major = (rec.get("schema_version") or {}).get("major")
    if major != record_mod.SCHEMA_VERSION["major"]:
        raise UnknownSchemaVersion(
            f"record {rec.get('record_id')!r} has schema_version.major {major!r}; this export only knows "
            f"major {record_mod.SCHEMA_VERSION['major']!r} (RFC #169 section 9: refuse rather than guess "
            "how an unknown shape should be scrubbed)")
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
                                                             new_index),
        "artifacts": _export_artifacts(rec.get("artifacts")),
    }
    exported = _walk(rec, record_mod.SCHEMA, "", state, overrides)
    return _check_no_leaks(exported)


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
    identifier, and ``PublicExportLeak`` the same as ``export_record``."""
    if obj.get("schema") != DERIVED_SCHEMA_ID:
        raise UnknownSchemaVersion(
            f"derived file has schema {obj.get('schema')!r}; this export only knows {DERIVED_SCHEMA_ID!r} "
            "(RFC #169 section 9: refuse rather than guess how an unknown shape should be scrubbed)")
    run_id, replica, attempt, n = _parse_record_id(obj.get("record_id"))
    new_run_id = state.opaque("run_id", run_id)
    new_attempt = state.opaque("attempt", attempt)
    new_replica = state.run_local_index(new_run_id, "replica", replica)
    overrides = {"record_id": ids.record_id(new_run_id, new_replica, new_attempt, n)}
    exported = _walk(obj, DERIVED_SCHEMA, "", state, overrides)
    return _check_no_leaks(exported)


def derived_output_path(exported_derived):
    """Where ``export_derived``'s own result belongs under an export's
    output directory: ``ids.derived_path``, rebuilt from the already-
    replaced ``record_id`` and the (always ``"keep"``) ``extractor``/
    ``extractor_version``."""
    _run_id, replica, attempt, n = _parse_record_id(exported_derived["record_id"])
    return ids.derived_path(replica, attempt, n, exported_derived["extractor"], exported_derived["extractor_version"])
