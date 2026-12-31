"""Instrumenting a vLLM engine's own step loop with accelbench_step's
``step()``/``phase()`` at the call site (RFC #169 section 14's "serving"
wrapper).

Checked against vLLM 0.34.0 with torch 2.14.0+cu130 (see
``accelbench_attribution/README.md``'s "Known issue: capturing shapes
under vLLM needs --enforce-eager" note; this module is a cleaned-up,
documented, pinned version of a real production wrapper for the same
engine loop): ``vllm.v1.engine.core.EngineCore.step`` is the method the
V1 engine's own core process (or its own thread, under the in-process
case) calls once per scheduling iteration. This module patches it in
place to open a ``step()``, with a ``phase("prefill")`` or
``phase("decode")`` around the same call depending on whether the
scheduler had a request still waiting before this step started -- a
heuristic read from the scheduler's own queue, not something vLLM itself
reports as a stage name (see ``_stage_for``). Only step-level attribution
is supported: a step is not broken down any further within one call, and
``--enforce-eager`` changes the measured performance (``torch.compile``'s
own warm-up and recompilation cost otherwise shows up inside the first
several steps' own time).

Pinned, not best-effort: ``install()`` raises ``VllmVersionError`` on any
installed vllm whose version is not in ``CHECKED_VLLM_VERSIONS``, rather
than silently patching nothing or patching a method whose own behavior
may have changed underneath this module since it was checked.

``patch_engine_core_step`` (the actual patch logic) and ``_stage_for``
take a class/instance directly and import nothing from ``vllm``: a unit
test can check them against a fake ``EngineCore``-shaped class without
vllm installed at all; only ``install()`` (the public entry point)
imports the real package and checks its version.
"""

import importlib

CHECKED_VLLM_VERSIONS = ("0.34.0",)


class VllmVersionError(RuntimeError):
    """The installed vllm (or none at all) has not been checked against
    this module's patch of ``EngineCore.step`` (``CHECKED_VLLM_VERSIONS``)."""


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


def patch_engine_core_step(cls, step_fn, phase_fn, name="step"):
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

    Returns ``True`` when it patched ``cls``, ``False`` when ``cls``
    already carried this module's wrapper (nothing to do)."""
    original = getattr(cls, name)
    if getattr(original, "_accelbench_wrapped", False):
        return False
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


def install():
    """Import the real ``vllm`` package, check its version against
    ``CHECKED_VLLM_VERSIONS``, and patch ``vllm.v1.engine.core.
    EngineCore.step`` with ``patch_engine_core_step``. Call once, any
    time before engine construction (importing ``vllm`` first is not
    required; this imports it). Raises ``VllmVersionError`` when vllm is
    not importable or its version has not been checked."""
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
    patch_engine_core_step(core_mod.EngineCore, step, phase)
