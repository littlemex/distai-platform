"""CPU-only unit tests for accelbench_step.vllm_hook: a real, tested
vLLM serving hook against ``EngineCore.step``/``step_with_batch_queue``.
No vllm installation is needed:
``patch_engine_core_step``/``_stage_for`` are tested directly against a
fake ``EngineCore``-shaped class, and ``install()``/
``_general_plugin_entry_point`` are each tested by injecting fake
``vllm``/``vllm.v1.engine.core`` modules through ``sys.modules`` --
``_general_plugin_entry_point`` is the callable this package's own
``pyproject.toml`` registers under vLLM's own ``vllm.general_plugins``
entry-point group; these tests call it directly, the same way vLLM's
own plugin loader would, rather than installing this package and
exercising real entry-point discovery."""

import sys
import types
import warnings

import pytest

from accelbench_step.vllm_hook import (
    CHECKED_VLLM_VERSIONS,
    STEP_METHOD_NAMES,
    VllmVersionError,
    _general_plugin_entry_point,
    _multiprocessing_would_spawn,
    _stage_for,
    _v1_multiprocessing_enabled,
    _vllm_hook_enabled,
    install,
    patch_engine_core,
    patch_engine_core_step,
)


class _FakeScheduler:
    def __init__(self, waiting):
        self.waiting = waiting


class _FakeEngineCore:
    """Stands in for vllm.v1.engine.core.EngineCore: a ``step`` method
    that takes no arguments beyond ``self`` and returns a sentinel, and
    an optional ``scheduler.waiting`` attribute, exactly the shape
    ``patch_engine_core_step``/``_stage_for`` read.

    Used directly (unpatched) only by the ``_stage_for`` tests below. Any
    test that calls ``patch_engine_core_step`` on an ``EngineCore``-shaped
    class must use ``_make_fake_engine_core_class()`` instead, for a
    class ``patch_engine_core_step`` has never seen before -- patching is
    in-place on the class object itself (``_accelbench_wrapped`` marks
    *the class*, not an instance), so sharing this one module-level class
    across more than one patching test would make the second test's call
    silently see an already-wrapped method from a previous test and skip
    re-wrapping it, rather than testing the wrap it meant to exercise."""

    def __init__(self, waiting=()):
        self.scheduler = _FakeScheduler(waiting)
        self.calls = 0

    def step(self):
        self.calls += 1
        return f"step-{self.calls}"


def _make_fake_engine_core_class(methods=("step",)):
    """A fresh class with the same shape as ``_FakeEngineCore``, for a
    test that patches it in place (see ``_FakeEngineCore``'s own
    docstring for why sharing one class across such tests is wrong), with
    one method per name in ``methods`` (default: ``step`` alone; pass
    ``STEP_METHOD_NAMES`` for a class shaped like a real vLLM 0.34.0
    ``EngineCore``, which has both ``step`` and ``step_with_batch_queue``).
    Every
    method increments one shared ``self.calls`` counter (as the real
    ``EngineCore`` only ever calls one of the two per instance, never
    both) and returns ``f"{name}-{self.calls}"``, so a test can tell
    which original method a wrapped call actually reached."""

    class _EngineCore:
        def __init__(self, waiting=()):
            self.scheduler = _FakeScheduler(waiting)
            self.calls = 0

    def _make_method(name):
        def method(self):
            self.calls += 1
            return f"{name}-{self.calls}"
        return method

    for name in methods:
        setattr(_EngineCore, name, _make_method(name))
    return _EngineCore


class _RecordingCm:
    """A no-op context manager that records what it was opened with, in
    ``log`` (shared across every instance built from one ``_Recorder``)."""

    def __init__(self, log, tag, value):
        self.log = log
        self.tag = tag
        self.value = value

    def __enter__(self):
        self.log.append((self.tag, self.value))
        return self

    def __exit__(self, *exc):
        return False


def _recorder(log, tag):
    return lambda value: _RecordingCm(log, tag, value)


# ---- _stage_for -----------------------------------------------------------

def test_stage_for_is_prefill_when_the_scheduler_has_a_waiting_request():
    engine = _FakeEngineCore(waiting=["req-1"])
    assert _stage_for(engine) == "prefill"


def test_stage_for_is_decode_when_nothing_is_waiting():
    engine = _FakeEngineCore(waiting=[])
    assert _stage_for(engine) == "decode"


def test_stage_for_is_decode_when_the_engine_has_no_scheduler_at_all():
    engine = types.SimpleNamespace()
    assert _stage_for(engine) == "decode"


