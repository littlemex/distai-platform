"""Instrumenting a vLLM engine's own step loop with accelbench_step's
``step()``/``phase()`` at the call site (RFC #169 section 14's "serving"
wrapper).

Checked against vLLM 0.34.0 with torch 2.14.0+cu130 (see
``accelbench_attribution/README.md``'s "Known issue: capturing shapes
under vLLM needs --enforce-eager" note; this module is a documented,
pinned wrapper for this engine loop:
``vllm.v1.engine.core.EngineCore.run_busy_loop`` calls
``self.step_fn()`` once per scheduling iteration, where ``step_fn`` is
set, once, in ``EngineCore.__init__``, to ``self.step`` when
``self.batch_queue is None`` or ``self.step_with_batch_queue`` otherwise
(``self.batch_queue`` is non-``None`` whenever
``vllm_config.max_concurrent_batches > 1``). vLLM 0.34.0 defaults
``async_scheduling=True``, which makes ``max_concurrent_batches =
pipeline_parallel_size + 1`` (``2`` for a single-stage model) -- the
default config, not an edge case -- so a default run's ``step_fn`` is
always ``step_with_batch_queue``, never ``step``. This module patches
*both* methods in place (``patch_engine_core``, used by ``install()``),
sharing one step counter, with a ``phase("prefill")`` or
``phase("decode")`` around the wrapped call depending on whether the
scheduler had a request still waiting before this step started -- a
heuristic read from the scheduler's own queue, not something vLLM itself
reports as a stage name (see ``_stage_for``). Patching only ``step``
would instrument nothing at all on a default-config real serving run --
no exception, no step file, a capture with zero
``accelbench.step``/``accelbench.phase.*`` ranges, on a server that
served every request successfully. Only step-level attribution is supported: a step is not
broken down any further within one call, and ``--enforce-eager`` changes
the measured performance (``torch.compile``'s own warm-up and
recompilation cost otherwise shows up inside the first several steps'
own time).

Pinned, not best-effort: ``install()`` raises ``VllmVersionError`` on any
installed vllm whose version is not in ``CHECKED_VLLM_VERSIONS``, or
whose ``EngineCore`` has neither known step-loop entry point at all,
rather than silently patching nothing or patching a method whose own
behavior may have changed underneath this module since it was checked.

With ``VLLM_ENABLE_V1_MULTIPROCESSING`` left at its default (``True``,
vLLM's own default), ``EngineCore`` runs in a second process, not this
one, so ``install()`` patches a class object this process holds, then
depends on that *same* class object -- already patched -- still being
what the engine-core process sees once it constructs its own
``EngineCore`` and binds ``step_fn`` (inside ``EngineCore.__init__``,
before ``run_busy_loop`` is ever reached). Whether that holds depends
entirely on vLLM's own multiprocessing start method
(``vllm.utils.system_utils.get_mp_context``), decided once, lazily, the
first time an engine-core process is about to be launched:

* ``fork`` (vLLM's own default, ``VLLM_WORKER_MULTIPROC_METHOD=fork``):
  the engine-core process is a fork of this one's own memory, including
  whichever ``EngineCore`` class object -- patched or not -- this
  process already holds at the moment of the fork. Call ``install()``
  any time before that fork (before the engine is constructed, as
  above) and the forked child inherits the already-patched class;
  nothing in the child re-imports ``vllm.v1.engine.core`` or re-applies
  the patch, so there is exactly one patch to keep consistent, not two.
* ``spawn`` (forced by vLLM itself, overriding
  ``VLLM_WORKER_MULTIPROC_METHOD``, whenever this process has already
  initialized CUDA before the engine is constructed -- a plausible
  order for a workload that does its own GPU work before building a
  vLLM engine in the same process -- or set explicitly, or under a Ray
  actor, NUMA-pinned CPUs, or WSL): the engine-core process starts a
  fresh Python interpreter and re-imports ``vllm.v1.engine.core`` from
  scratch, with no memory shared with this process at all. This
  process's own patched class object is never seen there; the engine
  core's ``EngineCore`` is the original, unpatched class, so
  ``run_busy_loop`` calls the original ``step``/``step_with_batch_queue``
  the whole time -- with no exception, no step file, and a server that
  still serves every request successfully, exactly the silent failure
  the module docstring already warns about for patching only ``step``.
  Calling ``install()`` directly cannot reach into that second,
  differently-started process from here.

There are therefore two separate ways to install this hook, not one:

1. **In-process, directly**: call ``install()`` (this module's own
   public entry point) any time before the engine is constructed, as
   above. Reaches the engine-core process only under ``fork``.
   ``install()`` warns (``RuntimeWarning``, naming the plugin route
   below), rather than refusing outright, when it can tell at call
   time that ``spawn`` already applies (``VLLM_WORKER_MULTIPROC_METHOD``
   already ``"spawn"``, or ``torch`` already imported with CUDA already
   initialized in this process) -- a warning, not a refusal, because
   this same check is necessarily best-effort (this process's own state
   at call time only; CUDA initialized here *after* ``install()``
   returns but still before the engine is constructed would force
   ``spawn`` late enough that this check could not have caught it
   either way) and because the plugin route below makes ``install()``
   reaching the right process optional, not the only way to get there.
2. **As a vLLM plugin, declared once in this package's own packaging
   metadata**: ``pyproject.toml`` registers
   ``_general_plugin_entry_point`` (below) under vLLM's own
   ``vllm.general_plugins`` entry-point group, which
   ``vllm.plugins.load_general_plugins`` loads inside
   ``EngineCore.__init__`` itself -- in *every* process a vLLM
   installation starts that constructs an ``EngineCore`` at all,
   ``fork`` or ``spawn`` alike, since each such process runs that same
   ``__init__`` fresh and loads its own plugins there, before
   ``step_fn`` is ever bound. Reaching this route at all needs this
   package actually installed (``pip install -e
   examples/tools/kernel-bench``, so this source tree stays the one
   copy), not only importable off ``PYTHONPATH`` the way everything
   else in this project is documented to run -- entry points are read
   from installed distribution metadata, not from source alone.
   ``_general_plugin_entry_point`` is a deliberate no-op unless
   ``ACCELBENCH_VLLM_HOOK=1`` is also set, so merely having this
   package installed in some shared environment never changes an
   unrelated vLLM run that neither needs nor asked for it.

``patch_engine_core``/``patch_engine_core_step`` (the actual patch
logic) and ``_stage_for`` take a class/instance directly and import
nothing from ``vllm``: a unit test can check them against a fake
``EngineCore``-shaped class without vllm installed at all; only
``install()``/``_general_plugin_entry_point`` (vllm_hook's two public
entry points) import the real package and check its version.
"""

