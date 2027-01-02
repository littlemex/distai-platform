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

import json
import sys
import types
import warnings

import pytest

from accelbench_step.vllm_hook import (
    CHECKED_VLLM_VERSIONS,
    STEP_METHOD_NAMES,
    VllmVersionError,
    _attention_config_from_engine,
    _computed_tokens_for,
    _general_plugin_entry_point,
    _install_schedule_capture,
    _multiprocessing_would_spawn,
    _paged_attention_hook_enabled,
    _record_paged_attention_config,
    _record_paged_attention_lengths,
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


# ---- Issue #184: paged-attention scheduler-output fakes -----------------
# _FakeScheduler above only has .waiting (_stage_for's own needs);
# _computed_tokens_for/_install_schedule_capture/_record_paged_attention_
# lengths also need .requests and a real .schedule(), which these add.

class _FakeRequest:
    """Stands in for vllm.v1.request.Request: only the one attribute
    _computed_tokens_for reads."""

    def __init__(self, num_computed_tokens):
        self.num_computed_tokens = num_computed_tokens


class _FakeSchedulerOutput:
    """Stands in for vllm.v1.core.sched.output.SchedulerOutput: only the
    one attribute _record_paged_attention_lengths reads."""

    def __init__(self, num_scheduled_tokens):
        self.num_scheduled_tokens = num_scheduled_tokens


class _SchedulingFakeScheduler:
    """A scheduler with a real ``.schedule()`` (returns one entry of
    ``outputs`` per call, in order, falling back to an empty
    ``_FakeSchedulerOutput`` once they run out) and ``.requests`` (a
    plain ``{request_id: _FakeRequest}`` map) -- the shape
    ``_install_schedule_capture``/``_record_paged_attention_lengths``
    need, which ``_FakeScheduler`` (``.waiting`` only, for ``_stage_for``)
    does not have."""

    def __init__(self, requests=None, outputs=()):
        self.requests = requests or {}
        self._outputs = list(outputs)
        self.waiting = []
        self.calls = 0

    def schedule(self):
        output = self._outputs[self.calls] if self.calls < len(self._outputs) else _FakeSchedulerOutput({})
        self.calls += 1
        return output


def _make_fake_engine_core_class_with_schedule(methods=("step",), outputs=(), requests=None, vllm_config=None):
    """Like ``_make_fake_engine_core_class``, but every patched method
    also calls ``self.scheduler.schedule()`` before returning -- the real
    ``EngineCore.step``/``step_with_batch_queue`` both call
    ``self.scheduler.schedule()`` internally, which is exactly the call
    ``_install_schedule_capture`` means to intercept (see its own
    docstring); a fake whose step methods never call ``schedule()`` at
    all could not exercise that interception even once.

    ``vllm_config``, when given, is set on every instance as
    ``self.vllm_config`` (the one attribute
    ``_attention_config_from_engine`` reads); omitted (``None``, the
    default), instances simply have no ``vllm_config`` attribute at all,
    the same as every pre-Issue-#184-follow-up fake already built by this
    module -- ``_attention_config_from_engine`` then reads ``None`` via
    ``getattr`` and returns ``None`` itself, so those existing fakes stay
    usable unchanged with a ``paged_attention_config_hook`` that simply
    never fires."""

    class _EngineCore:
        def __init__(self, waiting=()):
            self.scheduler = _SchedulingFakeScheduler(requests=requests, outputs=outputs)
            self.calls = 0
            if vllm_config is not None:
                self.vllm_config = vllm_config

    def _make_method(name):
        def method(self):
            self.calls += 1
            self.scheduler.schedule()
            return f"{name}-{self.calls}"
        return method

    for name in methods:
        setattr(_EngineCore, name, _make_method(name))
    return _EngineCore


# ---- Issue #184 follow-up: fake vllm_config/model_config/cache_config ---

class _FakeModelConfig:
    """Stands in for vllm.config.ModelConfig: only the methods
    ``_attention_config_from_engine`` calls. ``sliding_window``/
    ``num_kv_heads`` may be set to ``None`` (no sliding window) or to a
    callable that raises, to exercise the best-effort/never-raise paths;
    ``num_kv_heads``/``num_attention_heads`` ignore the
    ``parallel_config`` argument (a real vLLM divides by its own
    ``tensor_parallel_size`` inside these same two methods; this fake
    simply returns the already-per-rank value a test wants read back)."""

    def __init__(self, num_attention_heads=8, num_kv_heads=2, head_size=128, sliding_window=None):
        self._num_attention_heads = num_attention_heads
        self._num_kv_heads = num_kv_heads
        self._head_size = head_size
        self._sliding_window = sliding_window

    def get_num_attention_heads(self, parallel_config):
        return self._num_attention_heads

    def get_num_kv_heads(self, parallel_config):
        return self._num_kv_heads

    def get_head_size(self):
        return self._head_size

    def get_sliding_window(self):
        return self._sliding_window


class _FakeCacheConfig:
    """Stands in for vllm.config.CacheConfig: only the two plain
    attributes ``_attention_config_from_engine`` reads (never a method,
    unlike ``_FakeModelConfig`` above)."""

    def __init__(self, block_size=16, cache_dtype="auto"):
        self.block_size = block_size
        self.cache_dtype = cache_dtype


def _fake_vllm_config(model_config=None, cache_config=None, parallel_config=None):
    return types.SimpleNamespace(
        model_config=model_config if model_config is not None else _FakeModelConfig(),
        cache_config=cache_config if cache_config is not None else _FakeCacheConfig(),
        parallel_config=parallel_config if parallel_config is not None else types.SimpleNamespace())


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


# ---- Issue #184: _computed_tokens_for ------------------------------------

def test_computed_tokens_for_reads_each_requests_own_num_computed_tokens():
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler(
        requests={"req-a": _FakeRequest(32), "req-b": _FakeRequest(0)}))
    assert _computed_tokens_for(engine, ["req-a", "req-b"]) == {"req-a": 32, "req-b": 0}


