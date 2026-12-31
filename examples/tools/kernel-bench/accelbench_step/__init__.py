"""accelbench_step: the optional helper of RFC #169 section 14.

Reads the ``ACCELBENCH_*`` environment variables through
``kernel_bench.ids``, opens NVTX ranges in the ``accelbench.step`` / ``accelbench.phase.<phase>``
domains, and appends to this rank's step file,
``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl`` --
including the ``clock_pair`` line written once per file.

Its only dependency is NVTX bindings (see ``nvtx_compat.py``), and it keeps
working, still writing the step file, when they cannot be imported (RFC
#169 section 14, "Scope and owners"): a training loop, an RL loop or a
vLLM engine step gets its step file either way. See ``README.md`` for how
to wrap each of those three loops.

    from accelbench_step import step, phase

    with step(global_step):
        with phase("forward"):
            ...
        with phase("backward"):
            ...

``phase`` picks up the enclosing ``step``'s number automatically (through a
``contextvars.ContextVar``, so it also works across an ``async`` boundary)
when used nested like this; pass ``step_n=`` explicitly to associate a
phase with a step some other way (for example, a phase that outlives the
``with step(...):`` block).

``step`` and ``phase`` also work as decorators (``contextlib.
ContextDecorator``), for a function called once per step or phase whose
number or name is known only at call time -- give a zero-argument callable
instead of a value, and it is resolved on every call. Each call gets its
own fresh instance (``_recreate_cm``, below), not the one built at
decoration time, so two overlapping or recursive calls never share one
``_start_ns``/NVTX range:

    @step(lambda: trainer.global_step)
    def training_step(...):
        ...

One step-file writer is opened per process (lazily, from the environment)
and reused by every ``step``/``phase`` use in it; call ``close()`` when the
process is done with it (not required: the OS reclaims the open file
handle at process exit either way, but a clean shutdown wants it closed
sooner than that, and tests want a fresh one for the next identity).
"""

import contextlib
import contextvars
import os
import threading
import time

from kernel_bench import ids as kb_ids

from . import nvtx_compat
from .nvtx_names import PHASE_NAME_RE, STEP_DOMAIN, STEP_MESSAGE, phase_domain
from .writer import StepFileWriter

__all__ = ["step", "phase", "close"]

_current_step = contextvars.ContextVar("accelbench_step_current_step", default=None)

_lock = threading.Lock()
_state = {"writer": None, "identity": None, "default_attempt": None}


def _resolve(value):
    return value() if callable(value) else value


def _default_attempt():
    """A random attempt id, generated once per process and reused for
    every later call that needs one (RFC #169 section 4: "otherwise a
    random ID per process start" -- a *fresh* id on every call would
    reopen a new, differently-named step file on every single
    ``step``/``phase`` write instead of once per process; a fixed
    default such as the literal string ``"0"`` would let two unrelated
    runs started in the same working directory with no attempt set
    collide on one path and silently merge their step files)."""
    with _lock:
        if _state["default_attempt"] is None:
            _state["default_attempt"] = kb_ids.default_attempt()
        return _state["default_attempt"]


def _env_replica(environ):
    """``ACCELBENCH_REPLICA`` (section 14), read directly rather than
    through ``kernel_bench.ids.env_run_identity`` (which carries only
    ``run_id``/``run_kind``/``attempt`` -- its own docstring says a
    caller that needs replica or rank reads the corresponding ``ENV_*``
    variable itself). Mirrors ``kernel_bench.cli.py``'s own reading of the
    same variable: ``None`` when unset, and a clear error on anything
    that is not a non-negative integer, rather than a silent fallback."""
    raw = environ.get(kb_ids.ENV_REPLICA)
    if raw is None:
        return None
    if not raw.isdigit():
        raise kb_ids.RunIdentityError(f"{kb_ids.ENV_REPLICA}={raw!r} is not a non-negative integer")
    return int(raw)


def _env_rank(environ):
    """``RANK`` (torch.distributed's own variable, section 14), read
    directly for the step file's own ``rank`` field and its
    ``steps-rank<rank>.jsonl`` path. Defaults to 0 when unset: an
    untracked rank is still one rank, not an error. A rank that *is* set
    but is not a non-negative integer is refused with a clear error,
    mirroring ``_env_replica`` above, rather than silently defaulting to
    0 the way a genuinely unset ``RANK`` does."""
    raw = environ.get(kb_ids.ENV_RANK)
    if raw is None:
        return 0
    if not raw.isdigit():
        raise kb_ids.RunIdentityError(f"{kb_ids.ENV_RANK}={raw!r} is not a non-negative integer")
    return int(raw)


