"""Replaying a stored config without benchmarking (``impls.use_cached_config``),
restoring the full search space (``reset_autotuner``), and opting into
Triton's own on-disk autotune cache (``impls.enable_triton_disk_cache``).

``ReplayAutotuner`` models the one part of the real ``triton.Autotuner.run``
this feature depends on (confirmed against triton-lang/triton v3.9.0,
python/triton/runtime/autotuner.py): ``len(self.configs) <= 1`` skips the
key, the in-memory cache, the disk cache and the benchmark entirely and
runs ``self.configs[0]`` directly, while still setting ``best_config``."""

from conftest import load

impls = load("backends.cuda.impls")


class Cfg:
    """Stands for a triton.Config: ``triton_config()`` reads ``kwargs`` and
    the rest of ``__dict__`` (minus ``kwargs``/``pre_hook``/``post_hook``)."""

    def __init__(self, tag, num_warps=4):
        self.kwargs = {"tag": tag}
        self.num_warps = num_warps
        self.pre_hook = None


class ReplayAutotuner:
    def __init__(self, configs):
        self.configs = list(configs)
        self.cache = {}
        self.best_config = None
        self.configs_timings = None
        self.benchmarks = 0

    def run(self):
        if len(self.configs) > 1:
            self.benchmarks += 1
            self.configs_timings = {c: [float(i)] for i, c in enumerate(self.configs)}
            self.best_config = self.configs[0]
        else:
            self.best_config = self.configs[0]


def original_configs():
    return [Cfg("a", 4), Cfg("b", 8), Cfg("c", 4)]


def test_use_cached_config_matches_by_value_and_skips_benchmarking():
    at = ReplayAutotuner(original_configs())
    hit = impls.use_cached_config(at, {"tag": "b", "num_warps": 8})
    assert hit is True
    assert len(at.configs) == 1 and at.configs[0].kwargs["tag"] == "b"
    at.run()
    assert at.benchmarks == 0, "a single candidate must not go through the benchmark path"
    assert at.best_config is at.configs[0]


def test_use_cached_config_preserves_the_original_object_not_a_rebuild():
    at = ReplayAutotuner(original_configs())
    original_b = at.configs[1]
    impls.use_cached_config(at, {"tag": "b", "num_warps": 8})
    assert at.configs[0] is original_b


def test_use_cached_config_with_no_match_is_a_clean_miss():
    at = ReplayAutotuner(original_configs())
    hit = impls.use_cached_config(at, {"tag": "does-not-exist", "num_warps": 4})
    assert hit is False
    assert len(at.configs) == 3, "a miss must not narrow the search space"


def test_reset_autotuner_restores_the_full_space_after_a_hit():
    at = ReplayAutotuner(original_configs())
    impls.use_cached_config(at, {"tag": "a", "num_warps": 4})
    assert len(at.configs) == 1
    impls.reset_autotuner(at)
    assert len(at.configs) == 3
    at.run()
    assert at.benchmarks == 1, "after reset, the next run tunes over the full space again"


def test_reset_autotuner_is_safe_before_any_cache_use():
    at = ReplayAutotuner(original_configs())
    impls.reset_autotuner(at)
    assert len(at.configs) == 3
    assert at.cache == {} and at.best_config is None and at.configs_timings is None


def test_a_second_implementation_sharing_the_autotuner_gets_its_own_hit():
    """Two implementations that share one autotuner object (as the two
    Triton tutorial 09 variants do) must not see each other's narrowed
    config list when each does its own setup immediately before its own
    warm-up (never two setups queued ahead of either warm-up)."""
    at = ReplayAutotuner(original_configs())
    impls.use_cached_config(at, {"tag": "a", "num_warps": 4})
    at.run()
    assert at.best_config.kwargs["tag"] == "a"
    impls.reset_autotuner(at)
    impls.use_cached_config(at, {"tag": "c", "num_warps": 4})
    at.run()
    assert at.best_config.kwargs["tag"] == "c"


class FakeDiskAutotuner:
    def __init__(self, hit):
        self._hit = hit
        self.calls = 0
        self.cache, self.best_config, self.configs_timings = {}, None, None
        self.cache_results = False

    def check_disk_cache(self, *args, **kwargs):
        self.calls += 1
        return self._hit


def test_enable_triton_disk_cache_wraps_check_disk_cache_once():
    at = FakeDiskAutotuner(hit=True)
    impls.enable_triton_disk_cache(at)
    impls.enable_triton_disk_cache(at)
    assert at.cache_results is True
    assert at.check_disk_cache() is True
    assert at.calls == 1
    assert impls.last_disk_cache_hit(at) is True


def test_last_disk_cache_hit_is_none_before_any_check():
    at = FakeDiskAutotuner(hit=False)
    impls.enable_triton_disk_cache(at)
    assert impls.last_disk_cache_hit(at) is None


def test_last_disk_cache_hit_of_none_autotuner_is_none():
    assert impls.last_disk_cache_hit(None) is None


def test_enable_triton_disk_cache_tolerates_no_check_disk_cache_method():
    at = ReplayAutotuner(original_configs())
    impls.enable_triton_disk_cache(at)
    assert at.cache_results is True
    assert impls.last_disk_cache_hit(at) is None
