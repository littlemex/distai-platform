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
  ``true``. An *open* "keep" dict (no declared ``properties`` at all,
  only ``additionalProperties``-as-schema, governed instead through its
  own ``x-public-allow-keys``/``x-public-value-format`` annotation or one
  of this module's own per-path key/value transforms -- ``shape.dims``,
  ``toolchain.versions``, ``timing.order.positions``/``predecessors``)
  still has every one of its keys and values checked against that
  narrower governance before crossing: an unlisted key is dropped
  (``shape.dims``' own ``x-public-allow-keys`` enum), a non-numeric value
  is dropped (``shape.dims``' own ``x-public-value-format``), and a
  package's local build metadata is substituted when it is not a known-
  public tag (``toolchain.versions``, ``_replace_version_local_part``) --
  never "whole, unchanged" the way a scalar with no annotation at all is.
  A field whose own schema instead annotates the *whole* object/array
  "replace" (``layout``, ``accelerator.details``, ``artifacts``) is never
  "keep" in the first place, whatever shape its own content has: it gets
  this module's own per-field substitute (a generic opaque token for
  ``layout``; a dedicated function for the handful of fields this module
  knows something specific about), the same as any other "replace"
  scalar. A "keep" *scalar* whose own schema node also
  carries an ``"x-public-allow"`` annotation (a small object with its own
  ``enum``, the export-only allow list this field's real, closed set of
  values is grounded in -- ``impl``, ``toolchain.name`` and every
  ``details_schema``) crosses raw only when the value is one of that
  list's members; otherwise it degrades to the same opaque substitute a
  "replace" field gets. Every other "keep" scalar (one with no
  ``"x-public-allow"`` at all) crosses unchanged too -- but only when the
  value is actually a scalar (a string, number, boolean or ``null``): a
  dict or a list smuggled into a field this module only ever governed as
  a scalar (``_expected_shape``) is opaqued wholesale at this same front
  door, never passed through on the theory that a scanner further on
  would catch it. For an unchanged scalar's own text, the pattern
  scanner (``find_internal_leaks``) and the known-value check are this
  module's defence in depth, run after the fact as a second line, not
  the first.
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
  ``implementation.provenance.source_uri`` rebuilt to a canonical, minimal
  form -- never any part of the original path -- only on an allow-listed
  public host, over ``https``, with no embedded userinfo, and only for an
  org/repo or package name this field's own allow list approves; the local
  part of a ``toolchain.versions`` version string (after a literal ``+``)
  substituted whenever it is not one of the known-public build tags
  (``_known_public_local_part_ok``), never the release segment in front
  of it; and a generic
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

Imports nothing beyond the standard library and this package's own
``ids``/``record``/``shapes``/``third_party``/``known_packages``: ``shapes``
only for ``shapes.OPS``/``shapes.PHASES``, two small closed vocabularies the
known-value check exempts (see ``_PUBLIC_TAXONOMY_WORDS``); ``third_party``
only to read ``third_party/sources.tsv``'s own ``repository`` column, the
closed list of organisation/repository prefixes a kept
``implementation.provenance.source_uri`` must itself start with on an
allow-listed host (see ``_replace_source_uri``); ``known_packages`` only for
``known_packages.PACKAGES``, the closed set of distribution names a kept
``source_uri`` on pypi.org/files.pythonhosted.org is ever allowed to name
(see ``_pypi_allowed_package_names``) -- none of these four imports, nor
anything else in this file, touches ``torch`` or CUDA. ``PACKAGES`` lives in
this engine-owned module, not in a backend's own ``envinfo.py``, because an
engine module may never import ``kernel_bench.backends.*`` (``backend.py``'s
module docstring; enforced by ``tests/unit/test_core_imports.py``): the cuda
backend's ``envinfo.py`` imports the same tuple from here instead of
defining a second copy, so the list can be shared without inverting that
boundary.
"""

import builtins
import hashlib
import json
import math
import os
import re
import unicodedata
import urllib.parse

from . import ids
from . import known_packages
from . import record as record_mod
from . import shapes
from . import third_party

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

# github.com/raw.githubusercontent.com have no org/repo concept of their
# own at the host level alone: a URI on either host can name *any*
# org/repo path, including a private one (for example
# "https://github.com/acme-internal/team-shadow-ops-kernels"), and the
# host-only check above would let it cross raw. This package's own
# ``third_party/sources.tsv`` -- the pin file its Dockerfile/third_party.py
# already fetch real third-party code from -- is read through
# ``third_party.read_pins`` (the one existing parser for that file,
# reused rather than hand-rolled a second time) to build the only
# org/repo prefixes this field is ever allowed to keep: a repository this
# package does not itself already depend on and pin has no business
# appearing in a published source_uri in the first place. ``pypi.org``/
# ``files.pythonhosted.org`` have no org/repo path segment at all
# (a package name and a wheel filename are not an org/repo pair), so the
# equivalent restriction there is by package name instead
# (``_replace_source_uri``), never by an org/repo path segment that does
# not exist on either host to begin with.
_SOURCE_URI_REPO_HOSTS = frozenset({"github.com", "raw.githubusercontent.com"})


def _sources_tsv_path():
    """``third_party/sources.tsv``'s own path, resolved relative to this
    file -- *not* ``third_party.directory()``'s own default
    (``/opt/kernel-bench/third_party``, a runtime-only directory the
    separately-fetched third-party *code* is unpacked into, never where
    this repository's own committed pin file lives)."""
    project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(project_root, "third_party", "sources.tsv")


def _source_uri_allowed_repos():
    """The closed set of lowercase ``org/repo`` strings this field's
    kept ``source_uri`` is ever allowed to name on a github.com/
    raw.githubusercontent.com host -- every ``repository`` column
    ``third_party/sources.tsv`` itself lists, and nothing else. Read
    fresh each time rather than cached at import time: this module has
    no other state that depends on when the file on disk is read, and a
    pin file only ever changes between process runs, never mid-export."""
    try:
        rows = third_party.read_pins(_sources_tsv_path())
    except (OSError, ValueError):
        return frozenset()
    return frozenset(row["repository"].strip().lower() for row in rows if row.get("repository"))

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


_UNBOUNDED_DIGIT_RUN_RE = re.compile(r"[0-9]{10,}", re.ASCII)
_DOTTED_QUAD_SHAPE_RE = re.compile(r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}", re.ASCII)


def _has_unbounded_digit_or_ipv4_shape(value):
    """The one rule every one of this module's four named per-field
    formats (``number``, ``version``, ``instance-type``, ``iso-time``)
    applies to a value right before it is allowed raw, in place of a
    scattered set of per-format digit bounds each of which had to be
    individually correct (RFC #169 section 9: a release component, a
    CUDA/cuDNN/ROCm/git build tag, an instance-type size suffix or a
    timestamp fraction that was not bounded tightly enough let an
    account id or a private address ride along inside an otherwise
    well-formed string). It does not apply to ``shape_key``/``case_id``,
    which this module replaces with a hash-shaped opaque token instead
    of ever publishing their own original text at all, or to every
    field whose own ``x-public-allow`` is a fixed, unrelated hex-digit
    length ``pattern`` instead of one of this check's four named
    formats -- ``implementation.provenance.library_sha256``,
    ``artifacts[].sha256``, ``suite.sha256`` and a ``derived/`` file's
    own ``sha256`` (64 hex characters), and ``implementation.provenance.
    commit``/``harness.commit`` (40 hex characters, a full git commit
    sha) -- each already a hex digest or a commit sha computed outside
    this module, crossing raw once it matches that fixed pattern (via
    ``_allow_matches``'s own ``"pattern"`` branch, which never calls
    this function at all), never hashed again and never run through
    this check either: replacing a real digest or a real commit sha
    would be actively harmful (it is the one thing a reader checks a
    file or a pinned revision against), and a real hex digest/sha
    contains a run of ten or more hex digits often enough, by chance
    alone, that this check would otherwise misfire on an ordinary one
    far more often than it would ever catch a real account id or
    address hiding inside one.
    ``value`` is first normalised with Unicode NFKC, which rewrites a
    full-width digit (``"\uff11\uff12\uff13"``) to its ordinary ASCII
    form, so the ASCII-only digit classes below still find it; both
    regexes are compiled with ``re.ASCII`` so neither one's own digit
    class reaches past that normalised text into some other Unicode
    "digit-like" character NFKC did not already fold down. The
    normalised text then fails this check -- and the value it came from
    degrades to the generic opaque substitute, never an abort -- when it
    contains a run of ten or more digits anywhere (a 12-digit account id
    is the shortest real-world value this rule exists to catch; a run
    that long is longer than any real version component, build tag or
    size suffix any format below accepts ever needs, but still short
    enough to let an 8-digit ``YYYYMMDD`` dev-build date, or any other
    9-digit-or-shorter run, keep crossing raw) or four dot-separated,
    one-to-three-digit groups anywhere, unanchored and regardless of
    what precedes or follows them (an IPv4-shaped substring is still
    found immediately followed by a pre-release/build suffix with no
    separator of its own, such as ``"192.0.2.1rc1"``, which a check
    anchored to the whole string would miss). The per-field formats
    below still decide whether a value is shaped like a number/version/
    instance-type/timestamp at all; this is the one check, applied by
    every one of them, that decides whether crossing raw is actually
    safe."""
    if not isinstance(value, str):
        return False
    normalized = unicodedata.normalize("NFKC", value)
    return bool(_UNBOUNDED_DIGIT_RUN_RE.search(normalized) or _DOTTED_QUAD_SHAPE_RE.search(normalized))


_NUMBER_STRING_RE = re.compile(r"^\d+(?:\.\d+)?$", re.ASCII)
# Every real cloud instance-family name this project's own code, tests
# or README actually name, listed explicitly rather than matched by a
# free-form shape: only the trailing size (nano/.../metal, below) may
# vary at all. A shape-only bound ("a digit appears somewhere early")
# would accept an organisation-chosen name whenever it happens to put a
# digit early too ("p5-acme", "ops1-shadowteam") -- an explicit list is
# never fooled by shape alone, and only grows by adding a new family
# this project genuinely uses.
_INSTANCE_FAMILIES = frozenset({
    "p5", "p6-b200", "p6-b300", "trn1", "trn2", "trn2n", "g5", "g6e", "c5", "m6i", "inf2",
})
_INSTANCE_FAMILY_RE = "(?:" + "|".join(
    sorted((re.escape(f) for f in _INSTANCE_FAMILIES), key=len, reverse=True)) + ")"
# The size suffix's own digit runs are bounded the same way a version's
# are: a real "Nxlarge" is always 1-3 digits ("2xlarge", "48xlarge"), and
# a real "metal-Nxl" is always 1-3 digits too ("metal-24xl") -- an
# unbounded \d+ let an account-id-length decimal run ride through
# disguised as "p5.<12 digits>xlarge"/"p5.metal-<12 digits>xl".
_INSTANCE_TYPE_RE = re.compile(
    r"^(?:ml\.)?" + _INSTANCE_FAMILY_RE + r"\.(?:nano|micro|small|medium|large|(?:\d{1,3})?xlarge|"
    r"metal(?:-\d{1,3}xl)?)$", re.IGNORECASE | re.ASCII)
# The fractional-seconds run is bounded too: a real timestamp's own
# sub-second precision never exceeds nanoseconds (9 digits); an unbounded
# \.\d+ let an account-id-length decimal run ride through disguised as
# the fractional-seconds part of a timestamp, "2026-12-25T00:00:00.<12
# digits>Z".
_ISO_TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$", re.ASCII)
# Every digit run is bounded, and so is the number of dot-separated
# components: an organisation- or account-chosen number smuggled into an
# otherwise version-shaped string (a 12-digit account id after "cu" or
# "post", or as a release component on its own) must fail this grammar
# outright rather than cross raw just because *some* digits followed the
# right keyword or sat where a release number goes. A real release
# component is rarely more than four digits (a calendar-style major such
# as "2026" is the longest in practice); a real CUDA tag is 2-3 digits
# ("cu121", "cu128"); a real pre-release/epoch counter ("a0", "b1", "rc1")
# is 1-3 digits; a real post-release counter is 1-4 digits; a real
# date-stamped dev build is an 8-digit YYYYMMDD. Bounding each component
# alone is still not the leak guarantee -- a suffix directly following an
# unbounded run with no separator (``_has_unbounded_digit_or_ipv4_shape``)
# is what actually closes this; the bound here is for well-formedness,
# so a value this grammar lets through at all is at least shaped like a
# real release to begin with.
_VERSION_RELEASE_RE = re.compile(
    r"^\d{1,4}(?:\.\d{1,4}){0,3}(?:(?:a|b|rc)\d{1,3})?(?:\.post\d{1,4})?(?:\.dev\d{8})?$", re.ASCII)
# A build-metadata ("local version") segment that is itself a known public
# convention naming a CUDA/cuDNN/ROCm build, the CPU-only build, or a
# short git commit hash pinning a dev build -- "cu128", "cu130", "cudnn",
# "rocm62", "cpu", "git1234abc" -- rather than something an organisation
# chose to stamp into its own internal build. Case-insensitive: pip's own
# normalisation lower-cases these anyway. "cu" is bounded to 2-3 digits (a
# real CUDA minor/patch tag), "cudnn" to 0-5 digits (bare, or a real
# cuDNN major like "cudnn9"), "rocm" to 1-4 digits -- each bounded so a
# longer, organisation-chosen number cannot be smuggled in behind the
# right keyword; the git hash is bounded to 7-12 hex characters, the
# range `git rev-parse --short` actually produces, but a run of that
# length made up of decimal digits alone is indistinguishable from an
# organisation-chosen number of the same length and is rejected
# separately by ``_known_public_local_part_ok`` below, since a regex
# character class alone cannot require "at least one real hex letter".
_KNOWN_PUBLIC_LOCAL_PART_RE = re.compile(
    r"^(?:cu\d{2,3}|cudnn\d{0,5}|rocm\d{1,4}|cpu|cuda|git[0-9a-f]{7,12})$", re.IGNORECASE | re.ASCII)


def _known_public_local_part_ok(local):
    """``local`` (a ``toolchain.versions`` entry's own build-metadata
    segment, after the ``+``) is a genuine known-public build tag:
    matches ``_KNOWN_PUBLIC_LOCAL_PART_RE``, and, when it is a
    ``git``-prefixed hash, is not made up of decimal digits alone. A
    7-12 character hex string is also a valid 7-12 digit decimal number
    whenever every one of its characters happens to be ``0``-``9`` --
    exactly as plausible a shape for an organisation- or account-chosen
    number stamped into this same position as it is for a real
    ``git rev-parse --short`` hash, so at least one genuine hex letter
    (``a``-``f``) is required before a ``git...`` local part is treated
    as known-public."""
    if not _KNOWN_PUBLIC_LOCAL_PART_RE.fullmatch(local):
        return False
    if local[:3].lower() == "git" and local[3:].isdigit():
        return False
    return True


def _version_release_shaped(value):
    """``value``'s own release segment (everything before a literal
    ``+``, or the whole string when there is none) matches
    ``_VERSION_RELEASE_RE`` -- a weaker check than
    ``_is_safe_version_string``, which also requires the local part
    itself to be one of the known-public build tags. This decides only
    whether the *shape* of the value is a well-formed version at all (so
    the generic "internal hostname" leak pattern, which has no idea what
    a version string looks like, does not re-reject it purely because it
    has letters and dots), never whether its local part is safe to
    publish raw -- that second question is ``_replace_version_local_part``'s
    own job, and a value exempt from the hostname check here can still
    have its local part opaqued."""
    if not isinstance(value, str):
        return False
    release, _, _ = value.partition("+")
    return bool(_VERSION_RELEASE_RE.fullmatch(release))


def _ipv4_shaped_release(release):
    """``release`` (a version string's own segment before any ``+``) is
    shaped exactly like a dotted-quad IPv4 address: four dot-separated,
    all-decimal parts, each ``0``-``255``. A real four-part package
    version (cuDNN's own ``"9.5.1.17"``, a compiler's own ``"12.4.1.2"``)
    is indistinguishable by shape alone from an organisation- or
    host-chosen private address written into the same field instead --
    this check is the shared test both ``_is_safe_version_string`` (which
    rejects the shape outright, for the fields that go through it) and
    ``_four_part_version_exempt`` (which re-admits it, but only for a
    package whose own real major version is known to use this shape) key
    off of."""
    if not isinstance(release, str):
        return False
    parts = release.split(".")
    if len(parts) != 4 or not all(p.isdigit() for p in parts):
        return False
    return all(0 <= int(p) <= 255 for p in parts)


def _is_safe_version_string(value):
    """``value`` is shaped like a real release version end to end: a loose
    PEP 440/semver release segment (``_VERSION_RELEASE_RE``), optionally
    followed by ``+`` and a local part that is either absent or one of the
    known-public build tags above -- never an arbitrary organisation- or
    host-chosen local part. Used both as the "version" format of
    ``x-public-allow`` (a scalar field such as ``harness.version``,
    ``accelerator.driver``, ``implementation.provenance.compiler_version``,
    which opaques wholesale when this is False) and by
    ``_replace_version_local_part`` (``toolchain.versions``' own entries,
    which keep the release segment raw and only ever substitute an unsafe
    local part, never the whole string, so two entries that genuinely
    differ only in their local part still differ after export -- a
    published comparison must never merge what was different).

    The whole value is checked against ``_has_unbounded_digit_or_ipv4_shape``
    before anything else: a run of ten or more digits anywhere, or a
    dotted-quad shape anywhere (including one directly followed by a
    pre-release/build suffix with no separator, such as
    ``"192.0.2.1rc1"``), degrades the whole value to the generic
    opaque substitute, the same way an actual private address would --
    this function has no package name in scope to tell a genuine
    four-part version (``compiler_version``'s own ``"12.4.1.2"``) apart
    from a private address written into the same field, so neither one
    is ever kept raw here (the field never aborts the export over this;
    it is simply replaced, same as any other value this check turns
    down). The local part, when present, is checked the same way
    ``_replace_version_local_part`` checks a ``toolchain.versions``
    entry's own local part (``_known_public_local_part_ok``), never by
    matching ``_KNOWN_PUBLIC_LOCAL_PART_RE`` directly: the direct match
    alone accepts a ``git``-prefixed local part made up of decimal
    digits alone (an account id is exactly as valid a 7-12 character
    hex string as a real short commit hash is), which only the extra
    all-decimal check inside ``_known_public_local_part_ok`` catches."""
    if not isinstance(value, str):
        return False
    if _has_unbounded_digit_or_ipv4_shape(value):
        return False
    release, sep, local = value.partition("+")
    if not _VERSION_RELEASE_RE.fullmatch(release):
        return False
    return not sep or _known_public_local_part_ok(local)


# The four formats "x-public-allow"/"x-public-allow-keys" may name instead
# of an "enum"/"pattern" (this module's own "allow-list only" principle,
# format category (c): "a value matching a strict per-field format"): a
# plain number (as the string form a schema field with type "string"
# declares it, e.g. timing.method_version, extractor_version -- a JSON
# number *value*, as shape.dims/input.params hold, is checked directly by
# type in _walk's own open-dict handling instead, via
# "x-public-value-format", since there is no string to match a pattern
# against there at all), a loose version string, a cloud instance-type
# shape, or an ISO 8601 timestamp. No field uses "iso-time" yet beyond
# time_utc itself; the category exists because this module's own
# principle names it as one of the four, not because more than one field
# needs it today.
_FORMAT_VALIDATORS = {
    "number": lambda v: isinstance(v, str) and not _has_unbounded_digit_or_ipv4_shape(v)
                         and bool(_NUMBER_STRING_RE.fullmatch(v)),
    "version": _is_safe_version_string,
    "instance-type": lambda v: isinstance(v, str) and not _has_unbounded_digit_or_ipv4_shape(v)
                                and bool(_INSTANCE_TYPE_RE.fullmatch(v)),
    "iso-time": lambda v: isinstance(v, str) and not _has_unbounded_digit_or_ipv4_shape(v)
                           and bool(_ISO_TIME_RE.fullmatch(v)),
}

# "x-public-value-format": the open-dict counterpart of "x-public-allow"'s
# own "format" -- governs a dict's *values* directly (shape.dims/
# input.params hold real JSON numbers, never the string form
# "x-public-allow"'s own "number" format checks), so it is a separate,
# smaller table keyed by the JSON type itself rather than a string
# pattern. A key whose value fails this check is dropped (never
# substituted -- a non-numeric value under a dims/params key is not a
# name to find a substitute for, it is data that does not belong there
# at all).
def _is_integer(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_integer_or_list_of_integers(v):
    """``timing.order.positions``' own value: a single round number, or a
    list of them (an implementation entered at more than one position in
    the same round-robin order) -- never a string. A list containing even
    one non-integer element fails the whole value, the same way a single
    non-integer scalar does: there is no partial value to keep here, only
    a position or a list of positions."""
    if isinstance(v, list):
        return all(_is_integer(item) for item in v)
    return _is_integer(v)


def _is_finite_number(v):
    """A real JSON number -- never a bool (``isinstance(True, int)`` is
    true in Python, but a boolean is not what ``shape.dims``/
    ``input.params`` mean by "number"), and never a non-finite float:
    ``json.loads`` happily parses the non-standard tokens ``NaN``/
    ``Infinity``/``-Infinity`` an operator-supplied input can contain
    into exactly these Python floats, and the later
    ``json.dumps(..., allow_nan=False)`` that writes ``--out`` refuses
    them outright -- dropping one here, the same way any other
    disallowed shape under this value format is dropped, means that
    refusal can never happen mid-write with part of the batch already
    on disk, the same reason ``_export_accuracy_outputs``'s own
    ``_finite_numeric_or_none`` drops one instead of keeping it raw."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return False
    return not isinstance(v, float) or math.isfinite(v)


_VALUE_FORMAT_VALIDATORS = {
    "number": _is_finite_number,
    "integer-or-list-of-integers": _is_integer_or_list_of_integers,
}


def _allow_matches(value, allow):
    """True when ``value`` is a member of ``allow``'s own ``enum``,
    matches its own ``pattern``, or satisfies its own named ``format`` --
    the export-only allow list an ``"x-public-allow"``/
    ``"x-public-allow-keys"`` annotation carries next to a "keep" field's
    own ``x-public`` (``impl``, ``toolchain.name``, every
    ``details_schema`` by ``enum``; a hash digest or a git commit sha by
    ``pattern``; a version string, a cloud instance type or a timestamp
    by ``format``): a value outside this list degrades to the generic
    opaque substitute (a scalar) or is dropped outright (a dict key),
    never kept raw, however the schema's own recording-side type/pattern
    for the same field reads -- publication limits live only here, never
    in ``record.SCHEMA`` itself. Exactly one of ``enum``/``pattern``/
    ``format`` is ever set on one allow annotation; checked in that
    order, the first one present wins."""
    if not isinstance(value, str):
        return False
    if "enum" in allow:
        return value in allow["enum"]
    if "pattern" in allow:
        return re.fullmatch(allow["pattern"], value) is not None
    if "format" in allow:
        return _FORMAT_VALIDATORS[allow["format"]](value)
    return False


_KNOWN_PREFIXES = ("reference: ", "case: ")
_EXCEPTION_SUFFIX_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Interrupt|Exit))(?::|$)")

# Every exception type name ``exception_type_only`` ever keeps: matching
# the "*Error"/"*Exception"/... *shape* alone would accept any made-up
# name (a "TeamShadowOpsError" is shaped exactly like a real one), so
# the shape match is only the first of two filters -- the resulting
# name must also be a member of this closed set. ``vars(builtins)`` is every
# exception Python itself ships (``RuntimeError``, ``ValueError``,
# ``KeyboardInterrupt``, ...), which covers the overwhelming majority of
# what ``runner.py``'s own blanket ``except Exception as e`` can ever
# catch. The handful of real, non-builtin names this project can
# actually produce are listed by hand, each grounded in a specific,
# checkable source: ``OutOfMemoryError`` (torch.cuda.OutOfMemoryError /
# torch.OutOfMemoryError, the one CUDA-specific exception type a kernel
# benchmark realistically raises) and ``CompilationError``
# (triton.compiler.errors.CompilationError, raised when a Triton kernel
# fails to compile) are real, public, upstream exception classes; the
# rest are this package's own exception classes, defined and readable in
# this same repository (``export.UnknownSchemaVersion``/
# ``InvalidDerivedFile``/``PublicExportLeak``, ``ids.RunIdentityError``,
# ``record.InvalidRecord``, ``migrate.MigrationError``,
# ``timing.WarmupFailed``) -- never an operator-editable list, and never
# grown just because one more invented "<Team>Error" string needs to
# pass.
_BUILTIN_EXCEPTION_NAMES = frozenset(
    name for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, BaseException))
_KNOWN_NON_BUILTIN_EXCEPTION_NAMES = frozenset({
    "OutOfMemoryError", "CompilationError",
    "UnknownSchemaVersion", "InvalidDerivedFile", "PublicExportLeak",
    "RunIdentityError", "InvalidRecord", "MigrationError", "WarmupFailed",
})
_ALLOWED_EXCEPTION_TYPE_NAMES = _BUILTIN_EXCEPTION_NAMES | _KNOWN_NON_BUILTIN_EXCEPTION_NAMES

# exception_type_only's own fixed fallback text for an error it could not
# reduce to one of _ALLOWED_EXCEPTION_TYPE_NAMES -- a named module
# constant, not an inline literal repeated at each return site, so
# _governed_safe can recognise it by exact equality as this module's own
# generated text (never derived from any part of the record's real
# content) and treat it as governed for the auto-collected known-value
# bucket only. An operator's own --deny-file term is never exempted by
# this or any other code-level governance, so a deny term that happens to
# match text inside this constant (for example "redacted") still matches.
_REDACTED_ERROR_TEXT = "(redacted error text)"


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
    rather than passed through unexamined; so is a word that *does* have
    the right shape but is not one of ``_ALLOWED_EXCEPTION_TYPE_NAMES``
    (for example ``"TeamShadowOpsError"``) -- the suffix pattern alone is
    not an allow list, since any organisation can shape a made-up name
    exactly like a real one."""
    if text is None:
        return None
    if not isinstance(text, str):
        # record.check's own schema declares this field a string, so a
        # non-string error only ever reaches here from an input this
        # module's own export dispatch validates *before* collecting or
        # exporting (cli.py) -- but exception_type_only is also called
        # directly by kernel_bench.compare on an operator-supplied row,
        # with no schema check of its own in front of it, so this is
        # still its own, independent safety net: redacted the same way
        # an unrecognised exception name is, never a crash.
        return _REDACTED_ERROR_TEXT
    prefix, rest = "", text
    for known in _KNOWN_PREFIXES:
        if text.startswith(known):
            prefix, rest = known, text[len(known):]
            break
    m = _EXCEPTION_SUFFIX_RE.match(rest)
    if m:
        name = m.group(1).rsplit(".", 1)[-1]
        if name in _ALLOWED_EXCEPTION_TYPE_NAMES:
            return prefix + name
    return _REDACTED_ERROR_TEXT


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
                # is implementation.provenance.source_uri rebuilt to its
                # own canonical form on one of ALLOWED_PUBLIC_PROVENANCE_
                # HOSTS (_replace_source_uri, _published_source_uri_is_
                # approved); that host is intentionally public, not a
                # leak.
                if m.group(0).lower() in ALLOWED_PUBLIC_PROVENANCE_HOSTS:
                    continue
            yield label, m.group(0)


def scan_text_for_leaks(text, exempt=frozenset(), reveal=False):
    """Every ``_LEAK_PATTERNS`` category found in one free-text string, as
    ``"label"`` strings (or ``"label: match"`` when ``reveal`` is true);
    empty when nothing matched. Unlike ``find_internal_leaks``, this
    takes no schema and grants no per-field IPv4 exemption by itself --
    for a caller with no schema path of its own to match against a field
    name (``kernel_bench.compare``'s own finished, already-rendered
    md/csv table cells, its own last-resort net over the whole rendered
    text, after every record that built it already went through
    ``export_record``). ``exempt`` lets such a caller grant the same
    per-cell exemption ``find_internal_leaks`` grants by field name: a
    cell the caller already knows is a validated package version, not a
    field path this function could check itself -- never a blanket
    exemption for the whole call, only for the one cell the caller can
    vouch for. ``reveal`` defaults to false: a refusal is for an operator
    deciding whether to fix an export, not a second place for the very
    value it is complaining about to get written down (a terminal, a
    log, a CI message), so the matched text itself is withheld unless the
    caller explicitly opts in."""
    return [f"{label}: {match}" if reveal else label
            for label, match in _leak_matches(text) if label not in exempt]


# toolchain.versions' own open dictionary (path, not field name -- the
# dict itself has no value of its own to scan, only its children):
# granting every one of its children the IPv4 exemption just because
# they sit under a field named "versions" let an arbitrary value under
# an *unrelated* package key (torch, triton, numpy, ...) exempt itself
# from the IPv4 check merely by being nested there -- a private address
# such as "192.0.2.1" under "torch" parses as a valid-looking version
# (three dots, four numeric parts, every octet <= 255) just as easily as
# it parses as an IPv4 address, and torch's own real versions are never
# four parts. The exemption below is granted only to the specific
# package names (by key, not by parent) whose own real upstream
# versioning genuinely uses four dot-separated numeric parts -- and, for
# each of those packages, only to the exact major.minor pairs that
# package has actually released as four parts, listed explicitly rather
# than accepted by major version alone. Checking the package name alone
# let a real package name with a *fabricated* major version exempt
# itself ("nvidia-cudnn-cu13": "192.0.2.1" is not a cuDNN release that
# has ever existed, but the name-only check let it cross raw as though
# it were); checking the major version alone still let a real package
# name with a genuine major but a fabricated minor exempt itself
# ("nvidia-cublas": "13.52.10.20" -- there is no cuBLAS 13.52 release;
# cuBLAS 13 has shipped minors 0-8, 10 and 11, never 9 or 12-and-up --
# and "cudnn": "8.1.0.1" -- cuDNN has only ever shipped major 8 as 8.8.x
# or 8.9.x, never 8.1). Every minor set below was read off PyPI's own
# published release history for each package (ignoring any 0.0.x
# placeholder and any ``.devNNNNNNNN`` build with no corresponding
# stable release at that same major.minor), not derived from a
# contiguous-range assumption: a gap in a real package's own minor
# sequence (cuBLAS never shipped a 12.7 or a 13.9) is exactly as real a
# boundary as the top or bottom of the range, and guessing a
# range() over it would silently re-open the same hole this exemption
# exists to close. This list needs extending by hand whenever a package
# in it ships a new minor as four parts; it is not kept in sync
# automatically.
_VERSION_DICT_PATHS = frozenset({"toolchain.versions"})
_FOUR_PART_VERSION_MAJOR_MINORS = {
    # cudnn: envinfo/runner's own "cudnn" key (torch.backends.cudnn.
    # version(), decoded by _cudnn_int_version_as_dotted) -- PyPI
    # "nvidia-cudnn-cu12" has shipped 8.8, 8.9, and every minor 9.0
    # through 9.29 (no gap) as four parts; nothing at major 8 below 8.8.
    "cudnn": {
        "8": frozenset({"8", "9"}),
        "9": frozenset({"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12", "13", "14",
                         "15", "16", "17", "18", "19", "20", "21", "22", "23", "24", "25", "26", "27",
                         "28", "29"}),
    },
    # nvidia-cudnn-cu13: PyPI "nvidia-cudnn-cu13" started at 9.12 and has
    # shipped every minor 9.12 through 9.29 since (no gap); no major 8
    # release exists under this package name at all.
    "nvidia-cudnn-cu13": {
        "9": frozenset({"12", "13", "14", "15", "16", "17", "18", "19", "20", "21", "22", "23", "24",
                         "25", "26", "27", "28", "29"}),
    },
    # nvidia-cublas: this one schema key records either of two PyPI
    # packages depending on which CUDA toolkit the run used -- "nvidia-
    # cublas-cu12" (major 12: minors 0-6, 8, 9; no 12.7) or "nvidia-
    # cublas" itself, unsuffixed, for CUDA 13 (major 13: minors 0-8, 10,
    # 11; no 13.9).
    "nvidia-cublas": {
        "12": frozenset({"0", "1", "2", "3", "4", "5", "6", "8", "9"}),
        "13": frozenset({"0", "1", "2", "3", "4", "5", "6", "7", "8", "10", "11"}),
    },
}


def _four_part_version_exempt(key, release):
    """``release`` (a ``toolchain.versions`` entry's own release segment,
    before any ``+``) is a genuine four-part version of package ``key``:
    shaped like a dotted quad (``_ipv4_shaped_release``), for a package
    name ``_FOUR_PART_VERSION_MAJOR_MINORS`` lists, *and* its own leading
    major.minor pair is explicitly in that package's own listed set of
    minors for that major -- never by major alone, since every package
    this dict covers has at least one minor it has never shipped as four
    parts. A real package name paired with a major or major.minor it has
    never shipped (a fabricated ``"nvidia-cublas": "99.0.0.1"`` or
    ``"nvidia-cublas": "13.52.10.20"``) is exactly as plausible a private
    address as any other four-part value, and is not
    exempted."""
    pairs = _FOUR_PART_VERSION_MAJOR_MINORS.get(key)
    if not pairs or not _ipv4_shaped_release(release):
        return False
    major, minor = release.split(".", 2)[:2]
    return major in pairs and minor in pairs[major]

# flops and bytes are real measurement fields whose own magnitude is
# unbounded by design (a large GEMM's own FLOP count, a large profile's
# own file size) and routinely lands on exactly twelve digits in
# perfectly ordinary data -- an 8192x8192x1024 GEMM's own doubled
# multiply-add count happens to be exactly twelve digits long, and that
# is ordinary for a realistic kernel, not unusual. The "12-digit account
# id" pattern cannot tell that count apart from an actual AWS account id
# by shape alone, so, the same way a version field is exempted from the
# IPv4 check by name rather than by declared type, these two fields are
# exempted from the account-id check by name. A field whose own
# magnitude normally stays small (a seed, a millisecond timing, a clock
# speed in MHz) keeps no such exemption: an account-id-shaped value
# there is exactly as suspicious as it would be in a string field.
_ACCOUNT_ID_EXEMPT_LEAF_NAMES = frozenset({"flops", "bytes"})


def _scan_for_leaks(value, schema_node, path, exempt, found, reveal=False):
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
    frozenset of leak-category labels this one field is exempt from.
    No field is ever exempt from the "IPv4 address" category by name:
    every scalar ``"version"``-format field already refuses an
    IPv4-shaped value at the point it would otherwise cross raw
    (``_has_unbounded_digit_or_ipv4_shape``, inside
    ``_is_safe_version_string``), so there is nothing dangerous left in
    one for this independent scan to need to look past. The one
    exception is ``toolchain.versions``' own children, exempt from the
    "IPv4 address" category by ``_four_part_version_exempt`` (by package
    name and exact major.minor pair, scoped to ``_VERSION_DICT_PATHS``)
    -- a genuine four-part release such as cuDNN's own ``"9.15.1.9"``
    really is dotted-quad shaped, by design, and crosses raw on purpose.
    A field whose own schema names a strict ``"x-public-allow"``
    ``"format"`` (``instance-type``, ``version``) is exempt from the
    "internal hostname" category, since that format validator, not this
    generic shape check, is what decided the value could stay raw at
    all -- a format-approved value with dots and letters (``"ml.p5.
    48xlarge"``, ``"3.3.0rc1"``) is just as capable of matching the
    generic hostname shape as an actual hostname is. ``source_uri``
    needs no exemption of its own at all: ``_replace_source_uri`` only
    ever returns a rebuilt ``org/repo``/``pypi.org/project/<name>`` URL,
    never the original free-text path, so there is nothing in it any
    leak category could find in the first place. ``reveal`` defaults
    to false: the appended text is only ``"path: label (key)"``/``"path:
    label"``, never the matched text itself, so a refusal is not a second
    place the secret it complains about gets written down; pass
    ``reveal=True`` only when the caller itself is the one place that
    text is allowed to go (an operator's own ``--show-secrets``)."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    if isinstance(value, dict):
        props = schema_node.get("properties") or {}
        addl = schema_node.get("additionalProperties")
        for key, sub in value.items():
            # The key itself, not only the value under it: a pattern on
            # the *field* must never stop a key from being scanned.
            for label, match in _leak_matches(key):
                suffix = f": {match}" if reveal else ""
                found.append(f"{path}: {label} (key){suffix}")
            sub_path = f"{path}.{key}" if path else key
            if key in props:
                child_schema = props[key]
                child_exempt = set()
                if key in _ACCOUNT_ID_EXEMPT_LEAF_NAMES:
                    child_exempt.add("12-digit account id")
                # A field whose own "x-public-allow" names a strict
                # format (instance-type, version, ...) only ever stays
                # raw here because that format validator, not the
                # generic pattern scanner, already approved its exact
                # shape (_walk's own "keep" handling opaques anything
                # that fails it). A dotted, letter-bearing value that
                # format validator approves -- "ml.p5.48xlarge" (three
                # labels), "3.3.0rc1"/"2.7.0.dev20250101" (a letter
                # after the last digit run) -- is just as capable of
                # also matching the generic "internal hostname" shape,
                # which knows nothing about instance types or versions
                # and would otherwise re-reject an already-approved
                # value for the same reason a version's own digits
                # already get the narrower IPv4 exemption above.
                if isinstance(child_schema.get("x-public-allow"), dict) and \
                        child_schema["x-public-allow"].get("format"):
                    child_exempt.add("internal hostname")
                child_exempt = frozenset(child_exempt)
            elif path in _VERSION_DICT_PATHS:
                # An undeclared key under toolchain.versions' own open
                # dictionary. The IPv4 exemption is granted per *package
                # name and exact major.minor pair together* here
                # (``_four_part_version_exempt``), not inherited from the
                # enclosing "versions" field itself and not granted to a
                # real package name paired with a major.minor pair it has
                # never shipped as four parts. The "internal
                # hostname" exemption, unlike IPv4, is granted per
                # *value*: a pre-release or dev-dated version
                # ("3.3.0rc1", "2.7.0.dev20250101") is exactly as
                # version-shaped as any other entry under this same
                # field, whichever package it names, so it would be
                # arbitrary to grant it only to the hand-picked packages
                # the four-part/IPv4 case must name.
                child_schema = addl if isinstance(addl, dict) else {}
                child_exempt = set()
                release = sub.partition("+")[0] if isinstance(sub, str) else sub
                if _four_part_version_exempt(key, release):
                    child_exempt.add("IPv4 address")
                if _version_release_shaped(sub):
                    child_exempt.add("internal hostname")
                child_exempt = frozenset(child_exempt)
            else:
                # An undeclared key, reached either through this
                # object's own additionalProperties-as-schema or through
                # a bare additionalProperties: true: an exemption already
                # granted to the *enclosing* object still applies to
                # every one of its own free-form children, whether or
                # not they have a declared sub-schema of their own.
                child_schema = addl if isinstance(addl, dict) else {}
                child_exempt = exempt
            _scan_for_leaks(sub, child_schema, sub_path, child_exempt, found, reveal)
    elif isinstance(value, list):
        items_schema = schema_node.get("items") or {}
        for i, v in enumerate(value):
            _scan_for_leaks(v, items_schema, f"{path}[{i}]", exempt, found, reveal)
    elif isinstance(value, str):
        for label, match in _leak_matches(value):
            if label in exempt:
                continue
            suffix = f": {match}" if reveal else ""
            found.append(f"{path}: {label}{suffix}")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        # A number is scanned as text too (an account-id-shaped seed, or
        # a dims/params value typed in as the account number itself): the
        # scalar branch above only handles a Python ``str``, so a JSON
        # number needs its own branch to ever reach ``_leak_matches`` at
        # all. ``exempt`` is the
        # same per-field set a string at this same position would use --
        # ``flops``/``bytes`` carry the one extra "12-digit account id"
        # exemption added by the dict branch above, since their own
        # magnitude is unbounded by design and ordinarily reaches exactly
        # twelve digits for a realistic kernel or profile. Only the
        # integer part of a float is ever scanned, never its fractional
        # digits: an ordinary unrounded measurement (a TFLOPS figure, a
        # mean-absolute-error) routinely has twelve-plus digits after the
        # decimal point with no significance of its own, and a decimal
        # point is not a word-boundary character, so scanning ``str(value)``
        # whole let those digits collide with the 12-digit account id
        # pattern purely by coincidence of precision. A non-finite float
        # (``inf``/``nan``, never valid JSON, but possible on an
        # in-memory object before ``json.dumps(..., allow_nan=False)``
        # itself refuses it) has no integer part to scan at all.
        if isinstance(value, float):
            if not math.isfinite(value):
                return
            text = str(int(value))
        else:
            text = str(value)
        for label, match in _leak_matches(text):
            if label in exempt:
                continue
            suffix = f": {match}" if reveal else ""
            found.append(f"{path}: {label}{suffix}")


def find_internal_leaks(obj, schema=None, reveal=False):
    """Every suspicious value still in ``obj`` (the result of
    ``export_record``/``export_derived``) that looks like one of the
    internal-value shapes RFC #169 section 9 lists -- an account id, an IP
    address, an EC2-style node name, an e-mail address or a filesystem
    path -- as a list of ``"path: label"`` strings (``"path: label:
    match"`` only when ``reveal`` is true); empty when nothing matched.
    ``schema`` (default ``record_mod.SCHEMA``; pass ``DERIVED_SCHEMA`` for
    a ``derived/`` envelope) drives the one narrow IPv4-only exemption
    this scanner still grants: a schema *pattern* alone does not exempt a
    field from being scanned at all -- a dict key is always scanned,
    whatever its enclosing field's own annotation says, and every leak
    category but IPv4 is checked on every string unconditionally; see
    ``_scan_for_leaks``."""
    schema = record_mod.SCHEMA if schema is None else schema
    found = []
    _scan_for_leaks(obj, schema, "", frozenset(), found, reveal)
    return found


def _expected_shape(schema_node, path):
    """Which JSON type a "keep" ``schema_node``'s own governance rule was
    written for -- ``"object"``, ``"array"``, ``"open-dict"`` or
    ``"scalar"`` -- decided from which annotation the node itself
    carries, never from the runtime type of the value being exported.
    Both ``_walk`` and ``_collect_sensitive_values`` call this one
    function so the two can never disagree about which rule a field is
    governed by: a node with a declared ``properties``/
    ``additionalProperties`` object is ``"object"``; a node with declared
    ``items`` is ``"array"``; a node whose keys or values get governed
    through ``x-public-allow-keys``/``x-public-value-format`` or one of
    this module's own per-path key/value transforms (``toolchain.
    versions``, ``timing.order.positions``/``predecessors``) is
    ``"open-dict"``; everything else -- including a scalar's own
    ``x-public-allow``, the ``impl``-family substitute, and a "keep"
    scalar with no annotation at all (left to the pattern scanner and
    known-value check) -- is ``"scalar"``. A value whose own JSON type
    does not match this node's shape is never routed to that shape's own
    handling: it is the caller's job to replace it with an opaque token
    instead, so a node written for one shape can never be satisfied by a
    value of a different one."""
    props = schema_node.get("properties")
    addl = schema_node.get("additionalProperties")
    if props or isinstance(addl, dict):
        return "object"
    if schema_node.get("items"):
        return "array"
    if (schema_node.get("x-public-allow-keys") is not None
            or schema_node.get("x-public-value-format") is not None
            or path in _KEY_TRANSFORMS or path in _VALUE_TRANSFORMS
            or path in _KEY_SUBSTITUTE_PATHS):
        return "open-dict"
    return "scalar"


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
    its own explicit ``x-public`` (``_xpublic`` raises otherwise), rather
    than silently defaulting an unannotated array's own ``items`` node to
    "keep" and skipping it here even when the array itself is "drop"/
    "replace" (an evidence-shaped array holding the very value a sibling
    "replace" field should have scrubbed): every array-``items`` node in
    this package's own schemas carries the same ``x-public`` its parent
    array does, so this can never happen unnoticed.

    A field with a dedicated entry in ``_REPLACERS`` (today,
    ``implementation.provenance.source_uri``) is skipped entirely rather
    than collected, and so is any field ``_replacer_for`` maps to
    ``_replace_error_text`` (every ``error``/``first_call_error`` leaf):
    each of those replacers' own value-dependent logic already decides,
    per value, whether the original is rebuilt to a fixed, already-
    approved form that discards everything else in it (an allow-listed
    provenance host's own ``org/repo`` or package name, never the
    original free-text path) or is replaced with something that can
    legitimately equal the original (``exception_type_only`` of an error
    with no prefix to strip, for example ``"KeyboardInterrupt"``) --
    treating
    every "replace"-annotated field as unconditionally sensitive
    regardless of its own replacer would make the known-value check
    contradict this field's own intentional, idempotent-on-some-inputs
    behaviour and abort an export whose correctly-reduced output happens
    to equal its input.

    ``accuracy.outputs`` is skipped the same way, for a different
    reason: its own schema annotation is a wholesale ``"replace"`` with
    no declared shape, which would make this function collect every
    string anywhere under it -- including the few fixed metric key names
    (``max_abs``, ``mean_abs``, ...) ``_export_accuracy_outputs`` always
    keeps raw -- as though they were sensitive, and then the known-value
    check would refuse the very output ``export_record`` itself produces.
    ``_export_accuracy_outputs`` is its own override, not the generic
    wholesale-opaque path this schema annotation alone would suggest; an
    output name it substitutes never crosses raw either way, so there is
    nothing under this field left to collect.

    A "keep" scalar with its own ``"x-public-allow"`` that fails that
    allow check, and a "keep" open dict's own key or value that
    ``_collect_open_dict_entry`` finds would not cross raw, are collected
    too -- both degrade to a substitute in the real export path exactly
    as a "replace" field does, just through a per-field allow list
    instead of a blanket annotation on the whole field, so they are known
    internal values the same way."""
    schema_node = schema_node if isinstance(schema_node, dict) else {}
    # path == "" is the top-level record/derived-envelope document itself
    # -- a structural container, not a field with its own x-public, the
    # same exception _walk's own root call makes.
    xpublic = "keep" if path == "" else _xpublic(schema_node, path)
    props = schema_node.get("properties") or {}
    addl = schema_node.get("additionalProperties")
    items_schema = schema_node.get("items")
    has_declared_shape = bool(props) or isinstance(addl, dict) or bool(items_schema)
    if path in _REPLACERS or _replacer_for(path) is _replace_error_text or path == "accuracy.outputs":
        return
    if xpublic in ("drop", "replace") and not has_declared_shape:
        _collect_all_strings(value, found, min_len)
        return
    if xpublic in ("drop", "replace"):
        # has_declared_shape is True here (the branch above already
        # returned otherwise): recurse into each declared child the same
        # way _walk_declared_object does, so a child's own "keep"
        # genuinely survives collection unscathed.
        if isinstance(value, dict):
            for key, sub in value.items():
                child_path = f"{path}.{key}" if path else key
                if key in props:
                    _collect_sensitive_values(sub, props[key], found, min_len, child_path)
                elif isinstance(addl, dict):
                    _collect_sensitive_values(sub, addl, found, min_len, child_path)
                else:
                    # An undeclared key under a "drop"/"replace" object
                    # with no additionalProperties schema of its own:
                    # this exact key would never survive export either
                    # way, so treat it (and everything under it) the
                    # same as the wholesale case above.
                    _collect_all_strings(sub, found, min_len)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                _collect_sensitive_values(v, items_schema or {}, found, min_len, f"{path}[{i}]" if items_schema
                                           else f"{path}[]")
        else:
            _collect_all_strings(value, found, min_len)
        return
    # xpublic == "keep": this node's own governance shape (never the
    # runtime type of value) decides how value is examined, the same way
    # _expected_shape drives _walk itself. A value whose JSON type does
    # not match this node's own shape is exactly what _walk replaces
    # with an opaque token instead of publishing raw -- every string
    # nested inside it is still collected here, defensively, the same
    # way a wholesale "replace" value already is, in case that same text
    # is also, legitimately, a real value somewhere else in the batch.
    shape = _expected_shape(schema_node, path)
    if shape == "object" and isinstance(value, dict):
        for key, sub in value.items():
            child_path = f"{path}.{key}" if path else key
            if key in props:
                _collect_sensitive_values(sub, props[key], found, min_len, child_path)
            elif isinstance(addl, dict):
                _collect_sensitive_values(sub, addl, found, min_len, child_path)
            # An undeclared key under a declared "keep" object is always
            # dropped by _walk_declared_object, never published -- there
            # is nothing of it left to collect.
    elif shape == "array" and isinstance(value, list):
        for i, v in enumerate(value):
            _collect_sensitive_values(v, items_schema or {}, found, min_len, f"{path}[{i}]" if items_schema
                                       else f"{path}[]")
    elif shape == "open-dict" and isinstance(value, dict):
        # An open dict (toolchain.versions, timing.order.positions/
        # predecessors, shape.dims, input.params) whose own key or value
        # can still get a substitute, or be dropped, in the real export
        # path even though the dict as a whole is "keep" -- mirrored
        # here so a value only this one path's own governance would hide
        # is still caught by the known-value check.
        for key, sub in value.items():
            _collect_open_dict_entry(key, sub, schema_node, path, found, min_len)
    elif shape == "scalar" and isinstance(value, str):
        # An implementation-name field is governed by the shared impl
        # substitute, whatever its own dotted path is (the same basename
        # check _walk's own scalar branch makes); every other scalar
        # with its own "x-public-allow" is collected here when it fails
        # that allow check, the exact value _walk would itself degrade
        # to an opaque substitute for -- a scalar with no "x-public-
        # allow" at all has nothing to check (its value is safe by the
        # recording schema's own enum/const, or is free-form data this
        # module's pattern scanner covers instead).
        if path == "impl" or path.endswith(".impl"):
            if not _allow_matches(value, _impl_allow()) and len(value) >= min_len:
                found.add(value)
        else:
            allow = schema_node.get("x-public-allow")
            if allow is not None and not _allow_matches(value, allow) and len(value) >= min_len:
                found.add(value)
    elif shape == "scalar":
        # A number/bool/other non-string scalar: _walk crosses it
        # unchanged (x-public-allow, in this schema, only ever governs
        # strings), so there is nothing to collect.
        pass
    else:
        # The value's own JSON type does not match the shape this node
        # is governed as (object/array/open-dict expected, something
        # else found, or a scalar expected and an object/array found):
        # _walk opaques the value wholesale rather than publishing it,
        # so every string nested inside it is collected the same
        # defensive way a wholesale "replace" value already is.
        _collect_all_strings(value, found, min_len)


def _collect_open_dict_entry(key, sub, schema_node, path, found, min_len):
    """One ``(key, sub)`` pair of an open "keep" dict, checked the same
    way the real export path itself decides whether this exact key or
    value crosses raw: anything that would not is a known internal value
    the known-value check must still catch if it reappears anywhere else
    in the exported result. A value a dict's own ``"x-public-value-
    format"`` rejects is dropped outright there (never reaches the
    exported result at all), so nothing of it needs collecting."""
    allow_keys = schema_node.get("x-public-allow-keys")
    value_format = schema_node.get("x-public-value-format")
    key_transform = _KEY_TRANSFORMS.get(path)
    value_transform = _VALUE_TRANSFORMS.get(path)
    if key_transform is _impl_substitute:
        key_survives = isinstance(key, str) and _allow_matches(key, _impl_allow())
    elif allow_keys is not None:
        key_survives = isinstance(key, str) and _allow_matches(key, allow_keys)
    else:
        key_survives = True
    if not key_survives and isinstance(key, str) and len(key) >= min_len:
        found.add(key)
    if value_format is not None and not _VALUE_FORMAT_VALIDATORS[value_format](sub):
        return
    if value_transform is _impl_substitute:
        if isinstance(sub, str) and not _allow_matches(sub, _impl_allow()) and len(sub) >= min_len:
            found.add(sub)
    elif value_transform is _substitute_predecessor_list:
        # Each element of the list (or the bare value itself, for a
        # hand-edited record where it is not a list) is its own impl
        # name or None -- checked one at a time, the same way
        # ``_substitute_predecessor_list`` itself substitutes one at a
        # time, never the list's own JSON form as a single unit.
        items = sub if isinstance(sub, list) else [sub]
        for item in items:
            if isinstance(item, str) and not _allow_matches(item, _impl_allow()) and len(item) >= min_len:
                found.add(item)
    elif value_transform is _replace_version_local_part:
        if not isinstance(sub, str):
            # Not a string at all: _replace_version_local_part opaques
            # the whole thing wholesale (never crosses it raw), the same
            # way a "replace" field's own non-string value is collected
            # defensively below, in case some piece of text nested
            # inside it is also, legitimately, a real value elsewhere.
            _collect_all_strings(sub, found, min_len)
        else:
            release, sep, local = sub.partition("+")
            if not _VERSION_RELEASE_RE.fullmatch(release):
                if len(sub) >= min_len:
                    found.add(sub)
            elif not _four_part_version_exempt(key, release) and _has_unbounded_digit_or_ipv4_shape(release):
                # The real export path (_replace_version_local_part)
                # opaques this whole value wholesale once it fails the
                # one uniform digit-run/IPv4-shape rule and is not
                # exempt for this exact package and major version --
                # mirrored here the same way, rather than only ever
                # collecting the local part, so this exact whole value
                # is still caught as a known internal value if it
                # reappears raw anywhere else in the batch. Checking
                # the uniform rule here too, not only
                # ``_ipv4_shaped_release``'s own narrower exact-four-
                # part shape, closes the same bypass
                # ``_replace_version_local_part`` itself closes: a run
                # of ten or more digits with no dotted-quad shape at all
                # (an account-id-length decimal run under a package
                # name with no four-part convention of its own) is just
                # as much a leak sitting in this field as a four-part
                # one is.
                if len(sub) >= min_len:
                    found.add(sub)
            elif sep and not _known_public_local_part_ok(local) and len(local) >= min_len:
                found.add(local)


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


def _known_value_pattern(term):
    """A whole-word, case-insensitive match for ``term`` where only a
    letter or digit counts as the edge of a word -- never ``_``/``-``/``.``
    the way ``re``'s own ``\\b`` does, which let "acme_suite" slip past a
    deny term of "acme" (``\\b`` treats ``_`` as a word character, so it
    never breaks there) and made the whole check case-sensitive (missing
    "Team-Shadow-Ops" against a deny term of "team-shadow-ops"). Trailing
    punctuation ("Acme Inc.") still matches, since a ``.`` is not a
    letter or digit either."""
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", re.IGNORECASE)


def _published_source_uri_is_approved(value):
    """``True`` when ``value`` is exactly one of the two shapes
    ``_replace_source_uri`` itself ever rebuilds an approved
    ``source_uri`` into -- ``https://<repo-host>/<org>/<repo>`` for an
    ``org/repo`` ``_source_uri_allowed_repos`` lists, or
    ``https://pypi.org/project/<name>/`` for a ``name``
    ``_pypi_allowed_package_names`` lists -- never a looser check on the
    host alone: an already-published, already-approved ``source_uri``
    governed this way is not a known-value leak merely because some
    unrelated, dropped field of the same record happens to hold the same
    org/repo or package name, but a value that is merely *on* an allowed
    host, without matching the exact rebuilt shape, is not vouched for by
    this check at all."""
    if not isinstance(value, str):
        return False
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    segments = [s for s in parsed.path.split("/") if s]
    if host in _SOURCE_URI_REPO_HOSTS:
        return len(segments) == 2 and "/".join(segments).lower() in _source_uri_allowed_repos()
    if host == "pypi.org":
        return (len(segments) == 2 and segments[0] == "project"
                and segments[1].lower().replace("_", "-") in _pypi_allowed_package_names())
    return False


def _find_known_values(exported, auto_known, deny_known=(), schema=None, reveal=False, self_generated=()):
    """``exported`` checked against two separate buckets of known values,
    one whole-word case-insensitive match at a time
    (``_known_value_pattern``):

    - ``auto_known`` -- values this module itself decided were internal
      (collected, before scrubbing, from this record's own ``"drop"``/
      ``"replace"`` fields and/or from the rest of the batch this record
      is exported alongside, ``cli.py``'s ``collect_sensitive_values``).
      A value whose *own* field is governed by an ``"x-public-allow"``/
      ``"x-public-allow-keys"`` that this already-exported value actually
      satisfies is exempt from this bucket only: an identical harness/
      plugin version across two records, or ``suite.name`` genuinely
      equal to ``input.distribution``'s own ``"normal"``, is a
      legitimately governed, safe value this module's own allow list
      already vouches for, not a leak.
    - ``deny_known`` -- an operator's own ``--deny-file`` terms. Never
      exempt, for any reason: the whole point of naming a term by hand is
      that this schema has no field, and so no allow list, that could
      ever vouch for it being safe -- a team or customer name is just as
      much a leak sitting inside an allow-listed GPU model name or
      version string as it is sitting inside free text.

    ``schema`` (when given) is walked alongside ``exported`` the same way
    ``_scan_for_leaks`` does, only to evaluate the ``auto_known``
    exemption above. ``self_generated`` is a third, narrower exemption
    from the ``auto_known`` bucket only (the same way the allow-list
    exemption above is): text this module's own code generated, never
    derived from any part of the original record (``ExportState``'s own
    opaque tokens and every other value it has published, for example
    the hardcoded ``f"artifact-{i}"`` filename stem) is not a leak merely
    because it happens to collide with an unrelated dropped field's real
    value elsewhere in the batch (``--run-id artifact`` colliding with
    the generated ``"artifact-0...` filename is exactly this case, not a
    leak). A schema-declared property name is governed the same way, but
    unconditionally rather than through ``self_generated``: a key that is
    itself real schema vocabulary of its own enclosing object (``timing``'s
    own ``launch_bound``, matched as a *substring* by a shorter collected
    value such as ``"launch"``, since ``_known_value_pattern`` treats
    ``_`` as a non-word boundary on purpose) is never sensitive data, so
    it is checked against ``schema_node``'s own declared ``properties``
    directly in ``_scan`` below, not folded into this set.

    Refusal text never includes the matched value itself unless
    ``reveal`` is true -- only the field path (with a matched *key*
    itself redacted to ``<key>``, never printed, since the key is exactly
    the secret the match found) and that a known value matched -- so a
    refusal is not a second place the secret it complains about gets
    written down."""
    auto_patterns = {kv: _known_value_pattern(kv) for kv in auto_known if kv}
    deny_patterns = {kv: _known_value_pattern(kv) for kv in deny_known if kv}
    self_generated = frozenset(self_generated)
    found = []

    def _child_schema(schema_node, key):
        if not isinstance(schema_node, dict):
            return {}
        props = schema_node.get("properties") or {}
        if key in props:
            return props[key]
        addl = schema_node.get("additionalProperties")
        return addl if isinstance(addl, dict) else {}

    def _owning_dict_path(path, is_value):
        """``path`` (a dict key's own full path, or a value's own full
        path) with its own trailing position stripped, back to the path
        of the open dict ``_KEY_TRANSFORMS``/``_VALUE_TRANSFORMS`` are
        themselves keyed by (``"timing.order.positions"``, not
        ``"timing.order.positions.round0"``): those two tables, and
        ``_KEY_SUBSTITUTE_PATHS``, know nothing about any one record's
        own dynamic key names (a round name, a package name), only about
        the dict itself, so a value one level further down than a key
        (``is_value``, stripping one ``[i]`` first for a list element
        such as one ``predecessors`` round's own list entry) must be
        walked back up to that same fixed path before either table can
        ever be asked about it."""
        p = re.sub(r"\[\d+\]$", "", path) if is_value else path
        return p.rsplit(".", 1)[0] if "." in p else ""

    def _governed_safe(value, schema_node, allow_key, path=""):
        # Code-level governance this module's real export path
        # (``_walk``) already applies through ``_KEY_TRANSFORMS``/
        # ``_VALUE_TRANSFORMS``/the ``impl`` basename rule, or through a
        # fixed key name this module's own code writes rather than a
        # declared schema property (``accuracy.outputs``, which has no
        # declared ``properties`` at all for this schema-driven check to
        # find on its own) -- checked before any schema-declared
        # allow/const/enum, and for the auto-collected bucket only, the
        # same scope every check below this one is already limited to:
        # an operator's own ``--deny-file`` term is never exempted by any
        # of this, the same reason it is never exempted by a declared
        # schema allow list either.
        is_key = allow_key == "x-public-allow-keys"
        if is_key:
            owning = _owning_dict_path(path, is_value=False)
            if _KEY_TRANSFORMS.get(owning) is _impl_substitute and _allow_matches(value, _impl_allow()):
                return True
            if (owning == "accuracy.outputs" or owning.startswith("accuracy.outputs.")) \
                    and value in _ACCURACY_FIXED_KEY_NAMES:
                return True
            if value == "opaque":
                # _wrap_opaque_token's own fixed wrapper key for a
                # "replace" field whose declared type is "object" -- the
                # same literal string at every such field, named for
                # what it is, never derived from any part of the
                # original record.
                return True
        else:
            if path == "impl" or path.endswith(".impl"):
                if _allow_matches(value, _impl_allow()):
                    return True
            owning = _owning_dict_path(path, is_value=True)
            value_transform = _VALUE_TRANSFORMS.get(owning)
            if value_transform is _substitute_predecessor_list:
                if isinstance(value, str) and _allow_matches(value, _impl_allow()):
                    return True
            elif value_transform is _replace_version_local_part:
                # The exact logic ``_replace_version_local_part`` itself
                # applies, reproduced here rather than re-derived from
                # the allow-list machinery this open-dict field has none
                # of: an already-exported entry only ever reaches this
                # point raw because the real export path already decided
                # its release segment is version-shaped and either
                # exempt (a genuine four-part release) or not
                # IPv4-/digit-run-shaped, and its own local part (after
                # a literal ``+``) is either absent, a known-public
                # build tag with no digit-run/IPv4 shape of its own, or
                # this exact export's own opaque substitute for an
                # unrecognised local part (``self_generated``) -- never
                # because this check re-approves something the real
                # export path would not have. The ``self_generated``
                # branch is what lets an already-governed entry such as
                # ``"2.16.0+toolchain-versions-local-<nonce>-0"`` stay
                # governed even though its own release segment
                # (``"2.16.0"``) happens to equal some other, unrelated
                # field's real, auto-collected sensitive value: this
                # exact value was never raw to begin with, so a
                # substring match against it is not a leak to abort
                # over, the same reason ``_scan``'s own two call sites
                # below already OR in ``value in self_generated`` for a
                # whole value this function's own value-transform
                # branches above do not otherwise recognise.
                pkg = path.rsplit(".", 1)[-1]
                if isinstance(value, str):
                    release, sep, local = value.partition("+")
                    release_ok = _VERSION_RELEASE_RE.fullmatch(release) and (
                        _four_part_version_exempt(pkg, release)
                        or not _has_unbounded_digit_or_ipv4_shape(release))
                    local_ok = not sep or local in self_generated or (
                        _known_public_local_part_ok(local) and not _has_unbounded_digit_or_ipv4_shape(local))
                    if release_ok and local_ok:
                        return True
        if not isinstance(schema_node, dict):
            return False
        allow = schema_node.get(allow_key)
        if allow is not None and _allow_matches(value, allow):
            return True
        if allow_key != "x-public-allow-keys":
            # "const"/"enum" govern a value exactly the same way
            # "x-public-allow" does, for the auto-collected bucket only
            # (the caller never reaches here for deny_known, which stays
            # strict regardless): this schema's own identifying constant
            # (for example "record": "accelbench/v1alpha1") is not a
            # leak merely because an unrelated field's own, genuinely
            # internal value happens to collide with a *substring* of
            # it, and an allow-listed exception type name
            # (_ALLOWED_EXCEPTION_TYPE_NAMES) is not a leak merely
            # because one record's own free-text field happens to equal
            # one, by coincidence, elsewhere in the same batch.
            if "const" in schema_node and value == schema_node["const"]:
                return True
            if "enum" in schema_node and value in schema_node["enum"]:
                return True
            if isinstance(value, str):
                # A record error this package's own exception_type_only
                # itself can publish, behind one of its own two known
                # prefixes ("reference: "/"case: ", _KNOWN_PREFIXES) --
                # stripped the same way exception_type_only strips them
                # before matching, never only the bare name: a value
                # published as "case: RuntimeError" is exactly as
                # governed as a bare "RuntimeError" is, and must not
                # abort an export merely because some unrelated dropped
                # field of the same batch happens to equal the bare
                # exception name it ends in.
                stripped = value
                for known in _KNOWN_PREFIXES:
                    if stripped.startswith(known):
                        stripped = stripped[len(known):]
                        break
                if stripped in _ALLOWED_EXCEPTION_TYPE_NAMES:
                    return True
                if value == _REDACTED_ERROR_TEXT:
                    # exception_type_only's own fixed fallback text for an
                    # error it could not reduce to a known exception type
                    # -- never derived from any part of the record's real
                    # content, only ever this one literal module constant,
                    # so an unrelated field's own, genuinely sensitive
                    # value happening to contain the substring "redacted"
                    # must not abort the export merely because this
                    # module's own fixed placeholder text also contains
                    # it.
                    return True
            # An already-rebuilt, already-approved source_uri (never the
            # original free-text path -- see _replace_source_uri) is
            # governed the same way: the field's own path, not its
            # schema node, says which leaf this is, since source_uri has
            # no "x-public-allow" of its own at all (its allow list lives
            # in code).
            if path.rsplit(".", 1)[-1] == "source_uri" and _published_source_uri_is_approved(value):
                return True
        return False

    def _report(path, kv, suffix, is_key=False):
        if reveal:
            text = f"{path}: contains a known internal value {kv!r}{suffix}"
        elif is_key:
            # The matched text IS the path's own last segment here (a
            # dict key, not a value) -- printing the path unredacted
            # would print the very secret this refusal is about.
            parent = path.rsplit(".", 1)[0] if "." in path else ""
            safe_path = f"{parent}.<key>" if parent else "<key>"
            text = f"{safe_path}: contains a known internal value{suffix}"
        else:
            text = f"{path}: contains a known internal value{suffix}"
        found.append(text)

    def _scan(value, schema_node, path):
        if isinstance(value, dict):
            props = schema_node.get("properties") if isinstance(schema_node, dict) else None
            props = props or {}
            for key, v in value.items():
                sub_path = f"{path}.{key}" if path else key
                governed = (_governed_safe(key, schema_node, "x-public-allow-keys", sub_path)
                            or key in props or key in self_generated)
                for kv, pattern in deny_patterns.items():
                    if pattern.search(key):
                        _report(sub_path, kv, " (key)", is_key=True)
                if not governed:
                    for kv, pattern in auto_patterns.items():
                        if pattern.search(key):
                            _report(sub_path, kv, " (key)", is_key=True)
                _scan(v, _child_schema(schema_node, key), sub_path)
        elif isinstance(value, list):
            items_schema = schema_node.get("items") if isinstance(schema_node, dict) else None
            for i, v in enumerate(value):
                _scan(v, items_schema or {}, f"{path}[{i}]")
        elif isinstance(value, str):
            governed = (_governed_safe(value, schema_node, "x-public-allow", path)
                        or value in self_generated)
            for kv, pattern in deny_patterns.items():
                if pattern.search(value):
                    _report(path, kv, "")
            if not governed:
                for kv, pattern in auto_patterns.items():
                    if pattern.search(value):
                        _report(path, kv, "")
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            # A deny term (an operator's own exact digit string, for
            # example a seed value they already know is sensitive) is
            # just as much a known internal value sitting in a JSON
            # number as it would be sitting in a string -- without this
            # branch, an integer or integral float field would be
            # silently exempt from every known-value check regardless of
            # what it equalled, since the branches above handle only
            # ``dict``/``list``/``str``. Only the
            # integer part of a float is ever checked, the same "never
            # the fractional digits" rule _scan_for_leaks' own number
            # branch applies, and a non-finite float has no integer part
            # to check at all.
            if isinstance(value, float):
                if not math.isfinite(value):
                    return
                text = str(int(value))
            else:
                text = str(value)
            governed = _governed_safe(value, schema_node, "x-public-allow")
            for kv, pattern in deny_patterns.items():
                if pattern.search(text):
                    _report(path, kv, "")
            if not governed:
                for kv, pattern in auto_patterns.items():
                    if pattern.search(text):
                        _report(path, kv, "")

    _scan(exported, schema if isinstance(schema, dict) else {}, "")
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
    file, as a plain set a caller outside this module can use:
    ``cli.py``'s own export subcommand calls this once per input,
    *before* any record in the batch is scrubbed, and unions every
    result into one combined ``batch_known`` set passed to every single
    export call of the batch -- so a value that only leaks from a
    *different* record of the same batch is caught the same way a value
    this record's own ``"drop"``/``"replace"`` fields hold already is.
    ``schema`` is ``record.SCHEMA`` for a record, ``export.DERIVED_SCHEMA``
    for a derived file -- the same one the caller is about to pass to
    ``export_record``/``export_derived`` itself.

    The schema's own vocabulary (``_schema_declared_strings`` -- every
    property/key name and every ``enum``/``const`` value this schema
    declares anywhere, for example the key ``"config"`` inside a
    free-form ``candidates`` entry) and ``_PUBLIC_TAXONOMY_WORDS``
    (``shapes.OPS``/``shapes.PHASES``) are subtracted here, at the
    source, before this result is ever merged across records: an
    ordinary record whose own ``candidates``/``timing``/``profile`` field
    happens to hold the schema's own word ``"config"``/``"timing"``/
    ``"profile"`` as a key must never make *every other record of the
    same batch* that also happens to have a field literally named
    ``"config"``/``"timing"``/``"profile"`` look like it leaked that
    word -- this is exactly the gap a caller that instead subtracted
    schema words only from a single record's own auto-collected set, but
    merged every record's raw ``collect_sensitive_values`` result
    unfiltered into one shared batch set, would leave open."""
    known = set()
    _collect_sensitive_values(original, schema, known, min_len=min_len, path="")
    known -= _schema_declared_strings(schema)
    known -= _PUBLIC_TAXONOMY_WORDS
    return known


def _check_no_leaks(original, exported, schema, state, batch_known=(), extra_known=(), reveal=False):
    """``exported`` passes both of this module's independent safety nets
    before ``export_record``/``export_derived`` return it: the pattern
    scanner (``find_internal_leaks``) and the known-value check -- every
    string ``original`` held under a ``"drop"``/``"replace"`` field,
    collected before scrubbing, must not reappear verbatim anywhere in
    ``exported``, whether or not it happens to match one of the pattern
    scanner's own shapes.

    ``batch_known`` and ``extra_known`` are two different kinds of extra
    term, checked by ``_find_known_values`` in two different ways
    (``auto_known`` vs. ``deny_known`` there):

    - ``batch_known`` -- collected across the rest of the batch this
      record is exported alongside (``cli.py``'s own
      ``collect_sensitive_values`` per input, unioned before any record
      is scrubbed): automatically collected, the same as this record's
      own ``auto_known`` half below, and so joins it before the same
      subtraction and the same per-field allow-list exemption apply.
    - ``extra_known`` -- an operator-supplied deny list of team/customer
      names (``--deny-file``): never subtracted, never exempted by any
      field's own allow list, checked everywhere regardless of whether
      the value it coincides with is otherwise perfectly safe -- the
      whole point of naming a term by hand is that nothing about this
      schema could tell it apart from a safe value on its own.

    ``reveal`` is passed straight through to both scanners
    (``PublicExportLeak``'s own message prints only a field path and a
    category unless an operator explicitly asks for the raw text with
    ``--show-secrets``).

    Three kinds of string are excluded from the *auto-collected* half of
    the known-value set (this record's own collection, unioned with
    ``batch_known``) before it is searched for, each for a different
    reason a real match there would be a false positive, not a leak --
    and only from this half, never from ``extra_known``:

    - ``state``'s own opaque substitutes (``ExportState.opaque``'s own
      tokens, for example ``"attempt-0"``): a dropped/replaced field of
      ``original`` that happens to hold that exact, independently-
      generated text is not evidence the *original* value crossed over,
      since the substitute's own text was never derived from that
      unrelated field's value in the first place.
    - every property/key name and every ``enum``/``const`` value this
      schema declares anywhere (``_schema_declared_strings``), applied
      again here even though ``batch_known`` (via ``collect_sensitive_
      values``) and this record's own collection are each already
      filtered this way on their own -- idempotent, and a second layer
      of defence for a caller that passes raw, unfiltered terms into
      ``batch_known`` directly.
    - ``_PUBLIC_TAXONOMY_WORDS`` (``shapes.OPS``/``shapes.PHASES``): a
      dropped/replaced field that happens to hold the same word as the
      record's own, legitimately public ``op``/``shape.phase`` (for
      example ``suite.name`` set to ``"attention"`` on an attention
      record) is not evidence of a leak either."""
    leaks = find_internal_leaks(exported, schema, reveal)
    auto_known = set()
    _collect_sensitive_values(original, schema, auto_known, path="")
    auto_known |= set(batch_known)
    # Every value this module's own code generated, never derived from
    # any part of the original record: ExportState's own opaque-token
    # tables (``_opaque``), and every other value it has published
    # (``_published`` -- covers a value a replacer writes directly
    # through ``record_published`` without ever calling ``opaque()``
    # itself, for example the hardcoded ``f"artifact-{i}"`` filename
    # stem). Subtracting both from ``auto_known`` here catches the case
    # where a generated value happens to exactly equal a collected term;
    # passing the same set through as ``self_generated`` below also
    # catches the different case ``--run-id artifact`` exposed, where
    # the collected term ("artifact") is only a *substring* of a longer
    # generated value ("artifact-0.nsys-rep") that the exported record
    # legitimately still contains -- no exact-equality subtraction can
    # ever catch that, since the two strings are not equal.
    generated = {token for table in state._opaque.values() for token in table.values()}  # noqa: SLF001
    generated |= {token for table in state._published.values() for token in table.values()}  # noqa: SLF001
    auto_known -= generated
    auto_known -= _schema_declared_strings(schema)
    auto_known -= _PUBLIC_TAXONOMY_WORDS
    leaks += _find_known_values(exported, auto_known, set(extra_known), schema, reveal,
                                 self_generated=generated)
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
    real values -- a bare, nonce-free ``f"{field}-{index}"`` token
    (always starting at index 0) would risk exactly that whenever two
    exports happened to assign the same field the same 0-based index,
    the exact false-join ``compare --comparison per-group`` must never
    make.
    Share one instance across every record and ``derived/`` file of one
    export call so a record and the ``derived/`` file that summarizes it
    get the same substituted ``run_id``/``replica``/``attempt`` (and so
    their ``record_id``s -- rebuilt from those -- still match each other
    after export)."""

    def __init__(self):
        self._opaque = {}
        self._index = {}
        self._published = {}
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
        self.record_published(field, value, table[key])
        return table[key]

    def record_published(self, field, original, published, scope=None):
        """Pins ``published`` -- the exact value a reader of the exported
        file sees -- against ``original`` under ``field``, for
        ``mapping()`` to report. ``opaque`` already calls this for its
        own token on every substitute it hands out, so this only needs
        calling directly when a field's real published value is not that
        token itself: a run-local index (``run_local_index``, below), a
        hash of the token rather than the token (``case_id``/
        ``shape_key``), or a value built without going through ``opaque``
        at all (a generated artifact name, a UUID replaced by a run-local
        index string). Called again for the exact same ``field``/
        ``original``/``scope`` triple, the later call wins -- the same
        field recorded twice means a later stage corrected what an
        earlier one started with (exactly what ``_replace_as_hex_digest``
        does to its own ``opaque`` call), never two unrelated originals
        colliding by accident. A ``None`` ``original`` is never recorded,
        the same as ``opaque``.

        ``scope`` disambiguates two different records whose own
        ``original`` values happen to coincide by accident, not by
        meaning: two replicas of the same run each see their own single
        GPU as device index 0 locally, so a *second* replica's
        ``record_published("accelerator.index", 0, 1)`` call would
        otherwise silently overwrite the first replica's own
        ``(field, 0) -> 0`` entry in the exact same table, losing one of
        the two mapping entries ``--map-out`` must report. Two different
        records also writing an artifact to the exact same relative
        ``path`` text collide the same way. ``export_record``/
        ``export_derived`` pass this record's own already-published
        ``record_id`` as ``scope`` -- itself a published, public value,
        so a mapping key built from it is still something an operator
        can search the public export for -- rather than, say, the raw
        ``run_id``/``replica`` pair, which would put an unpublished,
        pre-substitution value back into ``mapping()``'s own key. Passing
        ``scope`` keys the two calls apart the same way two genuinely
        different original values already are -- without changing the
        key at all for a caller that never passes ``scope``, so every
        other field's own mapping stays exactly as before."""
        if original is None:
            return
        field = re.sub(r"\[\d+\]", "[]", field)
        value_key = original if isinstance(original, (str, int, float, bool)) else json.dumps(
            original, sort_keys=True, default=str)
        key = value_key if scope is None else json.dumps([scope, value_key], sort_keys=True, default=str)
        self._published.setdefault(field, {})[key] = published

    def mapping(self):
        """``{field: {original_value_or_its_json_form: published_value}}``
        for every substitute this instance has handed out so far -- the
        one thing ``--map-out`` writes, so an operator who ran the export
        can still trace a substitute back to the real value it stands
        for, without that mapping ever being written unless ``--map-out``
        is passed explicitly (RFC #169 section 9's own substitutes are
        otherwise one-way: nothing in a published file or in this
        module's own default output lets a reader go the other way). The
        value recorded is always the *final* published value -- a hex
        digest, a run-local index, a generated artifact name -- never an
        intermediate token a later step still transforms further."""
        return {field: dict(table) for field, table in self._published.items()}

    def run_local_index(self, scope, kind, identity):
        """A 0-based index for ``identity`` inside ``scope`` (the
        already-replaced ``run_id``) and ``kind`` (``"replica"`` or
        ``"device"``): two distinct identities of the same scope and kind
        get two different indices, the same identity always gets the same
        index, and identities of different scopes or kinds never collide
        (RFC #169 section 9: GPU UUIDs and ``accelerator.index``
        "replaced with run-local indices"). Recording this in ``mapping()``
        under ``field`` is the caller's own job (``export_record``), not
        this method's, because the ``identity`` this method keys on (a
        UUID, or a ``(replica, attempt, index)`` tuple when none was
        recorded) is not itself the value published at any one field --
        ``accelerator.index`` and ``accelerator.details.uuid`` each
        publish this same index under their own, more specific original
        value."""
        if identity is None:
            return None
        table = self._index.setdefault((scope, kind), {})
        if identity not in table:
            table[identity] = len(table)
        return table[identity]


_DROP = object()


def _pypi_allowed_package_names():
    """The closed set of normalised (lowercase, every ``_`` collapsed to
    ``-``) distribution names a kept ``source_uri`` on pypi.org/
    files.pythonhosted.org is ever allowed to name:
    ``known_packages.PACKAGES`` -- the one already-existing list of every
    distribution a backend's own toolchain collection records a version
    for -- never a second, hand-maintained copy of the same vocabulary."""
    return frozenset(name.lower().replace("_", "-") for name in known_packages.PACKAGES)


def _pypi_path_package_name(path):
    """The package name named by a pypi.org path shaped
    ``/simple/<name>/`` or ``/project/<name>/...``, normalised the same
    way ``_pypi_allowed_package_names`` is, or ``None`` when the path
    does not have either shape."""
    segments = [s for s in path.split("/") if s]
    if len(segments) >= 2 and segments[0] in ("simple", "project"):
        return segments[1].lower().replace("_", "-")
    return None


_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.bz2", ".whl", ".zip")


def _pypi_filename_package_name(filename):
    """The leading distribution-name segment of a real sdist/wheel
    filename (``<name>-<version>...``), normalised the same way. A
    wheel's own filename convention (PEP 427) replaces every ``-`` in
    the distribution name with ``_`` (``nvidia_cudnn_cu13-9.5.1.17-...``
    for the real distribution ``nvidia-cudnn-cu13``); normalising both
    sides before comparing means this never needs its own second parser
    for "where the version starts" inside an arbitrary filename. ``None``
    when ``filename`` does not end in a known archive suffix at all."""
    for suffix in _ARCHIVE_SUFFIXES:
        if filename.lower().endswith(suffix):
            stem = filename[: -len(suffix)]
            name, sep, _rest = stem.partition("-")
            return name.lower().replace("_", "-") if sep else stem.lower().replace("_", "-")
    return None


def _has_dot_segment_or_percent_encoding(raw_path):
    """``True`` when ``raw_path`` has a ``.``/``..`` path segment (which
    ``urllib.parse`` never resolves on its own) or any percent-encoded
    byte: either one can walk a kept, already-approved org/repo or
    package path to somewhere this field's own allow list never
    approved, so a literal ``..`` or an encoded ``%2e%2e`` segment in
    ``implementation.provenance.source_uri`` must refuse the whole value
    rather than being resolved or kept literally."""
    if "%" in raw_path:
        return True
    return any(seg in (".", "..") for seg in raw_path.split("/"))


def _replace_source_uri(value, state, path):
    """RFC #169 section 9: "a source URI is kept only on an allow-listed
    public host ... and replaced otherwise." Three more ways a URI on an
    allowed host could still leak something internal are also closed
    here: the scheme must be exactly ``https`` (not ``http``, ``s3``,
    or anything else that reuses the host's name); any userinfo
    (``user:pass@host``) refuses the URI outright, even on an allowed
    host, since a credential there is internal regardless of where it
    points; and a ``.``/``..`` path segment or any percent-encoding
    refuses it too, rather than being resolved or kept literally, since
    either can walk an approved org/repo or package path somewhere this
    field's own allow list never approved. The host itself is matched
    exactly against the allow list, not by subdomain suffix -- matching
    by suffix alone would accept ``github.com.attacker.example`` merely
    because it *ends with* "github.com" as a literal string.

    On github.com/raw.githubusercontent.com, the host alone is not
    enough: either one can name *any* org/repo path, including a private
    one, so the path's own leading ``org/repo`` segment must also be one
    this package already depends on and pins in ``third_party/
    sources.tsv`` (``_source_uri_allowed_repos``) -- an allowed host with
    an unlisted org/repo still degrades to the generic opaque substitute,
    exactly as if the host itself were not allowed. The kept value is
    ``https://<host>/<org>/<repo>`` only, nothing past the repo name: a
    blob/tree path, a branch name or a file path can itself name an
    internal branch or file, and this field already has a separate
    ``commit`` field for pinning exactly which revision, so nothing past
    the repo name is ever needed here. On pypi.org/files.pythonhosted.org,
    which have no org/repo path at all, the equivalent restriction is by
    package name instead: the path's (or, on files.pythonhosted.org,
    the wheel/sdist filename's) own distribution name must be one of
    ``envinfo.PACKAGES``. Unlike the repo-host branch above, the kept
    value here is never any part of the original path at all -- always
    the rebuilt, canonical ``https://pypi.org/project/<name>/``,
    whichever of the two input hosts the value named: the path half of a
    pypi.org/files.pythonhosted.org URL (a ``/simple/...`` index path, a
    hash-prefixed storage directory, a wheel filename with its own
    compiler tags) is free text this module's own code never wrote, so
    nothing in it past the package name itself is ever safe to publish,
    whether or not the package name matched: keeping any part of that
    path once the name is approved would let a second, unapproved path
    segment, or a four-part version string inside a wheel filename, ride
    along to the published value."""
    try:
        parsed = urllib.parse.urlparse(value)
    except ValueError:
        return state.opaque(path, value)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or parsed.username or parsed.password \
            or host not in ALLOWED_PUBLIC_PROVENANCE_HOSTS:
        return state.opaque(path, value)
    if _has_dot_segment_or_percent_encoding(parsed.path):
        return state.opaque(path, value)
    if host in _SOURCE_URI_REPO_HOSTS:
        segments = [s for s in parsed.path.split("/") if s]
        if len(segments) < 2:
            return state.opaque(path, value)
        repo_path = "/".join(segments[:2]).lower()
        if repo_path not in _source_uri_allowed_repos():
            return state.opaque(path, value)
        return f"https://{host}/{segments[0]}/{segments[1]}"
    # pypi.org / files.pythonhosted.org: no org/repo path, so the
    # equivalent restriction is by package name instead. The kept value
    # is always rebuilt as the canonical pypi.org project URL, never any
    # part of the original path on either host: once the package name is
    # approved, nothing else in the path (an index path, a storage
    # directory, a wheel filename and its own compiler tags/version) has
    # any business surviving into the published value.
    segments = [s for s in parsed.path.split("/") if s]
    name = _pypi_path_package_name(parsed.path)
    if name is None and segments:
        name = _pypi_filename_package_name(segments[-1])
    if name not in _pypi_allowed_package_names():
        return state.opaque(path, value)
    return f"https://pypi.org/project/{name}/"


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
    if token is None:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    # opaque() already recorded the token itself as this field's
    # published value; the digest is what a reader actually sees here,
    # so it replaces that entry rather than sitting next to it.
    state.record_published(path, value, digest)
    return digest


def _cudnn_int_version_as_dotted(value):
    """``envinfo.toolchain_info``'s own ``"cudnn"`` entry comes straight
    from ``torch.backends.cudnn.version()``, a plain Python ``int``
    encoding ``MAJOR * 10000 + MINOR * 100 + PATCH`` (cuDNN's own
    versioning convention; ``90102`` is cuDNN 9.1.2, ``91002`` is cuDNN
    9.10.2) -- never a dotted string the way every other
    ``toolchain.versions`` entry already is.
    Decoded back to that same dotted form here so a real cuDNN version
    can cross this field's own ordinary version checks instead of being
    wholesale-opaqued merely for arriving as an ``int``, or for being
    five or six digits long with no dots at all once stringified
    (``_VERSION_RELEASE_RE``'s own ``\\d{1,4}``-per-component bound
    rejects a bare ``"91002"`` outright, the same as any other
    unbounded digit run). ``None`` for anything outside cuDNN's own
    realistic major/minor/patch ranges (a negative number, or one too
    large to be this encoding at all), so a value that is not really
    this shape is never misread as though it were."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 10000 or value > 999999:
        return None
    major, remainder = divmod(value, 10000)
    minor, patch = divmod(remainder, 100)
    if major > 99 or minor > 99 or patch > 99:
        return None
    return f"{major}.{minor}.{patch}"


def _replace_version_local_part(value, state, path, key):
    """A ``toolchain.versions`` entry (for example ``"2.6.0+team-shadow-
    ops"``) with only its local part (after a literal ``+``) substituted,
    never the release segment in front of it and never the whole string:
    a package's own official release version (``"2.6.0"``) is not
    internal and crosses raw, a known-public local part (``"cu128"``,
    ``"cudnn9"``, ``"cpu"`` -- ``_known_public_local_part_ok``) crosses
    raw too, and only an organisation- or host-chosen local part
    (``"team-shadow-ops"``) is ever substituted -- with a per-value
    consistent opaque token, not deleted outright, so two toolchains
    whose real local parts genuinely differed still differ after export
    (a published comparison must never merge what was different). A
    value whose release segment is not version-shaped at all (a bogus
    string smuggled into this field in place of a real version), and a
    value that is not a string at all (an object or array smuggled into
    this field, or a hand-edited record whose ``toolchain.versions`` key
    holds anything else this schema's own ``additionalProperties`` does
    not restrict), is opaqued wholesale instead, the same way any other
    unrecognised scalar degrades, since nothing about either one can be
    trusted to be a release number in the first place -- never returned
    unchanged merely because it fails ``isinstance(value, str)``.

    ``key`` is ``value``'s own dict key, the real package name
    (``"nvidia-cublas"``, ``"cudnn"``) -- needed here because a release
    segment shaped like a dotted-quad IPv4 address (``"192.0.2.1"``) is
    exactly as plausible a private address as it is a real four-part
    package version, and only this function has the package name in
    scope to tell the two apart (``_four_part_version_exempt``). Once a
    release is not exempt for this package and major.minor version, it
    is checked the same way every other published string is
    (``_has_unbounded_digit_or_ipv4_shape``): a dotted-quad shape or a
    run of ten or more digits anywhere opaques it wholesale, the same
    as a release with no version shape at all, rather than kept raw and
    left for the leak scanner to abort the whole export over later --
    this also catches a dotted-quad shape directly followed by a
    pre-release/build suffix with no separator of its own
    (``"192.0.2.1rc1"``), which checking the release segment's own
    exact four-part shape alone would miss.

    The local part goes through the exact same digit-run/IPv4-shape
    check once it is otherwise accepted (``_known_public_local_part_ok``
    or absent), not only the release in front of it: ``_known_public_
    local_part_ok``'s own git-hex-tag shape (``"git" + 7-12 hex
    characters``) accepts a hex alphabet that is itself nine-tenths
    decimal digits, so a value such as ``"2.7.0+git1234567890a"`` would
    otherwise cross this field's own release-only check, with its own
    account-id-length run of decimal digits riding along inside a
    local part this function would have called "known public" and let
    through unchecked.

    ``key == "cudnn"`` gets one more step before any of the above: a
    plain, non-string ``int`` there is ``envinfo.toolchain_info``'s own
    raw ``torch.backends.cudnn.version()`` reading, decoded back to an
    ordinary dotted version string (``_cudnn_int_version_as_dotted``)
    so a real cuDNN version crosses this field's own normal checks
    below instead of being wholesale-opaqued merely for arriving as an
    int."""
    if key == "cudnn" and not isinstance(value, str):
        decoded = _cudnn_int_version_as_dotted(value)
        if decoded is not None:
            value = decoded
    if not isinstance(value, str):
        return state.opaque(path, value)
    release, sep, local = value.partition("+")
    if not _VERSION_RELEASE_RE.fullmatch(release):
        return state.opaque(path, value)
    if not _four_part_version_exempt(key, release) and _has_unbounded_digit_or_ipv4_shape(release):
        return state.opaque(path, value)
    if not sep:
        return value
    if _known_public_local_part_ok(local) and not _has_unbounded_digit_or_ipv4_shape(local):
        return value
    return f"{release}+{state.opaque(f'{path}.local', local)}"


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
# on the value itself (rebuilt to a canonical, minimal org/repo or
# pypi.org/project/<name> form on an allow-listed host, replaced with a
# per-export opaque token otherwise -- never the original free-text path
# either way); ``shape_key``/``case_id`` need the hex-digest wrapper above because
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

def _impl_allow():
    """The top-level ``impl`` field's own ``x-public-allow`` (``impls.
    REGISTRY``'s names, enum-governed) -- the one place this list is
    declared; ``_impl_substitute`` reuses it instead of a second copy."""
    return record_mod.SCHEMA["properties"]["impl"]["x-public-allow"]


def _impl_substitute(value, state, path=None):  # noqa: ARG001 - uniform transform signature
    """The one substitute an implementation name gets, wherever in a
    record it is found: the record's own top-level ``impl`` field,
    ``window[].impl``, and a ``timing.order.positions``/``predecessors``
    key (and ``predecessors``' own per-round values, each either another
    impl name or ``None``) all name the exact same thing -- one of
    ``impls.REGISTRY``'s implementations -- so every one of them is keyed
    into ``ExportState.opaque`` under the literal field name ``"impl"``,
    never under each call site's own dotted path, so the same real name
    always gets the same substitute wherever it is found; keying by each
    call site's own path the way every other field does would let the
    same real implementation get a different substitute depending on
    where it was found, which is exactly the disagreement this module
    must never produce. A name on the ``impl`` field's own allow list
    crosses raw; ``None`` stays ``None``; anything else gets this
    module's own per-export-consistent opaque substitute."""
    if value is None:
        return None
    if _allow_matches(value, _impl_allow()):
        return value
    return state.opaque("impl", value)


def _substitute_predecessor_list(value, state, path, key):  # noqa: ARG001 - uniform transform signature
    """``timing.order.predecessors``' own value: one entry per round,
    each either another implementation name or ``None`` -- substituted
    element by element through the exact same ``_impl_substitute`` every
    other implementation-name field agrees on, never as one opaque blob
    for the whole list. ``_impl_substitute`` keys ``ExportState.opaque``
    by the value it is given, so handing it the whole list in one call
    (as plain ``_impl_substitute`` would, called the way ``_walk``'s
    open-dict loop calls every other value transform) opaques the *list*
    as a single unit -- the same real round-2 predecessor
    (``"triton"``) then gets a different substitute depending on what
    else shares its list, and the per-round structure itself is lost
    inside one token. A non-list value (defensive only -- this field's
    own schema has no ``type`` declared, so a hand-edited record could
    still hold a bare string here) is substituted the same way, unwrapped.
    ``key`` (the real round-name, here) is unused: unlike
    ``_replace_version_local_part``, this transform has no package-name-
    dependent exemption to apply, and is accepted only so every entry of
    ``_VALUE_TRANSFORMS`` shares one calling convention with ``_walk``'s
    open-dict loop."""
    if isinstance(value, list):
        return [_impl_substitute(v, state) for v in value]
    return _impl_substitute(value, state)


# Path(s) whose open-dict content gets one value transform applied before
# the generic opaque fallback would otherwise run, keyed by the dotted
# path of the *dict itself* (not of each key, which is dynamic) -- see
# ``_replace_version_local_part``/``_impl_substitute``. ``predecessors``'
# own values are each another impl name or ``None``, or a list of those
# (one implementation can hold more than one position in the same
# round), so they go through ``_substitute_predecessor_list`` -- never
# plain ``_impl_substitute``, which would treat the whole list as one
# opaque unit instead of substituting each element on its own.
_VALUE_TRANSFORMS = {
    "toolchain.versions": _replace_version_local_part,
    "timing.order.predecessors": _substitute_predecessor_list,
}

# Path(s) whose open-dict *keys* get one transform applied instead of the
# generic allow-list-or-drop handling every other open dict's keys get:
# a ``timing.order.positions``/``predecessors`` key is never itself
# allow-listed (there is no separate vocabulary to list -- it is always
# an implementation name, already governed by the ``impl`` field's own
# allow list through ``_impl_substitute``).
_KEY_TRANSFORMS = {
    "timing.order.positions": _impl_substitute,
    "timing.order.predecessors": _impl_substitute,
}

# Path(s) whose open-dict keys get a consistent per-export *substitute*
# instead of being dropped outright when they fail that dict's own
# ``x-public-allow-keys`` (``toolchain.versions``' own key is a package
# name this module has no closed vocabulary for; dropping an unlisted
# package's version entirely, rather than substituting its name, would
# let two toolchains that genuinely differ only by one extra package
# look identical after export -- the same "never merge what was
# different" requirement ``_replace_version_local_part`` meets for an
# entry's own value).
_KEY_SUBSTITUTE_PATHS = frozenset({"toolchain.versions"})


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
    ``accelerator.index``, ``accelerator.details``, ``artifacts``,
    ``accuracy.outputs``) --
    checked next, so it still wins over the generic "keep"/"replace"
    handling below it, just never over a schema's own "drop". Returns
    ``_DROP`` when the caller must leave this key out of the enclosing
    object entirely.

    ``path == ""`` is the top-level record or ``derived/`` envelope
    document itself -- a structural container, not a field with its own
    publication decision -- so it always recurses into its declared
    children the same way a "keep" object does, with no ``x-public`` of
    its own to check: ``record.SCHEMA``/``DERIVED_SCHEMA``'s root node is
    the one schema node this module's "every node carries an explicit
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
    # "keep": the node's own governance shape (never the runtime type of
    # value) decides how it is handled, through the exact same
    # _expected_shape _collect_sensitive_values uses, so the two can
    # never disagree about which rule governs a field. A value whose
    # JSON type does not match that shape is never routed to that
    # shape's own handling below -- not a declared object's recursion,
    # not an open dict's per-key/value governance, not a scalar's own
    # allow check -- it is always replaced by a fresh opaque token
    # first, built only from this field's own path and this export's own
    # nonce, never from any part of the mismatched value itself. An
    # object/array with a declared shape then recurses into it
    # structurally; an open dict (no declared properties at all, only
    # additionalProperties-as-schema, governed instead through
    # "x-public-allow-keys"/"x-public-value-format" or one of this
    # module's own per-path key/value transforms) has every one of its
    # keys and values checked against that narrower governance below,
    # never crossed whole -- a key an "x-public-allow-keys" annotation
    # does not list is dropped (record.check accepts any key here, so a
    # future backend's own new package name is never refused at
    # recording time, but export only publishes the keys this module's
    # own code is known to ever write, the same safety "keys are bounded
    # by their own code" gives for free when nothing adversarial reaches
    # this field through the normal path, and still gives when
    # something does); a value an "x-public-value-format" annotation
    # rejects is dropped the same way; and a value transform (see
    # _replace_version_local_part) substitutes whatever part of its own
    # value is not a known-public convention. A
    # scalar with its own "x-public-allow" crosses raw only when it is
    # one of that allow list's members, and degrades to the generic
    # opaque substitute otherwise; every other scalar crosses unchanged
    # -- the pattern scanner and the known-value check are this
    # module's secondary defence for free text that does match a
    # node's own expected shape, behind the type check above.
    shape = _expected_shape(schema_node, path)
    if shape == "object":
        if not isinstance(value, dict):
            return _wrap_opaque_token(state.opaque(path, value), schema_node)
        return _walk_declared_object(value, schema_node, path, state, overrides)
    if shape == "array":
        if not isinstance(value, list):
            return _wrap_opaque_token(state.opaque(path, value), schema_node)
        items_schema = schema_node["items"]
        exported = [_walk(v, items_schema, f"{path}[{i}]", state, overrides) for i, v in enumerate(value)]
        # items' own x-public can be "drop": every element becomes
        # _DROP, which must not land in the published list -- an array
        # of "drop" is an empty array, not a list of unserializable
        # sentinels.
        return [v for v in exported if v is not _DROP]
    if shape == "open-dict":
        if not isinstance(value, dict):
            return _wrap_opaque_token(state.opaque(path, value), schema_node)
        allow_keys = schema_node.get("x-public-allow-keys")
        value_format = schema_node.get("x-public-value-format")
        key_transform = _KEY_TRANSFORMS.get(path)
        value_transform = _VALUE_TRANSFORMS.get(path)
        substitute_keys = path in _KEY_SUBSTITUTE_PATHS
        out = {}
        for k, v in value.items():
            if key_transform is not None:
                # No separate vocabulary to list for this dict's own
                # keys -- every one of them is an implementation name,
                # already governed by the ``impl`` field's own allow
                # list through ``_impl_substitute`` itself.
                new_key = key_transform(k, state, path)
            elif allow_keys is None or _allow_matches(k, allow_keys):
                new_key = k
            elif substitute_keys:
                # "KEY" (uppercase), never the literal placeholder text
                # "<key>": every real field name under this schema is
                # lowercase snake_case, so this suffix can never collide
                # with an actual nested field, and -- because it ends up
                # inside the published substitute's own token text below
                # -- it must never look like leftover template syntax to
                # a reader of the exported file.
                new_key = state.opaque(f"{path}.KEY", k)
            else:
                # An unlisted key with nothing else to fall back on is
                # dropped, never kept raw.
                continue
            if value_format is not None and not _VALUE_FORMAT_VALIDATORS[value_format](v):
                continue
            # The constant dict-level path, never ``f"{path}.{k}"``: ``k``
            # is the real, data-derived package/implementation name (for
            # example ``"acme"`` under ``toolchain.versions``), and a
            # value transform that itself opaques its own value (
            # ``_replace_version_local_part``) builds its token's own
            # text from the ``field`` string it is given -- passing a
            # per-key path there would put that real name straight into
            # the published token text, the one thing an opaque
            # substitute must never contain any part of. Each of this
            # module's own value transforms is itself responsible for
            # never returning ``v`` unchanged when ``v``'s own JSON type
            # is not the one it was written for (``_replace_version_
            # local_part`` opaques a non-string entry wholesale rather
            # than returning it raw; ``_substitute_predecessor_list``/
            # ``_impl_substitute`` already opaque anything that is not
            # an allow-listed implementation name or ``None``, whatever
            # its type).
            out[new_key] = v if value_transform is None else value_transform(v, state, path, k)
        return out
    # shape == "scalar". An object or array reaching a node whose own
    # rule was written for a scalar (an "x-public-allow" enum, the
    # ``impl``-family substitute, or no annotation at all) is replaced
    # outright, the same as every other shape mismatch above -- a dict
    # or list is never something "x-public-allow" or the pattern
    # scanner was ever meant to look inside.
    if isinstance(value, (dict, list)):
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    # An implementation-name field crosses through the one shared
    # substitute every such field agrees on, whatever its own dotted
    # path is (``impl`` itself, or ``window[0].impl`` -- both end in the
    # same basename), rather than through this field's own
    # ``x-public-allow`` (which the top-level ``impl`` field happens to
    # also carry, but ``window[].impl`` does not need its own copy of,
    # since it is never allowed to disagree with ``impl`` in the first
    # place).
    if path == "impl" or path.endswith(".impl"):
        return _impl_substitute(value, state, path)
    allow = schema_node.get("x-public-allow")
    if allow is not None and not _allow_matches(value, allow):
        return _wrap_opaque_token(state.opaque(path, value), schema_node)
    return value


def _device_identity(rec):
    """The one value that tells this record's GPU apart from another GPU
    of the same run (RFC #169 section 9): the GPU UUID when one was
    recorded, else the composite of replica, attempt and
    ``accelerator.index`` -- never ``accelerator.index`` alone, which
    would let two different GPUs that each happened to be index 0 in two
    different replicas of one run, with neither reporting a UUID, collide
    into a single run-local device index instead of two."""
    acc = rec.get("accelerator") or {}
    details = acc.get("details") or {}
    uuid = details.get("uuid")
    if uuid is not None:
        return uuid
    return (rec.get("replica"), rec.get("attempt"), acc.get("index"))


def _export_accelerator_details(details, new_index, state, scope=None):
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
    recursion, the safe default ``_walk`` applies everywhere else.

    ``None`` stays ``None``, the same as every other field in this
    module (``ExportState.opaque`` included): "not recorded" is not a
    value with anything to hide. The schema shipped today types
    ``accelerator.details`` strictly ``"object"`` (never ``"object"``/
    ``"null"``) and requires it, so ``record_mod.check`` already refuses
    a null value here before ``export_record`` ever reaches this
    function -- this guard is only for a future schema that loosens the
    type to allow null, or for a caller (a unit test among them) that
    calls this function directly, bypassing ``record_mod.check``
    entirely."""
    if details is None:
        return None
    node = record_mod.SCHEMA["properties"]["accelerator"]["properties"]["details"]
    # uuid's own type is string/null, not integer, so the index is
    # written as its string form -- the same required-schema-type
    # problem as the missing-required-field and bare-opaque-string
    # cases elsewhere in this module, just for an integer substitute
    # where a string was declared.
    new_uuid = None if new_index is None else str(new_index)
    overrides = {"accelerator.details.uuid": new_uuid}
    state.record_published("accelerator.details.uuid", details.get("uuid"), new_uuid, scope=scope)
    return _walk_declared_object(details, node, "accelerator.details", state, overrides)


_ARTIFACT_EXTENSIONS = (".nsys-rep", ".ncu-rep", ".ncu-repz", ".sqlite", ".json")


def _export_artifacts(artifacts, state, path="artifacts", scope=None):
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
    already has. ``scope`` (the caller's own already-published
    ``record_id``) is passed straight through to ``record_published``,
    so two different records that happen to write an artifact to the
    exact same relative path text never collide in ``mapping()``'s own
    table either."""
    items_schema = (record_mod.SCHEMA["properties"].get("artifacts") or {}).get("items") or {}
    out = []
    for i, art in enumerate(artifacts or []):
        if not isinstance(art, dict):
            continue
        raw_path = art.get("path") or ""
        _, ext = os.path.splitext(raw_path)
        new_path = f"artifact-{i}" + (ext if ext in _ARTIFACT_EXTENSIONS else "")
        field = f"{path}[{i}].path"
        overrides = {field: new_path}
        state.record_published(field, art.get("path"), new_path, scope=scope)
        out.append(_walk(art, items_schema, f"{path}[{i}]", state, overrides))
    return out


# Every output name accuracy.py's own gemm()/attention() ever write into
# one record's accuracy.outputs ("c" for gemm's forward result; "o" for
# attention's forward result; "dq"/"dk"/"dv" for attention's backward
# pass) -- test_export.py checks this set stays in sync with accuracy.py.
_ACCURACY_OUTPUT_NAMES = frozenset({"c", "o", "dq", "dk", "dv"})
# Every numeric key _Collector.finish()'s own entry = acc.result() ever
# writes directly into one output's own entry (accuracy.py).
_ACCURACY_NUMERIC_KEYS = ("max_abs", "mean_abs", "nonfinite", "elements", "ref_abs_max")
# Every numeric key accuracy.py's own entry["ref_rounding"] ever holds.
_ACCURACY_ROUNDING_NUMERIC_KEYS = ("max_abs", "mean_abs")

# Every key name _export_accuracy_outputs itself always writes, at either
# level of accuracy.outputs' own two-deep nesting (an output name such as
# "max_abs", or one of its own fixed children) -- this field has no
# declared ``properties`` of its own at all (free-form per implementation,
# "x-public: replace" as a whole), so ``_find_known_values`` has no
# schema-declared property name to exempt these through the way it
# already exempts a real schema field name; these are this module's own
# code-level vocabulary instead, just as fixed and just as safe. Checked
# by ``_governed_safe`` for the *auto-collected* bucket only, the same
# scope every other code-level exemption there is limited to -- an
# operator's own ``--deny-file`` term matching one of these words exactly
# is still reported, the same as it would be for a real schema property
# name.
_ACCURACY_FIXED_KEY_NAMES = (_ACCURACY_OUTPUT_NAMES | frozenset(_ACCURACY_NUMERIC_KEYS)
                              | frozenset(_ACCURACY_ROUNDING_NUMERIC_KEYS) | frozenset({"ref_rounding", "error"}))


def _export_accuracy_outputs(outputs, state):
    """``accuracy.outputs`` (``x-public: "replace"`` as a whole, the same
    as ``accelerator.details``/``artifacts``): wholesale-opaquing it the
    generic "replace" way this schema's own annotation alone would get it
    throws away every numeric comparison result a reviewer needs to judge
    whether an implementation is actually correct, with no way back --
    so this function, not the generic substitute, is what actually keeps
    ``accuracy.outputs`` useful after export: it opaques only the output
    name itself when that name is not one of this module's own known
    operators, and keeps every numeric comparison result underneath it
    unchanged. An output name
    outside ``_ACCURACY_OUTPUT_NAMES`` gets a per-export-consistent
    substitute instead of being dropped outright (two records whose real
    output names genuinely differed must still differ after export, the
    same "never merge what was different" requirement every other
    substitute in this module meets); each entry then keeps only its own
    known-numeric children, each checked to actually be a JSON number (or
    ``None``) before crossing raw -- never a string or any other type,
    whatever key it sits under -- plus its own ``ref_rounding`` object's
    two numeric children the same way, and reduces an ``error`` child
    (not written by any op today, but the same shared convention
    ``_replacer_for`` already matches everywhere else in this schema)
    through ``exception_type_only`` the same as every other error-shaped
    field. This stays an export-only function, not a declared schema
    shape for ``accuracy.outputs``' own children: record.check already
    accepts any per-op shape here (free-form per implementation), and
    this module's own code has no ``additionalProperties``-as-schema
    support at all, since no shipped schema needs it -- adding a new use
    of it here just to cover this one field would leave every per-op
    value ungoverned the same way a plain open dict does, with none of
    the per-key numeric checks above.

    A non-finite float (``NaN``/``inf``/``-inf``) is silently dropped,
    the same as any other disallowed shape, rather than kept raw: this
    free-form field is read straight from ``json.loads`` on an
    operator-supplied input, which happily parses the non-standard
    tokens ``NaN``/``Infinity``/``-Infinity`` into exactly these Python
    floats, and the later ``json.dumps(..., allow_nan=False)`` that
    writes ``--out`` refuses them outright -- keeping one here would let
    the refusal happen mid-write, after some earlier lines of the batch
    may already be flushed to disk, instead of before any output exists
    at all. An ordinary finite float (including one with no significant
    fractional digits) is unaffected."""
    if not isinstance(outputs, dict):
        return {}

    def _finite_numeric_or_none(v):
        if v is None:
            return True
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        return not isinstance(v, float) or math.isfinite(v)

    out = {}
    for name, entry in outputs.items():
        pub_name = name if name in _ACCURACY_OUTPUT_NAMES else state.opaque("accuracy.outputs", name)
        if not isinstance(entry, dict):
            continue
        pub_entry = {}
        for key in _ACCURACY_NUMERIC_KEYS:
            if key not in entry:
                continue
            v = entry[key]
            if _finite_numeric_or_none(v):
                pub_entry[key] = v
        rounding = entry.get("ref_rounding")
        if isinstance(rounding, dict):
            pub_rounding = {}
            for key in _ACCURACY_ROUNDING_NUMERIC_KEYS:
                if key not in rounding:
                    continue
                v = rounding[key]
                if _finite_numeric_or_none(v):
                    pub_rounding[key] = v
            if pub_rounding:
                pub_entry["ref_rounding"] = pub_rounding
        if "error" in entry:
            pub_entry["error"] = exception_type_only(entry["error"])
        out[pub_name] = pub_entry
    return out


def _sequence_number(record_id):
    """The trailing ``<n>`` of a ``<run_id>/<replica>/<attempt>/<n>``
    ``record_id`` (RFC #169 section 4); never itself replaced -- a bare
    0-based sequence number carries no internal information. Raises
    ``ValueError`` when it is not one, rather than keeping a non-integer
    tail as a literal string and silently producing a malformed exported
    ``record_id``."""
    tail = (record_id or "").rsplit("/", 1)[-1]
    return int(tail)


def _parse_record_id(record_id, reveal=False):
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
    ``n`` is not a non-negative integer -- the raw ``record_id`` (a real
    identity, built from ``run_id``/``replica``/``attempt``) is in that
    message only when ``reveal`` is true, the same as every other
    identity-revealing message in this module."""
    parts = (record_id or "").rsplit("/", 3)
    if len(parts) != 4:
        if reveal:
            raise ValueError(f"record_id {record_id!r} is not <run_id>/<replica>/<attempt>/<n>")
        raise ValueError("record_id is not <run_id>/<replica>/<attempt>/<n> (pass --show-secrets to see the value)")
    run_id, replica, attempt, n = parts
    if replica == "None":
        replica = None
    else:
        try:
            replica = int(replica)
        except ValueError:
            if reveal:
                raise ValueError(f"record_id {record_id!r} has a non-integer, non-null replica {replica!r}")
            raise ValueError("record_id has a non-integer, non-null replica (pass --show-secrets to see the value)")
    try:
        n = int(n)
    except ValueError:
        if reveal:
            raise ValueError(f"record_id {record_id!r} has a non-integer sequence number {n!r}")
        raise ValueError("record_id has a non-integer sequence number (pass --show-secrets to see the value)")
    if n < 0:
        if reveal:
            raise ValueError(f"record_id {record_id!r} has a negative sequence number {n!r}")
        raise ValueError("record_id has a negative sequence number (pass --show-secrets to see the value)")
    return run_id, replica, attempt, n


def _check_record_id_agrees(rec, reveal=False):
    """Refuses (``record_mod.InvalidRecord``) a record whose own
    ``record_id`` does not actually agree with its own ``run_id``,
    ``replica`` and ``attempt`` fields:
    ``record_mod.validate`` checks that each of these fields is
    individually well-formed, but never that ``record_id`` -- a string
    this module parses apart to decide the exported identity -- was
    actually built from the very same values sitting next to it on the
    same record, which a hand-edited or migrated record could disagree
    with. ``reveal`` matches every other identity-revealing message in
    this module (``PublicExportLeak``'s own): the raw ``run_id``/
    ``replica``/``attempt``/``record_id`` values are real identities,
    never printed in this exception's own message unless an operator
    explicitly asked for them with ``--show-secrets``."""
    run_id, replica, attempt, _n = _parse_record_id(rec.get("record_id"), reveal)
    if (run_id, replica, attempt) != (rec.get("run_id"), rec.get("replica"), rec.get("attempt")):
        if reveal:
            raise record_mod.InvalidRecord(
                f"record_id {rec.get('record_id')!r} does not match this record's own run_id "
                f"{rec.get('run_id')!r}, replica {rec.get('replica')!r} and attempt {rec.get('attempt')!r}")
        raise record_mod.InvalidRecord(
            "this record's record_id does not match its own run_id/replica/attempt fields "
            "(pass --show-secrets to see the values)")


def export_record(rec, state, batch_known=(), extra_known=(), reveal=False):
    """``rec`` (an ``accelbench/v1alpha1`` record) scrubbed for publishing
    (RFC #169 section 9). Raises ``UnknownSchemaVersion`` when
    ``rec["schema_version"]["major"]`` is not the one major version this
    module's ``x-public`` annotations were read from; ``record_mod.
    InvalidRecord`` when ``rec`` is not a valid record to begin with
    (validate before scrubbing, not after) or its ``record_id`` does not
    agree with its own identity fields; and ``PublicExportLeak`` when the
    result still looks internal somewhere (the safety net below,
    independent of every field's own annotation). ``batch_known``/
    ``extra_known``/``reveal`` are passed straight through to
    ``_check_no_leaks`` -- see its own docstring for the difference
    between the two known-value buckets. ``reveal`` also gates every
    identity-revealing message this function itself can raise
    (``UnknownSchemaVersion``'s own, and ``_check_record_id_agrees``'s):
    none of them print a raw ``record_id``/``run_id``/``replica``/
    ``attempt`` unless an operator explicitly asked for them with
    ``--show-secrets``, the same as ``PublicExportLeak``'s own message."""
    schema_version = rec.get("schema_version")
    # A malformed, non-dict-but-truthy schema_version (a hand-edited
    # record's own "1" in place of {"major": 1, ...}) must still reach
    # the clean UnknownSchemaVersion below, not crash here with
    # AttributeError on ``.get`` -- ``"1" or {}`` would otherwise
    # evaluate to the string itself, which has no ``.get`` method, and
    # record_mod.check(rec) (the actual shape validator) has not run
    # yet at this point.
    major = schema_version.get("major") if isinstance(schema_version, dict) else None
    if major != record_mod.SCHEMA_VERSION["major"]:
        if reveal:
            raise UnknownSchemaVersion(
                f"record {rec.get('record_id')!r} has schema_version.major {major!r}; this export only "
                f"knows major {record_mod.SCHEMA_VERSION['major']!r} (RFC #169 section 9: refuse rather "
                "than guess how an unknown shape should be scrubbed)")
        raise UnknownSchemaVersion(
            "this record's schema_version.major does not match the one major version this export "
            f"knows ({record_mod.SCHEMA_VERSION['major']!r}) (RFC #169 section 9: refuse rather than "
            "guess how an unknown shape should be scrubbed; pass --show-secrets to see the value)")
    record_mod.check(rec, reveal)
    _check_record_id_agrees(rec, reveal)
    new_run_id = state.opaque("run_id", rec.get("run_id"))
    new_attempt = state.opaque("attempt", rec.get("attempt"))
    new_index = state.run_local_index(new_run_id, "device", _device_identity(rec))
    new_replica = state.run_local_index(new_run_id, "replica", rec.get("replica"))
    new_record_id = ids.record_id(new_run_id, new_replica, new_attempt, _sequence_number(rec.get("record_id")))
    # record_id itself is never substituted on its own (it is rebuilt
    # from the already-replaced run_id/replica/attempt, RFC #169 section
    # 9), so it never goes through state.opaque and would otherwise never
    # be registered as this export's own generated text at all -- the
    # known-value check would then find "run_id"/"attempt" (both real
    # words inside new_record_id's own rebuilt text) sitting there
    # whenever a dropped "data" dict elsewhere in the batch happens to
    # hold a key literally named "run_id" or "attempt", and wrongly
    # refuse the whole export. Registering it here, the same way opaque()
    # registers its own tokens, makes _check_no_leaks treat this exact
    # value as self-generated instead.
    state.record_published("record_id", rec.get("record_id"), new_record_id)
    # new_record_id is itself the record's own already-published
    # identity -- using it (rather than the raw run_id/replica pair) as
    # record_published's own scope keeps mapping()'s own keys traceable
    # back to a real published record, never to an unpublished,
    # pre-substitution value.
    state.record_published("replica", rec.get("replica"), new_replica, scope=new_record_id)
    state.record_published("accelerator.index", (rec.get("accelerator") or {}).get("index"), new_index,
                            scope=new_record_id)
    overrides = {
        "run_id": new_run_id,
        "attempt": new_attempt,
        "replica": new_replica,
        "record_id": new_record_id,
        "accelerator.index": new_index,
        "accelerator.details": _export_accelerator_details((rec.get("accelerator") or {}).get("details"),
                                                             new_index, state, scope=new_record_id),
        "artifacts": _export_artifacts(rec.get("artifacts"), state, scope=new_record_id),
        "accuracy.outputs": _export_accuracy_outputs((rec.get("accuracy") or {}).get("outputs"), state),
    }
    exported = _walk(rec, record_mod.SCHEMA, "", state, overrides)
    exported = _restore_required_drops(exported, record_mod.SCHEMA)
    return _check_no_leaks(rec, exported, record_mod.SCHEMA, state, batch_known, extra_known, reveal)


def _check_derived(obj, reveal=False):
    """Structural check of a ``derived/`` envelope before scrubbing (the
    ``derived/`` counterpart of ``record_mod.check``): ``record_mod.
    _walk`` -- the same generic type/const/enum/pattern/required/
    properties/additionalProperties walk ``record_mod.
    validate_against_schema`` itself uses -- run directly against
    ``DERIVED_SCHEMA``, rather than a second, hand-written description of
    its shape. Raises ``InvalidDerivedFile`` (not ``UnknownSchemaVersion``,
    which is only for the wrong schema identifier/major version -- this
    is for input that already claims to be ``DERIVED_SCHEMA_ID`` but does
    not actually conform to it). ``reveal`` is ``record_mod._walk``'s own
    -- see its docstring -- and defaults to false here, the export-side
    default, unlike that function's own default of true."""
    if not isinstance(obj, dict):
        raise InvalidDerivedFile("derived file is not a JSON object")
    problems = []
    record_mod._walk(obj, DERIVED_SCHEMA, "", problems, reveal=reveal)  # noqa: SLF001
    if problems:
        raise InvalidDerivedFile("; ".join(problems))


def export_derived(obj, state, batch_known=(), extra_known=(), reveal=False):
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
    ``export_record``. ``batch_known``/``extra_known``/``reveal`` are
    passed straight through to ``_check_no_leaks``, the same as
    ``export_record``'s own."""
    if not isinstance(obj, dict) or obj.get("schema") != DERIVED_SCHEMA_ID:
        schema_value = obj.get("schema") if isinstance(obj, dict) else None
        if reveal:
            raise UnknownSchemaVersion(
                f"derived file has schema {schema_value!r}; this export only knows "
                f"{DERIVED_SCHEMA_ID!r} (RFC #169 section 9: refuse rather than guess how an unknown "
                "shape should be scrubbed)")
        raise UnknownSchemaVersion(
            "derived file does not have this export's one known schema (pass --show-secrets to see "
            "the value)")
    _check_derived(obj, reveal)
    run_id, replica, attempt, n = _parse_record_id(obj.get("record_id"), reveal)
    new_run_id = state.opaque("run_id", run_id)
    new_attempt = state.opaque("attempt", attempt)
    new_replica = state.run_local_index(new_run_id, "replica", replica)
    new_record_id = ids.record_id(new_run_id, new_replica, new_attempt, n)
    # Registered as generated text for the same reason export_record's
    # own call is: record_id never goes through state.opaque, so without
    # this it would never be recognised as self-generated, and a
    # derived/ envelope's own dropped "data" dict holding a key literally
    # named "run_id" or "attempt" would make the known-value check wrongly
    # refuse this record_id for containing those same words.
    state.record_published("record_id", obj.get("record_id"), new_record_id)
    state.record_published("replica", replica, new_replica, scope=new_record_id)
    overrides = {"record_id": new_record_id}
    exported = _walk(obj, DERIVED_SCHEMA, "", state, overrides)
    exported = _restore_required_drops(exported, DERIVED_SCHEMA)
    return _check_no_leaks(obj, exported, DERIVED_SCHEMA, state, batch_known, extra_known, reveal)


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
