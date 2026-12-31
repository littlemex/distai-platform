"""Run identity: the ``ACCELBENCH_*`` environment variables, the Pod-label-safe
id rule, and the ``run_id`` a benchmark uses (RFC #169 section 14).

This module is the contract named by the accelbench RFC between the schema
side of this package and the workload side: both read the same environment
variable names and the same id rule from here, so that a run's ``run_id``,
its ``attempt`` and the correlation ids section 14 describes mean the same
thing on both sides of the workload loop (a workload run, a benchmark run
that improves one of its kernels, and the workload run that measures the
fix). Imports nothing beyond the standard library.
"""

import os
import re
import secrets

# Section 14: the environment variables every rank of a run shares, and the
# ones the CLI of this package reads to pick its own run_id.
ENV_RUN_ID = "ACCELBENCH_RUN_ID"
ENV_RUN_KIND = "ACCELBENCH_RUN_KIND"
ENV_REPLICA = "ACCELBENCH_REPLICA"
ENV_ATTEMPT = "ACCELBENCH_ATTEMPT"
ENV_ORIGIN_RUN_ID = "ACCELBENCH_ORIGIN_RUN_ID"
ENV_RANK = "RANK"  # torch.distributed's own variable, not accelbench's.

RUN_KINDS = ("workload", "bench")

# Pod-label safe (section 9): at most 63 characters, alphanumeric at both
# ends, ``-_.`` inside, no ``/``. Used for run_id and attempt alike.
_ID_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9._-]{0,61}[A-Za-z0-9])?$")


class RunIdentityError(ValueError):
    """An invalid or self-contradictory run identity (section 14)."""


def validate_run_id(value):
    """Raise ``RunIdentityError`` when ``value`` is not a Pod-label-safe id
    (at most 63 characters, alphanumeric at both ends, ``-_.`` inside, no
    ``/``); used for both ``run_id`` and ``attempt``. Returns ``value``."""
    if not isinstance(value, str) or not _ID_RE.match(value):
        raise RunIdentityError(
            f"{value!r} is not a valid accelbench id: at most 63 characters, alphanumeric at "
            "both ends, '-_.' inside, no '/' (RFC #169 section 9)")
    return value


def make_run_id(now=None, token=None):
    """``YYYYMMDDTHHMMSSZ-xxxxxx``: the UTC start time and 6 random hex
    digits. Pod-label safe by construction."""
    import datetime

    now = now or datetime.datetime.now(datetime.timezone.utc)
    token = token if token is not None else secrets.token_hex(3)
    return now.strftime("%Y%m%dT%H%M%SZ") + "-" + token


def default_attempt():
    """A random attempt id for a process that was given neither ``--attempt``
    nor ``ACCELBENCH_ATTEMPT`` (section 4): defined on any machine, and
    before cluster glue exists to build one from the Pod UID (section 7)."""
    return "a" + secrets.token_hex(6)


def new_interleave_group_id():
    """An opaque id for the records one process measures on one device in
    one attempt, following one schedule (section 4). Never derived from a
    GPU UUID or a Pod name, so it carries no internal information and needs
    no substitution on export (section 9)."""
    return "ig" + secrets.token_hex(12)


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def env_run_identity(environ):
    """What the environment declares about run identity (section 14), read
    without judging whether it is a *valid* combination: ``run_id``,
    ``run_kind``, ``replica``, ``attempt`` and ``rank`` (``RANK``, falling
    back to 0). Raises ``RunIdentityError`` only when a *set* id (``run_id``
    or ``attempt``) is not Pod-label safe; a missing or mismatched
    ``ACCELBENCH_RUN_KIND`` is left for a caller that knows whether
    ``--run-id`` was also given (see ``resolve_run_id``), because the
    workload side sets these same variables on itself and an unpaired
    ``run_kind`` there is not necessarily an error."""
    run_id = environ.get(ENV_RUN_ID) or None
    if run_id is not None:
        validate_run_id(run_id)
    run_kind = environ.get(ENV_RUN_KIND) or None
    attempt = environ.get(ENV_ATTEMPT) or None
    if attempt is not None:
        validate_run_id(attempt)
    return {
        "run_id": run_id,
        "run_kind": run_kind,
        "replica": _as_int(environ.get(ENV_REPLICA)),
        "attempt": attempt,
        "rank": _as_int(environ.get(ENV_RANK)) or 0,
    }