import importlib
import os
import sys
import warnings

CHECKED_VLLM_VERSIONS = ("0.34.0",)

# Every method name vllm.v1.engine.core.EngineCore.run_busy_loop might
# call once per scheduling iteration, across the versions this module has
# been checked against (see the module docstring's step_fn note) -- not a
# single hard-coded name, so a future checked version that adds a third
# entry point only needs this tuple extended, not a second code path.
STEP_METHOD_NAMES = ("step", "step_with_batch_queue")


class VllmVersionError(RuntimeError):
    """The installed vllm (or none at all) has not been checked against
    this module's patch of ``EngineCore`` (``CHECKED_VLLM_VERSIONS``), or
    its ``EngineCore`` has none of ``STEP_METHOD_NAMES`` at all even
    though its ``__version__`` matched (``patch_engine_core``'s own
    check)."""


def _multiprocessing_would_spawn(environ):
    """Best-effort, checked at ``install()`` call time only (see the
    module docstring's own caveat on this): ``True`` when this process
    already satisfies one of the two most likely, cheaply-checkable
    reasons vLLM would use ``spawn`` instead of ``fork`` for its
    engine-core process -- ``VLLM_WORKER_MULTIPROC_METHOD`` already set
    to ``"spawn"`` explicitly, or ``torch`` already imported into this
    process (checked via ``sys.modules`` rather than importing it here,
    so calling ``install()`` never itself triggers the very CUDA
    initialization this check is trying to detect) with a CUDA context
    already initialized. Does not replicate vLLM's own remaining
    ``spawn``-forcing conditions (a Ray actor, NUMA-pinned CPUs, WSL);
    those are checked by vLLM itself, not duplicated here, since
    replicating vllm.utils.system_utils._maybe_force_spawn's exact logic
    would be a second place for that logic to drift out of sync with
    vLLM's own, across versions, as this module's own pinned-version
    caution already avoids elsewhere. Used only to decide whether
    ``install()`` should warn (see the module docstring's two-route
    section); the plugin route below needs no such check at all, since
    it is loaded inside the right process either way."""
    if environ.get("VLLM_WORKER_MULTIPROC_METHOD") == "spawn":
        return True
    torch = sys.modules.get("torch")
    if torch is not None and getattr(torch, "cuda", None) is not None:
        try:
            return bool(torch.cuda.is_initialized())
        except Exception:  # pragma: no cover -- a torch build with no CUDA support at all
            return False
    return False


