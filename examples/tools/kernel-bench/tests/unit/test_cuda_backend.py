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
