"""The derived-file envelope (RFC #169 section 8, CONTRACT.md #4):

    {"schema", "record_id", "sha256", "extractor", "extractor_version",
     "details_schema", "data"}

Schema owner: the "schema" worker (``kernel_bench/ids.py`` and
``schemas/``, RFC #169 section 13 step 2). ``record_id`` for a workload run
with no bench record is ``kernel_bench.ids.derived_record_id(run_id,
replica, attempt)``, always ``<run_id>/<replica>/<attempt>/0`` (CONTRACT.md
#4's own rule, confirmed by the schema worker in ``kernel_bench/ids.py``).

Review finding 8: an earlier version of ``envelope`` computed
``record_id`` from the same ``n`` used to pick this file's own name
(``derived_path``, below), so running the nsys extractor and then the cpu
extractor on one run gave ``record_id``s of ``.../0`` and ``.../1`` for
what RFC #169 section 8 calls one record -- "readers join on
``record_id``" -- and ``.../1`` could coincidentally collide with an
unrelated bench record's own first measurement. ``record_id`` and the
file number are now two different, independently supplied values:
``record_id`` always resolves to ``.../0`` for a workload run (there is
only one such record to summarize), while ``n`` only numbers this run's
own derived *files* (one extractor run can supersede another with a new
``extractor_version``, per RFC #169 section 8, without changing what
record either of them summarizes).

The path of one derived file is ``kernel_bench.ids.derived_path`` (review
finding 16, the schema worker's own fix): ``derived/<replica>-<attempt>/
<n>/<extractor>-<extractor_version>.json``, one definition shared with
that module rather than duplicated here -- the path this module used to
build by hand (``<n>.<extractor>.json``, with no room for a version) is
gone.

Imports nothing beyond the standard library, plus ``kernel_bench.ids``
for the one shared path/record_id definition above.
"""

import hashlib
import json
import os

from kernel_bench import ids as kb_ids

SCHEMA = "accelbench/derived/v1alpha1"


def sha256_of_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def envelope(*, record_id, report_sha256, extractor, extractor_version, details_schema, data):
    """One ``accelbench/derived/v1alpha1`` record (RFC #169 section 8).
    ``record_id`` is the record this file summarizes -- for a workload
    run, ``kernel_bench.ids.derived_record_id(run_id, replica, attempt)``
    (review finding 8: independent of the file's own ``n``, see the
    module docstring above). ``report_sha256`` is the SHA-256 of the
    artifact this extractor read (the ``.nsys-rep`` or the perf/py-spy
    report it was exported from, not the SQLite export itself, when the
    two differ -- see each extractor's ``--report`` option)."""
    return {
        "schema": SCHEMA,
        "record_id": record_id,
        "sha256": report_sha256,
        "extractor": extractor,
        "extractor_version": extractor_version,
        "details_schema": details_schema,
        "data": data,
    }


def derived_path(root, replica, attempt, n, extractor, extractor_version):
    """``root`` joined with ``kernel_bench.ids.derived_path`` (review
    finding 16): ``derived/<replica>-<attempt>/<n>/<extractor>-
    <extractor_version>.json``. The extractor's own version is in the
    name, so a corrected extractor's new ``extractor_version`` does not
    also need a new ``n`` the way the old, version-less path shape did;
    callers still pick the next unused ``n`` under ``root`` themselves
    (``next_n``, below) when one extractor is run again from scratch,
    since write-once stores do not overwrite an existing file either way
    (RFC #169 section 7)."""
    return os.path.join(root, kb_ids.derived_path(replica, attempt, n, extractor, extractor_version))


def next_n(root, replica, attempt):
    """The smallest non-negative ``n`` for which no ``derived/<replica>-
    <attempt>/<n>/`` directory exists yet under ``root`` (review finding
    16: ``n`` is now a directory, not a filename prefix)."""
    directory = os.path.join(root, "derived", f"{replica}-{attempt}")
    if not os.path.isdir(directory):
        return 0
    used = {int(name) for name in os.listdir(directory)
            if name.isdigit() and os.path.isdir(os.path.join(directory, name))}
    n = 0
    while n in used:
        n += 1
    return n


def write(path, env):
    """Write-once (RFC #169 section 7: "files are written under a
    temporary name and given their final name with an operation that
    fails when the name exists, ``link()``"). Creates parent directories
    as needed.

    Review finding 15: writing straight to ``path`` under
    ``O_CREAT | O_EXCL`` makes the *name* exclusive but not the
    *content*: the final name is visible (and openable, mid-write) the
    moment ``open()`` returns, before ``json.dump`` has written a single
    byte, so a reader racing this call, or a crash or ``ENOSPC`` partway
    through, can observe or permanently leave truncated JSON at the
    supposedly write-once path -- and a retry under the same ``path``
    then gets ``FileExistsError`` for a file that was never actually
    written. Writing to a temporary name in the same directory (so
    ``link()`` stays on one file system), flushing and ``fsync``-ing it,
    linking it to the final name (which is what actually enforces
    "once"), and then unlinking the temporary name leaves the final name
    either absent or fully written, never partial."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp-{os.getpid()}-{id(env)}"
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(env, f, indent=2, sort_keys=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.link(tmp_path, path)
    finally:
        os.unlink(tmp_path)