def _stage_for(engine):
    """``"prefill"`` when ``engine.scheduler.waiting`` is non-empty
    before this step runs (a request admitted but not yet running), else
    ``"decode"``. A step can legitimately do both -- admit a new request
    into the running batch and also decode requests already running --
    this only reports which one the step is *more* about, read from the
    scheduler's own queue, not a stage name vLLM itself assigns."""
    scheduler = getattr(engine, "scheduler", None)
    waiting = getattr(scheduler, "waiting", None)
    return "prefill" if waiting else "decode"


def patch_engine_core_step(cls, step_fn, phase_fn, name="step", counter=None):
    """Replace ``cls.<name>`` (default ``"step"``) in place with a
    version that opens ``step_fn(n)`` (an increasing counter, one per
    call) and, nested inside it, ``phase_fn(_stage_for(self))``, around
    the original call. Safe to call more than once on the same class (a
    second call is a no-op, marked by ``_accelbench_wrapped`` on the
    wrapper itself). Takes the context-manager factories
    (``accelbench_step.step``/``phase``) as arguments instead of
    importing them itself, so this function -- the actual patch logic,
    testable against a fake ``EngineCore`` class -- needs no
    ``ACCELBENCH_RUN_ID`` or any other accelbench_step environment
    variable set to be exercised directly.

    ``counter``: an optional ``{"n": int}`` dict to share across more
    than one patched name (``patch_engine_core`` below passes the same
    one to every ``STEP_METHOD_NAMES`` entry it patches, since a real
    engine instance only ever calls one of them, decided once at
    construction time -- see the module docstring). A fresh one of its
    own when omitted, so a lone call to this function needs no counter
    of its own to pass in.

    Returns ``True`` when it patched ``cls``, ``False`` when ``cls``
    already carried this module's wrapper (nothing to do)."""
    original = getattr(cls, name)
    if getattr(original, "_accelbench_wrapped", False):
        return False
    if counter is None:
        counter = {"n": 0}

    def wrapped(self, *args, **kwargs):
        n = counter["n"]
        counter["n"] += 1
        with step_fn(n):
            with phase_fn(_stage_for(self)):
                return original(self, *args, **kwargs)

    wrapped._accelbench_wrapped = True
    setattr(cls, name, wrapped)
    return True


