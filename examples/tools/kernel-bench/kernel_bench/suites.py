"""Suites (RFC #169 section 13 step 4): the shape tables ``shapes.py`` used
to keep as inline Python literals, moved into versioned data files under
``kernel_bench/suites/``, one file per (op, table) pair, validated against
``schemas/suite-v1alpha1.json`` the same way ``record.py`` validates a
result record (``record._walk``, not a second hand-written checker).

A suite file cannot name a library path (RFC #169 section 13 step 6's
rule): the schema has ``additionalProperties: false`` everywhere and no
property for one, so this is structural -- there is no key to put a path
in, not a value that happens to be rejected when someone tries.

This module does not import ``shapes``: ``shapes.py`` imports this module
(at its own import time) and passes its own ``GemmShape``/``AttentionShape``
classes in, so the shape of a row stays owned by ``shapes.py``, the same as
before this file existed.
"""

import glob
import hashlib
import json
import os

from . import record

_SUITES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "suites")
_SCHEMA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "schemas", "suite-v1alpha1.json")


def _load_schema(path=_SCHEMA_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


SCHEMA = _load_schema()


class SuiteError(ValueError):
    """A suite file does not match ``schemas/suite-v1alpha1.json``, or two
    suite files claim the same (op, table)."""


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise SuiteError(f"{path}: not valid JSON: {e}") from e
    problems = []
    record._walk(data, SCHEMA, os.path.basename(path), problems)
    if problems:
        raise SuiteError(f"{path}: " + "; ".join(problems))
    return data, _sha256(text)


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
