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

import contextlib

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


@contextlib.contextmanager
def _with_payload_fallback(message, domain, payload):
    try:
        with _nvtx.annotate(message=message, domain=domain, payload=payload):
            yield
    except TypeError:
        # This installed nvtx binding's annotate() does not accept payload=;
        # fall back to carrying the value in the message text only.
        with _nvtx.annotate(message=f"{message} payload={payload}", domain=domain):
            yield


def annotate(domain, message, payload=None):
    """An NVTX range (usable as ``with annotate(...):``) in ``domain`` named
    ``message``, with ``payload`` as its int64 payload when the installed
    binding accepts one (RFC #169 section 14: "the step number is the NVTX
    payload (int64)"). A no-op range when NVTX bindings are not importable."""
    if _nvtx is None:
        return _NullRange()
    if payload is None:
        return _nvtx.annotate(message=message, domain=domain)
    return _with_payload_fallback(message, domain, payload)
