"""Suites (RFC #169 section 13 step 4): the shape tables ``shapes.py`` used
to keep as inline Python literals, moved into versioned data files under
``kernel_bench/suites/``, one file per (op, table) pair, checked two ways:
the field-level shape against ``kernel_bench/schemas/suite-v1alpha1.json``
the same way ``record.py`` validates a result record (``record._walk``,
not a second hand-written checker), and the op-conditional rules ``_walk``
cannot express -- below (review finding 6, round 2).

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

# A table name can never be "all" (kernel_bench.shapes.resolve reserves it
# for "every table of this op"), and a row's own ID can never collide with
# any table name of its op, including "all" (review finding 12, round 2):
# shapes.resolve looks a token up as a table name before a row ID, so a
# row ID matching one would be silently unreachable by itself.
RESERVED_TABLE_NAME = "all"

# One row definition per op (review finding 6, round 2): the dimension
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
    round 2): a row has exactly the dimension fields its own op uses, not
    the other op's and not the bare minimum the field-level schema alone
    would still accept (a gemm row with only ``M`` and ``N`` passes the
    schema -- each field is individually optional there, see its own
    docstring -- but must fail here, before ``shapes.py`` ever imports it
    and gets a bare ``KeyError`` instead); phase and causal are required
    together or not at all; and a valid ``origin.run_id`` is Pod-label
    safe, checked now rather than the first time a case using it runs
    (review finding 4, round 2)."""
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
    if op == "attention" and ("phase" in row) != ("causal" in row):
        raise SuiteError(f"{path}: row {rid!r}: 'phase' and 'causal' must both be given or both left out "
                         "(a row with one but not the other would silently keep the missing one at None, "
                         "or have it overwritten by the command line -- review finding 6, round 2)")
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


def _files():
    """Every suite file, in a fixed (sorted by path) order: the data
    decides which (op, table) pairs exist, not a list of filenames kept
    here too."""
    return sorted(glob.glob(os.path.join(_SUITES_DIR, "*.json")))


_LOADED = None  # {(op, table): (data, sha256_hex, path)}; built once.


def _load_all():
    global _LOADED
    if _LOADED is not None:
        return _LOADED
    loaded = {}
    for path in _files():
        data, digest = _read(path)
        key = (data["op"], data["table"])
        if key in loaded:
            raise SuiteError(f"{path}: duplicate suite for op={data['op']!r} table={data['table']!r} "
                             f"(already loaded from {loaded[key][2]})")
        loaded[key] = (data, digest, path)
    _LOADED = loaded
    return loaded


def table_names(op):
    """Every table name a suite file defines for ``op``, derived from the
    loaded files themselves (review finding 12, round 2: this used to be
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
