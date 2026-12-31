"""Instrumenting a vLLM engine's own step loop with accelbench_step's
``step()``/``phase()`` at the call site (RFC #169 section 14's "serving"
wrapper).

Checked against vLLM 0.34.0 with torch 2.14.0+cu130 (see
``accelbench_attribution/README.md``'s "Known issue: capturing shapes
under vLLM needs --enforce-eager" note; this module is a cleaned-up,
documented, pinned version of a real production wrapper for the same
engine loop): ``vllm.v1.engine.core.EngineCore.run_busy_loop`` calls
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
reports as a stage name (see ``_stage_for``). An earlier version of this
module patched only ``step``, which instrumented nothing at all on a
default-config real serving run -- no exception, no step file, a
capture with zero ``accelbench.step``/``accelbench.phase.*`` ranges, on
a server that served every request successfully (round 3 e2e's own
repro: ``e2e/round3/fixtures/vllm_hook_defect_repro.md``, not shipped in
this repo). Only step-level attribution is supported: a step is not
broken down any further within one call, and ``--enforce-eager`` changes
the measured performance (``torch.compile``'s own warm-up and
recompilation cost otherwise shows up inside the first several steps'
own time).

Pinned, not best-effort: ``install()`` raises ``VllmVersionError`` on any
installed vllm whose version is not in ``CHECKED_VLLM_VERSIONS``, or
whose ``EngineCore`` has neither known step-loop entry point at all,
rather than silently patching nothing or patching a method whose own
behavior may have changed underneath this module since it was checked.

``patch_engine_core``/``patch_engine_core_step`` (the actual patch
logic) and ``_stage_for`` take a class/instance directly and import
nothing from ``vllm``: a unit test can check them against a fake
``EngineCore``-shaped class without vllm installed at all; only
``install()`` (the public entry point) imports the real package and
checks its version.
"""

import importlib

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
    own when omitted, so a lone call to this function still works exactly
    as before.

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
    docstring's repro note).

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


def install():
    """Import the real ``vllm`` package, check its version against
    ``CHECKED_VLLM_VERSIONS``, and patch ``vllm.v1.engine.core.
    EngineCore`` with ``patch_engine_core`` (every real per-iteration
    entry point that version's ``run_busy_loop`` might call, not only
    ``step``). Call once, any time before engine construction (importing
    ``vllm`` first is not required; this imports it). Raises
    ``VllmVersionError`` when vllm is not importable, its version has not
    been checked, or its ``EngineCore`` has none of the entry points this
    module knows about."""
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