# ---- patch_engine_core_step (tested against a fake EngineCore-shaped class) -

def test_patch_engine_core_step_wraps_step_with_an_increasing_step_number():
    log = []
    cls = _make_fake_engine_core_class()
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"))
    engine = cls(waiting=[])
    assert engine.step() == "step-1"
    assert engine.step() == "step-2"
    # One (step, phase) pair per call, numbered 0 then 1 -- not the
    # fake's own internal call counter, which starts at 1.
    assert [entry for entry in log if entry[0] == "step"] == [("step", 0), ("step", 1)]


def test_patch_engine_core_step_opens_the_phase_matching_the_scheduler_queue():
    log = []
    cls = _make_fake_engine_core_class()
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"))
    prefill_engine = cls(waiting=["req-1"])
    prefill_engine.step()
    decode_engine = cls(waiting=[])
    decode_engine.step()
    phases = [entry[1] for entry in log if entry[0] == "phase"]
    assert phases == ["prefill", "decode"]


def test_patch_engine_core_step_is_idempotent():
    log = []
    cls = _make_fake_engine_core_class()
    first = patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"))
    second = patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"))
    assert first is True
    assert second is False  # already wrapped; a second call must not wrap the wrapper itself
    engine = cls(waiting=[])
    engine.step()
    assert len([e for e in log if e[0] == "step"]) == 1


def test_patch_engine_core_step_preserves_the_original_return_value_and_args():
    class _WithArgs:
        def step(self, n, extra=None):
            return (n, extra)

    log = []
    patch_engine_core_step(_WithArgs, _recorder(log, "step"), _recorder(log, "phase"))
    assert _WithArgs().step(5, extra="x") == (5, "x")


# ---- patch_engine_core: every real entry point a vLLM config can call ----
#
# A real vLLM 0.34.0 EngineCore has both
# ``step`` and ``step_with_batch_queue``, but a default config
# (``async_scheduling=True``) only ever calls ``step_with_batch_queue`` --
# patching ``step`` alone would silently instrument nothing on that
# config, with no exception and no
# step file ever written, on a server that served every request
# successfully.

def test_patch_engine_core_patches_every_name_the_class_has_sharing_one_counter():
    log = []
    cls = _make_fake_engine_core_class(methods=STEP_METHOD_NAMES)
    patched = patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"))
    assert patched is True
    engine = cls(waiting=[])
    assert engine.step() == "step-1"
    assert engine.step_with_batch_queue() == "step_with_batch_queue-2"
    # One shared counter across both names, not two independent ones each
    # starting at 0 -- numbered 0 then 1 in call order.
    assert [entry for entry in log if entry[0] == "step"] == [("step", 0), ("step", 1)]


def test_patch_engine_core_catches_a_call_through_step_with_batch_queue_alone():
    # A config that never calls step() at all must still produce a real
    # (step, phase) pair.
    log = []
    cls = _make_fake_engine_core_class(methods=STEP_METHOD_NAMES)
    patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"))
    engine = cls(waiting=[])
    assert engine.step_with_batch_queue() == "step_with_batch_queue-1"
    assert [entry for entry in log if entry[0] == "step"] == [("step", 0)]


def test_patch_engine_core_skips_a_name_the_class_does_not_have():
    # A class shaped like an older/partial EngineCore (step only): the
    # absent name is not an error by itself, only patched when present.
    log = []
    cls = _make_fake_engine_core_class(methods=("step",))
    patched = patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"))
    assert patched is True
    assert not hasattr(cls, "step_with_batch_queue")


def test_patch_engine_core_is_idempotent_across_both_names():
    log = []
    cls = _make_fake_engine_core_class(methods=STEP_METHOD_NAMES)
    first = patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"))
    second = patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"))
    assert first is True
    assert second is False  # already wrapped; a second install() must not double-wrap either name
    engine = cls(waiting=[])
    engine.step()
    engine.step_with_batch_queue()
    assert len([e for e in log if e[0] == "step"]) == 2  # one entry per call, not two per call


def test_patch_engine_core_raises_when_the_class_has_neither_known_entry_point():
    # A class reorganized in a way CHECKED_VLLM_VERSIONS' own version
    # check could not catch (same __version__, different EngineCore
    # shape): fail loudly rather than silently instrumenting nothing.
    class _EmptyEngineCore:
        pass

    with pytest.raises(VllmVersionError, match="none of this module's known step-loop entry points"):
        patch_engine_core(_EmptyEngineCore, _recorder([], "step"), _recorder([], "phase"))


