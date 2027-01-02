"""Suites (RFC #169 section 13 step 4): the shape tables ``shapes.py`` used
to keep as inline Python literals, moved into versioned data files under
``kernel_bench/suites/``, one file per (op, table) pair, checked two ways:
the field-level shape against ``kernel_bench/schemas/suite-v1alpha1.json``
the same way ``record.py`` validates a result record (``record._walk``,
not a second hand-written checker), and the op-conditional rules ``_walk``
cannot express -- below.

A suite file cannot name a library path (RFC #169 section 13 step 6's
rule): the schema has ``additionalProperties: false`` everywhere and no
property for one, so this is structural -- there is no key to put a path
in, not a value that happens to be rejected when someone tries.

This module does not import ``shapes``: ``shapes.py`` imports this module
(at its own import time) and passes its own ``GemmShape``/``AttentionShape``
classes in, so the shape of a row stays owned by ``shapes.py``, the same as
before this file existed.

The schema is package data, read with ``importlib.resources`` (the same
``kernel_bench.schemas`` package ``record.py`` reads from) rather than a
filesystem path built from ``__file__``, so
it is present wherever ``kernel_bench`` is importable -- a Docker image
that copies only ``kernel_bench/``, a wheel, or a different working
directory (``tests/unit/test_schema_packaging.py``)."""

import glob
import hashlib
import json
import os
from importlib import resources

from . import ids, record

_SUITES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suites")
_SCHEMA_PACKAGE = "kernel_bench.schemas"
_SCHEMA_NAME = "suite-v1alpha1.json"

# A directory of extra suite files outside the package, same idea and
# same naming convention as third_party.directory()'s
# KERNEL_BENCH_THIRD_PARTY. os.pathsep-joined, so more than one extra
# directory can be given (a shared "house" suite plus a one-off scratch
# directory, say), same convention as PATH/PYTHONPATH.
ENV_EXTRA_SUITES = "KERNEL_BENCH_EXTRA_SUITES"

# A table name can never be one of these: "all" (kernel_bench.shapes.resolve
# reserves it for "every table of this op") or "custom" (shapes.py gives
# every row built from an explicit --shapes MxNxK/BxHxSxD token this exact
# table name, in _explicit() -- a suite file that also used "custom" as its
# own table name would have its rows silently attributed to, and its
# "source" field recorded as, whatever shape.py's own explicit-shape
# constant says, since shape_record/provenance both key off the table name
# alone and cannot tell "a suite file named its table custom" apart from
# "this row came from an explicit token"). A row's own ID can never collide
# with either reserved name either: shapes.resolve looks a token up as a
# table name before a row ID, so a row ID matching one would be silently
# unreachable by itself. (A row ID colliding with some other, real table
# name is a separate check, _check_cross_file_ids below, since that can
# only be caught once every file of the op has been loaded, not from one
# file alone.)
RESERVED_TABLE_NAMES = frozenset({"all", "custom"})

# One row definition per op: the dimension fields each op's rows use and
# must not mix with another op's. "D" (head dimension) is shared between
# attention and paged_attention on purpose -- both are "one number per
# head", the same concept under the same name -- everything else is
# disjoint.
_DIMS_BY_OP = {
    "gemm": ("M", "N", "K"),
    "attention": ("B", "H", "S_q", "S_kv", "D"),
    "paged_attention": ("num_sequences", "q_heads", "kv_heads", "D", "block_size"),
}

# Every dimension key that belongs to at least one op, and which op(s)
# claim it -- built from _DIMS_BY_OP itself so adding a fourth op's own
# dims here is the only edit a row-foreign-dimension check ever needs.
_ALL_DIM_KEYS = frozenset(k for dims in _DIMS_BY_OP.values() for k in dims)


def _owner_ops(key):
    return sorted(op for op, dims in _DIMS_BY_OP.items() if key in dims)

# table_names/"--shapes all" lists the paper's own tables first, since
# they are the canonical reference (the TLX paper's own numbered
# shapes), then extra (deliberately outside the paper's tables), then
# smoke (small, for any GPU) -- a fixed reading order a caller or a
# report can rely on, not an accident of whichever table name sorts
# first alphabetically ("extra" < "paper" < "smoke" would otherwise put
# the paper's own tables in the middle). Any table name not in this list
# (a new suite file a future change adds) sorts after all three of
# these, alphabetically among themselves.
_TABLE_ORDER_PRIORITY = {"paper": 0, "extra": 1, "smoke": 2}


