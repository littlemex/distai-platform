"""A fake CPU backend (RFC #169 section 3: "the core's tests use a fake
CPU backend in a separate test package"), proving the whole bench and
compare path runs with no GPU and no accelerator package installed at
all. It is a genuinely separate package from ``kernel_bench`` (this
directory has no sibling inside ``kernel_bench/``), the same as a real
plug-in distributed on its own would be, found through the
``accelbench.backends`` entry point group (``tests/unit/
test_fake_cpu_backend.py`` registers it there for the duration of a test,
both by monkeypatching ``importlib.metadata.entry_points`` and, in
``test_discovery_through_a_real_entry_points_txt``, through a genuine
``entry_points.txt`` on ``sys.path`` with no monkeypatch at all).

Deterministic, pure Python: every implementation's one output is a hash of
the case's own shape, distribution and seed, so two runs of the same case
agree and two different cases almost never do -- enough to exercise the
whole record/compare path with no numerics worth believing in. Nothing
here imports anything outside the standard library.

Three implementations of ``gemm`` (review finding 13 -- "strengthen the
fake backend with 2-3 implementations", not the one trivial kernel this
had before, which let the bench/compare path run green with almost
nothing of the engine exercised):

- ``fake-plain``: the deterministic placeholder, not tunable.
- ``fake-tunable``: tunable through ``FakeTuner``/``FakeTuning`` below, a
  non-Triton autotoner -- a different shape from
  ``backends.cuda.impls``'s ``triton.Autotuner`` wrapper entirely (no
  ``configs_timings``, no Triton-shaped cache), proving the engine only
  ever calls ``ctx.backend.tuning``'s duck type, never anything
  Triton-shaped (review finding 2, round 2).
- ``fake-flaky``: succeeds through its own warm-up, then raises on every
  call from the interleaved rounds onward -- a real mid-run failure
  driven through the whole engine (not only the narrower fakes in
  ``test_measurement.py``), exercising ``timing.interleaved``'s discard
  (finding 1) and ``schedule.order_record``'s executed-order ``balanced``
  (finding 10) end to end.

``accuracy_check`` is a real check (review finding 13: not
``lambda op: None``, a backend that declines every accuracy check): the
reference is the same digest formula computed directly from the case,
independently of any implementation's own ``call()``, and every
implementation's output is compared against it -- a real, if synthetic,
pass/fail signal, the same shape ``backends.cuda.accuracy.gemm`` returns
for a real float64 reference.
"""

import hashlib
import time

from kernel_bench.backend import Backend, default_clock_policy
from kernel_bench.implementation import Impl, Prepared

ACCELERATOR_DETAILS_SCHEMA = "fake-cpu-accelerator/1"
TOOLCHAIN_DETAILS_SCHEMA = "fake-cpu-toolchain/1"


def _digest(*parts):
    h = hashlib.sha256("|".join(str(p) for p in parts).encode())
    return int.from_bytes(h.digest()[:8], "big") / 2 ** 64


def _reference(op, case):
    return _digest(op, case.shape.id, case.dist, case.seed)


class FakeDevice:
    def sync(self):
        pass

    def free(self):
        pass

    def profiler_start(self):
        pass

    def profiler_stop(self):
        pass


class GemmCase:
    def __init__(self, shape, dtype, layout_token, dist, seed):
        self.shape, self.dtype, self.layout_token, self.dist, self.seed = shape, dtype, layout_token, dist, seed

    def layout(self):
        s = self.shape
        return {"a": {"stored": "MK", "shape": [s.M, s.K]},
                "b": {"stored": self.layout_token.upper(), "shape": [s.K, s.N]}}


class AttentionCase:
    def __init__(self, shape, dtype, layout_token, dist, seed):
        if shape.causal and shape.S_q != shape.S_kv:
            raise ValueError("causal attention with S_q != S_kv is not run")
        self.shape, self.dtype, self.layout_token, self.dist, self.seed = shape, dtype, layout_token, dist, seed

    def layout(self):
        s = self.shape
        return {"storage": self.layout_token.upper(), "q": {"shape": [s.B, s.S_q, s.H, s.D]}}


