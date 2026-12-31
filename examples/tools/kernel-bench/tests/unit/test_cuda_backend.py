"""The ``cuda`` backend's own small pieces that need no GPU: resolving a
timer method name to a callable, and rejecting one it does not know
(review finding 14, round 2: a comment in ``test_measurement.py`` already
pointed here -- "the equivalent check lives with the cuda backend's own
tests (test_cuda_backend.py's test_an_unknown_timer_method_is_rejected)"
-- before this file existed, so the comment was false until now)."""

import pytest

from conftest import load

cuda_backend = load("backends.cuda")


def test_an_unknown_timer_method_is_rejected():
    with pytest.raises(ValueError, match="unknown timing method 'stopwatch'"):
        cuda_backend.timer("stopwatch")


def test_the_known_timer_methods_resolve_to_callables():
    assert callable(cuda_backend.timer("events"))
    assert callable(cuda_backend.timer("do_bench"))


def test_backend_object_advertises_the_same_timer_methods_the_function_knows():
    # BACKEND.timer_methods/calibrated_timers/default_timer must agree with
    # what cuda_backend.timer() itself accepts and what the engine
    # calibrates a launch count for (review finding 7).
    assert set(cuda_backend.BACKEND.timer_methods) == {"events", "do_bench"}
    assert cuda_backend.BACKEND.calibrated_timers == ("events",)
    assert cuda_backend.BACKEND.default_timer == "events"
    for method in cuda_backend.BACKEND.timer_methods:
        assert callable(cuda_backend.BACKEND.timer(method))


# -- toolchain_record()/clock_policy() against a patched envinfo (review
# finding 11, round 2: the move under backends/cuda/ dropped the test
# that named all four CUDA version keys, and its replacement -- if any --
# only ever checked keys it chose itself, so a mutation that drops one of
# the real four from _TOOLCHAIN_VERSION_KEYS, or that makes clock_policy
# ignore the accelerator's own details and return the bland default
# instead, would still pass) --

_FAKE_TOOLCHAIN_INFO = {
    "name": "upstream", "python": "3.12.3", "packages": {"transformers": "6.1.0"},
    "torch_cuda": "12.8", "cudnn": 90800, "triton_module_version": "3.8.0",
    "triton_distributions": {},
}


def test_toolchain_record_names_all_four_cuda_version_keys(monkeypatch):
    # The mutation this guards against: dropping any one of these four
    # from _TOOLCHAIN_VERSION_KEYS silently stops that key from reaching
    # toolchain.versions, so a tuned-store entry tagged with it (review
    # finding 3) could replay across a real version change undetected.
    monkeypatch.setattr(cuda_backend.envinfo, "toolchain_info", lambda: dict(_FAKE_TOOLCHAIN_INFO))
    rec = cuda_backend.toolchain_record()
    for key, value in {"python": "3.12.3", "torch_cuda": "12.8", "cudnn": 90800,
                       "triton_module_version": "3.8.0"}.items():
        assert rec["versions"][key] == value
    assert rec["details"]["details_schema"] == cuda_backend.CUDA_TOOLCHAIN_DETAILS_SCHEMA
    # Neither "name" nor a version key: stays in details, not promoted.
    assert "triton_distributions" in rec["details"]
    assert "triton_distributions" not in rec["versions"]


def test_clock_policy_reads_the_accelerators_own_limits_not_the_bland_default(monkeypatch):
    # The mutation this guards against: returning backend.default_clock_
    # policy(accelerator) unconditionally -- ignoring the accelerator's
    # own power_limit_w/clocks_max_sm_mhz details entirely -- would make
    # compare.py's own "timed with the clock held down" diagnostic
    # disappear silently, since there would be no limit left to compare
    # the observed clock against.
    accelerator = {
        "type": "nvidia-gpu", "name": "B200", "driver": "580.0", "index": 0,
        "details": {"details_schema": "cuda-accelerator/1", "power_limit_w": 700.0, "clocks_max_sm_mhz": 1980.0},
    }
    policy = cuda_backend.clock_policy(accelerator)
    limits = {limit["name"]: limit["value"] for limit in policy["limits"]}
    assert limits["power_limit_w"] == 700.0
    assert limits["clocks_max_sm_mhz"] == 1980.0
    assert policy["evidence"]  # names where each limit's own value came from


def test_clock_policy_adds_nothing_when_the_accelerator_has_no_limit_details():
    accelerator = {"type": "nvidia-gpu", "name": "B200", "driver": "580.0", "index": 0,
                    "details": {"details_schema": "cuda-accelerator/1"}}
    policy = cuda_backend.clock_policy(accelerator)
    assert policy["limits"] == []
