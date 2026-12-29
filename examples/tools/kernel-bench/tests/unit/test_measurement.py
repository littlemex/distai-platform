"""The measurement logic, on a CPU, with fake implementations, a fake
autotuner and a fake timer: which configuration a record gets, that each
case is tuned on its own, the warm-up retry, the interleaved order, the
number of launches per measurement and the launch-bound mark."""

from types import SimpleNamespace

import pytest

from conftest import load

impls = load("impls")
runner = load("runner")
record_mod = load("record")
schedule = load("schedule")
shapes = load("shapes")
timing = load("timing")


class FakeConfig:
    """Stands for a triton.Config: block sizes in ``kwargs``."""

    def __init__(self, tag, n):
        self.kwargs = {"tag": tag, "n": n}
        self.num_warps = 4


class FakeAutotuner:
    """Behaves like triton's Autotuner: a cache of choices by key; tuning
    sets ``configs_timings`` and ``best_config``; a cache hit only sets
    ``best_config`` and leaves ``configs_timings`` as the last tuning left it."""

    def __init__(self):
        self.cache, self.best_config, self.configs_timings = {}, None, None
        self.tunings = 0

    def run(self, key, tag):
        if key in self.cache:
            self.best_config = self.cache[key]
            return
        self.tunings += 1
        fast, slow = FakeConfig(tag, 1), FakeConfig(tag, 2)
        self.configs_timings = {slow: [2.0, 1.9, 2.1], fast: [1.0, 0.9, 1.1]}
        self.best_config = self.cache[key] = fast


class FakeImpl(impls.Impl):
    op, tunable, config_source = "gemm", True, "autotune"

    def __init__(self, name, tuner, variant):
        self.name, self.tuner, self.variant = name, tuner, variant
        self.summary = "fake"

    def autotuner(self):
        return self.tuner

    def prepare(self, case):
        key = (case.shape.M, case.shape.N, case.shape.K, self.variant)
        tag = f"{self.name}/{case.dist}"

        def call():
            self.tuner.run(key, tag)
            return "output"

        return impls.Prepared(call, lambda r: {"c": r}, lambda w=False: impls._autotune_config(self.tuner, w))


class FakeDevice:
    def sync(self):
        pass

    def free(self):
        pass

    def profiler_start(self):
        pass

    def profiler_stop(self):
        pass


def make_opts(**overrides):
    opts = dict(run_id="20261225T000000Z-abcdef", record_mode="tune", mode="tune", replica=0, op="gemm",
                dtype="bf16", seed=0, timer="events", rounds=3, warmup=2, profile_info=None, dists=["normal"],
                accuracy="off", launches=1, target_ms=1.0, profile_capture=False, impls=None)
    opts.update(overrides)
    return SimpleNamespace(**opts)


def make_ctx(opts):
    return runner.Context(opts, accelerator={"type": "nvidia-gpu", "name": "fake", "driver": "0"},
                          toolchain={"name": "upstream", "python": "3.12", "packages": {}}, cc=(10, 0))


SHAPE = shapes.GemmShape("GS1", 1024, 1024, 1024, "smoke")


def warm_up(ctx, opts, chosen, dist, shape=SHAPE):
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=shape, dist=dist)
    out = runner.warm_up_case(ctx, opts, writer, chosen, case, {"requested": "nk"}, dist, shape, FakeDevice())
    assert writer.records == [], [r["error"] for r in writer.records]
    return out


def tags(config):
    return {config["values"]["tag"]} | {c["config"]["tag"] for c in config.get("candidates") or []}


def test_each_implementation_gets_its_own_config_from_a_shared_autotuner():
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    opts = make_opts()
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    assert tags(configs["plain"]) == {"plain/normal"}
    assert tags(configs["ws"]) == {"ws/normal"}
    assert configs["plain"]["values"]["n"] == 1
    assert [c["ms"][0] for c in configs["ws"]["candidates"]] == [1.0, 2.0]


def test_every_case_is_tuned_on_its_own_distribution():
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(dists=["normal", "zeros"])
    ctx = make_ctx(opts)
    warm_up(ctx, opts, chosen, "normal")
    _, _, _, configs, _ = warm_up(ctx, opts, chosen, "zeros")
    assert tuner.tunings == 2
    assert tags(configs["plain"]) == {"plain/zeros"}
    assert configs["plain"]["tuned_on"] == {"shape": "GS1", "distribution": "zeros"}


