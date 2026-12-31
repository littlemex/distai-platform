"""Run identity from the environment (RFC #169 section 14, CONTRACT.md #1).

CONTRACT.md names the schema worker's ``kernel_bench/ids.py`` as the owner
of ``env_run_identity(environ) -> dict`` and ``validate_run_id(str)``, now
that ``feat/accelbench-schema`` has merged into this branch (see
REPORT.md's PROVISIONAL decision 1, which said deleting this module and
changing one import line would be enough). That turned out not to be
quite right: ``kernel_bench.ids.env_run_identity`` leaves ``replica`` and
``attempt`` as ``None`` when the corresponding ``ACCELBENCH_*`` variable is
unset (its own CLI supplies ``--replica``/``--attempt`` defaults itself,
so the shared function does not need to), and it does not check
``ACCELBENCH_RUN_KIND`` membership or that ``RANK`` is an integer (its own
callers, ``resolve_run_id`` and the CLI, decide separately whether an
unpaired or malformed value is an error). This package has no CLI and no
other caller standing between it and the environment, so it needs both:
the "0" default CONTRACT.md's step file path
(``artifacts/<replica>-<attempt>/...``) depends on, and the eager
validation this module's callers and tests already rely on (an invalid
``ACCELBENCH_RUN_KIND`` or non-integer ``RANK`` should fail the first
``step``/``phase`` use, not silently default).

This module is therefore a thin adapter over ``kernel_bench.ids``, not a
re-export of it: ``env_run_identity`` calls the real one and then applies
the two defaults and the two extra checks above, and
``InvalidRunIdentity`` is this module's own name for
``kernel_bench.ids.RunIdentityError`` (kept so existing call sites in this
package, and its tests, do not need the schema side's exception class
name). ``validate_run_id`` cannot simply be re-exported either:
``kernel_bench.ids.validate_run_id`` *raises* ``RunIdentityError`` on a bad
id and returns the id itself on a good one (every caller inside
``kernel_bench`` already wants to fail fast), but this package's own
callers (and its tests, written before ``feat/accelbench-schema`` existed)
want a boolean predicate -- ``if not validate_run_id(x): ...`` without a
``try``/``except``. This module's ``validate_run_id`` wraps the real one
to restore that shape.
"""

from kernel_bench import ids as _kernel_bench_ids

RUN_KINDS = _kernel_bench_ids.RUN_KINDS
InvalidRunIdentity = _kernel_bench_ids.RunIdentityError


def validate_run_id(value):
    """True when ``value`` is Pod-label safe (RFC #169 section 9) by
    ``kernel_bench.ids``'s own rule; False otherwise. See the module
    docstring for why this does not just alias
    ``kernel_bench.ids.validate_run_id``."""
    try:
        _kernel_bench_ids.validate_run_id(value)
    except _kernel_bench_ids.RunIdentityError:
        return False
    return True


def env_run_identity(environ):
    """``kernel_bench.ids.env_run_identity`` (CONTRACT.md #1), adapted for a
    caller with no CLI of its own: ``replica``/``attempt`` default to
    ``"0"`` (as strings -- ``kernel_bench.ids`` reads ``replica`` back as
    an ``int`` or ``None``; this package treats both fields as the opaque
    path components CONTRACT.md's step file path uses) when the matching
    environment variable is absent, ``ACCELBENCH_RUN_KIND`` is checked
    against ``RUN_KINDS`` when set, and ``RANK`` is checked to be an
    integer when set. Raises ``InvalidRunIdentity`` for any of: an
    ``ACCELBENCH_RUN_ID`` or ``ACCELBENCH_ATTEMPT`` that is not Pod-label
    safe (checked by ``kernel_bench.ids`` itself), an
    ``ACCELBENCH_RUN_KIND`` not in ``RUN_KINDS``, or a ``RANK`` that is not
    an integer."""
    identity = _kernel_bench_ids.env_run_identity(environ)
    run_kind = environ.get("ACCELBENCH_RUN_KIND")
    if run_kind is not None and run_kind not in RUN_KINDS:
        raise InvalidRunIdentity(f"ACCELBENCH_RUN_KIND {run_kind!r} is not one of {RUN_KINDS}")
    rank_raw = environ.get("RANK")
    if rank_raw is not None:
        try:
            int(rank_raw)
        except (TypeError, ValueError):
            raise InvalidRunIdentity(f"RANK {rank_raw!r} is not an integer") from None
    identity["replica"] = "0" if identity["replica"] is None else str(identity["replica"])
    identity["attempt"] = "0" if identity["attempt"] is None else identity["attempt"]
    return identity