def _load_schema(name=_SCHEMA_NAME, package=_SCHEMA_PACKAGE):
    data = resources.files(package).joinpath(name).read_text(encoding="utf-8")
    return json.loads(data)


SCHEMA = _load_schema()


class SuiteError(ValueError):
    """A suite file does not match ``kernel_bench/schemas/suite-v1alpha1.json``, fails
    one of the op-conditional rules this module checks itself, or two
    suite files claim the same (op, table) or the same table name."""


def _sha256_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def _check_row(path, op, row):
    """The rules ``record._walk`` has no keyword for: a row has exactly
    the dimension fields its own op uses, not the other op's and not the
    bare minimum the field-level schema alone would still accept (a gemm
    row with only ``M`` and ``N`` passes the schema -- each field is
    individually optional there, see its own docstring -- but must fail
    here, before ``shapes.py`` ever imports it and gets a bare
    ``KeyError`` instead); phase and causal must both resolve to a real
    value or both be absent/null, not just both be present as keys; and a
    valid ``origin.run_id`` is Pod-label safe, checked now rather than the
    first time a case using it runs."""
    rid = row["id"]
    own_dims = _DIMS_BY_OP[op]
    missing = [d for d in own_dims if d not in row]
    if missing:
        raise SuiteError(f"{path}: row {rid!r}: missing {op} dimension(s) {missing} (needs all of {own_dims})")
    foreign = sorted(k for k in row if k in _ALL_DIM_KEYS and k not in own_dims)
    if foreign:
        owners = sorted({o for k in foreign for o in _owner_ops(k) if o != op})
        raise SuiteError(f"{path}: row {rid!r}: {op} row has {'/'.join(owners)} "
                         f"dimension(s) {foreign}, which this op does not use")
    if op == "gemm" and ("phase" in row or "causal" in row):
        raise SuiteError(f"{path}: row {rid!r}: gemm row has 'phase' or 'causal', which only attention uses")
    if op == "attention":
        # Compare the *value* each key resolves to, not just whether the
        # key is present: "phase": null, "causal": true (the key is
        # present either way) would otherwise leave phase silently at
        # None; "phase":"fwd", "causal": null is the same failure from
        # the other side.
        phase_given = row.get("phase") is not None
        causal_given = row.get("causal") is not None
        if phase_given != causal_given:
            raise SuiteError(f"{path}: row {rid!r}: 'phase' and 'causal' must both have a real value or both "
                             "be left out/null (a row with only one would silently keep the missing one at "
                             "None, or have it overwritten by the command line)")
        if "sliding_window" in row or "q_lens" in row or "kv_lens" in row:
            raise SuiteError(f"{path}: row {rid!r}: attention row has 'sliding_window'/'q_lens'/'kv_lens', "
                             "which only paged_attention uses")
    if op == "gemm" and ("sliding_window" in row or "q_lens" in row or "kv_lens" in row):
        raise SuiteError(f"{path}: row {rid!r}: gemm row has 'sliding_window'/'q_lens'/'kv_lens', "
                         "which only paged_attention uses")
    if op == "paged_attention":
        _check_paged_attention_row(path, row)
    origin = row.get("origin")
    run_id = origin.get("run_id") if origin else None
    if run_id is not None:
        try:
            ids.validate_run_id(run_id)
        except ids.RunIdentityError as e:
            raise SuiteError(f"{path}: row {rid!r}: origin.run_id: {e}") from e


