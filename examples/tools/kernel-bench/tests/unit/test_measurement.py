"""The measurement logic, on a CPU, with fake implementations, a fake
autotuner and a fake timer: which configuration a record gets, that each
case is tuned on its own, the warm-up retry, the interleaved order, the
number of launches per measurement and the launch-bound mark."""

from types import SimpleNamespace

import pytest

from backend_stub import FakeNonTritonTuning, make_backend
from conftest import load

impls = load("backends.cuda.impls")
cuda_backend = load("backends.cuda")
runner = load("runner")
record_mod = load("record")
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
    ``best_config`` and leaves ``configs_timings`` as the last tuning left
    it. ``configs`` starts empty (as none of the existing tests narrow it);
    when a test (via ``impls.use_cached_config``) narrows it to exactly one
    config, ``run`` takes that config directly with no benchmarking, as the
    real ``triton.Autotuner.run`` does."""

    def __init__(self):
        self.cache, self.best_config, self.configs_timings = {}, None, None
        self.tunings = 0
        self.configs = []
        self.cache_results = False
        # What check_disk_cache returns when run() is set up to exercise it
        # (impls.enable_triton_disk_cache sets cache_results, as Triton's
        # real on-disk autotune cache would be consulted inside run()).
        self.disk_hit = False

    def check_disk_cache(self, *args, **kwargs):
        return self.disk_hit

    def run(self, key, tag):
        if len(self.configs) == 1:
            self.best_config = self.configs[0]
            return
        if self.cache_results:
            self.check_disk_cache()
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
                accuracy="off", launches=1, target_ms=1.0, profile_capture=False, impls=None,
                layout="nk", attn_layout="bshd", tuned_store_save=None, tuned_store_use=None,
                allow_triton_disk_cache=False)
    opts.update(overrides)
    return SimpleNamespace(**opts)


def test_harness_version_is_recorded():
    # "harness, timing.order and provenance are always recorded" (RFC
    # #169 section 4) -- harness.version must not stay null.
    from kernel_bench import __version__

    opts = make_opts()
    ctx = make_ctx(opts)
    assert ctx.harness["version"] == __version__


def make_ctx(opts, **backend_overrides):
    """A ``Context`` built on a stub ``Backend`` (review finding 2, round 2:
    ``Context`` no longer takes ``accelerator=``/``toolchain=``/``cc=``
    overrides, only a real ``backend.Backend``) wired with the genuine
    ``backends.cuda.CudaTuning`` for tuned-configuration reuse -- these
    tests exercise that reuse against ``FakeAutotuner`` below, which
    behaves like ``triton.Autotuner`` (the same duck typing the real
    ``impls.py`` functions already use), proving the engine only ever
    reaches them through ``ctx.backend.tuning``, never by importing
    ``impls`` itself."""
    backend = make_backend(
        accelerator_record=lambda index=0: {
            "type": "nvidia-gpu", "name": "fake", "driver": "0", "index": index,
            "details": {"uuid": "GPU-a", "details_schema": "cuda-accelerator/1"},
        },
        toolchain_record=lambda: {"name": "upstream", "versions": {}, "details": {"details_schema": "cuda-toolchain/1"}},
        capability=lambda index=0: (10, 0),
        timer=lambda method: (lambda call, launches: (1.0, 0.1)),
        timer_methods=("events", "do_bench"),
        calibrated_timers=("events",),
        default_timer="events",
        tuning=cuda_backend.CudaTuning(),
        **backend_overrides,
    )
    return runner.Context(opts, backend)


def test_two_ranks_of_one_pod_do_not_share_a_record_id(monkeypatch):
    # RANK=0 and RANK=1, both inheriting the same run_id, replica and
    # ACCELBENCH_ATTEMPT from their shared Pod environment, must not
    # write the identical record_id "r/0/a1/0": each rank's own n
    # counter starts at 0 independently and record_id never otherwise
    # carries rank at all.
    opts = make_opts(attempt="a1")
    monkeypatch.setenv("RANK", "0")
    ctx0 = make_ctx(opts)
    monkeypatch.setenv("RANK", "1")
    ctx1 = make_ctx(opts)
    assert ctx0.attempt != ctx1.attempt
    assert ctx0.next_record_id() != ctx1.next_record_id()


SHAPE = shapes.GemmShape("GS1", 1024, 1024, 1024, "smoke")

# to_record_accelerator/to_record_toolchain no longer exist (review finding
# 11, round 2): every backend shapes its own accelerator/toolchain record
# by calling backend.shape_accelerator/shape_toolchain with its own schema
# tag; those two generic functions are tested in test_backend.py, and
# backends.cuda's own wiring of them (its schema constants and version
# keys) is exercised by importing backends.cuda at all (test_backend.py's
# test_get_backend_resolves_the_built_in_cuda_backend) plus the CUDA-
# specific constants asserted in test_backend.py's shape_* tests using the
# same tags. The old "does not tag a non-CUDA type as CUDA" finding no
# longer has anything to test: shape_accelerator/shape_toolchain never
# infer a schema from accelerator.type at all any more, every caller
# passes its own, so there is no by-type branch left that could mislabel
# anything.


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

    def make(name, fail_from_round=None):
        """Fails every call from the implementation's own ``fail_from_round``
        occurrence onward (not only its exact Nth), so that review finding
        1's per-round discard call -- itself one more call() than before,
        and silently swallowed when it raises -- can never "use up" the
        one failure a test meant for the real, counted measurement: once a
        name is due to fail, it fails on every further call, discard or
        not, until something adds it to ``errors`` for real."""
        def call():
            order.append(name)
            if fail_from_round is not None and order.count(name) - 1 >= fail_from_round:
                raise RuntimeError("kernel failed")
        return call

    calls = {"a": make("a"), "b": make("b", fail_from_round=1), "c": make("c")}

    def timer(call, launches):
        call()
        return 1.0, 0.1

    ms, cpu_ms, errors, discarded_calls, executed = timing.interleaved(calls, 3, timer, {"a": 1, "b": 1, "c": 1})
    assert len(ms["a"]) == len(ms["c"]) == 3
    assert len(ms["b"]) == 1
    assert cpu_ms["a"] == [0.1, 0.1, 0.1]
    assert "round 1" in errors["b"] and "kernel failed" in errors["b"]
    assert set(errors) == {"b"}
    # Review finding 1, round 2: one discard per round that still had a
    # live implementation to start it -- here, all 3.
    assert discarded_calls == 3
    # Review finding 10, round 2: the actually-attempted order, not the
    # plan -- "b" drops out of round 2 after failing in round 1.
    assert executed == [["a", "c", "b"], ["b", "a", "c"], ["c", "a"]]
    # Every call() the fakes logged is accounted for: one discard per
    # round plus every name in that round's executed row.
    assert len(order) == discarded_calls + sum(len(o) for o in executed)


# An unknown timing *method* ("stopwatch") is no longer something
# timing.interleaved itself validates -- resolving a method name to a timer
# callable is a backend's own job now (backend.Backend.timer); the
# equivalent check lives with the cuda backend's own tests
# (test_cuda_backend.py's test_an_unknown_timer_method_is_rejected).


def test_interleaved_discards_one_measurement_at_the_start_of_every_round():
    # Review finding 1, round 2: schedule.py's own module docstring says
    # every round starts with one discarded measurement of its first
    # (still-live) implementation, so the uncontrolled round-to-round
    # switch cannot bias whichever implementation happens to lead a
    # round; this used to not happen at all (timing.rounds.discarded_calls
    # was hardcoded 0 everywhere).
    calls_made = {"a": 0, "b": 0}

    def make(name):
        def call():
            calls_made[name] += 1
        return call

    def timer(call, launches):
        call()
        return 1.0, None

    ms, _, errors, discarded_calls, executed = timing.interleaved({"a": make("a"), "b": make("b")}, 4, timer)
    assert errors == {}
    assert len(ms["a"]) == len(ms["b"]) == 4
    # 2 implementations, 4 rounds: one discard per round.
    assert discarded_calls == 4
    # Each name was actually called once per round it measured, plus
    # however many rounds it was the discarded one that round.
    discards_of_a = sum(1 for o in executed if o and o[0] == "a")
    discards_of_b = discarded_calls - discards_of_a
    assert calls_made["a"] == len(ms["a"]) + discards_of_a
    assert calls_made["b"] == len(ms["b"]) + discards_of_b


def test_a_discarded_measurements_own_exception_is_swallowed_not_recorded():
    # The discard's result and any exception it raises are both thrown
    # away; only a failure in the real, counted measurement later in the
    # same round may remove an implementation from the run. Two
    # implementations, not one (review finding 16, round 2: with only one
    # implementation there is nothing for the discard to protect against
    # at all, so it is skipped -- this test is specifically about the
    # discard itself, so it needs a second implementation present for the
    # discard to still happen).
    state = {"n": 0}

    def flaky_call():
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("the discard itself")

    def other_call():
        pass

    def timer(call, launches):
        call()
        return 1.0, None

    ms, _, errors, discarded_calls, executed = timing.interleaved(
        {"flaky": flaky_call, "other": other_call}, 1, timer)
    assert errors == {}
    assert len(ms["flaky"]) == 1
    assert discarded_calls == 1
    assert executed == [["flaky", "other"]]


def test_interleaved_skips_the_discard_with_only_one_implementation(monkeypatch):
    # Review finding 16, round 2 (second strict round): with only one
    # implementation left, the discard protects against nothing (there is
    # no *other* implementation's residual state to guard against), so it
    # must not make an extra, unreported call at all -- the case profile
    # mode (always exactly one implementation) cares about: every call
    # this makes shows up in a kernel trace, reported or not.
    calls_made = {"n": 0}

    def call():
        calls_made["n"] += 1

    def timer(call, launches):
        call()
        return 1.0, None

    ms, _, errors, discarded_calls, executed = timing.interleaved({"only": call}, 3, timer)
    assert errors == {}
    assert len(ms["only"]) == 3
    assert discarded_calls == 0
    assert calls_made["n"] == 3  # exactly the three real, counted calls -- no extra discard call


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
    def broken(call, target_ms, measure):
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
    # Review finding 17, round 2: a skipped (or failed-in-warm-up)
    # implementation never reaches a single timed round, so it must not
    # default to claiming its schedule was balanced.
    assert rec["timing"]["order"]["balanced"] is False


def test_a_warmup_failure_also_keeps_balanced_false():
    # Same as above, by way of an implementation that errors in warm-up
    # rather than being skipped (ctx.error, not ctx.skipped -- review
    # finding 17, round 2).
    opts = make_opts()
    writer = runner.Writer(stdout=False)
    impl = FailingImpl([RuntimeError("boom"), RuntimeError("boom again")])
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.warm_up_case(make_ctx(opts), opts, writer, [impl], case, {"requested": "nk"}, "normal", SHAPE,
                        FakeDevice())
    (rec,) = writer.records
    assert rec["error"] is not None
    assert rec["timing"]["order"]["balanced"] is False


def test_rounds_requested_survives_rounding_up_to_a_whole_set(monkeypatch):
    # Review finding 15, round 2: --rounds is rounded up to a whole number
    # of carry-over-balanced sets for however many implementations
    # survived warm-up (schedule.rounded_rounds); the record used to keep
    # only that rounded value, so the number actually requested on the
    # command line could never be recovered from it afterwards.
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved)
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    # set_size(2) == 2, so 3 requested rounds round up to 4.
    opts = make_opts(mode="bench", record_mode="bench", rounds=3)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    assert len(writer.records) == 2
    for rec in writer.records:
        assert rec["timing"]["rounds_requested"] == 3
        assert rec["timing"]["rounds"] == 4


def test_rounds_requested_is_x_compare_info_not_warn():
    # Review finding 15, round 2 (second strict round): two runs that
    # asked for 15 and 18 rounds but both actually ran 18 (set_size
    # rounds both up the same way) used to warn on rounds_requested
    # alone -- a difference with nothing actionable in it, since the
    # field that difference is really about, "rounds", already warns.
    schema = record_mod.SCHEMA
    node = schema["properties"]["timing"]["properties"]["rounds_requested"]
    assert node["x-compare"] == {"A": "info", "B1": "info", "B2": "info"}


def test_accuracy_not_supported_by_the_backend_is_recorded_not_silent(monkeypatch):
    # Review finding 18, round 2: ctx.backend.accuracy_check(op) returning
    # None (this backend has no fp64 reference for this op) used to leave
    # every implementation's accuracy silently at {}, indistinguishable
    # from "not checked because --accuracy was never requested".
    #
    # Review finding 6, round 2 (second strict round): "not supported" is
    # recorded without using accuracy.error -- that field means "the
    # check ran and failed" (record.has_error, the README's own exit
    # status 1 rule, and _save_tuned_config's own has_error skip all key
    # off it), and a case the backend simply cannot check at all is not a
    # failure of anything: it must not flip a clean run's exit status.
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved)
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(mode="bench", record_mode="bench", accuracy="fp64")
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    (rec,) = writer.records
    assert rec["accuracy"]["error"] is None
    assert rec["accuracy"]["unsupported"] == "not supported by this backend"
    assert not record_mod.has_error(rec)


def test_tune_skips_an_implementation_without_an_autotuner():
    (rec,) = _warm_up_records([UntunableImpl("heuristic", FakeAutotuner(), 0)], mode="tune")
    assert rec["error"] is None and "has no autotuner" in rec["skipped"]


# ------------------------------------------------- reusing tuned configs

tuned_store = load("tuned_store")


def _store_entry(cfg, **extra):
    return dict({"config": impls.triton_config(cfg)}, **extra)


def test_a_tuned_store_hit_is_replayed_with_no_benchmarking(tmp_path):
    tuner = FakeAutotuner()
    winner, other = FakeConfig("stored", 1), FakeConfig("stored", 2)
    tuner.configs = [winner, other]
    chosen = [FakeImpl("plain", tuner, False)]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    tuned_store.save_entry(str(tmp_path), "gemm", "plain", "fake", key, _store_entry(winner), toolchain="upstream")
    opts = make_opts(tuned_store_use=str(tmp_path))
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["source"] == "cache"
    assert cfg["cache"]["hit"] is True and cfg["cache"]["key"] == key
    assert "tuned_on" not in cfg
    assert cfg["values"]["n"] == 1
    assert tuner.tunings == 0, "a cache hit must not run the normal tuning path"


def test_a_tuned_store_miss_falls_back_to_a_full_autotune(tmp_path):
    tuner = FakeAutotuner()
    tuner.configs = [FakeConfig("stored", 1), FakeConfig("stored", 2)]
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(tuned_store_use=str(tmp_path))
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["source"] == "autotune"
    assert cfg["cache"]["hit"] is False
    assert "no entry" in cfg["cache"]["reason"]
    assert cfg["tuned_on"] == {"shape": "GS1", "distribution": "normal"}
    assert tuner.tunings == 1, "a miss must fall all the way back to a full autotune"


def test_a_tuned_store_miss_still_tries_the_triton_disk_cache(tmp_path):
    """``--use-tuned-configs`` and ``--allow-triton-disk-cache`` combine: a
    store miss must fall through to the disk cache, not skip it."""
    tuner = FakeAutotuner()
    tuner.disk_hit = True
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(tuned_store_use=str(tmp_path), allow_triton_disk_cache=True)
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["cache"]["hit"] is False and "no entry" in cfg["cache"]["reason"]
    assert cfg["triton_disk_cache"] == {"hit": True}


def test_a_stale_disk_cache_flag_does_not_leak_into_the_next_lookup(tmp_path):
    """A's disk-cache miss (or hit) must not be read as B's, whether B is a
    different implementation sharing the autotuner or the next case."""
    tuner = FakeAutotuner()
    plain_cfg, ws_cfg = FakeConfig("shared", 1), FakeConfig("shared", 2)
    tuner.configs = [plain_cfg, ws_cfg]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    # Only "ws" has a store entry; "plain" must fall through to the disk
    # cache (SF3) and set the flag -- which must not leak into "ws"'s hit.
    tuned_store.save_entry(str(tmp_path), "gemm", "ws", "fake", key, _store_entry(ws_cfg), toolchain="upstream")
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    opts = make_opts(tuned_store_use=str(tmp_path), allow_triton_disk_cache=True)
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    assert configs["plain"]["cache"]["hit"] is False
    assert "triton_disk_cache" in configs["plain"]
    assert configs["ws"]["source"] == "cache" and configs["ws"]["cache"]["hit"] is True
    assert "triton_disk_cache" not in configs["ws"], "ws never checked the disk cache; plain's flag must not leak"


def test_a_cache_hit_that_fails_in_warm_up_keeps_the_cache_source(tmp_path):
    """A store hit that then fails warming up must still say ``source:
    "cache"`` in its error record (it was about to replay with no
    benchmarking), not the generic autotune source."""
    tuner = FakeAutotuner()
    winner = FakeConfig("stored", 1)
    tuner.configs = [winner, FakeConfig("stored", 2)]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    tuned_store.save_entry(str(tmp_path), "gemm", "plain", "fake", key, _store_entry(winner), toolchain="upstream")

    class FailingOnPrepare(FakeImpl):
        def prepare(self, case):
            raise RuntimeError("boom")

    bad = FailingOnPrepare("plain", tuner, False)
    opts = make_opts(tuned_store_use=str(tmp_path))
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.warm_up_case(make_ctx(opts), opts, writer, [bad], case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    (rec,) = writer.records
    assert rec["config"]["source"] == "cache"
    assert rec["config"]["cache"]["hit"] is True
    assert "boom" in rec["error"]


def test_a_tuned_store_entry_from_a_different_triton_is_a_miss(tmp_path):
    tuner = FakeAutotuner()
    winner = FakeConfig("stored", 1)
    tuner.configs = [winner, FakeConfig("stored", 2)]
    chosen = [FakeImpl("plain", tuner, False)]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    tuned_store.save_entry(str(tmp_path), "gemm", "plain", "fake", key,
                           _store_entry(winner, compat="3.8.0"), toolchain="upstream")
    opts = make_opts(tuned_store_use=str(tmp_path))
    ctx = make_ctx(opts)
    ctx.toolchain.setdefault("versions", {})["triton_module_version"] = "3.9.0"
    _, _, _, configs, _ = warm_up(ctx, opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["source"] == "autotune"
    # Review finding 2, round 2: the reason is generic now (ctx.backend.
    # tuning.compatibility_key's own value, not a CUDA/Triton-specific
    # message the engine used to word itself).
    assert cfg["cache"]["hit"] is False and "'3.8.0'" in cfg["cache"]["reason"] and "'3.9.0'" in cfg["cache"]["reason"]


def test_an_entry_with_no_compat_key_at_all_is_a_miss_not_an_automatic_hit(tmp_path):
    """review finding 3, round 2: an entry written before the store
    tracked a compatibility key at all used the legacy name
    (``triton_module_version``, pre-RFC #169 section 13), not ``compat``.
    ``entry.get("compat")`` on such an entry is ``None``, which used to
    read as "nothing to disagree with" and replay the entry as a hit even
    though the backend genuinely has a different Triton today -- the
    entry's own real compatibility was simply never recorded, not
    actually compatible."""
    tuner = FakeAutotuner()
    winner = FakeConfig("stored", 1)
    tuner.configs = [winner, FakeConfig("stored", 2)]
    chosen = [FakeImpl("plain", tuner, False)]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    # The legacy key name, not "compat" -- this entry predates compat-key
    # tracking.
    tuned_store.save_entry(str(tmp_path), "gemm", "plain", "fake", key,
                           _store_entry(winner, triton_module_version="3.8.0"), toolchain="upstream")
    opts = make_opts(tuned_store_use=str(tmp_path))
    ctx = make_ctx(opts)
    ctx.toolchain.setdefault("versions", {})["triton_module_version"] = "3.9.0"
    _, _, _, configs, _ = warm_up(ctx, opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["source"] == "autotune"
    assert cfg["cache"]["hit"] is False
    assert "compat" in cfg["cache"]["reason"]


class _NonTritonAutotuner:
    """Shaped nothing like ``backends.cuda.impls``' own ``FakeAutotuner``
    above (review finding 5, round 2): its chosen value lives in
    ``.choice``, never Triton's ``.best_config``, so a ``pin`` that still
    read the engine-supplied ``getattr(at, "best_config", None)`` would
    get ``None`` every time and silently pin nothing."""

    def __init__(self):
        self.choice = None
        self.disk_cache_enabled = False
        self.disk_hit = None
        self.search_space = ()


class _NonTritonImpl(impls.Impl):
    op, tunable, config_source = "gemm", True, "autotune"

    def __init__(self, name, tuner, value):
        self.name, self.tuner, self.value = name, tuner, value
        self.summary = "fake-non-triton"

    def autotuner(self):
        return self.tuner

    def prepare(self, case):
        # Stands for autotuning: this implementation's own warm-up picks
        # its own value and leaves it as the autotuner's current choice,
        # the same shape Triton's own ``Autotuner.run`` leaves
        # ``best_config`` in.
        self.tuner.choice = self.value

        def call():
            # Reads the autotuner's *current* choice at call time, not a
            # value captured once at prepare() -- so a pin that leaked
            # the other implementation's value changes this call's own
            # result, not just an unread config field.
            return self.tuner.choice

        return impls.Prepared(call, lambda r: {"c": r}, lambda w=False: {"source": "autotune", "values": {}})


def test_two_fake_implementations_sharing_one_non_triton_tuner_each_keep_their_own_choice():
    """review finding 5, round 2: ``pin(autotuner, call)`` -- two
    arguments, as ``backend.py`` has always documented -- proven against
    an autotuner shaped nothing like Triton's own (``FakeNonTritonTuning``,
    until now unused by any test in this package's diff). A backend
    written exactly to the documented two-argument contract must not
    raise ``TypeError`` when the engine calls it, and pinning must
    actually use *this* implementation's own chosen value even though two
    implementations share one tuner object."""
    tuner = _NonTritonAutotuner()
    a, b = _NonTritonImpl("a", tuner, 1), _NonTritonImpl("b", tuner, 2)
    opts = make_opts(mode="bench")
    backend = make_backend(tuning=FakeNonTritonTuning())
    ctx = runner.Context(opts, backend)
    prepared, _, _, _, _ = warm_up(ctx, opts, [a, b], "normal")

    # The later, interleaved timed rounds call both through the one
    # shared tuner, in any order, any number of times: each call must
    # still read back *its own* chosen value, with no leakage either way.
    assert prepared["a"].call() == 1
    assert prepared["b"].call() == 2
    assert prepared["a"].call() == 1


def test_two_implementations_sharing_an_autotuner_each_get_their_own_hit(tmp_path):
    """The two Triton tutorial 09 variants share one autotuner object; a
    store hit for one must not leak into the other's record, including
    later, when the timed rounds call both through the same autotuner."""
    tuner = FakeAutotuner()
    plain_cfg, ws_cfg = FakeConfig("shared", 1), FakeConfig("shared", 2)
    tuner.configs = [plain_cfg, ws_cfg]
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    tuned_store.save_entry(str(tmp_path), "gemm", "plain", "fake", key, _store_entry(plain_cfg), toolchain="upstream")
    tuned_store.save_entry(str(tmp_path), "gemm", "ws", "fake", key, _store_entry(ws_cfg), toolchain="upstream")
    opts = make_opts(tuned_store_use=str(tmp_path))
    prepared, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    assert configs["plain"]["source"] == "cache" and configs["plain"]["values"]["n"] == 1
    assert configs["ws"]["source"] == "cache" and configs["ws"]["values"]["n"] == 2

    # The later, interleaved timed rounds call both implementations through
    # the one shared autotuner, in any order, any number of times: each
    # call must still run *its own* recorded config, with no re-tuning.
    prepared["plain"].call()
    assert tuner.best_config is plain_cfg
    prepared["ws"].call()
    assert tuner.best_config is ws_cfg
    prepared["plain"].call()
    assert tuner.best_config is plain_cfg
    assert tuner.tunings == 0, "a cache hit must never fall back to benchmarking"


def test_each_implementation_pins_its_own_config_through_the_timed_rounds():
    """Same as above with no new flags at all (today's default path): a
    full autotune, not a store hit, for each of two implementations
    sharing one autotuner object. Without re-pinning before every call,
    implementation B's warm-up/reset would leave the shared autotuner
    pointed at B's state by the time the timed rounds call A again."""
    tuner = FakeAutotuner()
    plain, ws = FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)
    opts = make_opts()
    prepared, _, _, configs, _ = warm_up(make_ctx(opts), opts, [plain, ws], "normal")
    tunings_after_warmup = tuner.tunings
    assert tunings_after_warmup == 2, "two distinct implementations, two distinct autotune keys"

    prepared["plain"].call()
    assert tuner.best_config.kwargs["tag"] == "plain/normal"
    prepared["ws"].call()
    assert tuner.best_config.kwargs["tag"] == "ws/normal"
    prepared["plain"].call()
    assert tuner.best_config.kwargs["tag"] == "plain/normal"
    assert tuner.tunings == tunings_after_warmup, "no implementation should retune during timed rounds"


def test_one_implementations_broken_autotuner_does_not_abort_the_case():
    """``impl.autotuner()`` raising for one implementation (e.g. a bad
    ``KERNEL_BENCH_TRITON_CONFIGS`` override) must give that implementation
    its own error record and let the others complete."""
    tuner = FakeAutotuner()
    good = FakeImpl("plain", tuner, False)

    class Broken(FakeImpl):
        def autotuner(self):
            raise RuntimeError("boom")

    bad = Broken("broken", tuner, False)
    opts = make_opts()
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    prepared, _, _, configs, _ = runner.warm_up_case(
        make_ctx(opts), opts, writer, [bad, good], case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    assert "plain" in prepared and "plain" in configs
    assert "broken" not in prepared
    assert len(writer.records) == 1
    assert writer.records[0]["impl"] == "broken"
    assert "boom" in writer.records[0]["error"]


def test_triton_disk_cache_hit_and_miss_are_recorded_on_the_config():
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(allow_triton_disk_cache=True)
    _, _, _, configs, _ = warm_up(make_ctx(opts), opts, chosen, "normal")
    cfg = configs["plain"]
    assert cfg["triton_disk_cache"] == {"hit": False}
    assert cfg["source"] == "autotune"
    assert cfg["tuned_on"] == {"shape": "GS1", "distribution": "normal"}

    tuner2 = FakeAutotuner()
    tuner2.disk_hit = True
    chosen2 = [FakeImpl("plain", tuner2, False)]
    opts2 = make_opts(allow_triton_disk_cache=True)
    _, _, _, configs2, _ = warm_up(make_ctx(opts2), opts2, chosen2, "normal")
    cfg2 = configs2["plain"]
    assert cfg2["triton_disk_cache"] == {"hit": True}
    # A disk-cache hit's config may be from an earlier run; it is not this
    # case's own "tuned_on".
    assert "tuned_on" not in cfg2


def _fake_interleaved(calls, rounds, timer, launches, nvtx_push=None, nvtx_pop=None):
    """Stands for timing.interleaved without needing torch: every call
    "succeeds" with the same per-round times, and (review finding 1/10,
    round 2) the full planned order ran exactly as given, with one
    discard per round."""
    names = list(calls)
    ms = {name: [1.0] * rounds for name in names}
    cpu_ms = {name: [0.1] * rounds for name in names}
    executed = [names] * rounds
    return ms, cpu_ms, {}, rounds, executed


def _fake_interleaved_with_error(calls, rounds, timer, launches, nvtx_push=None, nvtx_pop=None):
    """Like ``_fake_interleaved``, but ``"ws"`` fails in round 0 and is
    excluded from every round after -- the shape a real mid-run failure
    gives ``executed`` (review finding 10, round 2), not every round
    claiming the full, planned set regardless of who actually failed."""
    names = list(calls)
    ms = {name: ([1.0] if name == "ws" else [1.0] * rounds) for name in names}
    cpu_ms = {name: ([0.1] if name == "ws" else [0.1] * rounds) for name in names}
    errors = {"ws": "failed in timing round 0: boom"}
    survivors = [n for n in names if n != "ws"]
    executed = [names] + [survivors for _ in range(rounds - 1)]
    return ms, cpu_ms, errors, rounds, executed


def test_a_mid_run_failure_marks_every_record_of_the_case_unbalanced(monkeypatch):
    # Review finding 10, round 2 (finding 5, round 1): timing.order used to
    # be computed from opts.rounds and the full implementation list alone,
    # never from which implementation actually failed mid-run or which
    # rounds it was actually attempted in, so the surviving record stayed
    # marked balanced: True even though the failure broke the carry-over
    # balance the schedule assumed for every implementation. 6 rounds is
    # itself balanced for two implementations (test_schedule.py) when both
    # run every round, so "ws" dropping out after round 0 is the only
    # thing that should flip this to False here.
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved_with_error)
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    opts = make_opts(mode="bench", record_mode="bench", rounds=6)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    assert len(writer.records) == 2
    assert any(r["error"] for r in writer.records)
    for rec in writer.records:
        assert rec["timing"]["order"]["balanced"] is False


def _fake_interleaved_with_last_round_error(calls, rounds, timer, launches, nvtx_push=None, nvtx_pop=None):
    """Like ``_fake_interleaved_with_error``, but ``"ws"`` fails in the
    *last* round instead of the first: there is no later, shorter round
    left to make ``executed`` differ from the full plan, so every row
    still lists both implementations (review finding 4, round 2, second
    strict round) -- "attempted" is not "succeeded"."""
    names = list(calls)
    ms = {name: [1.0] * rounds for name in names}
    cpu_ms = {name: [0.1] * rounds for name in names}
    errors = {"ws": f"failed in timing round {rounds - 1}: boom"}
    executed = [names] * rounds
    return ms, cpu_ms, errors, rounds, executed


def test_a_last_round_failure_is_also_marked_unbalanced(monkeypatch):
    # Review finding 4, round 2 (second strict round): executed rows that
    # still list every implementation, because the failure happened in
    # the final round and there is no shorter later row to reveal it,
    # used to leave balanced: True -- the schedule's own shape was
    # unbroken, but the measurement was not. Any timing error anywhere in
    # the case must force balanced: False, not only one visible in the
    # shape of ``executed``.
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved_with_last_round_error)
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False), FakeImpl("ws", tuner, True)]
    opts = make_opts(mode="bench", record_mode="bench", rounds=6)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    assert len(writer.records) == 2
    assert any(r["error"] for r in writer.records)
    for rec in writer.records:
        assert rec["timing"]["order"]["balanced"] is False