def test_computed_tokens_for_omits_an_id_missing_from_requests():
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler(requests={"req-a": _FakeRequest(5)}))
    assert _computed_tokens_for(engine, ["req-a", "req-missing"]) == {"req-a": 5}


def test_computed_tokens_for_never_raises_with_no_scheduler_at_all():
    engine = types.SimpleNamespace()
    assert _computed_tokens_for(engine, ["req-a"]) == {}


def test_computed_tokens_for_ignores_a_non_int_num_computed_tokens():
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler(
        requests={"req-a": types.SimpleNamespace(num_computed_tokens="not-an-int")}))
    assert _computed_tokens_for(engine, ["req-a"]) == {}


# ---- Issue #184: _record_paged_attention_lengths -------------------------

def test_record_paged_attention_lengths_calls_the_hook_with_resolved_lengths():
    hook_calls = []
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler(
        requests={"req-a": _FakeRequest(0), "req-b": _FakeRequest(17)}))
    output = _FakeSchedulerOutput({"req-a": 5, "req-b": 1})
    _record_paged_attention_lengths(engine, 3, output, lambda *a, **kw: hook_calls.append((a, kw)))
    assert len(hook_calls) == 1
    args, kwargs = hook_calls[0]
    num_sequences, q_lens, kv_lens = args
    assert num_sequences == 2
    assert sorted(zip(q_lens, kv_lens)) == sorted([(5, 5), (1, 18)])
    assert kwargs == {"step_n": 3}


def test_record_paged_attention_lengths_is_a_no_op_for_empty_num_scheduled_tokens():
    calls = []
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler())
    output = _FakeSchedulerOutput({})
    _record_paged_attention_lengths(engine, 0, output, lambda *a, **kw: calls.append((a, kw)))
    assert calls == []


def test_record_paged_attention_lengths_swallows_any_exception_from_the_hook():
    # Instrumentation must never break the real step loop.
    def _raising_hook(*a, **kw):
        raise RuntimeError("boom")

    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler(requests={"req-a": _FakeRequest(0)}))
    output = _FakeSchedulerOutput({"req-a": 1})
    _record_paged_attention_lengths(engine, 0, output, _raising_hook)  # must not raise


def test_record_paged_attention_lengths_handles_a_scheduler_output_with_no_num_scheduled_tokens_at_all():
    # A scheduler-output-shaped object this module has never seen (the
    # attribute is simply missing) must not raise either.
    calls = []
    engine = types.SimpleNamespace(scheduler=_SchedulingFakeScheduler())
    _record_paged_attention_lengths(engine, 0, types.SimpleNamespace(), lambda *a, **kw: calls.append((a, kw)))
    assert calls == []


# ---- Issue #184: _install_schedule_capture -------------------------------