def _check_paged_attention_row(path, row):
    """The rules specific to a ``paged_attention`` row (Issue #184), none
    of which the field-level schema (``suite-v1alpha1.json``) can express
    on its own: ``causal`` is required (unlike attention, where it is
    optional and tied to ``phase``: a paged case has no ``phase`` at all,
    so there is no pairing rule to apply, but the kernel still needs to
    know one way or the other); ``q_lens``/``kv_lens`` are required,
    the same length as each other and as ``num_sequences``, and every
    entry is a positive integer with ``kv_lens[i] >= q_lens[i]`` (a
    sequence's KV length is its own new tokens plus every earlier one,
    so it can never be shorter than the new tokens alone); ``kv_heads``
    must evenly divide ``q_heads`` and be no larger than it (GQA: a group
    of query heads shares one KV head, so a remainder or a KV head count
    larger than the query head count describes no real grouping);
    ``sliding_window``, when given and not null, is a positive integer."""
    rid = row["id"]
    if not isinstance(row.get("causal"), bool):
        raise SuiteError(f"{path}: row {rid!r}: paged_attention row needs 'causal' (true or false), "
                         "it has no 'phase'-pairing rule to fall back on the way attention does")
    sliding_window = row.get("sliding_window")
    if sliding_window is not None and (not isinstance(sliding_window, int) or isinstance(sliding_window, bool)
                                        or sliding_window < 1):
        raise SuiteError(f"{path}: row {rid!r}: 'sliding_window' must be a positive integer or null, "
                         f"got {sliding_window!r}")
    q_heads, kv_heads = row.get("q_heads"), row.get("kv_heads")
    if isinstance(q_heads, int) and isinstance(kv_heads, int) and kv_heads > 0:
        if kv_heads > q_heads or q_heads % kv_heads:
            raise SuiteError(f"{path}: row {rid!r}: kv_heads ({kv_heads}) must divide q_heads ({q_heads}) "
                             "and be no larger than it (GQA: a group of query heads shares one KV head)")
    num_sequences = row.get("num_sequences")
    for name in ("q_lens", "kv_lens"):
        lengths = row.get(name)
        if not isinstance(lengths, list) or not lengths:
            raise SuiteError(f"{path}: row {rid!r}: paged_attention row needs a non-empty '{name}' list")
        if isinstance(num_sequences, int) and len(lengths) != num_sequences:
            raise SuiteError(f"{path}: row {rid!r}: '{name}' has {len(lengths)} entries, "
                             f"num_sequences is {num_sequences}")
        for n in lengths:
            if not isinstance(n, int) or isinstance(n, bool) or n < 1:
                raise SuiteError(f"{path}: row {rid!r}: every '{name}' entry must be a positive integer, "
                                 f"got {n!r}")
    q_lens, kv_lens = row.get("q_lens"), row.get("kv_lens")
    if isinstance(q_lens, list) and isinstance(kv_lens, list) and len(q_lens) == len(kv_lens):
        short = [i for i, (q, kv) in enumerate(zip(q_lens, kv_lens)) if kv < q]
        if short:
            raise SuiteError(f"{path}: row {rid!r}: kv_lens must be >= q_lens at every sequence index "
                             f"(a sequence's KV length is its own new tokens plus every earlier one); "
                             f"violated at index/indices {short}")


def _check_rows(path, op, table, rows):
    if not rows:
        raise SuiteError(f"{path}: 'rows' is empty")
    if table in RESERVED_TABLE_NAMES:
        raise SuiteError(f"{path}: table {table!r} is reserved (see RESERVED_TABLE_NAMES's own comment)")
    seen = {}
    for row in rows:
        _check_row(path, op, row)
        key = row["id"].lower()
        if key in seen:
            raise SuiteError(f"{path}: row id {row['id']!r} is already used by {seen[key]!r} in this file "
                             "(row IDs are matched case-insensitively, kernel_bench.shapes.resolve)")
        if key in RESERVED_TABLE_NAMES:
            raise SuiteError(f"{path}: row id {row['id']!r} collides with a reserved table name {key!r}")
        seen[key] = row["id"]


def _read(path):
    # Every way reading or decoding this one file can fail becomes a
    # SuiteError naming the path, the same as a schema/row-rule failure
    # does -- an unreadable file (permissions, a dangling symlink) used
    # to raise a bare OSError with no SuiteError wrapper at all, and
    # invalid UTF-8 raised UnicodeDecodeError, whose own message never
    # names which file it was (json.loads(bytes) decodes the bytes
    # itself before parsing).
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise SuiteError(f"{path}: cannot read this file: {e}") from e
    try:
        data = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise SuiteError(f"{path}: not valid JSON: {e}") from e
    problems = []
    record._walk(data, SCHEMA, os.path.basename(path), problems)
    if problems:
        raise SuiteError(f"{path}: " + "; ".join(problems))
    _check_rows(path, data["op"], data["table"], data["rows"])
    # The digest of the file's own bytes (text
    # mode normalizes CRLF to LF on read, so hashing the decoded text could
    # disagree with ``sha256sum`` on the file a reader actually has).
    return data, _sha256_bytes(raw)