def make_case(op, shape, dtype, layout_token, dist, seed):
    return GemmCase(shape, dtype, layout_token, dist, seed) if op == "gemm" \
        else AttentionCase(shape, dtype, layout_token, dist, seed)


class FakePlain(Impl):
    """One deterministic placeholder kernel per op; not tunable, not worth
    benchmarking, only worth exercising the plug-in protocol."""

    name = "fake-plain"
    summary = "deterministic placeholder (fake CPU backend)"

    def prepare(self, case):
        value = _reference(self.op, case)

        def call():
            return value

        return Prepared(call, lambda r: {"out": r}, lambda with_candidates=False: {"source": "internal",
                                                                                     "values": None})


class FakeGemm(FakePlain):
    op = "gemm"


class FakeAttention(FakePlain):
    op = "attention"


class FakeTuner:
    """A non-Triton autotuner: two fixed candidate configs (plain dicts,
    not ``triton.Config``), the cheaper one kept. Deliberately not shaped
    like ``triton.Autotuner`` (no ``configs_timings``, no Triton-keyed
    cache) -- ``FakeTuning`` below is the only thing that ever reaches
    into it, proving the engine itself never assumes a Triton-shaped
    autotuner anywhere (review finding 2, round 2)."""

    def __init__(self):
        self.candidates = [{"block": 16}, {"block": 32}]
        self.best_config = None
        self.disk_cache_enabled = False
        self.disk_hit = False
        self.tunings = 0

    def run(self, cost):
        self.tunings += 1
        self.best_config = min(self.candidates, key=cost)


class FakeTuning:
    """``kernel_bench.backend.Backend.tuning``'s duck type, implemented for
    ``FakeTuner`` above with its own method bodies (not a copy of
    ``backends.cuda.CudaTuning``, which wraps ``triton.Autotuner``), so a
    test against this backend proves the engine reaches tuned-configuration
    reuse only through ``ctx.backend.tuning``, never through any particular
    autotuner shape."""

    def reset(self, autotuner):
        if isinstance(autotuner, FakeTuner):
            autotuner.best_config = None
            autotuner.disk_hit = False

    def use_cached_config(self, autotuner, config):
        if not isinstance(autotuner, FakeTuner) or config not in autotuner.candidates:
            return False
        autotuner.best_config = config
        return True

    def enable_disk_cache(self, autotuner):
        if isinstance(autotuner, FakeTuner):
            autotuner.disk_cache_enabled = True

    def last_disk_cache_hit(self, autotuner):
        return autotuner.disk_hit if isinstance(autotuner, FakeTuner) else None

    def pin(self, autotuner, call):  # noqa: ARG002 - matches every backend's own pin(autotuner, call) signature
        # review finding 5, round 2: two arguments, not three -- this
        # backend would read its own ``autotuner.best_config`` itself if
        # pinning mattered to its output; it does not here (``FakeTunable``
        # always returns the same, config-independent reference value), so
        # this stays a no-op by design, not by accident.
        return call

    def compatibility_key(self, toolchain):
        return toolchain.get("versions", {}).get("fake_backend_version")


TUNING = FakeTuning()


class FakeTunable(Impl):
    """Tunable through ``FakeTuner``/``TUNING``: picks between two fixed
    candidate configs by a deterministic, per-case "cost" that differs
    between them, independently of the implementation's own (fixed)
    output -- the tuning search is real, the numbers it tunes are a fake
    kernel's, the same split ``backends.cuda.impls``'s Triton
    implementations make between the autotuner's benchmarking and the
    kernel's own correctness."""

    name, op, tunable, config_source = "fake-tunable", "gemm", True, "autotune"
    summary = "deterministic placeholder with a non-Triton autotuner (fake CPU backend)"

    def __init__(self):
        self.tuner = FakeTuner()

    def autotuner(self):
        return self.tuner

    def prepare(self, case):
        value = _reference(self.op, case)

        def cost(candidate):
            return _digest("cost", case.shape.id, case.dist, case.seed, candidate["block"])

        if self.tuner.best_config is None:
            self.tuner.run(cost)
        chosen = dict(self.tuner.best_config)

        def call():
            return value

        return Prepared(call, lambda r: {"out": r}, lambda with_candidates=False: {"source": "autotune",
                                                                                     "values": chosen})