def test_install_schedule_capture_invokes_the_hook_when_schedule_is_called():
    hook_calls = []
    scheduler = _SchedulingFakeScheduler(
        requests={"req-a": _FakeRequest(0)}, outputs=[_FakeSchedulerOutput({"req-a": 1})])
    engine = types.SimpleNamespace(scheduler=scheduler)
    restore = _install_schedule_capture(engine, 7, lambda *a, **kw: hook_calls.append((a, kw)))
    result = engine.scheduler.schedule()
    restore()
    assert len(hook_calls) == 1 and hook_calls[0][1] == {"step_n": 7}
    assert result is scheduler._outputs[0]  # the real return value passes through unchanged


def test_install_schedule_capture_restore_undoes_the_wrap():
    # Bound methods are not interned (instance.method is a fresh object
    # on every access, even for the same underlying function/instance),
    # so this compares with == (which bound methods define as
    # __self__/__func__ equality), not is.
    scheduler = _SchedulingFakeScheduler()
    engine = types.SimpleNamespace(scheduler=scheduler)
    original = scheduler.schedule
    restore = _install_schedule_capture(engine, 0, lambda *a, **kw: None)
    assert scheduler.schedule != original
    restore()
    assert scheduler.schedule == original


def test_install_schedule_capture_is_a_no_op_with_no_scheduler_at_all():
    engine = types.SimpleNamespace()
    restore = _install_schedule_capture(engine, 0, lambda *a, **kw: None)
    restore()  # must not raise


def test_install_schedule_capture_is_a_no_op_when_the_scheduler_has_no_schedule_method():
    engine = types.SimpleNamespace(scheduler=types.SimpleNamespace())
    restore = _install_schedule_capture(engine, 0, lambda *a, **kw: None)
    restore()  # must not raise


# ---- Issue #184: patch_engine_core_step/patch_engine_core's own
# paged_attention_hook wiring (end to end against a fake EngineCore whose
# step() itself calls scheduler.schedule(), the way the real one does) ----

def test_patch_engine_core_step_calls_the_paged_attention_hook_when_the_step_schedules():
    hook_calls = []
    outputs = [_FakeSchedulerOutput({"req-a": 5, "req-b": 1})]
    requests = {"req-a": _FakeRequest(0), "req-b": _FakeRequest(17)}
    cls = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    log = []
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"),
                            paged_attention_hook=lambda *a, **kw: hook_calls.append((a, kw)))
    engine = cls(waiting=[])
    engine.step()
    assert len(hook_calls) == 1
    args, kwargs = hook_calls[0]
    num_sequences, q_lens, kv_lens = args
    assert num_sequences == 2
    assert sorted(q_lens) == [1, 5]
    assert kwargs["step_n"] == 0


def test_patch_engine_core_step_restores_the_original_schedule_after_the_call():
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    requests = {"req-a": _FakeRequest(0)}
    cls = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    log = []
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"),
                            paged_attention_hook=lambda *a, **kw: None)
    engine = cls(waiting=[])
    original_schedule = engine.scheduler.schedule
    engine.step()
    # Bound methods are not interned, so this compares with == (see
    # test_install_schedule_capture_restore_undoes_the_wrap's own note),
    # not is.
    assert engine.scheduler.schedule == original_schedule  # unwrapped again, not left wrapped


def test_patch_engine_core_step_without_a_paged_attention_hook_never_touches_schedule():
    # paged_attention_hook=None (the default) must leave every existing
    # call site -- none of which pass this argument at all -- with
    # exactly the old behaviour: no wrap attempted at all.
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    requests = {"req-a": _FakeRequest(0)}
    cls = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    log = []
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"))
    engine = cls(waiting=[])
    original_schedule = engine.scheduler.schedule
    engine.step()
    assert engine.scheduler.schedule == original_schedule  # bound methods are not interned; compare by ==


def test_patch_engine_core_threads_the_paged_attention_hook_to_every_patched_name():
    hook_calls = []
    outputs = [_FakeSchedulerOutput({"req-a": 1}), _FakeSchedulerOutput({"req-a": 1, "req-b": 1})]
    requests = {"req-a": _FakeRequest(0), "req-b": _FakeRequest(0)}
    cls = _make_fake_engine_core_class_with_schedule(methods=STEP_METHOD_NAMES, outputs=outputs, requests=requests)
    log = []
    patch_engine_core(cls, _recorder(log, "step"), _recorder(log, "phase"),
                       paged_attention_hook=lambda *a, **kw: hook_calls.append((a, kw)))
    engine = cls(waiting=[])
    engine.step()
    engine.step_with_batch_queue()
    assert len(hook_calls) == 2
    assert hook_calls[0][0][0] == 1  # first step scheduled req-a alone
    assert hook_calls[1][0][0] == 2  # second step scheduled both