def _fake_interleaved_single_impl_error(calls, rounds, timer, launches, nvtx_push=None, nvtx_pop=None):
    """One implementation, failing in its own last round: ``_is_balanced_
    over`` is trivially ``True`` for a single implementation (no pair to
    balance, review finding 4's own second example), so only the explicit
    ``any(timing_errors.values())`` override catches this one."""
    names = list(calls)
    ms = {name: [1.0] * rounds for name in names}
    cpu_ms = {name: [0.1] * rounds for name in names}
    errors = {names[0]: f"failed in timing round {rounds - 1}: boom"}
    executed = [names] * rounds
    return ms, cpu_ms, errors, rounds, executed


def test_a_single_failing_implementation_is_also_marked_unbalanced(monkeypatch):
    # Review finding 4, round 2: "a single implementation that fails is
    # also 'balanced'" under the old logic, since a lone implementation
    # has no partner to be out of balance with.
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved_single_impl_error)
    tuner = FakeAutotuner()
    chosen = [FakeImpl("plain", tuner, False)]
    opts = make_opts(mode="bench", record_mode="bench", rounds=3)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist="normal")
    runner.run_case(make_ctx(opts), opts, writer, chosen, case, {"requested": "nk"}, "normal", SHAPE, FakeDevice())
    (rec,) = writer.records
    assert rec["error"]
    assert rec["timing"]["order"]["balanced"] is False


