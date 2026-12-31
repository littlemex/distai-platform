"""Best-effort NVTX ranges: the helper's only *optional* dependency (RFC
#169 section 1, "Helper"; it also depends on ``kernel_bench.ids``, this
directory's own stdlib-only core, see ``accelbench_step/README.md``),
imported lazily and only here, so that everything else in
``accelbench_step`` keeps working -- still measuring with
``time.monotonic_ns`` and still writing the step file -- when NVTX
bindings are not importable (RFC #169 section 14, "Scope and owners":
"The helper ... reads the variables, opens the NVTX ranges and writes
``steps-rank<rank>.jsonl``"; the step file must exist either way).

The binding assumed here is the ``nvtx`` package (NVIDIA's open-source
Python bindings for NVTX, ``pip install "nvtx>=0.2.10"`` -- see
``accelbench_step/README.md``'s "Installing" section), used as
``nvtx.annotate(message=..., domain=..., payload=...)``. 0.2.10 is the
first released version whose ``annotate()`` accepts a ``payload=``
keyword at all (confirmed against the real PyPI sdists of 0.2.5, 0.2.8
and 0.2.10: ``nvtx.py``'s ``annotate.__init__`` gained the parameter
between those two releases, with no ``0.2.9`` ever published). An
earlier version of this module instead detected an older, unpinned
install's missing keyword at call time (a ``TypeError`` from
``annotate(payload=...)``) and folded the payload into the message text
as a fallback -- deleted: pinning a real minimum version neither guesses
nor needs a second, harder-to-test code path for a binding this
repository does not actually support running against.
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


def annotate(domain, message, payload=None):
    """An NVTX range (usable as ``with annotate(...):``) in ``domain`` named
    ``message``, with ``payload`` as its int64 payload (RFC #169 section 14:
    "the step number is the NVTX payload (int64)"). A no-op range when NVTX
    bindings are not importable."""
    if _nvtx is None:
        return _NullRange()
    return _nvtx.annotate(message=message, domain=domain, payload=payload)