# ---- Issue #184: _paged_attention_hook_enabled ---------------------------

def test_paged_attention_hook_enabled_only_by_the_literal_string_one():
    assert _paged_attention_hook_enabled({"ACCELBENCH_PAGED_ATTENTION_HOOK": "1"}) is True
    assert _paged_attention_hook_enabled({}) is False
    assert _paged_attention_hook_enabled({"ACCELBENCH_PAGED_ATTENTION_HOOK": "0"}) is False
    assert _paged_attention_hook_enabled({"ACCELBENCH_PAGED_ATTENTION_HOOK": "true"}) is False


# ---- Issue #184 follow-up: _attention_config_from_engine -----------------

def test_attention_config_from_engine_reads_every_field():
    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config(
        model_config=_FakeModelConfig(num_attention_heads=32, num_kv_heads=4, head_size=128,
                                       sliding_window=4096),
        cache_config=_FakeCacheConfig(block_size=16, cache_dtype="fp8")))
    config = _attention_config_from_engine(engine)
    assert config == {"q_heads": 32, "kv_heads": 4, "head_dim": 128, "block_size": 16,
                       "kv_cache_dtype": "fp8", "sliding_window": 4096}


def test_attention_config_from_engine_sliding_window_none_is_a_real_config_not_a_failure():
    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config(
        model_config=_FakeModelConfig(sliding_window=None)))
    config = _attention_config_from_engine(engine)
    assert config is not None
    assert config["sliding_window"] is None


def test_attention_config_from_engine_is_none_with_no_vllm_config_at_all():
    assert _attention_config_from_engine(types.SimpleNamespace()) is None


def test_attention_config_from_engine_is_none_with_no_model_config():
    engine = types.SimpleNamespace(vllm_config=types.SimpleNamespace(model_config=None))
    assert _attention_config_from_engine(engine) is None


def test_attention_config_from_engine_is_none_when_kv_heads_cannot_be_read():
    class _RaisingModelConfig(_FakeModelConfig):
        def get_num_kv_heads(self, parallel_config):
            raise AttributeError("this vllm_config shape has no get_num_kv_heads")

    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config(model_config=_RaisingModelConfig()))
    assert _attention_config_from_engine(engine) is None


def test_attention_config_from_engine_is_none_when_block_size_is_not_an_int():
    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config(
        cache_config=_FakeCacheConfig(block_size="not-an-int")))
    assert _attention_config_from_engine(engine) is None


def test_attention_config_from_engine_never_raises_on_a_config_shape_it_has_not_seen():
    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config(model_config=types.SimpleNamespace()))
    assert _attention_config_from_engine(engine) is None  # no get_num_attention_heads etc. at all


# ---- Issue #184 follow-up: _record_paged_attention_config -----------------

def test_record_paged_attention_config_calls_the_hook_with_the_resolved_config():
    calls = []
    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config())
    _record_paged_attention_config(engine, calls.append)
    assert len(calls) == 1
    assert calls[0]["q_heads"] == 8 and calls[0]["kv_heads"] == 2


def test_record_paged_attention_config_is_a_no_op_when_no_config_can_be_read():
    calls = []
    _record_paged_attention_config(types.SimpleNamespace(), calls.append)
    assert calls == []


def test_record_paged_attention_config_swallows_any_exception_from_the_hook():
    def _raising_hook(config):
        raise RuntimeError("boom")

    engine = types.SimpleNamespace(vllm_config=_fake_vllm_config())
    _record_paged_attention_config(engine, _raising_hook)  # must not raise


# ---- Issue #184 follow-up: patch_engine_core_step/patch_engine_core's own
# paged_attention_config_hook wiring (once per run, at the first call) ----