class FakeFlaky(Impl):
    """Succeeds through its own warm-up, then raises on every call from
    the interleaved timed rounds onward (review finding 13: "a mid-run
    failure" exercised through the real engine, not only through
    ``test_measurement.py``'s narrower fakes). ``FAIL_AFTER`` matches the
    CLI's own default ``--warmup`` (10, see ``cli.py``): the first 10
    calls -- warm-up, with no retry needed -- succeed, and the 11th
    call, the first one ``timing.interleaved`` ever makes for this
    implementation, is where it fails. A test that overrides ``--warmup``
    away from the default must also override ``FAIL_AFTER`` (monkeypatch
    the class attribute) to keep this a *mid-run* failure rather than a
    warm-up one."""

    name, op = "fake-flaky", "gemm"
    summary = "fails on every call from the interleaved rounds onward (fake CPU backend)"
    FAIL_AFTER = 10

    def prepare(self, case):
        value = _reference(self.op, case)
        calls = {"n": 0}

        def call():
            calls["n"] += 1
            if calls["n"] > self.FAIL_AFTER:
                raise RuntimeError(f"fake-flaky always fails after its first {self.FAIL_AFTER} call(s)")
            return value

        return Prepared(call, lambda r: {"out": r}, lambda with_candidates=False: {"source": "internal",
                                                                                     "values": None})


REGISTRY = [FakeGemm(), FakeTunable(), FakeFlaky(), FakeAttention()]


def for_op(op):
    return [i for i in REGISTRY if i.op == op]


def by_name(op, name):
    for impl in for_op(op):
        if impl.name == name:
            return impl
    names = ", ".join(i.name for i in for_op(op))
    raise KeyError(f"unknown {op} implementation {name!r}; known: {names}")


def accelerator_record(index=0):
    return {"type": "cpu", "name": "fake-cpu", "driver": "n/a", "index": index,
            "details": {"details_schema": ACCELERATOR_DETAILS_SCHEMA}}


def toolchain_record():
    return {"name": "fake", "versions": {}, "details": {"details_schema": TOOLCHAIN_DETAILS_SCHEMA}}


def capability(index=0):  # noqa: ARG001 - matches every backend's own capability(index) signature
    return None


def clock_policy(accelerator):
    return default_clock_policy(accelerator)


def _timer(call, launches):
    launches = launches or 1
    t0 = time.perf_counter()
    for _ in range(launches):
        call()
    dt_ms = (time.perf_counter() - t0) * 1e3 / launches
    return max(dt_ms, 1e-6), None


def timer(method):
    if method != "events":
        raise ValueError(f"unknown timing method {method!r}; known: events")
    return _timer


def accuracy_check(op):
    return _accuracy if op in ("gemm", "attention") else None


def _accuracy(case, outputs):
    """``outputs``: impl -> {"out": value}. The reference is the same
    digest formula computed directly from ``case``, never from any
    implementation's own ``call()`` -- a real, independent comparison
    (review finding 13), the same shape ``backends.cuda.accuracy.gemm``
    returns for its own float64 reference."""
    op = "gemm" if isinstance(case, GemmCase) else "attention"
    ref = _reference(op, case)
    result = {}
    for impl, out in outputs.items():
        try:
            diff = abs(out["out"] - ref)
            result[impl] = {"reference": "fake-cpu-digest", "error": None,
                            "outputs": {"out": {"max_abs": diff, "mean_abs": diff, "nonfinite": 0}}}
        except Exception as e:  # noqa: BLE001 - a missing/broken output is this implementation's own error
            result[impl] = {"reference": "fake-cpu-digest", "outputs": {}, "error": "reference: " + repr(e)}
    return result


BACKEND = Backend(
    name="cpu",
    device=FakeDevice,
    accelerator_record=accelerator_record,
    toolchain_record=toolchain_record,
    capability=capability,
    clock_policy=clock_policy,
    implementations_for=for_op,
    by_name=by_name,
    make_case=make_case,
    timer=timer,
    timer_methods=("events",),
    default_timer="events",
    accuracy_check=accuracy_check,
    tuning=TUNING,
)