def _writer_for(environ):
    # kernel_bench.ids.env_run_identity reads the environment "without
    # judging whether any of it is even well-formed" and defers
    # validation to "each caller... at the point it decides to return
    # it" -- accelbench_step is exactly such a caller for run_id and
    # attempt (both share the Pod-label-safe id rule, kernel_bench.ids.
    # validate_run_id's own docstring), so both are validated here, once,
    # before either opens a writer or is woven into a path.
    environ = os.environ if environ is None else environ
    raw = kb_ids.env_run_identity(environ)
    if raw["run_id"] is None:
        raise kb_ids.RunIdentityError(
            "ACCELBENCH_RUN_ID is not set; accelbench_step needs it to write the step file's "
            "run_id field (RFC #169 section 14)")
    kb_ids.validate_run_id(raw["run_id"])
    attempt = raw["attempt"] if raw["attempt"] is not None else _default_attempt()
    kb_ids.validate_run_id(attempt)
    replica = _env_replica(environ)
    identity = {
        "run_id": raw["run_id"],
        "replica": replica if replica is not None else 0,
        "attempt": attempt,
        "rank": _env_rank(environ),
    }
    with _lock:
        if _state["writer"] is not None and _state["writer"].pid != os.getpid():
            # A forked child inherits this module's `_state` -- including
            # the parent's already-open `StepFileWriter` object -- by
            # value, not by re-running this function; reusing it here
            # would make the child a second, concurrent writer into the
            # same file (RFC #169 section 7: "no two writers append to
            # one file"), unless the fork happened before the first
            # step()/phase() of either process. This is a real misuse to
            # fix loudly, not one to paper over by silently reopening a
            # fresh writer under the same identity, which would only
            # move the same two-writers-one-file problem to a different
            # pair of file handles.
            raise RuntimeError(
                f"accelbench_step's process-wide writer was opened by pid {_state['writer'].pid}, "
                f"but this is pid {os.getpid()} -- this looks like a forked child process "
                "reusing its parent's writer, which RFC #169 section 7 forbids (\"no two "
                "writers append to one file\"). Call accelbench_step.close() in the child "
                "before its first step()/phase(), and give the child its own identity (for "
                "example a distinct RANK or ACCELBENCH_ATTEMPT) if it needs to write its own "
                "step file.")
        if _state["writer"] is None or _state["identity"] != identity:
            # Built before anything is mutated, and before the old
            # writer (if any) is closed: StepFileWriter's own
            # constructor can raise (the new identity's path already
            # holds a different identity's lines), and closing the old
            # writer first would then leave it cached, but closed,
            # under its own still-unchanged identity -- a later call
            # that legitimately returns to that old identity would get
            # back a writer whose file handle is already closed, instead
            # of either reopening cleanly or failing loudly again.
            path = os.path.join("artifacts", f"{identity['replica']}-{identity['attempt']}",
                                 f"steps-rank{identity['rank']}.jsonl")
            new_writer = StepFileWriter(path, identity["run_id"], identity["replica"],
                                         identity["attempt"], identity["rank"])
            old_writer = _state["writer"]
            _state["writer"] = new_writer
            _state["identity"] = identity
            if old_writer is not None:
                old_writer.close()
        return _state["writer"]


def close():
    """Close the process-wide step file writer, if one was opened. The next
    ``step``/``phase`` use re-opens (or re-creates) it from the
    environment. Does not forget the process's own random default
    attempt (``_default_attempt``): closing and reopening the writer
    mid-process must not start writing a second file under a second,
    newly rolled attempt id."""
    with _lock:
        if _state["writer"] is not None:
            _state["writer"].close()
        _state["writer"] = None
        _state["identity"] = None


