"""accelbench_step: the optional helper of RFC #169 section 14.

Reads the ``ACCELBENCH_*`` environment variables (CONTRACT.md #1), opens
NVTX ranges in the ``accelbench.step`` / ``accelbench.phase.<phase>``
domains (CONTRACT.md #2), and appends to this rank's step file,
``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl`` (CONTRACT.md #3) --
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
instead of a value, and it is resolved on every call:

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
import re
import threading
import time

from . import ids, nvtx_compat
from .writer import StepFileWriter

__all__ = ["step", "phase", "close"]

_PHASE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")

_current_step = contextvars.ContextVar("accelbench_step_current_step", default=None)

_lock = threading.Lock()
_state = {"writer": None, "identity": None}


def _resolve(value):
    return value() if callable(value) else value


def _writer_for(environ):
    identity = ids.env_run_identity(os.environ if environ is None else environ)
    if identity["run_id"] is None:
        raise ids.InvalidRunIdentity(
            "ACCELBENCH_RUN_ID is not set; accelbench_step needs it to write the step file's "
            "run_id field (RFC #169 section 14)")
    with _lock:
        if _state["writer"] is None or _state["identity"] != identity:
            if _state["writer"] is not None:
                _state["writer"].close()
            path = os.path.join("artifacts", f"{identity['replica']}-{identity['attempt']}",
                                 f"steps-rank{identity['rank']}.jsonl")
            _state["writer"] = StepFileWriter(path, identity["run_id"], identity["replica"],
                                               identity["attempt"], identity["rank"])
            _state["identity"] = identity
        return _state["writer"]


def close():
    """Close the process-wide step file writer, if one was opened. The next
    ``step``/``phase`` use re-opens (or re-creates) it from the
    environment."""
    with _lock:
        if _state["writer"] is not None:
            _state["writer"].close()
        _state["writer"] = None
        _state["identity"] = None


class step(contextlib.ContextDecorator):
    """``with step(n):`` or ``@step(n)``: one training iteration or one
    engine iteration (RFC #169 section 14). Opens an NVTX range in the
    ``accelbench.step`` domain with ``n`` as its payload, and on exit
    appends one line (``phase: null``) to this rank's step file. ``n`` may
    be an ``int`` or a zero-argument callable returning one, resolved at
    enter time -- needed for the decorator form, where the same wrapped
    function runs once per step with a changing number.

    ``environ``, when given, overrides ``os.environ`` for the identity read
    on this use (for tests; production code leaves it unset)."""

    def __init__(self, n, environ=None):
        self._n = n
        self._environ = environ

    def __enter__(self):
        self._resolved_n = int(_resolve(self._n))
        self._token = _current_step.set(self._resolved_n)
        self._cm = nvtx_compat.annotate("accelbench.step", f"step {self._resolved_n}",
                                         payload=self._resolved_n)
        self._cm.__enter__()
        self._start_ns = time.monotonic_ns()
        return self

    def __exit__(self, exc_type, exc, tb):
        end_ns = time.monotonic_ns()
        self._cm.__exit__(exc_type, exc, tb)
        _current_step.reset(self._token)
        _writer_for(self._environ).write_interval(self._resolved_n, None, self._start_ns, end_ns)
        return False


class phase(contextlib.ContextDecorator):
    """``with phase("prefill"):`` or ``@phase("forward")``: a part of a
    step (RFC #169 section 14: forward, backward, prefill, decode,
    optimizer, rollout, ... -- the vocabulary is open). ``name`` must match
    ``[a-z][a-z0-9_]*`` (CONTRACT.md #2) and is checked eagerly, at
    construction, since a bad name is a programming error rather than a
    runtime condition to recover from mid-range.

    Opens an NVTX range in the ``accelbench.phase.<name>`` domain. The
    ``step`` number written into the step file line comes from
    ``step_n`` when given (an ``int`` or a zero-argument callable,
    resolved at enter time, like ``step``'s own argument), otherwise from
    the innermost enclosing ``with step(...):`` of the same task/thread, or
    ``None`` when there is none."""

    def __init__(self, name, step_n=None, environ=None):
        if not _PHASE_NAME_RE.match(name):
            raise ValueError(f"phase name {name!r} does not match [a-z][a-z0-9_]*")
        self._name = name
        self._step_n = step_n
        self._environ = environ

    def __enter__(self):
        self._resolved_step = _resolve(self._step_n) if self._step_n is not None else _current_step.get()
        self._cm = nvtx_compat.annotate(f"accelbench.phase.{self._name}", self._name)
        self._cm.__enter__()
        self._start_ns = time.monotonic_ns()
        return self

    def __exit__(self, exc_type, exc, tb):
        end_ns = time.monotonic_ns()
        self._cm.__exit__(exc_type, exc, tb)
        step_n = int(self._resolved_step) if self._resolved_step is not None else None
        _writer_for(self._environ).write_interval(step_n, self._name, self._start_ns, end_ns)
        return False