def resolve_run_id(cli_run_id=None, environ=None, multi_rank=False):
    """Which ``run_id`` a benchmark uses (RFC #169 section 14, "Which
    run_id a benchmark uses"). ``--run-id`` (``cli_run_id``) wins. Otherwise
    an inherited ``ACCELBENCH_RUN_ID`` is used directly only when
    ``ACCELBENCH_RUN_KIND`` is ``bench``; when it is ``workload``, that id
    becomes this run's ``origin`` and a new ``run_id`` is generated; an
    ``ACCELBENCH_RUN_ID`` with a ``run_kind`` that is neither is an error
    unless ``--run-id`` was given; with no ``ACCELBENCH_RUN_ID`` at all, a
    new one is generated. A multi-rank benchmark (``multi_rank=True``) must
    end up with a *shared* id (``--run-id`` or an inherited ``bench`` kind);
    an inherited workload id does not count as one.

    Returns ``(run_id, origin_run_id)``: ``origin_run_id`` is set only when
    this run's id was generated because an inherited id was of kind
    ``workload``.
    """
    environ = os.environ if environ is None else environ
    env = env_run_identity(environ)
    if cli_run_id is not None:
        return validate_run_id(cli_run_id), None
    if env["run_id"] is not None:
        if env["run_kind"] not in RUN_KINDS:
            raise RunIdentityError(
                f"{ENV_RUN_ID} is set but {ENV_RUN_KIND} is {env['run_kind']!r}, not one of "
                f"{RUN_KINDS}; pass --run-id to use {env['run_id']!r} anyway")
        if env["run_kind"] == "bench":
            return env["run_id"], None
        if multi_rank:
            raise RunIdentityError(
                "a multi-rank benchmark must receive its own shared run_id through --run-id or "
                f"{ENV_RUN_KIND}=bench; an inherited workload run_id does not count as one")
        return make_run_id(), env["run_id"]
    if multi_rank:
        raise RunIdentityError(
            "a multi-rank benchmark must receive its own shared run_id through --run-id or "
            f"{ENV_RUN_KIND}=bench; this process has neither")
    return make_run_id(), None


def resolve_origin(cli_origin=None, suite_origin=None, environ=None, case_count=1):
    """The ``origin`` run_id a case was measured to improve (section 4):
    ``--origin``, then a suite entry's own origin, then
    ``ACCELBENCH_ORIGIN_RUN_ID``, then an inherited ``ACCELBENCH_RUN_ID``
    whose kind is ``workload``. ``--origin`` and ``ACCELBENCH_ORIGIN_RUN_ID``
    are accepted only when the run has exactly one case; with more than one,
    the last source found is ignored with a warning, not an error. Returns
    ``(origin_run_id_or_None, warning_or_None)``."""
    environ = os.environ if environ is None else environ
    env = env_run_identity(environ)
    candidate, source = None, None
    if cli_origin is not None:
        candidate, source = cli_origin, "--origin"
    elif suite_origin is not None:
        candidate, source = suite_origin, "the suite entry's origin"
    elif environ.get(ENV_ORIGIN_RUN_ID):
        candidate, source = environ[ENV_ORIGIN_RUN_ID], ENV_ORIGIN_RUN_ID
    elif env["run_id"] is not None and env["run_kind"] == "workload":
        candidate, source = env["run_id"], f"the inherited {ENV_RUN_ID} (workload)"
    if candidate is None:
        return None, None
    if case_count > 1:
        return None, (f"{source} names an origin run_id, but this run has {case_count} cases; "
                       "origin is accepted only for a single-case run and was ignored")
    return candidate, None


def record_id(run_id, replica, attempt, n):
    """``record_id`` (section 4): ``<run_id>/<replica>/<attempt>/<n>``."""
    return f"{run_id}/{replica}/{attempt}/{n}"


def derived_record_id(run_id, replica, attempt):
    """PROVISIONAL (CONTRACT item 4): the ``record_id`` a ``derived/`` file
    uses for a workload run that has no bench record of its own -- the
    schema worker confirms this as ``<run_id>/<replica>/<attempt>/0``,
    the same shape as a bench record's own first measurement, so a reader
    does not need a second rule to parse it."""
    return record_id(run_id, replica, attempt, 0)
