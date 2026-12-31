"""A stub ``backend.Backend`` for the CPU-only unit tests (review finding 2,
round 2): ``runner.Context`` now requires a real ``Backend`` -- no
``accelerator=``/``toolchain=``/``cc=`` override kwargs of its own any more,
and no CUDA-shaped reshaping default to fall back on when none is given --
so every test that used to build a ``Context`` that way now builds one of
these instead. Deliberately not CUDA-shaped itself (a fake name, a fake
accelerator type), so a test that passes still proves the engine went
through the ``Backend`` interface rather than happening to work only
because the stub reused CUDA's own constants.
"""

from conftest import load

backend_mod = load("backend")


class FakeNonTritonTuning:
    """Tuned-configuration reuse (``backend.Backend.tuning``) backed by
    nothing Triton-shaped at all (review finding 13, round 2: the fake CPU
    backend used to have no implementation that exercises this protocol
    with anything but a real Triton-style autotuner, so a second backend's
    own, differently-shaped tuning object was never actually proven to fit
    the same six methods). ``autotuner`` here is any object with a plain
    ``dict``-like ``.choices`` the test gives it; this class never reaches
    into Triton's own ``Config``/``Autotuner`` attributes."""

    def __init__(self):
        self.resets = 0

    def reset(self, autotuner):
        self.resets += 1
        if autotuner is not None:
            autotuner.choice = None

    def use_cached_config(self, autotuner, config):
        if autotuner is None or config not in getattr(autotuner, "search_space", (config,)):
            return False
        autotuner.choice = config
        return True

    def enable_disk_cache(self, autotuner):
        if autotuner is not None:
            autotuner.disk_cache_enabled = True

    def last_disk_cache_hit(self, autotuner):
        return None if autotuner is None else getattr(autotuner, "disk_hit", None)

    def pin(self, autotuner, call):
        # review finding 5, round 2: ``pin(autotuner, call)`` only -- this
        # backend reads its own autotuner's chosen config itself, under
        # the attribute name *this* (non-Triton) autotuner actually uses,
        # ``.choice``, never a Triton-specific name the engine would have
        # to know about.
        chosen = getattr(autotuner, "choice", None)
        if autotuner is None or chosen is None:
            return call

        def pinned():
            autotuner.choice = chosen
            return call()

        return pinned

    def compatibility_key(self, toolchain):
        return (toolchain.get("versions") or {}).get("fake_compiler_version")


def make_backend(**overrides):
    """A ``Backend`` good enough for ``runner.Context`` and ``runner.run``'s
    helpers: a fixed accelerator/toolchain/capability/clock_policy, no
    implementations and no tuning support by default. Pass ``tuning=``,
    ``implementations_for=``, ``by_name=``, ``timer=``, etc. to exercise a
    specific path; the defaults raise clearly rather than silently doing
    nothing, so a test that forgets to override something it actually
    needs fails loudly instead of passing by accident."""

    def _no_timer(method):
        raise ValueError(f"this stub backend has no timer named {method!r}")

    def _no_impl(op, name):
        raise KeyError(f"this stub backend has no implementation named {name!r}")

    kwargs = dict(
        name="fake",
        device=lambda: None,
        accelerator_record=lambda index=0: {
            "type": "fake-accelerator", "name": "fake-gpu", "driver": "0", "index": index,
            "details": {"uuid": "FAKE-0", "details_schema": "fake-accelerator/1"},
        },
        toolchain_record=lambda: {
            "name": "fake-toolchain", "versions": {},
            "details": {"details_schema": "fake-toolchain/1"},
        },
        capability=lambda index=0: (10, 0),
        clock_policy=backend_mod.default_clock_policy,
        implementations_for=lambda op: [],
        by_name=_no_impl,
        make_case=lambda *a, **k: None,
        timer=_no_timer,
        timer_methods=(),
        calibrated_timers=(),
        default_timer="",
        accuracy_check=lambda op: None,
        tuning=None,
        nvtx_push=None,
        nvtx_pop=None,
        supports_profiling=False,
        profile_run=None,
        extra={},
    )
    kwargs.update(overrides)
    return backend_mod.Backend(**kwargs)