def _tune_run(tmp_path, monkeypatch, dist="normal", impl=None, **overrides):
    monkeypatch.setattr(runner.timing, "interleaved", _fake_interleaved)
    tuner = FakeAutotuner()
    impl = impl or FakeImpl("plain", tuner, False)
    opts = make_opts(mode="tune", record_mode="tune", tuned_store_save=str(tmp_path), dists=[dist], **overrides)
    writer = runner.Writer(stdout=False)
    case = SimpleNamespace(shape=SHAPE, dist=dist)
    runner.run_case(make_ctx(opts), opts, writer, [impl], case, {"requested": "nk"}, dist, SHAPE, FakeDevice())
    return writer.records, tuner


def test_tune_mode_saves_an_autotuned_record_to_the_store(tmp_path, monkeypatch):
    records, _ = _tune_run(tmp_path, monkeypatch)
    (rec,) = [r for r in records if r.get("impl") == "plain"]
    assert rec["config"]["source"] == "autotune"
    assert rec["ms_median"] == 1.0 and rec["error"] is None
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    entry, _ = tuned_store.lookup(str(tmp_path), "gemm", "plain", rec["accelerator"]["name"], key,
                                  toolchain="upstream")
    assert entry is not None
    assert entry["config"] == rec["config"]["values"]
    assert entry["measured"]["run_id"] == rec["run_id"]


def test_tune_mode_does_not_save_a_non_default_distribution(tmp_path, monkeypatch):
    records, _ = _tune_run(tmp_path, monkeypatch, dist="zeros")
    rec = next(r for r in records if r.get("impl") == "plain")
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    entry, _ = tuned_store.lookup(str(tmp_path), "gemm", "plain", rec["accelerator"]["name"], key,
                                  toolchain="upstream")
    assert entry is None


def test_tune_mode_does_not_save_a_failed_record(tmp_path, monkeypatch):
    impl = FailingImpl([RuntimeError("boom"), RuntimeError("boom again")])
    records, _ = _tune_run(tmp_path, monkeypatch, impl=impl)
    (rec,) = records
    assert rec["error"] is not None
    key = tuned_store.shape_key("gemm", SHAPE, "bf16", "nk")
    entry, path = tuned_store.lookup(str(tmp_path), "gemm", "failing", "fake", key, toolchain="upstream")
    assert entry is None
    import os

    assert not os.path.exists(path), "a failed warm-up must leave no store file at all"