def test_reset_autotuner_forgets_choices_and_timings():
    tuner = FakeAutotuner()
    tuner.run((1, 2, 3), "x")
    tuner.cache_results = True
    impls.reset_autotuner(tuner)
    assert tuner.cache == {} and tuner.best_config is None and tuner.configs_timings is None
    assert tuner.cache_results is False
    impls.reset_autotuner(None)


class Flaky:
    """prepare() returns an object whose call fails the first ``fail`` times."""

    def __init__(self, fail):
        self.fail, self.calls, self.prepares = fail, 0, 0

    def prepare(self):
        self.prepares += 1
        return self

    def call(self):
        self.calls += 1
        if self.calls <= self.fail:
            raise AttributeError(f"failure {self.calls}")
        return "result"


def test_warmup_keeps_the_first_error_when_the_second_attempt_succeeds():
    f = Flaky(fail=1)
    p, result, first = timing.warmup(f.prepare, 3, sync=lambda: None)
    assert result == "result" and p is f
    assert "failure 1" in first
    assert f.prepares == 2, "the second attempt prepares again (the forward pass of a backward case)"
    assert f.calls == 4


def test_warmup_reports_both_errors_when_both_attempts_fail():
    f = Flaky(fail=2)
    with pytest.raises(timing.WarmupFailed) as e:
        timing.warmup(f.prepare, 3, sync=lambda: None)
    assert "failure 1" in str(e.value) and "failure 2" in str(e.value)


def test_warmup_records_a_failure_inside_prepare():
    state = {"n": 0}

    def prepare():
        state["n"] += 1
        if state["n"] == 1:
            raise AttributeError("forward pass failed")
        return Flaky(fail=0)

    _, _, first = timing.warmup(prepare, 1, sync=lambda: None)
    assert "forward pass failed" in first


def test_warmup_without_error():
    _, _, first = timing.warmup(Flaky(fail=0).prepare, 1, sync=lambda: None)
    assert first is None


def test_interleaved_follows_the_schedule_and_drops_a_failing_implementation():
    order = []

    def make(name, fail_round=None):
        def call():
            order.append(name)
            if fail_round is not None and order.count(name) - 1 == fail_round:
                raise RuntimeError("kernel failed")
        return call

    calls = {"a": make("a"), "b": make("b", fail_round=1), "c": make("c")}

    def timer(call, launches):
        call()
        return 1.0, 0.1

    ms, cpu_ms, errors = timing.interleaved(calls, 3, "events", {"a": 1, "b": 1, "c": 1}, timer=timer)
    expected = [n for o in schedule.schedule(["a", "b", "c"], 3) for n in o]
    assert order == [n for i, n in enumerate(expected) if not (n == "b" and expected[:i].count("b") >= 2)]
    assert len(ms["a"]) == len(ms["c"]) == 3
    assert len(ms["b"]) == 1
    assert cpu_ms["a"] == [0.1, 0.1, 0.1]
    assert "round 1" in errors["b"] and "kernel failed" in errors["b"]
    assert set(errors) == {"b"}


def test_interleaved_rejects_an_unknown_method():
    with pytest.raises(ValueError):
        timing.interleaved({"a": lambda: None}, 1, "stopwatch", timer=lambda c, n: (1.0, None))


def test_launches_for_reaches_the_target_despite_a_fixed_cost():
    fixed, per_call, target = 1.0, 0.01, 20.0
    seen = []

    def measure(call, launches):
        seen.append(launches)
        return fixed / launches + per_call, None

    n = timing.launches_for(lambda: None, target, maximum=100000, measure=measure)
    assert seen[0] == 1, "one untimed call before the estimate"
    assert n * (fixed / n + per_call) >= 0.8 * target


def test_launches_for_ignores_the_allocation_of_the_first_call():
    times = iter([500.0])

    def measure(call, launches):
        first = next(times, None)
        return (first if first is not None else 0.1), None

    assert timing.launches_for(lambda: None, 20.0, maximum=1000, measure=measure) == 200


