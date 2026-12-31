"""Suites (RFC #169 section 13 step 4): the shape tables ``shapes.py`` used
to keep as inline Python literals, moved into versioned data files under
``kernel_bench/suites/``, one file per (op, table) pair, checked two ways:
the field-level shape against ``kernel_bench/schemas/suite-v1alpha1.json``
the same way ``record.py`` validates a result record (``record._walk``,
not a second hand-written checker), and the op-conditional rules ``_walk``
cannot express -- below (review finding 6, round 1).

A suite file cannot name a library path (RFC #169 section 13 step 6's
rule): the schema has ``additionalProperties: false`` everywhere and no
property for one, so this is structural -- there is no key to put a path
in, not a value that happens to be rejected when someone tries.

This module does not import ``shapes``: ``shapes.py`` imports this module
(at its own import time) and passes its own ``GemmShape``/``AttentionShape``
classes in, so the shape of a row stays owned by ``shapes.py``, the same as
before this file existed.

The schema is package data, read with ``importlib.resources`` (the same
``kernel_bench.schemas`` package ``record.py`` reads from, round 3's
packaging fix) rather than a filesystem path built from ``__file__``, so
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

# Review finding 17, round 2 (second strict round; raised and unanswered in
# round 1): a directory of extra suite files outside the package, same
# idea and same naming convention as third_party.directory()'s
# KERNEL_BENCH_THIRD_PARTY. os.pathsep-joined, so more than one extra
# directory can be given (a shared "house" suite plus a one-off scratch
# directory, say), same convention as PATH/PYTHONPATH.
ENV_EXTRA_SUITES = "KERNEL_BENCH_EXTRA_SUITES"

# A table name can never be "all" (kernel_bench.shapes.resolve reserves it
# for "every table of this op"), and a row's own ID can never collide with
# the reserved name "all" itself (review finding 12, round 1): shapes.resolve
# looks a token up as a table name before a row ID, so a row ID matching
# one would be silently unreachable by itself. (A row ID colliding with
# some other, real table name is a separate check, _check_cross_file_ids
# below -- review finding 8, round 2, since that can only be caught once
# every file of the op has been loaded, not from one file alone.)
RESERVED_TABLE_NAME = "all"

# One row definition per op (review finding 6, round 1): the dimension
# fields each op's rows use and must not mix with the other op's.
_DIMS_BY_OP = {
    "gemm": ("M", "N", "K"),
    "attention": ("B", "H", "S_q", "S_kv", "D"),
}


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
    """The rules ``record._walk`` has no keyword for (review finding 6,
    round 1): a row has exactly the dimension fields its own op uses, not
    the other op's and not the bare minimum the field-level schema alone
    would still accept (a gemm row with only ``M`` and ``N`` passes the
    schema -- each field is individually optional there, see its own
    docstring -- but must fail here, before ``shapes.py`` ever imports it
    and gets a bare ``KeyError`` instead); phase and causal must both
    resolve to a real value or both be absent/null, not just both be
    present as keys (round 1 finding 6, tightened by review finding 8,
    round 2 below); and a valid ``origin.run_id`` is Pod-label safe,
    checked now rather than the first time a case using it runs (review
    finding 4, round 1)."""
    rid = row["id"]
    own_dims, other_dims = _DIMS_BY_OP[op], _DIMS_BY_OP["attention" if op == "gemm" else "gemm"]
    missing = [d for d in own_dims if d not in row]
    if missing:
        raise SuiteError(f"{path}: row {rid!r}: missing {op} dimension(s) {missing} (needs all of {own_dims})")
    foreign = [d for d in other_dims if d in row]
    if foreign:
        raise SuiteError(f"{path}: row {rid!r}: {op} row has {'attention' if op == 'gemm' else 'gemm'} "
                         f"dimension(s) {foreign}, which this op does not use")
    if op == "gemm" and ("phase" in row or "causal" in row):
        raise SuiteError(f"{path}: row {rid!r}: gemm row has 'phase' or 'causal', which only attention uses")
    if op == "attention":
        # Review finding 8, round 2 (second strict round): compare the
        # *value* each key resolves to, not just whether the key is
        # present. "phase": null, "causal": true used to pass -- the key
        # is present either way -- and left phase silently at None,
        # exactly the defect this check exists to catch; "phase":"fwd",
        # "causal": null is the same failure from the other side.
        phase_given = row.get("phase") is not None
        causal_given = row.get("causal") is not None
        if phase_given != causal_given:
            raise SuiteError(f"{path}: row {rid!r}: 'phase' and 'causal' must both have a real value or both "
                             "be left out/null (a row with only one would silently keep the missing one at "
                             "None, or have it overwritten by the command line)")
    origin = row.get("origin")
    run_id = origin.get("run_id") if origin else None
    if run_id is not None:
        try:
            ids.validate_run_id(run_id)
        except ids.RunIdentityError as e:
            raise SuiteError(f"{path}: row {rid!r}: origin.run_id: {e}") from e


def _check_rows(path, op, table, rows):
    if not rows:
        raise SuiteError(f"{path}: 'rows' is empty")
    if table == RESERVED_TABLE_NAME:
        raise SuiteError(f"{path}: table {table!r} is reserved (selects every table of this op)")
    seen = {}
    for row in rows:
        _check_row(path, op, row)
        key = row["id"].lower()
        if key in seen:
            raise SuiteError(f"{path}: row id {row['id']!r} is already used by {seen[key]!r} in this file "
                             "(row IDs are matched case-insensitively, kernel_bench.shapes.resolve)")
        if key == RESERVED_TABLE_NAME:
            raise SuiteError(f"{path}: row id {row['id']!r} collides with the reserved table name 'all'")
        seen[key] = row["id"]


def _read(path):
    with open(path, "rb") as f:
        raw = f.read()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        raise SuiteError(f"{path}: not valid JSON: {e}") from e
    problems = []
    record._walk(data, SCHEMA, os.path.basename(path), problems)
    if problems:
        raise SuiteError(f"{path}: " + "; ".join(problems))
    _check_rows(path, data["op"], data["table"], data["rows"])
    # The digest of the file's own bytes (review finding 20, round 2: text
    # mode normalizes CRLF to LF on read, so hashing the decoded text could
    # disagree with ``sha256sum`` on the file a reader actually has).
    return data, _sha256_bytes(raw)


def _extra_suite_dirs():
    """Every directory named by ``KERNEL_BENCH_EXTRA_SUITES``
    (``os.pathsep``-joined), in the order given, skipping blank entries --
    review finding 17, round 2."""
    raw = os.environ.get(ENV_EXTRA_SUITES, "")
    return [d for d in raw.split(os.pathsep) if d]


def _files():
    """Every suite file, in a fixed (sorted by path) order within the
    package's own ``_SUITES_DIR`` and then within each extra directory in
    turn (review finding 17, round 2): the data decides which (op, table)
    pairs exist, not a list of filenames kept here too. An extra
    directory redefining an (op, table) the package already ships, or
    that a second extra directory also defines, is caught the same way
    two package files would be -- ``_load_all``'s own duplicate check, not
    a special case here."""
    out = sorted(glob.glob(os.path.join(_SUITES_DIR, "*.json")))
    for extra_dir in _extra_suite_dirs():
        out.extend(sorted(glob.glob(os.path.join(extra_dir, "*.json"))))
    return out


_LOADED = None  # {(op, table): (data, sha256_hex, path)}; built once.


def _check_cross_file_ids(loaded):
    """Review finding 8, round 2 (second strict round): checks that span
    more than one file, so they cannot live in ``_check_row``/``_check_rows``
    (each of those only ever sees one file's own rows).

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
    files = _files()
    if not files:
        # Review finding 13, round 2 (second strict round): globbed from
        # _SUITES_DIR, built from __file__ -- a packaging mistake that
        # drops kernel_bench/suites/*.json (a Dockerfile COPY that misses
        # the directory, a wheel build that excludes non-.py data) used
        # to leave every table silently empty, exactly like "--shapes
        # paper" raising "unknown gemm shape" with no suite file to blame
        # at all, rather than this, naming the directory it looked in.
        raise SuiteError(f"no suite files found under {_SUITES_DIR!r}")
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
    loaded files themselves (review finding 12, round 1: this used to be
    a second, hand-kept tuple in ``shapes.py`` -- ``TABLE_NAMES`` -- that a
    new suite file's own table name was never added to, so ``--shapes
    <new table>`` failed even though the file loaded and validated fine)."""
    return tuple(sorted(table for (op_, table) in _load_all() if op_ == op))


def gemm_tables(gemm_shape):
    """``{table_name: [gemm_shape(...), ...]}`` for every gemm suite file,
    in the order its ``rows`` list gives."""
    out = {}
    for (op, table), (data, _digest, _path) in _load_all().items():
        if op != "gemm":
            continue
        out[table] = [gemm_shape(row["id"], row["M"], row["N"], row["K"], table, origin=row.get("origin"))
                      for row in data["rows"]]
    return out


def attention_tables(attention_shape):
    """``{table_name: [attention_shape(...), ...]}`` for every attention
    suite file, in the order its ``rows`` list gives."""
    out = {}
    for (op, table), (data, _digest, _path) in _load_all().items():
        if op != "attention":
            continue
        out[table] = [attention_shape(row["id"], row["B"], row["H"], row["S_q"], row["S_kv"], row["D"], table,
                                      row.get("phase"), row.get("causal"), origin=row.get("origin"))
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