def _extra_suite_dirs():
    """Every directory named by ``KERNEL_BENCH_EXTRA_SUITES``
    (``os.pathsep``-joined), in the order given, skipping blank entries."""
    raw = os.environ.get(ENV_EXTRA_SUITES, "")
    return [d for d in raw.split(os.pathsep) if d]


def _files():
    """Every suite file, in a fixed (sorted by path) order within the
    package's own ``_SUITES_DIR`` and then within each extra directory in
    turn: the data decides which (op, table) pairs exist, not a list of
    filenames kept here too. An extra
    directory redefining an (op, table) the package already ships, or
    that a second extra directory also defines, is caught the same way
    two package files would be -- ``_load_all``'s own duplicate check, not
    a special case here.

    The package's own files are checked on their own, before any extra
    directory is even looked at: a packaging mistake that drops
    ``kernel_bench/suites/*.json`` (a Dockerfile ``COPY`` that misses the
    directory, a wheel build that excludes non-``.py`` data) must still be
    caught even when ``KERNEL_BENCH_EXTRA_SUITES`` happens to supply a
    file for the one table a caller is about to ask for -- combining the
    two lists before checking for "any files at all" let an extra
    directory silently stand in for the whole package, with every other
    table (``paper``, say) gone and no error naming why. Each extra
    directory is checked the same way: a typo'd path
    (``KERNEL_BENCH_EXTRA_SUITES=/typo``) or an existing but empty
    directory must raise, naming the path, rather than glob returning
    nothing and the caller only ever seeing "unknown shape" with nothing
    to blame."""
    package_files = sorted(glob.glob(os.path.join(_SUITES_DIR, "*.json")))
    if not package_files:
        raise SuiteError(f"no suite files found under {_SUITES_DIR!r}")
    out = list(package_files)
    for extra_dir in _extra_suite_dirs():
        if not os.path.isdir(extra_dir):
            raise SuiteError(
                f"{ENV_EXTRA_SUITES} names {extra_dir!r}, which is not a directory (check the path)")
        extra_files = sorted(glob.glob(os.path.join(extra_dir, "*.json")))
        if not extra_files:
            raise SuiteError(f"{ENV_EXTRA_SUITES} names {extra_dir!r}, which has no *.json suite file in it")
        out.extend(extra_files)
    return out


_LOADED = None  # {(op, table): (data, sha256_hex, path)}; built once.


def _check_cross_file_ids(loaded):
    """Checks that span more than one file, so they cannot live in
    ``_check_row``/``_check_rows`` (each of those only ever sees one
    file's own rows).

    A row ID must not equal any table name of its own op, in *any* file of
    that op, not only its own: ``kernel_bench.shapes.resolve`` looks a
    token up as a table name before a row ID, so a row ID that happens to
    match one -- even a table defined in a different file -- would be
    reachable only as "every row of that table", never as itself. And a
    row ID must not repeat across two files of the same op: whichever
    file's row the caller meant, the other file's row of the same ID
    would silently answer instead, depending on load order."""
    table_names_by_op = {}
    for op, table in loaded:
        table_names_by_op.setdefault(op, set()).add(table.lower())
    seen_by_op = {}  # op -> {row_id.lower(): (path, table)}
    for (op, table), (data, _digest, path) in loaded.items():
        seen = seen_by_op.setdefault(op, {})
        for row in data["rows"]:
            key = row["id"].lower()
            if key in table_names_by_op.get(op, ()):
                raise SuiteError(f"{path}: row id {row['id']!r} collides with a table name of op {op!r} "
                                 "(kernel_bench.shapes.resolve would select that whole table, never reach "
                                 "this row by its own ID)")
            prev = seen.get(key)
            if prev is not None:
                prev_path, prev_table = prev
                raise SuiteError(f"{path}: row id {row['id']!r} in table {table!r} is already used by table "
                                 f"{prev_table!r} in {prev_path!r} (row IDs must be unique within one op, "
                                 "across every suite file of that op, not only within one file)")
            seen[key] = (path, table)