def test_launches_for_stays_within_bounds():
    assert timing.launches_for(lambda: None, 20.0, maximum=50, measure=lambda c, n: (1e-6, None)) == 50
    assert timing.launches_for(lambda: None, 20.0, maximum=50, measure=lambda c, n: (100.0, None)) == 1


def test_launch_bound():
    assert timing.launch_bound([1.0, 1.0, 1.0], [0.95, 0.96, 0.97]) is True
    assert timing.launch_bound([1.0, 1.0, 1.0], [0.1, 0.1, 0.1]) is False
    assert timing.launch_bound([1.0], [None]) is None
    assert timing.launch_bound([], []) is None


class FailingImpl(FakeImpl):
    """An implementation whose preparation fails with the given errors in turn."""

    def __init__(self, errors):
        super().__init__("failing", FakeAutotuner(), False)
        self.errors = list(errors)

    def prepare(self, case):
        raise self.errors.pop(0)


def test_both_long_warmup_errors_reach_the_record():
    opts = make_opts()
    writer = runner.Writer(stdout=False)
    first, second = "A" * 600, "B" * 600
    impl = FailingImpl([AttributeError(first), RuntimeError(second)])
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.warm_up_case(make_ctx(opts), opts, writer, [impl], case, {"requested": "nk"}, "normal", SHAPE,
                        FakeDevice())
    (rec,) = writer.records
    assert "AttributeError" in rec["error"] and "AAAA" in rec["error"]
    assert "RuntimeError" in rec["error"] and "BBBB" in rec["error"]


def test_a_later_warmup_failure_keeps_the_first_error():
    state = {"calls": 0}

    class P:
        def call(self):
            state["calls"] += 1
            if state["calls"] in (1, 3):
                raise AttributeError(f"failure {state['calls']}")
            return "result"

    with pytest.raises(timing.WarmupFailed) as e:
        timing.warmup(P, 3, sync=lambda: None)
    assert "failure 1" in str(e.value) and "failure 3" in str(e.value)


class FirstCallFails(FakeImpl):
    """An implementation whose first call raises once and then works."""

    def __init__(self):
        super().__init__("retried", FakeAutotuner(), False)
        self.failed = False

    def prepare(self, case):
        p = super().prepare(case)
        inner = p.call

        def call():
            if not self.failed:
                self.failed = True
                raise AttributeError("first call only")
            return inner()

        p.call = call
        return p


def test_a_launch_count_failure_keeps_warmup_config_and_accuracy(monkeypatch):
    def broken(call, target_ms):
        raise RuntimeError("estimate failed")

    monkeypatch.setattr(timing, "launches_for", broken)
    opts = make_opts(launches=None)
    writer = runner.Writer(stdout=False)
    impl = FirstCallFails()
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, [impl], case, {"requested": "nk"}, "normal", SHAPE,
                    FakeDevice())
    (rec,) = writer.records
    assert "estimate failed" in rec["error"]
    assert "first call only" in rec["warmup"]["first_call_error"]
    assert rec["config"]["source"] == "autotune" and rec["config"]["values"]["tag"] == "retried/normal"
    assert rec["config"]["tuned_on"] == {"shape": "GS1", "distribution": "normal"}
    assert rec["ms_median"] is None


class UnavailableImpl(FakeImpl):
    def available(self, cc):
        return "needs compute capability 11.0 or newer, this GPU is 10.0"


class UntunableImpl(FakeImpl):
    tunable = False


def _warm_up_records(chosen, **overrides):
    opts = make_opts(**overrides)
    ctx = make_ctx(opts)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.warm_up_case(ctx, opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    return writer.records


def test_an_implementation_that_cannot_run_here_is_skipped_not_failed():
    (rec,) = _warm_up_records([UnavailableImpl("tma", FakeAutotuner(), 0)])
    assert rec["error"] is None
    assert rec["skipped"].startswith("needs compute capability 11.0")
    assert not record_mod.has_error(rec) and record_mod.validate(rec) == []


def test_tune_skips_an_implementation_without_an_autotuner():
    (rec,) = _warm_up_records([UntunableImpl("heuristic", FakeAutotuner(), 0)], mode="tune")
    assert rec["error"] is None and "has no autotuner" in rec["skipped"]
