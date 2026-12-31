"""CPU-only unit tests for accelbench_attribution.stepfiles (CONTRACT.md
#3)."""

import pytest

from accelbench_attribution.stepfiles import (
    IntervalIndex,
    StepFileError,
    monotonic_to_realtime_ns,
    read_step_file,
)

CLOCK_PAIR_LINE = (
    '{"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", '
    '"CLOCK_MONOTONIC_ns": 1000000000, "CLOCK_REALTIME_ns": 1700000000000000000, '
    '"uncertainty_ns": 500}'
)


def _interval_line(step, phase, start, end, run_id="run-1", replica="0", attempt="0", rank=0):
    import json

    return json.dumps({
        "schema": "accelbench/steps/v1alpha1", "run_id": run_id, "replica": replica,
        "attempt": attempt, "rank": rank, "pid": 1, "step": step, "phase": phase,
        "start_ns": start, "end_ns": end, "clock": "CLOCK_MONOTONIC",
    })


# ---- clock-pair conversion ---------------------------------------------

def test_monotonic_to_realtime_ns_hand_computed():
    # CLOCK_REALTIME_ns - CLOCK_MONOTONIC_ns = 1699999999000000000 (the
    # offset read at the clock_pair's own two readings); applying that
    # same offset to a later CLOCK_MONOTONIC reading from the same
    # process must give the corresponding CLOCK_REALTIME reading.
    clock_pair = {"CLOCK_MONOTONIC_ns": 1_000_000_000, "CLOCK_REALTIME_ns": 1_700_000_000_000_000_000,
                  "uncertainty_ns": 500}
    offset = 1_700_000_000_000_000_000 - 1_000_000_000
    assert monotonic_to_realtime_ns(clock_pair, 1_000_000_000) == 1_700_000_000_000_000_000
    assert monotonic_to_realtime_ns(clock_pair, 1_000_000_500) == 1_700_000_000_000_000_000 + 500
    assert monotonic_to_realtime_ns(clock_pair, 2_000_000_000) == 2_000_000_000 + offset


# ---- read_step_file -----------------------------------------------------

def test_read_step_file_parses_clock_pair_and_intervals():
    lines = [CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200)]
    clock_pair, intervals = read_step_file(lines)
    assert clock_pair["CLOCK_MONOTONIC_ns"] == 1000000000
    assert intervals == [{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": "0",
                           "attempt": "0", "rank": 0, "pid": 1, "step": 1, "phase": None,
                           "start_ns": 100, "end_ns": 200, "clock": "CLOCK_MONOTONIC"}]


def test_read_step_file_requires_clock_pair_first():
    with pytest.raises(StepFileError):
        read_step_file([_interval_line(1, None, 100, 200)])


def test_read_step_file_rejects_a_second_clock_pair_line():
    with pytest.raises(StepFileError):
        read_step_file([CLOCK_PAIR_LINE, CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200)])


def test_read_step_file_rejects_invalid_json():
    with pytest.raises(StepFileError):
        read_step_file([CLOCK_PAIR_LINE, "not json"])


def test_read_step_file_rejects_empty_input():
    with pytest.raises(StepFileError):
        read_step_file([])


def test_read_step_file_skips_blank_lines():
    _, intervals = read_step_file([CLOCK_PAIR_LINE, "", "   ", _interval_line(1, None, 100, 200)])
    assert len(intervals) == 1


# ---- IntervalIndex: containment, nested phase inside step ----------------

def test_interval_index_attributes_inside_a_step_with_no_phase():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 100, "end_ns": 200}])
    assert index.attribute(150) == (1, None)


def test_interval_index_attributes_outside_every_step():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 100, "end_ns": 200}])
    assert index.attribute(50) == (None, None)
    assert index.attribute(250) == (None, None)
    assert index.attribute(200) == (None, None)  # end is exclusive


def test_interval_index_nested_phase_inside_step():
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "forward", "start_ns": 100, "end_ns": 400},
        {"step": None, "phase": "backward", "start_ns": 500, "end_ns": 900},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(50) == (1, None)      # inside the step, before any phase
    assert index.attribute(250) == (1, "forward")
    assert index.attribute(450) == (1, None)      # between the two phases
    assert index.attribute(700) == (1, "backward")
    assert index.attribute(950) == (1, None)      # after both phases, still inside the step


def test_interval_index_picks_the_narrowest_overlapping_phase():
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "outer", "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "inner", "start_ns": 200, "end_ns": 300},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(250) == (1, "inner")
    assert index.attribute(50) == (1, "outer")