def test_patch_engine_core_step_calls_the_config_hook_once_at_the_first_call():
    config_calls = []
    cls = _make_fake_engine_core_class_with_schedule(vllm_config=_fake_vllm_config())
    log = []
    patch_engine_core_step(cls, _recorder(log, "step"), _recorder(log, "phase"),
                            paged_attention_config_hook=config_calls.append)
    engine = cls(waiting=[])
    engine.step()
    engine.step()
    engine.step()
    assert len(config_calls) == 1
    assert config_calls[0]["q_heads"] == 8


def test_patch_engine_core_step_config_hook_runs_before_step_fn_opens():
    # The config hook reads this call's own engine, which is already
    # fully built by the time wrapped() runs at all -- it need not run
    # inside step_fn/phase_fn's own span, only before the real call.
    order = []
    cls = _make_fake_engine_core_class_with_schedule(vllm_config=_fake_vllm_config())

    def _config_hook(config):
        order.append("config")

    def _step_fn(n):
        order.append("step_fn")
        return _RecordingCm([], "step", n)

    patch_engine_core_step(cls, _step_fn, _recorder([], "phase"), paged_attention_config_hook=_config_hook)
    cls(waiting=[]).step()
    assert order == ["config", "step_fn"]


def test_patch_engine_core_step_without_a_config_hook_never_calls_it():
    cls = _make_fake_engine_core_class_with_schedule(vllm_config=_fake_vllm_config())
    patch_engine_core_step(cls, _recorder([], "step"), _recorder([], "phase"))  # no paged_attention_config_hook
    cls(waiting=[]).step()  # must not raise, and there is nothing to call anyway


def test_patch_engine_core_shares_one_config_hook_call_across_both_patched_names():
    # The config hook's "once per run" promise relies on patch_engine_core's
    # own shared counter (the same one paged_attention_hook's step numbers
    # already share) -- not a separate counter per patched name, which
    # would call it once per name instead of once per run.
    config_calls = []
    cls = _make_fake_engine_core_class_with_schedule(methods=STEP_METHOD_NAMES, vllm_config=_fake_vllm_config())
    patch_engine_core(cls, _recorder([], "step"), _recorder([], "phase"),
                       paged_attention_config_hook=config_calls.append)
    engine = cls(waiting=[])
    engine.step()
    engine.step_with_batch_queue()
    assert len(config_calls) == 1


# ---- Issue #184: install(paged_attention=True) end to end, writing a
# real histogram line via the real accelbench_step.paged_attention ----

