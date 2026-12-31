"""Run identity from the environment (RFC #169 section 14, CONTRACT.md #1).

PROVISIONAL: CONTRACT.md names this contract's owner as the "schema" worker's
``kernel_bench/ids.py`` (``env_run_identity(environ) -> dict``,
``validate_run_id(str)``), to be consumed with ``feat/accelbench-schema``
merged in and imported from there. That branch did not exist on GitHub yet
when this module was written (see REPORT.md), so this is a local copy of the
same two functions, kept deliberately small, so the helper of section 14 is
not blocked on it. Delete this module and import the real one once the merge
in CONTRACT.md's own instructions happens; nothing else in this package
needs to change (only the one ``from . import ids`` line in
``accelbench_step/__init__.py``).
"""

import re

# Pod-label safe: at most 63 characters, alphanumeric at both ends, "-_."
# inside (RFC #169 section 9).
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9_.-]{0,61}[A-Za-z0-9])?$")

RUN_KINDS = ("workload", "bench")


class InvalidRunIdentity(ValueError):
    """The environment does not describe a valid accelbench run identity."""


def validate_run_id(value):
    """True when ``value`` is Pod-label safe (RFC #169 section 9): a string
    of at most 63 characters, alphanumeric at both ends, with ``-_.``
    allowed inside."""
    return isinstance(value, str) and bool(_RUN_ID_RE.match(value))


def env_run_identity(environ):
    """``{"run_id", "run_kind", "replica", "attempt", "rank"}`` read from
    ``ACCELBENCH_RUN_ID``, ``ACCELBENCH_RUN_KIND``, ``ACCELBENCH_REPLICA``,
    ``ACCELBENCH_ATTEMPT`` and ``RANK`` (CONTRACT.md #1). ``rank`` falls back
    to ``0`` when ``RANK`` (set by ``torch.distributed``) is absent;
    ``replica`` and ``attempt`` fall back to ``"0"`` so the helper also works
    off-cluster, outside a Job. Raises ``InvalidRunIdentity`` when
    ``ACCELBENCH_RUN_ID`` is set but not Pod-label safe, when
    ``ACCELBENCH_RUN_KIND`` is set to anything other than ``"workload"`` or
    ``"bench"``, or when ``RANK`` is set but not an integer."""
    run_id = environ.get("ACCELBENCH_RUN_ID")
    if run_id is not None and not validate_run_id(run_id):
        raise InvalidRunIdentity(f"ACCELBENCH_RUN_ID {run_id!r} is not Pod-label safe")
    run_kind = environ.get("ACCELBENCH_RUN_KIND")
    if run_kind is not None and run_kind not in RUN_KINDS:
        raise InvalidRunIdentity(f"ACCELBENCH_RUN_KIND {run_kind!r} is not one of {RUN_KINDS}")
    rank_raw = environ.get("RANK", "0")
    try:
        rank = int(rank_raw)
    except (TypeError, ValueError):
        raise InvalidRunIdentity(f"RANK {rank_raw!r} is not an integer") from None
    return {
        "run_id": run_id,
        "run_kind": run_kind,
        "replica": environ.get("ACCELBENCH_REPLICA", "0"),
        "attempt": environ.get("ACCELBENCH_ATTEMPT", "0"),
        "rank": rank,
    }
