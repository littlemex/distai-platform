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
    ``/``); used for both ``run_id`` and ``attempt``. Returns ``value``.

    Uses ``fullmatch``, not ``match`` (review finding 11): ``match`` only
    anchors the *start* of the pattern, so ``"$"`` in ``_ID_RE`` matched
    right before a trailing newline and let ``"run-1\\n"`` through."""
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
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
    without judging whether any of it is even well-formed: ``run_id``,
    ``run_kind`` and ``attempt``, exactly as the environment spelled them.
    This function never raises -- not even for a malformed ``run_id``/
    ``attempt`` -- because a caller may end up never using the value it
    read (``--run-id``/``--origin`` can outrank it, and a single-case
    ``resolve_origin`` call may not need ``run_id`` at all); each caller
    below validates the one field it is about to return, at the point it
    decides to return it, and only then. Does not read ``replica`` or
    ``rank``: ``_finish_case_opts`` (``cli.py``) reads ``ENV_REPLICA``
    directly for the record's own ``replica``, and
    ``rank_qualified_attempt`` reads ``ENV_RANK`` directly, so a third
    copy of either here would have no caller."""
    return {
        "run_id": environ.get(ENV_RUN_ID) or None,
        "run_kind": environ.get(ENV_RUN_KIND) or None,
        "attempt": environ.get(ENV_ATTEMPT) or None,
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
    if cli_run_id is not None:
        # ``--run-id`` wins outright (RFC #169 section 14): checked before
        # ``env_run_identity`` is even called, not just before its result is
        # used, so a malformed or mismatched-kind ACCELBENCH_RUN_ID/
        # ACCELBENCH_RUN_KIND in the environment can never make this call
        # fail when a valid ``--run-id`` was given (review finding 11).
        return validate_run_id(cli_run_id), None
    environ = os.environ if environ is None else environ
    env = env_run_identity(environ)
    if env["run_id"] is not None:
        if env["run_kind"] not in RUN_KINDS:
            raise RunIdentityError(
                f"{ENV_RUN_ID} is set but {ENV_RUN_KIND} is {env['run_kind']!r}, not one of "
                f"{RUN_KINDS}; pass --run-id to use {env['run_id']!r} anyway")
        if env["run_kind"] == "bench":
            # Validated here, at the point this value is actually about to
            # be returned and used -- not inside env_run_identity, which a
            # --run-id caller never even reaches (review finding 1, round 2).
            return validate_run_id(env["run_id"]), None
        if multi_rank:
            raise RunIdentityError(
                f"a multi-rank benchmark needs a shared run_id, but the inherited {ENV_RUN_ID} is of "
                f"kind {env['run_kind']!r} (workload), which does not count as one: pass --run-id, or "
                f"set both {ENV_RUN_ID} and {ENV_RUN_KIND}=bench (round 3 review finding 10 -- naming "
                f"only {ENV_RUN_KIND}=bench here used to still fail, since {ENV_RUN_ID} alone was never "
                "enough either)")
        return make_run_id(), validate_run_id(env["run_id"])
    if multi_rank:
        raise RunIdentityError(
            f"a multi-rank benchmark needs a shared run_id, and this process has neither --run-id nor "
            f"{ENV_RUN_ID}: pass --run-id, or set both {ENV_RUN_ID} and {ENV_RUN_KIND}=bench")
    return make_run_id(), None


def resolve_origin(cli_origin=None, suite_origin=None, environ=None, case_count=1):
    """The ``origin`` run_id a case was measured to improve (section 4):
    ``--origin``, then a suite entry's own origin, then
    ``ACCELBENCH_ORIGIN_RUN_ID``, then an inherited ``ACCELBENCH_RUN_ID``
    whose kind is ``workload``. Returns ``(origin_run_id_or_None,
    warning_or_None)``; the value, when not ``None``, is always a validated
    Pod-label-safe id.

    Review finding 3: the RFC's "the last source is ignored with a warning,
    not an error" names the *last* source in the precedence list above --
    the inherited workload run_id -- not every source. ``--origin`` and
    ``ACCELBENCH_ORIGIN_RUN_ID`` are accepted only for a single-case run and
    *raise* ``RunIdentityError`` for more than one, the same as any other
    self-contradictory identity in this module; a suite entry's own origin
    is per case already, so ``case_count`` never applies to it."""
    environ = os.environ if environ is None else environ
    env = env_run_identity(environ)
    if cli_origin is not None:
        if case_count > 1:
            # Round 3 review finding 10: "use the suite entry's own
            # origin" pointed at a feature (suites) this package does not
            # have yet -- the only ways to actually fix this today are to
            # run a single case, or not pass --origin at all.
            raise RunIdentityError(
                f"--origin names an origin run_id, but this run has {case_count} cases; --origin is "
                "accepted only for a single-case run (RFC #169 section 4): run one shape and one "
                "--dist, or drop --origin")
        return validate_run_id(cli_origin), None
    if suite_origin is not None:
        return validate_run_id(suite_origin), None
    if environ.get(ENV_ORIGIN_RUN_ID):
        if case_count > 1:
            raise RunIdentityError(
                f"{ENV_ORIGIN_RUN_ID} names an origin run_id, but this run has {case_count} cases; "
                f"{ENV_ORIGIN_RUN_ID} is accepted only for a single-case run (RFC #169 section 4): run "
                f"one shape and one --dist, or unset {ENV_ORIGIN_RUN_ID}")
        return validate_run_id(environ[ENV_ORIGIN_RUN_ID]), None
    if env["run_id"] is not None and env["run_kind"] == "workload":
        if case_count > 1:
            return None, (f"the inherited {ENV_RUN_ID} (workload) names an origin run_id, but this run "
                           f"has {case_count} cases; origin is accepted only for a single-case run and "
                           "was ignored")
        # Validated here, not inside env_run_identity: a malformed
        # ACCELBENCH_RUN_ID must not fail this call when it was never
        # going to be used as the origin anyway (review finding 1, round 2).
        return validate_run_id(env["run_id"]), None
    return None, None


def rank_qualified_attempt(attempt, environ=None):
    """``attempt`` qualified by this process's own distributed rank
    (``RANK``, torch.distributed's own variable, falling back to not
    qualifying it at all when ``RANK`` is not set), so two ranks of one
    Pod that inherited the *same* ``ACCELBENCH_ATTEMPT`` from their shared
    environment do not end up with the same ``attempt`` -- and therefore
    the same ``record_id``, since ``record_id`` does not otherwise carry
    rank at all and each rank's own ``n`` counter starts over at 0 in its
    own process (round 3 review finding 13: ``RANK=0`` and ``RANK=1``
    sharing ``--run-id r`` and ``ACCELBENCH_ATTEMPT=a1`` both wrote
    ``r/0/a1/0``).

    Every rank is qualified, including rank 0, rather than leaving rank 0
    as a special case with no suffix: one uniform rule is less surprising
    than "every attempt has a rank suffix except the first one". Returns
    ``attempt`` unchanged when ``RANK`` is absent (the ordinary,
    non-distributed case this package's own tests build most records
    with) so single-process runs keep today's ``record_id`` shape."""
    environ = os.environ if environ is None else environ
    raw_rank = environ.get(ENV_RANK)
    if raw_rank is None:
        return attempt
    rank = _as_int(raw_rank)
    if rank is None:
        return attempt
    return validate_run_id(f"{attempt}-r{rank}")


def record_id(run_id, replica, attempt, n):
    """``record_id`` (section 4): ``<run_id>/<replica>/<attempt>/<n>``.
    ``attempt`` should already be ``rank_qualified_attempt``'d by the
    caller when more than one rank of one Pod could share a run_id,
    replica and attempt (round 3 finding 13) -- this function itself does
    not read the environment, so it stays a pure, three-field format."""
    return f"{run_id}/{replica}/{attempt}/{n}"


def derived_record_id(run_id, replica, attempt):
    """PROVISIONAL (CONTRACT item 4): the ``record_id`` a ``derived/`` file
    uses for a workload run that has no bench record of its own -- the
    schema worker confirms this as ``<run_id>/<replica>/<attempt>/0``,
    the same shape as a bench record's own first measurement, so a reader
    does not need a second rule to parse it."""
    return record_id(run_id, replica, attempt, 0)


def derived_path(replica, attempt, n, extractor, extractor_version):
    """The path of one ``derived/`` file (RFC #169 sections 7 and 8,
    CONTRACT item 4; review finding 16): ``derived/<replica>-<attempt>/<n>/
    <extractor>-<extractor_version>.json``. The extractor's own version is
    in the file name, not just inside the envelope, so two versions of one
    extractor never collide under write-once storage (section 7) -- unlike
    the earlier, wrong ``<n>.<extractor>.json`` this function replaces."""
    return f"derived/{replica}-{attempt}/{n}/{extractor}-{extractor_version}.json"