def patch_engine_core(cls, step_fn, phase_fn):
    """Patch every name in ``STEP_METHOD_NAMES`` that ``cls`` actually
    has (``patch_engine_core_step``, above, for each, sharing one step
    counter -- see its own docstring), instead of ``step`` alone: vLLM
    decides once, at ``EngineCore.__init__`` time, which one
    ``run_busy_loop`` will call for the lifetime of that instance (never
    both), and its own default config (``async_scheduling=True``) picks
    ``step_with_batch_queue``, not ``step`` -- patching ``step`` alone
    silently instruments nothing on that default (see the module
    docstring).

    Raises ``VllmVersionError`` when ``cls`` has *neither* name: that
    means the installed vllm's ``EngineCore`` has a shape this module has
    never seen, even though ``install()`` already checked its
    ``__version__`` -- a class reorganized without a version bump the
    checked-versions guard would have caught. Returns ``True`` when it
    newly patched at least one name, ``False`` when every name it found
    was already wrapped (``install()`` called more than once)."""
    counter = {"n": 0}
    found_any = False
    newly_patched = False
    for name in STEP_METHOD_NAMES:
        if not hasattr(cls, name):
            continue
        found_any = True
        if patch_engine_core_step(cls, step_fn, phase_fn, name=name, counter=counter):
            newly_patched = True
    if not found_any:
        raise VllmVersionError(
            f"{cls!r} has none of this module's known step-loop entry points "
            f"({STEP_METHOD_NAMES!r}); this vllm's EngineCore has a different shape than "
            "CHECKED_VLLM_VERSIONS was checked against, even though its __version__ matched. "
            "Verify step()/phase() still wrap a real per-iteration call on this version before "
            "trusting the resulting attribution, add it to CHECKED_VLLM_VERSIONS, or run "
            "without this module (see accelbench_step/README.md's \"Wrapping a vLLM engine "
            "step\" section; serving attribution is not supported on an unchecked version).")
    return newly_patched


def _v1_multiprocessing_enabled(environ):
    """``VLLM_ENABLE_V1_MULTIPROCESSING`` (vLLM's own switch for whether
    ``EngineCore`` runs in a second process at all; vLLM's own default is
    enabled). Only vLLM's own documented way to disable it (the literal
    string ``"0"``) is treated as disabled here; any other value --
    including one vLLM's own parsing would itself reject -- is left for
    vLLM to validate, not re-validated a second time by this module."""
    return environ.get("VLLM_ENABLE_V1_MULTIPROCESSING", "1") != "0"


def _patch_installed_vllm():
    """Shared by ``install()`` and ``_general_plugin_entry_point`` (below):
    import the real ``vllm`` package, check its version against
    ``CHECKED_VLLM_VERSIONS``, and patch ``vllm.v1.engine.core.
    EngineCore`` with ``patch_engine_core`` (every real per-iteration
    entry point that version's ``run_busy_loop`` might call, not only
    ``step``). Raises ``VllmVersionError`` when vllm is not importable,
    its version has not been checked, or its ``EngineCore`` has none of
    the entry points this module knows about -- deliberately with no
    multiprocessing-start-method awareness of its own (see the module
    docstring's two-route section): the two callers differ on whether
    that question even applies to them, not on how to patch once it is
    settled."""
    try:
        import vllm
    except ImportError as e:
        raise VllmVersionError(f"vllm is not importable: {e}") from e
    version = getattr(vllm, "__version__", None)
    if version not in CHECKED_VLLM_VERSIONS:
        raise VllmVersionError(
            f"vllm {version!r} has not been checked against this module's patch of "
            f"EngineCore.step; checked versions: {CHECKED_VLLM_VERSIONS!r}. Verify "
            "step()/phase() still wrap a real per-iteration call on this version before "
            "trusting the resulting attribution, add it to CHECKED_VLLM_VERSIONS, or run "
            "without this module (see accelbench_step/README.md's \"Wrapping a vLLM engine "
            "step\" section; serving attribution is not supported on an unchecked version).")
    from accelbench_step import phase, step

    core_mod = importlib.import_module("vllm.v1.engine.core")
    patch_engine_core(core_mod.EngineCore, step, phase)


