"""The backend plug-in protocol and registry (RFC #169 sections 1 and 3).

A backend supplies everything the engine (``runner.py``) needs to run a
case on a real device: accelerator/toolchain info, a device object
(``sync``/``free``/``profiler_start``/``profiler_stop``/``clock_sampler``),
the implementations for an op, a timer for a timing method, an accuracy
check and a case factory. The engine calls only the methods below; it
never imports an accelerator package itself (``tests/unit/
test_core_imports.py`` checks this statically for every module listed
there), so a backend that needs no accelerator at all -- a test's fake CPU
backend -- can stand in for ``cuda`` without the rest of the package
noticing.

Backends are found by name: a small built-in table for the one that ships
in this package (``cuda``), then the ``accelbench.backends`` entry point
group (``importlib.metadata``), so a backend packaged and installed
separately -- a future Neuron backend, or a test's fake CPU backend -- is
found exactly the same way a real plug-in would be after this project is
extracted (RFC #169 section 13 step 7).
"""

import importlib
from dataclasses import dataclass, field
from typing import Callable, Optional, Tuple

ENTRY_POINT_GROUP = "accelbench.backends"

# The one backend that ships in this package; every other name is looked
# up through entry points only, so this table does not grow with each
# backend added outside this repository.
_BUILTIN = {"cuda": ("kernel_bench.backends.cuda", "BACKEND")}


class BackendNotFound(ValueError):
    """No backend of this name is built in or registered through
    ``accelbench.backends`` (section 3)."""


@dataclass(frozen=True)
class Backend:
    """One backend's implementation of every plug-in point the engine
    needs. Every field is required except the few explicitly optional
    ones (profiling, NVTX): a backend that cannot do something still
    names a callable that says so clearly (``ValueError``/``KeyError``),
    rather than leaving the engine to guess from a missing attribute."""

    name: str
    # () -> a device object with sync/free/profiler_start/profiler_stop/
    # clock_sampler(accelerator).
    device: Callable[[], object]
    # (index) -> the record's accelerator dict (common fields plus
    # details, details_schema already set; RFC #169 section 3).
    accelerator_info: Callable[[int], dict]
    # () -> the record's toolchain dict, same shape.
    toolchain_info: Callable[[], dict]
    # (index) -> this backend's notion of compute capability (opaque to
    # the engine; only ever handed back to this backend's own functions).
    capability: Callable[[int], object]
    # (op) -> every Impl this backend has for the op (the engine's
    # ``select`` filters this by name, default-selection and
    # availability; the policy itself stays in the engine, common across
    # backends, RFC #169 section 12).
    implementations_for: Callable[[str], list]
    # (op, name) -> Impl, raising KeyError when unknown.
    by_name: Callable[[str, str], object]
    # (op, shape, dtype, layout_token, dist, seed) -> a case object with a
    # ``layout()`` method, the implementations' own input.
    make_case: Callable
    # (method) -> a timer callable ``(call, launches) -> (device_ms,
    # cpu_issue_ms_or_None)``, raising ValueError for an unsupported
    # method name.
    timer: Callable[[str], Callable]
    # The method names ``timer`` accepts (CLI help/validation only).
    timer_methods: Tuple[str, ...]
    # (op) -> a callable(case, outputs) -> accuracy dict, or None when
    # this backend has no accuracy check for the op.
    accuracy_check: Callable[[str], Optional[Callable]]
    # The tuned-config store and the Triton autotuner-cache management
    # (reset/lookup/pin) are deliberately *not* plug-in points here: they
    # are themselves backend-agnostic (duck-typed over whatever
    # ``impl.autotuner()`` returns, no accelerator import at module scope)
    # and stay as direct engine-level calls into ``impls``/``tuned_store``
    # (RFC #169 section 12: "common across backends" -- PROVISIONAL, see
    # REPORT.md).
    # (rec) -> the common accelerator/toolchain detail-schema strings this
    # backend writes (RFC #169 section 3); used only for documentation and
    # the one place record shapes are asserted in tests.
    details_schema_accelerator: str = ""
    details_schema_toolchain: str = ""
    # (name) -> the string to push as an NVTX range, and () -> pop it;
    # both None when this backend has no NVTX (profiling unsupported).
    nvtx_push: Optional[Callable[[str], None]] = None
    nvtx_pop: Optional[Callable[[], None]] = None
    # Whether ``profile`` mode (Nsight Systems/Compute) is implemented.
    supports_profiling: bool = False
    # (opts, writer) -> an exit status; only called when
    # ``supports_profiling`` is true.
    profile_run: Optional[Callable] = None
    extra: dict = field(default_factory=dict)


def get_backend(name):
    """The ``Backend`` named ``name``: the built-in table first, then the
    ``accelbench.backends`` entry point group. Raises ``BackendNotFound``
    when neither has it, or when the thing found is not a ``Backend`` with
    this name (a miswired entry point is a configuration error, not a
    silent fallback)."""
    builtin = _BUILTIN.get(name)
    if builtin is not None:
        module_name, attr = builtin
        backend = getattr(importlib.import_module(module_name), attr)
    else:
        backend = _from_entry_points(name)
    if backend is None:
        raise BackendNotFound(
            f"no backend named {name!r} (looked in the built-in backend and the "
            f"{ENTRY_POINT_GROUP!r} entry point group)")
    if not isinstance(backend, Backend) or backend.name != name:
        raise BackendNotFound(f"backend {name!r} resolved to {backend!r}, not a Backend named {name!r}")
    return backend


def _from_entry_points(name):
    import importlib.metadata as md

    try:
        eps = md.entry_points(group=ENTRY_POINT_GROUP)
    except TypeError:
        # Python 3.9's EntryPoints has no group= keyword on entry_points().
        eps = md.entry_points().get(ENTRY_POINT_GROUP, [])
    for ep in eps:
        if ep.name == name:
            return ep.load()
    return None
