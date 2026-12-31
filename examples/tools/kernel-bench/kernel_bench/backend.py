"""The backend plug-in protocol and registry (RFC #169 sections 1 and 3).

A backend supplies everything the engine (``runner.py``) needs to run a
case on a real device: the already-shaped accelerator/toolchain records, a
device object (``sync``/``free``/``profiler_start``/``profiler_stop``/
``clock_sampler``), the implementations for an op, a timer for a timing
method, an accuracy check, a case factory, a clock-policy reading and
(optionally) tuned-configuration reuse. The engine calls only the methods
below; it never imports an accelerator package itself, nor an
implementation module such as ``impls``/``triton_kernels``
(``tests/unit/test_core_imports.py`` checks this statically for every
module listed there -- the engine never calls ``impls``/``tuned_store``
directly for tuned-configuration reuse either, so a second backend's own
autotuner never gets CUDA-shaped cache operations applied to it). A
backend that needs no accelerator at all -- a test's
fake CPU backend -- can stand in for ``cuda`` without the rest of the
package noticing.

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

# accelerator.{type,name,driver,index} are the record's common fields (RFC
# #169 section 3); everything else a backend's flat info dict carries moves
# to accelerator.details / toolchain.details.
_ACCELERATOR_COMMON = ("type", "name", "driver", "index")


class BackendNotFound(ValueError):
    """No backend of this name is built in or registered through
    ``accelbench.backends`` (section 3), the thing registered under that
    name is not a ``Backend``, or loading it raised -- a broken plug-in
    must not crash the CLI with a traceback."""


def _is_already_shaped_accelerator(info):
    return "details" in info and "index" in info


def shape_accelerator(flat, details_schema):
    """A backend's flat accelerator-info dict, reshaped into
    accelbench/v1alpha1's ``accelerator`` (common fields only, everything
    else under ``details``, which always carries ``details_schema``);
    idempotent on a dict already in that shape. ``details_schema`` is
    required and must be a non-empty string, checked for emptiness and
    not only ``is None`` (``"" is not None``, so an unset
    ``details_schema`` would otherwise be tagged with the empty string
    instead of raising a clear error here) -- every backend calls this
    with its own schema string, so the engine itself never has a CUDA
    (or any other backend's) default to fall back on."""
    if not details_schema:
        raise ValueError(f"details_schema must be a non-empty string, got {details_schema!r}")
    if _is_already_shaped_accelerator(flat):
        details = dict(flat.get("details") or {})
        details.setdefault("details_schema", details_schema)
        return {**flat, "details": details}
    common = {k: flat.get(k) for k in _ACCELERATOR_COMMON}
    details = {k: v for k, v in flat.items() if k not in _ACCELERATOR_COMMON}
    details.setdefault("details_schema", details_schema)
    common["details"] = details
    return common


def _is_already_shaped_toolchain(info):
    return "versions" in info and "packages" not in info


def shape_toolchain(flat, details_schema, version_keys=()):
    """A backend's flat toolchain-info dict, reshaped into
    accelbench/v1alpha1's ``toolchain`` (``name``, ``versions`` -- every
    package version this backend wants a comparison to key or warn on,
    named by ``version_keys`` -- and ``details`` for everything else,
    which always carries ``details_schema``); idempotent, the same as
    ``shape_accelerator``. ``details_schema`` is required and non-empty,
    for the same reason."""
    if not details_schema:
        raise ValueError(f"details_schema must be a non-empty string, got {details_schema!r}")
    if _is_already_shaped_toolchain(flat):
        details = dict(flat.get("details") or {})
        details.setdefault("details_schema", details_schema)
        return {**flat, "details": details}
    versions = dict(flat.get("packages") or {})
    versions.update({k: flat[k] for k in version_keys if k in flat})
    details = {k: v for k, v in flat.items() if k not in ("name", "packages") and k not in version_keys}
    details.setdefault("details_schema", details_schema)
    return {"name": flat.get("name"), "versions": versions, "details": details}


def default_clock_policy(accelerator):  # noqa: ARG001 - the signature every backend's own override matches
    """The neutral ``clock_policy`` every backend starts from: ``mode``
    stays ``unknown`` until RFC #169 step 8a reads a
    real clock-lock observation; a backend that has something to say about
    its own clock limits returns its own dict built from this shape
    instead of calling this function, as ``backends.cuda`` does."""
    return {
        "mode": "unknown", "set_by": None,
        "evidence": ["no clock_policy declaration or clock-lock observation is read yet (RFC #169 step 8a)"],
        "requested": [], "limits": [],
    }


@dataclass(frozen=True)
class Backend:
    """One backend's implementation of every plug-in point the engine
    needs. Every field is required except the few explicitly optional
    ones (profiling, NVTX, tuned-configuration reuse): a backend that
    cannot do something still names a callable that says so clearly
    (``ValueError``/``KeyError``), rather than leaving the engine to guess
    from a missing attribute."""

    name: str
    # () -> a device object with sync/free/profiler_start/profiler_stop/
    # clock_sampler(accelerator).
    device: Callable[[], object]
    # (index) -> the record's accelerator dict, already shaped (common
    # fields plus details, details_schema already set and non-empty --
    # RFC #169 section 3: the engine does not reshape this itself, so it
    # has no CUDA default to silently fall back on).
    accelerator_record: Callable[[int], dict]
    # () -> the record's toolchain dict, same shape.
    toolchain_record: Callable[[], dict]
    # (index) -> this backend's notion of compute capability (opaque to
    # the engine; only ever handed back to this backend's own functions).
    capability: Callable[[int], object]
    # (accelerator) -> {mode, set_by, evidence, requested, limits}; start
    # from ``default_clock_policy`` and add to it.
    clock_policy: Callable[[dict], dict]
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
    # The method names ``timer`` accepts, and which of them the engine
    # must calibrate a launch count for first (never a literal name such
    # as ``"events"`` special-cased in the engine, which would make a
    # backend with a timer named anything else uncalibratable through the
    # CLI without an engine edit). Every name in ``calibrated_timers``
    # must also be in ``timer_methods``.
    timer_methods: Tuple[str, ...]
    calibrated_timers: Tuple[str, ...] = ()
    # The default ``--timer`` method when the CLI was given none; must be
    # one of ``timer_methods``.
    default_timer: str = ""
    # (op) -> a callable(case, outputs) -> accuracy dict, or None when
    # this backend has no accuracy check for the op.
    accuracy_check: Callable[[str], Optional[Callable]] = None
    # Tuned-configuration reuse: an object
    # with ``reset(autotuner)``, ``use_cached_config(autotuner, config) ->
    # bool``, ``enable_disk_cache(autotuner)``,
    # ``last_disk_cache_hit(autotuner) -> bool | None``,
    # ``pin(autotuner, call) -> call`` and
    # ``compatibility_key(toolchain) -> object`` (anything comparable with
    # ``==``; the engine uses it only to decide whether a stored config
    # may be replayed under the current toolchain, never to read into it
    # for any other reason). ``None`` when this backend has no tunable
    # implementation at all; the engine then skips tuned-store/disk-cache
    # lookup for every implementation of this backend. The tuned-config
    # *store* itself (``tuned_store.py``) stays in the engine as a plain
    # JSON file format with no backend-specific key of its own.
    tuning: Optional[object] = None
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

    def __post_init__(self):
        """A backend that simply omits an optional field must fail here,
        at construction, not later and confusingly deep inside the engine:
        ``accuracy_check`` left at its bare ``None`` default would make the
        engine call ``None(op)`` the first time anything asked for an
        accuracy check (a backend with genuinely no check for any op must
        still name a callable that says so, ``lambda op: None``, not an
        absent attribute); and a ``default_timer`` that is not one of this
        backend's own ``timer_methods`` (empty by omission, or simply
        wrong) was accepted silently all the way through
        ``cli.py``'s own validation (fixed there too, for ``--timer``
        left unset) until ``ctx.backend.timer("")`` finally raised, deep
        inside ``run_case``, outside any ``try`` the caller could give a
        clean record from. A backend that genuinely has no timer support
        at all (``timer_methods=()``, every test stub here) is still
        allowed to leave ``default_timer`` empty; the check only applies
        once there is something to be a member of."""
        if not callable(self.accuracy_check):
            raise TypeError(
                f"Backend {self.name!r}.accuracy_check must be a callable (op) -> Optional[Callable], "
                "never bare None -- a backend with no accuracy check for any op still names one "
                "that returns None for every op")
        if isinstance(self.timer_methods, str):
            # ("events") with no trailing comma is the plain string
            # "events", not a one-element tuple -- every check below that
            # does ``x not in self.timer_methods`` would then be a
            # substring test, not a membership test, so a bogus method
            # name that happens to be a substring of the real one (e.g.
            # "event") would wrongly pass.
            raise TypeError(
                f"Backend {self.name!r}.timer_methods is the string {self.timer_methods!r}, not a tuple "
                f"of method names -- did you mean ({self.timer_methods!r},) with a trailing comma?")
        if self.timer_methods and self.default_timer not in self.timer_methods:
            raise ValueError(
                f"Backend {self.name!r}.default_timer {self.default_timer!r} is not one of its own "
                f"timer_methods {self.timer_methods!r}")
        unknown_calibrated = [t for t in self.calibrated_timers if t not in self.timer_methods]
        if unknown_calibrated:
            raise ValueError(
                f"Backend {self.name!r}.calibrated_timers {unknown_calibrated!r} not in its own "
                f"timer_methods {self.timer_methods!r}")
        if self.supports_profiling and self.profile_run is None:
            raise ValueError(
                f"Backend {self.name!r}.supports_profiling is True but profile_run is None -- "
                "the engine's profile mode would call None(opts, writer) the first time anything ran it")
        if (self.nvtx_push is None) != (self.nvtx_pop is None):
            raise ValueError(
                f"Backend {self.name!r} has nvtx_push={self.nvtx_push!r} but nvtx_pop={self.nvtx_pop!r} -- "
                "both must be given together or both left None; one without the other leaves an NVTX "
                "range pushed with nothing to ever pop it, or tries to pop a range nothing ever pushed")


def get_backend(name):
    """The ``Backend`` named ``name``: the built-in table first, then the
    ``accelbench.backends`` entry point group. Raises ``BackendNotFound``
    when neither has it, when loading it raises, when two entry points
    claim the same name, or when the thing found is not a ``Backend`` with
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
        eps = list(md.entry_points(group=ENTRY_POINT_GROUP))
    except TypeError:
        # Python 3.9's EntryPoints has no group= keyword on entry_points().
        eps = list(md.entry_points().get(ENTRY_POINT_GROUP, []))
    matches = [ep for ep in eps if ep.name == name]
    if len(matches) > 1:
        raise BackendNotFound(
            f"{len(matches)} entry points in {ENTRY_POINT_GROUP!r} are named {name!r}: "
            f"{[str(ep.value) for ep in matches]}")
    if not matches:
        return None
    try:
        return matches[0].load()
    except Exception as e:  # noqa: BLE001 - a broken plug-in is BackendNotFound, not a traceback
        raise BackendNotFound(f"backend {name!r} ({matches[0].value}) failed to load: {type(e).__name__}: {e}") \
            from e
