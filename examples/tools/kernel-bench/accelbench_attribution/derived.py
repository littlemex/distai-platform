"""The derived-file envelope (RFC #169 section 8):

    {"schema", "record_id", "sha256", "extractor", "extractor_version",
     "details_schema", "data"}

This envelope's shape is defined by ``kernel_bench/ids.py`` and
``kernel_bench/schemas/`` (RFC #169 section 13 step 2). ``record_id`` for
a workload run with no bench record is ``kernel_bench.ids.
derived_record_id(run_id, replica, attempt)``, always ``<run_id>/
<replica>/<attempt>/0`` (the same rule ``kernel_bench/ids.py`` itself
enforces).

``record_id`` and the file number are two different, independently
supplied values. Computing ``record_id`` from the same ``n`` that picks
this file's own name (``derived_path``, below) would make running the
nsys extractor and then the cpu extractor on one run give ``record_id``s
of ``.../0`` and ``.../1`` for what RFC #169 section 8 calls one record
-- "readers join on ``record_id``" -- and ``.../1`` could coincidentally
collide with an unrelated bench record's own first measurement. Instead,
``record_id`` always resolves to ``.../0`` for a workload run (there is
only one such record to summarize), while ``n`` only numbers this run's
own derived *files* (one extractor run can supersede another with a new
``extractor_version``, per RFC #169 section 8, without changing what
record either of them summarizes).

The path of one derived file is ``kernel_bench.ids.derived_path``:
``derived/<replica>-<attempt>/<n>/<extractor>-<extractor_version>.json``,
one definition shared with that module rather than duplicated here --
not a hand-built path such as ``<n>.<extractor>.json``, which would
leave no room for a version.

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
    (independent of the file's own ``n``, see the module docstring
    above). ``report_sha256`` is the SHA-256 of the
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
    """``root`` joined with ``kernel_bench.ids.derived_path``:
    ``derived/<replica>-<attempt>/<n>/<extractor>-
    <extractor_version>.json``. The extractor's own version is in the
    name, so a corrected extractor's new ``extractor_version`` does not
    also need a new ``n``: a version-less path shape would, since the
    file name alone would then be the only thing distinguishing the old
    and corrected output. Callers still pick the next unused ``n`` under
    ``root`` themselves
    (``next_n``, below) when one extractor is run again from scratch,
    since write-once stores do not overwrite an existing file either way
    (RFC #169 section 7)."""
    return os.path.join(root, kb_ids.derived_path(replica, attempt, n, extractor, extractor_version))


class RankCollisionError(ValueError):
    """A CPU derived file for a *different* rank already exists under
    this ``(replica, attempt)`` tree (RFC #169 section 8: every rank
    sharing one replica/attempt resolves to the same ``record_id``, so
    two ranks' CPU derived files cannot be told apart by that field
    alone -- see ``cpu_ranks_already_written``)."""


def cpu_ranks_already_written(root, replica, attempt):
    """The distinct ranks already recorded in this ``(replica,
    attempt)`` tree's own CPU derived files: every ``cpu-*.json``
    file's own ``data["rank"]``, read directly off disk rather than
    tracked in a separate index this module would then have to keep
    consistent with the write-once files themselves (RFC #169 section
    7). A derived file written before this field existed has no
    ``rank`` to read and is not counted either way: there is nothing in
    it to compare a rank against, and guessing "no rank" or "every
    rank" for it would both be guesses this function does not make. A
    file that is not valid JSON, or not readable at all (a race with
    another writer still creating it), is skipped the same way -- this
    is a best-effort check for a human-facing refusal, not this
    module's own write-once guarantee, which does not depend on it."""
    directory = os.path.join(root, "derived", f"{replica}-{attempt}")
    if not os.path.isdir(directory):
        return set()
    ranks = set()
    for n_name in os.listdir(directory):
        n_dir = os.path.join(directory, n_name)
        if not os.path.isdir(n_dir):
            continue
        for fname in os.listdir(n_dir):
            if not (fname.startswith("cpu-") and fname.endswith(".json")):
                continue
            try:
                with open(os.path.join(n_dir, fname), encoding="utf-8") as f:
                    env = json.load(f)
            except (OSError, ValueError):
                continue
            data = env.get("data")
            rank = data.get("rank") if isinstance(data, dict) else None
            if rank is not None:
                ranks.add(rank)
    return ranks


def refuse_cross_rank_cpu_collision(root, replica, attempt, rank):
    """Raise ``RankCollisionError`` when ``derived/<replica>-<attempt>/``
    already holds a CPU derived file naming a rank other than ``rank``
    (see ``cpu_ranks_already_written``). A no-op when ``rank`` is
    ``None`` (this run's own step file carries none to compare) or when
    every rank already on disk is this same rank -- re-running the same
    rank's own extractor again (for example ``--pyspy`` after an
    earlier ``--perf``) is not a collision with itself."""
    if rank is None:
        return
    others = cpu_ranks_already_written(root, replica, attempt) - {rank}
    if others:
        raise RankCollisionError(
            f"derived/{replica}-{attempt}/ already holds a CPU derived file for rank(s) "
            f"{sorted(others)!r}, not only this run's own rank {rank!r}: every rank sharing one "
            "replica/attempt resolves to the same record_id (RFC #169 section 8), so a reader "
            "could not tell this rank's file apart from the other rank's by record_id alone. "
            "Give each rank its own --out-dir (or --replica/--attempt) instead of sharing one "
            "derived/ tree across ranks")


def next_n(root, replica, attempt):
    """The smallest non-negative ``n`` for which no ``derived/<replica>-
    <attempt>/<n>/`` directory exists yet under ``root`` (``n`` is a
    directory, not a filename prefix)."""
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

    Writing straight to ``path`` under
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