class step(contextlib.ContextDecorator):
    """``with step(n):`` or ``@step(n)``: one training iteration or one
    engine iteration (RFC #169 section 14). Opens an NVTX range in the
    ``accelbench.step`` domain (a constant message, ``n`` as its int64
    payload -- a per-step message would give every step its own NVTX
    name, breaking a by-name summary), and on exit
    appends one line (``phase: null``) to this rank's step file. ``n`` may
    be an ``int`` or a zero-argument callable returning one, resolved at
    enter time -- needed for the decorator form, where the same wrapped
    function runs once per step with a changing number.

    ``environ``, when given, overrides ``os.environ`` for the identity read
    on this use (for tests; production code leaves it unset)."""

    def __init__(self, n, environ=None):
        self._n = n
        self._environ = environ

    def _recreate_cm(self):
        # A decorated function reuses one `step` instance across every
        # call by default (`ContextDecorator`'s own `_recreate_cm`
        # returns `self`); that instance's `__enter__`/`__exit__` store
        # per-call state (`_start_ns`, `_cm`, `_token`) on `self`, so two
        # overlapping calls -- two threads, or one recursive call --
        # clobber each other's state. A fresh instance per call fixes
        # this.
        return step(self._n, environ=self._environ)

    def __enter__(self):
        # Resolved before the body runs: a missing ACCELBENCH_RUN_ID (or
        # any other identity error) must fail here, loudly and on its own, not only
        # once __exit__ tries to write the interval line -- deferring it
        # would mean a body that itself raises an exception has that
        # exception silently replaced by this one, the moment __exit__
        # runs, hiding the real failure behind a confusing identity error
        # on every single step()/phase() use in a misconfigured process.
        self._writer = _writer_for(self._environ)
        self._resolved_n = int(_resolve(self._n))
        self._token = _current_step.set(self._resolved_n)
        self._cm = nvtx_compat.annotate(STEP_DOMAIN, STEP_MESSAGE, payload=self._resolved_n)
        self._cm.__enter__()
        self._start_ns = time.monotonic_ns()
        return self

    def __exit__(self, exc_type, exc, tb):
        end_ns = time.monotonic_ns()
        self._cm.__exit__(exc_type, exc, tb)
        _current_step.reset(self._token)
        self._writer.write_interval(self._resolved_n, None, self._start_ns, end_ns)
        return False


class phase(contextlib.ContextDecorator):
    """``with phase("prefill"):`` or ``@phase("forward")``: a part of a
    step (RFC #169 section 14: forward, backward, prefill, decode,
    optimizer, rollout, ... -- the vocabulary is open). ``name`` must match
    ``[a-z][a-z0-9_]*`` and is checked eagerly, at
    construction (with ``fullmatch``, not ``match`` against a pattern
    ending in ``$``: ``$`` matches before a final newline, so
    ``"forward\\n"`` would otherwise pass), since a
    bad name is a programming error rather than a runtime condition to
    recover from mid-range.

    Opens an NVTX range in the ``accelbench.phase.<name>`` domain, with
    this phase's own step number (see below) as its int64 payload, the
    same way ``step`` carries its own number -- a
    reader can recover which step a phase belonged to from the capture
    alone, without the step file. The ``step`` number written into the
    step file line, and carried as the NVTX payload, comes from
    ``step_n`` when given (an ``int`` or a zero-argument callable,
    resolved at enter time, like ``step``'s own argument), otherwise from
    the innermost enclosing ``with step(...):`` of the same task/thread, or
    ``None`` when there is none."""

    def __init__(self, name, step_n=None, environ=None):
        if not PHASE_NAME_RE.fullmatch(name):
            raise ValueError(f"phase name {name!r} does not match [a-z][a-z0-9_]*")
        self._name = name
        self._step_n = step_n
        self._environ = environ

    def _recreate_cm(self):
        # Same reason as step._recreate_cm.
        return phase(self._name, step_n=self._step_n, environ=self._environ)

    def __enter__(self):
        # Resolved before the body runs -- same reason as step.__enter__, above.
        self._writer = _writer_for(self._environ)
        self._resolved_step = _resolve(self._step_n) if self._step_n is not None else _current_step.get()
        payload = int(self._resolved_step) if self._resolved_step is not None else None
        self._cm = nvtx_compat.annotate(phase_domain(self._name), self._name, payload=payload)
        self._cm.__enter__()
        self._start_ns = time.monotonic_ns()
        return self

    def __exit__(self, exc_type, exc, tb):
        end_ns = time.monotonic_ns()
        self._cm.__exit__(exc_type, exc, tb)
        step_n = int(self._resolved_step) if self._resolved_step is not None else None
        self._writer.write_interval(step_n, self._name, self._start_ns, end_ns)
        return False