# ---- install() --------------------------------------------------------

def _fake_vllm_module(version):
    mod = types.ModuleType("vllm")
    mod.__version__ = version
    return mod


def test_install_raises_when_vllm_is_not_importable(monkeypatch):
    monkeypatch.setitem(sys.modules, "vllm", None)  # import vllm -> ImportError, the None-sentinel convention
    with pytest.raises(VllmVersionError, match="not importable"):
        install()


def test_install_raises_on_an_unchecked_vllm_version(monkeypatch):
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module("0.1.0"))
    with pytest.raises(VllmVersionError, match="0.1.0"):
        install()


def test_install_patches_a_checked_vllm_version(monkeypatch, tmp_path):
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class()
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    try:
        install()
        engine = core_mod.EngineCore(waiting=[])
        assert engine.step() == "step-1"
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_install_also_patches_step_with_batch_queue_when_the_engine_core_has_it(monkeypatch, tmp_path):
    # A real vLLM 0.34.0 EngineCore's default config (async_scheduling=True)
    # never calls step() at all, only step_with_batch_queue() -- install()
    # must reach it too, not only step().
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class(methods=STEP_METHOD_NAMES)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    try:
        install()
        engine = core_mod.EngineCore(waiting=[])
        assert engine.step_with_batch_queue() == "step_with_batch_queue-1"
        assert core_mod.EngineCore.step_with_batch_queue._accelbench_wrapped is True
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


# ---- _v1_multiprocessing_enabled / _multiprocessing_would_spawn -------

def test_v1_multiprocessing_enabled_by_default_with_no_env_var_set():
    assert _v1_multiprocessing_enabled({}) is True


def test_v1_multiprocessing_disabled_only_by_the_literal_string_zero():
    assert _v1_multiprocessing_enabled({"VLLM_ENABLE_V1_MULTIPROCESSING": "0"}) is False
    assert _v1_multiprocessing_enabled({"VLLM_ENABLE_V1_MULTIPROCESSING": "1"}) is True


def test_multiprocessing_would_spawn_when_the_env_var_says_so():
    assert _multiprocessing_would_spawn({"VLLM_WORKER_MULTIPROC_METHOD": "spawn"}) is True
    assert _multiprocessing_would_spawn({"VLLM_WORKER_MULTIPROC_METHOD": "fork"}) is False
    assert _multiprocessing_would_spawn({}) is False


def test_multiprocessing_would_spawn_when_torch_cuda_is_already_initialized(monkeypatch):
    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_initialized=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    assert _multiprocessing_would_spawn({}) is True


def test_multiprocessing_would_not_spawn_when_torch_is_imported_but_cuda_is_not_initialized(monkeypatch):
    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_initialized=lambda: False)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    assert _multiprocessing_would_spawn({}) is False


def test_multiprocessing_would_not_spawn_when_torch_is_not_imported_at_all(monkeypatch):
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    assert _multiprocessing_would_spawn({}) is False


# ---- install() warns, but still patches, rather than refusing, when vLLM
# would use the 'spawn' multiprocessing start method -- the entry-point
# route below is the one that actually reaches that process; install()
# patching anyway is never wrong by itself (patching is idempotent), only
# possibly insufficient on its own --

def _install_with_a_working_fake_engine_core(monkeypatch, tmp_path, methods=("step",)):
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class(methods=methods)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    return core_mod