def _load_all():
    global _LOADED
    if _LOADED is not None:
        return _LOADED
    files = _files()  # raises SuiteError itself when the package or an extra directory has none
    loaded = {}
    for path in files:
        data, digest = _read(path)
        key = (data["op"], data["table"])
        if key in loaded:
            raise SuiteError(f"{path}: duplicate suite for op={data['op']!r} table={data['table']!r} "
                             f"(already loaded from {loaded[key][2]})")
        loaded[key] = (data, digest, path)
    _check_cross_file_ids(loaded)
    _LOADED = loaded
    return loaded


def table_names(op):
    """Every table name a suite file defines for ``op``, derived from the
    loaded files themselves, not from a second, hand-kept tuple elsewhere
    that a new suite file's own table name could be left out of, making
    ``--shapes <new table>`` fail even though the file loaded and
    validated fine. Ordered ``paper``, ``extra``, ``smoke`` (see
    ``_TABLE_ORDER_PRIORITY`` above), not plain alphabetical sorting,
    which puts ``extra`` before ``paper`` -- the wrong order for a reader
    expecting the paper's own tables listed first."""
    names = (table for (op_, table) in _load_all() if op_ == op)
    return tuple(sorted(names, key=lambda t: (_TABLE_ORDER_PRIORITY.get(t, len(_TABLE_ORDER_PRIORITY)), t)))


def gemm_tables(gemm_shape):
    """``{table_name: [gemm_shape(...), ...]}`` for every gemm suite file,
    in the order its ``rows`` list gives. ``source`` is the file's own
    top-level ``source`` field (its citation, e.g. an arXiv id), the same
    for every row of one file -- not a per-row field, since a suite file
    is one (op, table) pair's citation, not a mix of several."""
    out = {}
    for (op, table), (data, _digest, _path) in _load_all().items():
        if op != "gemm":
            continue
        source = data.get("source")
        out[table] = [gemm_shape(row["id"], row["M"], row["N"], row["K"], table,
                                 origin=row.get("origin"), source=source)
                      for row in data["rows"]]
    return out


def attention_tables(attention_shape):
    """``{table_name: [attention_shape(...), ...]}`` for every attention
    suite file, in the order its ``rows`` list gives. ``source`` -- see
    ``gemm_tables``."""
    out = {}
    for (op, table), (data, _digest, _path) in _load_all().items():
        if op != "attention":
            continue
        source = data.get("source")
        out[table] = [attention_shape(row["id"], row["B"], row["H"], row["S_q"], row["S_kv"], row["D"], table,
                                      row.get("phase"), row.get("causal"), origin=row.get("origin"), source=source)
                      for row in data["rows"]]
    return out


def paged_attention_tables(paged_attention_shape):
    """``{table_name: [paged_attention_shape(...), ...]}`` for every
    ``paged_attention`` suite file, in the order its ``rows`` list gives
    (Issue #184). ``source`` -- see ``gemm_tables``. ``q_lens``/
    ``kv_lens`` are passed as tuples, not the suite file's own JSON
    lists: ``shapes.PagedAttentionShape`` must be hashable (see its own
    docstring), which a list field would break."""
    out = {}
    for (op, table), (data, _digest, _path) in _load_all().items():
        if op != "paged_attention":
            continue
        source = data.get("source")
        out[table] = [
            paged_attention_shape(
                row["id"], row["num_sequences"], row["q_heads"], row["kv_heads"], row["D"], row["block_size"],
                row["causal"], row.get("sliding_window"), tuple(row["q_lens"]), tuple(row["kv_lens"]), table,
                origin=row.get("origin"), source=source)
            for row in data["rows"]]
    return out


def provenance(op, table):
    """``{"name": ..., "sha256": ...}`` for a result record's own ``suite``
    field (RFC #169 sections 4 and 14): which suite file this case's shape
    came from, and its content hash, so a later edit to the file is
    visible on every record made from it. ``None`` for a shape that did
    not come from a suite file (an explicit MxNxK/BxHxSxD token, or a
    table no suite file here defines)."""
    if op is None or table is None:
        return None
    entry = _load_all().get((op, table))
    if entry is None:
        return None
    _data, digest, path = entry
    return {"name": os.path.basename(path), "sha256": digest}