def install():
    """Patch ``vllm.v1.engine.core.EngineCore`` in this process directly
    (``_patch_installed_vllm``, above). Call once, any time before the
    engine is constructed (importing ``vllm`` first is not required;
    this imports it). Raises ``VllmVersionError`` when vllm is not
    importable, its version has not been checked, or its ``EngineCore``
    has none of the entry points this module knows about.

    Warns (``RuntimeWarning``) rather than refusing when
    ``VLLM_ENABLE_V1_MULTIPROCESSING`` is left enabled (vLLM's own
    default -- ``EngineCore`` then runs in a second process this one
    does not share memory with once ``spawn`` applies -- see the module
    docstring's ``fork``/``spawn`` section) and this process already
    shows one of the two cheaply-checkable reasons vLLM would use
    ``spawn`` instead of ``fork`` there: patching still happens (this
    process's own copy of the class is patched either way, which is
    never wrong by itself), but it may not be the patch the engine-core
    process actually runs under -- register
    ``_general_plugin_entry_point`` as a ``vllm.general_plugins`` entry
    point instead (or as well; both can be active at once, since
    patching is idempotent) for a route that reaches that process
    either way."""
    environ = os.environ
    if _v1_multiprocessing_enabled(environ) and _multiprocessing_would_spawn(environ):
        warnings.warn(
            "this process already looks set up to launch vLLM's engine-core process with "
            "the 'spawn' multiprocessing start method (VLLM_WORKER_MULTIPROC_METHOD=spawn, "
            "or CUDA already initialized in this process): install() patches only this "
            "process's own copy of EngineCore, which the engine-core process's own, "
            "separately-imported copy will not see once spawn applies, with no exception and "
            "no step file once the engine actually runs. Register "
            "accelbench_step.vllm_hook:_general_plugin_entry_point as a "
            "'vllm.general_plugins' entry point and set ACCELBENCH_VLLM_HOOK=1 instead (see "
            "accelbench_step/README.md's \"Wrapping a vLLM engine step\" section), which "
            "vLLM itself loads inside every process it starts, fork or spawn alike.",
            RuntimeWarning, stacklevel=2)
    _patch_installed_vllm()


def _vllm_hook_enabled(environ):
    """``ACCELBENCH_VLLM_HOOK=1`` (exactly that literal), checked by
    ``_general_plugin_entry_point`` so that merely having this package
    installed in some shared environment never changes an unrelated
    vLLM run that neither needs nor asked for this hook. Every other
    value, including unset, is disabled -- not validated any further,
    unlike accelbench_step's own ``ACCELBENCH_*`` run-identity variables
    (``kernel_bench.ids.RunIdentityError``'s own callers): an unrelated
    vLLM run must never fail over a stray, malformed value of a variable
    it does not use."""
    return environ.get("ACCELBENCH_VLLM_HOOK") == "1"


def _general_plugin_entry_point():
    """The callable this package's own ``pyproject.toml`` registers under
    vLLM's own ``vllm.general_plugins`` entry-point group (see the
    module docstring's two-route section). ``vllm.plugins.
    load_general_plugins`` loads every entry point in that group, and
    calls each with no arguments, inside ``EngineCore.__init__`` itself
    -- in *every* process a vLLM installation starts that constructs an
    ``EngineCore`` at all (vLLM's own comment: "loaded in all processes
    (process0, engine core process and ... processes)"), before
    ``step_fn`` is bound, regardless of whether that process was forked
    or spawned. A no-op unless ``ACCELBENCH_VLLM_HOOK=1``
    (``_vllm_hook_enabled``) is also set: an entry point, once
    registered in this package's own metadata, is discovered and loaded
    by every vLLM process that can find it, whether or not that
    particular run wants it instrumented at all.

    Raises ``VllmVersionError`` (propagated from ``_patch_installed_vllm``)
    on an unchecked vllm version or an unrecognized ``EngineCore`` shape,
    same as ``install()``, when the hook *is* enabled: vLLM's own
    ``load_general_plugins`` calls a loaded plugin's callable with no
    exception handling of its own around that call (only around
    discovering/importing it), so this propagates out of
    ``EngineCore.__init__`` and fails that process's own construction
    loudly, consistent with this module's "pinned, not best-effort"
    stance elsewhere -- opting in with ``ACCELBENCH_VLLM_HOOK=1`` on an
    unchecked vllm must not silently instrument nothing instead."""
    if not _vllm_hook_enabled(os.environ):
        return
    _patch_installed_vllm()