def test_install_warns_but_still_patches_when_the_worker_multiproc_method_is_already_spawn(monkeypatch, tmp_path):
    monkeypatch.setenv("VLLM_WORKER_MULTIPROC_METHOD", "spawn")
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    try:
        with pytest.warns(RuntimeWarning, match="spawn"):
            install()
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_install_warns_but_still_patches_when_torch_cuda_is_already_initialized(monkeypatch, tmp_path):
    monkeypatch.delenv("VLLM_WORKER_MULTIPROC_METHOD", raising=False)
    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_initialized=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    try:
        with pytest.warns(RuntimeWarning, match="CUDA"):
            install()
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_install_does_not_warn_on_spawn_conditions_when_v1_multiprocessing_is_disabled(monkeypatch, tmp_path):
    # VLLM_ENABLE_V1_MULTIPROCESSING=0 means EngineCore runs in this same
    # process -- fork vs. spawn is then irrelevant, so the same
    # spawn-looking conditions above must not warn here.
    monkeypatch.setenv("VLLM_ENABLE_V1_MULTIPROCESSING", "0")
    monkeypatch.setenv("VLLM_WORKER_MULTIPROC_METHOD", "spawn")
    fake_torch = types.ModuleType("torch")
    fake_torch.cuda = types.SimpleNamespace(is_initialized=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", fake_torch)
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")  # any warning here fails the test
            install()
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_install_does_not_warn_without_either_spawn_condition(monkeypatch, tmp_path):
    monkeypatch.delenv("VLLM_WORKER_MULTIPROC_METHOD", raising=False)
    monkeypatch.delitem(sys.modules, "torch", raising=False)
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            install()
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_install_raises_when_the_checked_engine_core_has_no_known_step_method(monkeypatch):
    # A class reorganized without a version bump CHECKED_VLLM_VERSIONS
    # would have caught: install() must still fail loudly, not silently
    # patch nothing.
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    core_mod = types.ModuleType("vllm.v1.engine.core")

    class _EngineCoreWithNoStepMethod:
        pass

    core_mod.EngineCore = _EngineCoreWithNoStepMethod
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    with pytest.raises(VllmVersionError, match="none of this module's known step-loop entry points"):
        install()


# ---- _vllm_hook_enabled / _general_plugin_entry_point -----------------
#
# _general_plugin_entry_point is what this package's own pyproject.toml
# registers under vLLM's own "vllm.general_plugins" entry-point group,
# which vllm.plugins.load_general_plugins loads inside EngineCore.__init__
# itself -- in every vLLM process that constructs one at all, fork or spawn
# alike, since each such process runs that same __init__ fresh. These tests
# call it the way that loader would (no arguments, direct call), not by
# installing this package and exercising real entry-point discovery.

def test_vllm_hook_enabled_only_by_the_literal_string_one():
    assert _vllm_hook_enabled({"ACCELBENCH_VLLM_HOOK": "1"}) is True
    assert _vllm_hook_enabled({}) is False
    assert _vllm_hook_enabled({"ACCELBENCH_VLLM_HOOK": "0"}) is False
    assert _vllm_hook_enabled({"ACCELBENCH_VLLM_HOOK": "true"}) is False


def test_general_plugin_entry_point_is_a_no_op_without_the_env_var(monkeypatch):
    # Merely having this package installed (so vLLM can discover the entry
    # point at all) must change nothing for a vLLM run that never asked
    # for this hook -- no patching, no import of vllm, nothing.
    monkeypatch.delenv("ACCELBENCH_VLLM_HOOK", raising=False)
    monkeypatch.setitem(sys.modules, "vllm", None)  # would raise VllmVersionError if ever reached
    _general_plugin_entry_point()  # must return quietly, not raise


def test_general_plugin_entry_point_is_a_no_op_when_the_env_var_is_not_exactly_one(monkeypatch):
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "true")
    monkeypatch.setitem(sys.modules, "vllm", None)
    _general_plugin_entry_point()  # still a no-op: only the literal "1" enables it


def test_general_plugin_entry_point_patches_when_the_env_var_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path, methods=STEP_METHOD_NAMES)
    try:
        _general_plugin_entry_point()
        engine = core_mod.EngineCore(waiting=[])
        assert engine.step_with_batch_queue() == "step_with_batch_queue-1"
        assert core_mod.EngineCore.step._accelbench_wrapped is True
        assert core_mod.EngineCore.step_with_batch_queue._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_general_plugin_entry_point_does_not_warn_about_spawn_even_when_it_looks_like_spawn(monkeypatch, tmp_path):
    # The entry point is loaded inside the right process either way (that
    # is the entire point of registering it); unlike install(), it must
    # never warn about vLLM's own multiprocessing start method.
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    monkeypatch.setenv("VLLM_WORKER_MULTIPROC_METHOD", "spawn")
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            _general_plugin_entry_point()
        assert core_mod.EngineCore.step._accelbench_wrapped is True
    finally:
        import accelbench_step

        accelbench_step.close()


def test_general_plugin_entry_point_raises_on_an_unchecked_vllm_version_when_enabled(monkeypatch):
    # Opting in with ACCELBENCH_VLLM_HOOK=1 on an unchecked vllm must not
    # silently instrument nothing -- same "pinned, not best-effort" stance
    # as install() itself.
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module("0.1.0"))
    with pytest.raises(VllmVersionError, match="0.1.0"):
        _general_plugin_entry_point()
