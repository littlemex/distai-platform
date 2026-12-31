"""Best-effort NVTX ranges: the helper's only dependency (RFC #169 section 1,
"Helper"), imported lazily and only here, so that everything else in
``accelbench_step`` keeps working -- still measuring with
``time.monotonic_ns`` and still writing the step file -- when NVTX bindings
are not importable (RFC #169 section 14, "Scope and owners": "The helper
... reads the variables, opens the NVTX ranges and writes
``steps-rank<rank>.jsonl``"; the step file must exist either way).

PROVISIONAL (not run on real hardware by this issue; see REPORT.md): the
binding assumed here is the ``nvtx`` package (NVIDIA's open-source Python
bindings for NVTX, ``pip install nvtx``), used as
``nvtx.annotate(message=..., domain=..., payload=...)``. Its ``payload``
keyword is new enough that an older installed version may not accept it;
this module degrades to embedding the payload in the message text instead
of raising, so "the step number is the NVTX payload (int64)" (RFC #169
section 14) is met on a binding that supports it and visible, if not
machine-readable from the payload field, on one that does not.
"""

try:
    import nvtx as _nvtx
except ImportError:  # pragma: no cover - exercised by injecting a fake module
    _nvtx = None

NVTX_AVAILABLE = _nvtx is not None


class _NullRange:
    """A no-op range: used in place of a real NVTX range when NVTX bindings
    are not importable, so callers never need to branch on availability."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class _PayloadFallbackRange:
    """Opens ``_nvtx.annotate(..., payload=payload)``; if the installed
    binding's ``annotate()`` rejects ``payload=`` (a ``TypeError`` raised
    while *building or entering* the real NVTX range), re-opens it
    without that keyword and folds the value into the message text
    instead.

    Review finding 7: an earlier version of this fallback wrapped the
    caller's own ``with`` body in the same ``try/except TypeError`` used
    to detect an unsupported keyword, as a ``@contextlib.contextmanager``
    generator with the body's ``yield`` inside the ``try``. A
    ``TypeError`` raised by the caller's own code was then
    indistinguishable from "this binding does not accept ``payload=``",
    so it was silently treated as the latter and the generator was
    entered a second time -- which raises ``RuntimeError: generator
    didn't stop after throw()`` instead of propagating the caller's
    original exception, and skips the rest of ``step.__exit__``/
    ``phase.__exit__`` (resetting the step ``ContextVar``, writing the
    step file's line). Building and entering the real range is the only
    thing this class's ``try`` ever covers; the caller's body runs
    entirely outside it, under the real (or already-chosen fallback)
    NVTX range, so a ``TypeError`` raised there is never caught here at
    all."""

    def __init__(self, domain, message, payload):
        self._domain = domain
        self._message = message
        self._payload = payload
        self._cm = None

    def __enter__(self):
        try:
            cm = _nvtx.annotate(message=self._message, domain=self._domain, payload=self._payload)
            cm.__enter__()
        except TypeError:
            cm = _nvtx.annotate(message=f"{self._message} payload={self._payload}", domain=self._domain)
            cm.__enter__()
        self._cm = cm
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._cm.__exit__(exc_type, exc, tb)


def annotate(domain, message, payload=None):
    """An NVTX range (usable as ``with annotate(...):``) in ``domain`` named
    ``message``, with ``payload`` as its int64 payload when the installed
    binding accepts one (RFC #169 section 14: "the step number is the NVTX
    payload (int64)"). A no-op range when NVTX bindings are not importable."""
    if _nvtx is None:
        return _NullRange()
    if payload is None:
        return _nvtx.annotate(message=message, domain=domain)
    return _PayloadFallbackRange(domain, message, payload)