def test_install_with_paged_attention_writes_a_real_histogram_line(monkeypatch, tmp_path):
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    requests = {"req-a": _FakeRequest(0), "req-b": _FakeRequest(17)}
    outputs = [_FakeSchedulerOutput({"req-a": 5, "req-b": 1})]
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    import accelbench_step
    from accelbench_step import paged_attention as pa

    try:
        install(paged_attention=True)
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        lines = [json.loads(line) for line in
                 (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
        assert len(lines) == 1
        assert lines[0]["num_sequences"] == 2
        assert sorted(q for q, _count in lines[0]["q_lens_histogram"] for _ in range(_count)) == [1, 5]
        assert sorted(kv for kv, _count in lines[0]["kv_lens_histogram"] for _ in range(_count)) == [5, 18]
    finally:
        accelbench_step.close()
        pa.close()


def test_install_with_paged_attention_writes_a_real_config_line(monkeypatch, tmp_path):
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1}), _FakeSchedulerOutput({"req-a": 1})]
    fake_config = _fake_vllm_config(
        model_config=_FakeModelConfig(num_attention_heads=32, num_kv_heads=4, head_size=128,
                                       sliding_window=4096),
        cache_config=_FakeCacheConfig(block_size=16, cache_dtype="fp8"))
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests,
                                                                       vllm_config=fake_config)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    import accelbench_step
    from accelbench_step import paged_attention as pa

    try:
        install(paged_attention=True)
        engine = core_mod.EngineCore(waiting=[])
        engine.step()  # first call: writes the one config line
        engine.step()  # second call: must not write a second one
        lines = [json.loads(line) for line in
                 (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
        config_lines = [line for line in lines if line["kind"] == "config"]
        assert len(config_lines) == 1
        assert config_lines[0]["q_heads"] == 32 and config_lines[0]["kv_heads"] == 4
        assert config_lines[0]["head_dim"] == 128 and config_lines[0]["block_size"] == 16
        assert config_lines[0]["kv_cache_dtype"] == "fp8" and config_lines[0]["sliding_window"] == 4096
        histogram_lines = [line for line in lines if line["kind"] == "histogram"]
        assert len(histogram_lines) == 2  # one per step(), unaffected by the config line
    finally:
        accelbench_step.close()
        pa.close()


def test_install_with_paged_attention_and_no_readable_vllm_config_writes_no_config_line(monkeypatch, tmp_path):
    # A real engine the config reader cannot make sense of (or, as here,
    # simply has no vllm_config attribute at all) must still write its
    # histogram lines -- the two hooks fail independently.
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    import accelbench_step
    from accelbench_step import paged_attention as pa

    try:
        install(paged_attention=True)
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        lines = [json.loads(line) for line in
                 (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
        assert [line["kind"] for line in lines] == ["histogram"]
    finally:
        accelbench_step.close()
        pa.close()


def test_install_without_paged_attention_writes_no_histogram_file(monkeypatch, tmp_path):
    # paged_attention=False (the default) must not create the sibling
    # file at all, not merely leave it empty.
    checked_version = CHECKED_VLLM_VERSIONS[0]
    monkeypatch.setitem(sys.modules, "vllm", _fake_vllm_module(checked_version))
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    core_mod = types.ModuleType("vllm.v1.engine.core")
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    monkeypatch.setitem(sys.modules, "vllm.v1", types.ModuleType("vllm.v1"))
    monkeypatch.setitem(sys.modules, "vllm.v1.engine", types.ModuleType("vllm.v1.engine"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ACCELBENCH_RUN_ID", "run-1")
    monkeypatch.setenv("ACCELBENCH_REPLICA", "0")
    monkeypatch.setenv("ACCELBENCH_ATTEMPT", "a1")
    monkeypatch.setenv("RANK", "0")
    import accelbench_step

    try:
        install()  # paged_attention=False by default
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        assert not (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl").exists()
        assert (tmp_path / "artifacts" / "0-a1" / "steps-rank0.jsonl").exists()
    finally:
        accelbench_step.close()


def test_general_plugin_entry_point_with_both_env_vars_writes_a_real_histogram_line(monkeypatch, tmp_path):
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    monkeypatch.setenv("ACCELBENCH_PAGED_ATTENTION_HOOK", "1")
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    import accelbench_step
    from accelbench_step import paged_attention as pa

    try:
        _general_plugin_entry_point()
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        assert (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl").exists()
    finally:
        accelbench_step.close()
        pa.close()


def test_general_plugin_entry_point_with_both_env_vars_writes_a_real_config_line(monkeypatch, tmp_path):
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    monkeypatch.setenv("ACCELBENCH_PAGED_ATTENTION_HOOK", "1")
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    fake_config = _fake_vllm_config(model_config=_FakeModelConfig(num_attention_heads=16, num_kv_heads=2))
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests,
                                                                       vllm_config=fake_config)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    import accelbench_step
    from accelbench_step import paged_attention as pa

    try:
        _general_plugin_entry_point()
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        lines = [json.loads(line) for line in
                 (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line.strip()]
        config_lines = [line for line in lines if line["kind"] == "config"]
        assert len(config_lines) == 1 and config_lines[0]["kv_heads"] == 2
    finally:
        accelbench_step.close()
        pa.close()


def test_general_plugin_entry_point_with_only_the_vllm_hook_env_var_writes_no_histogram_file(
        monkeypatch, tmp_path):
    # ACCELBENCH_PAGED_ATTENTION_HOOK unset: opting into the step/phase
    # hook alone must not also opt into the histogram hook.
    monkeypatch.setenv("ACCELBENCH_VLLM_HOOK", "1")
    monkeypatch.delenv("ACCELBENCH_PAGED_ATTENTION_HOOK", raising=False)
    requests = {"req-a": _FakeRequest(0)}
    outputs = [_FakeSchedulerOutput({"req-a": 1})]
    core_mod = _install_with_a_working_fake_engine_core(monkeypatch, tmp_path)
    core_mod.EngineCore = _make_fake_engine_core_class_with_schedule(outputs=outputs, requests=requests)
    monkeypatch.setitem(sys.modules, "vllm.v1.engine.core", core_mod)
    import accelbench_step

    try:
        _general_plugin_entry_point()
        engine = core_mod.EngineCore(waiting=[])
        engine.step()
        assert not (tmp_path / "artifacts" / "0-a1" / "paged-attention-rank0.jsonl").exists()
    finally:
        accelbench_step.close()
