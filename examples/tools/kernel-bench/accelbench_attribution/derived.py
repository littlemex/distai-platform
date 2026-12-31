"""The derived-file envelope (RFC #169 section 8, CONTRACT.md #4):

    {"schema", "record_id", "sha256", "extractor", "extractor_version",
     "details_schema", "data"}

Schema owner: the "schema" worker (``kernel_bench/ids.py`` and
``schemas/``, RFC #169 section 13 step 2). ``record_id`` for a workload run
with no bench record follows CONTRACT.md #4's own PROVISIONAL rule,
``<run_id>/<replica>/<attempt>/<n>``; see REPORT.md for the path
reconciliation this module also had to decide PROVISIONALLY (RFC #169
section 7's store-layout sketch and CONTRACT.md #4's own path text do not
literally agree, and CONTRACT.md is the document this pair of workers uses
verbatim, so it wins here).

Imports nothing beyond the standard library.
"""

import hashlib
import json
import os

SCHEMA = "accelbench/derived/v1alpha1"


def record_id(run_id, replica, attempt, n):
    return f"{run_id}/{replica}/{attempt}/{n}"


def sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def envelope(*, run_id, replica, attempt, n, report_sha256, extractor, extractor_version,
             details_schema, data):
    """One ``accelbench/derived/v1alpha1`` record (RFC #169 section 8).
    ``report_sha256`` is the SHA-256 of the artifact this extractor read
    (the ``.nsys-rep`` or the perf/py-spy report it was exported from, not
    the SQLite export itself, when the two differ -- see each extractor's
    ``--report`` option)."""
    return {
        "schema": SCHEMA,
        "record_id": record_id(run_id, replica, attempt, n),
        "sha256": report_sha256,
        "extractor": extractor,
        "extractor_version": extractor_version,
        "details_schema": details_schema,
        "data": data,
    }


def derived_path(root, replica, attempt, n, extractor):
    """``derived/<replica>-<attempt>/<n>.<extractor>.json`` (CONTRACT.md
    #4). A corrected extractor writes a new ``extractor_version``; this
    path has no room for one, so it also needs a new ``n`` (RFC #169
    section 8: "a corrected extractor gets a new ``extractor_version`` and
    a new file") -- callers pick the next unused ``n`` under ``root``
    themselves (``next_n``, below), since write-once stores do not
    overwrite an existing file either way (RFC #169 section 7)."""
    return os.path.join(root, "derived", f"{replica}-{attempt}", f"{n}.{extractor}.json")


def next_n(root, replica, attempt):
    """The smallest non-negative ``n`` for which no ``derived/<replica>-
    <attempt>/<n>.*.json`` file exists yet under ``root``."""
    directory = os.path.join(root, "derived", f"{replica}-{attempt}")
    if not os.path.isdir(directory):
        return 0
    used = set()
    for name in os.listdir(directory):
        head, _, rest = name.partition(".")
        if rest and head.isdigit():
            used.add(int(head))
    n = 0
    while n in used:
        n += 1
    return n


def write(path, env):
    """Write-once (RFC #169 section 7): refuses to replace an existing
    file. Creates parent directories as needed."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(env, f, indent=2, sort_keys=False)
        f.write("\n")
