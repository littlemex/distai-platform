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


def _interval_line(step, phase, start, end, run_id="run-1", replica="0", attempt="0", rank=0, pid=1):
    import json

    return json.dumps({
        "schema": "accelbench/steps/v1alpha1", "run_id": run_id, "replica": replica,
        "attempt": attempt, "rank": rank, "pid": pid, "step": step, "phase": phase,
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


# ---- review finding 9: reject mixed identities ---------------------------

def test_read_step_file_accepts_two_lines_of_the_same_identity():
    lines = [CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200, run_id="run-1"),
              _interval_line(2, None, 200, 300, run_id="run-1")]
    _, intervals = read_step_file(lines)
    assert len(intervals) == 2


def test_read_step_file_rejects_a_second_run_id():
    lines = [CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200, run_id="run-1"),
              _interval_line(2, None, 200, 300, run_id="run-2")]
    with pytest.raises(StepFileError, match="mixes two writers"):
        read_step_file(lines)


def test_read_step_file_rejects_a_second_replica_attempt_or_rank():
    base = dict(run_id="run-1")
    for kwargs in ({"replica": "1"}, {"attempt": "1"}, {"rank": 1}):
        lines = [CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200, **base),
                  _interval_line(2, None, 200, 300, **{**base, **kwargs})]
        with pytest.raises(StepFileError, match="mixes two writers"):
            read_step_file(lines)


# ---- review's second round, finding 11: pid joins the compared fields ---

def test_read_step_file_rejects_a_second_pid():
    # A process that forks after its first `step`/`phase` write shares its
    # parent's cached accelbench_step writer; if that writer's own `pid`
    # field were still cached from construction time (the bug this fix
    # removes -- see writer.py's write_interval), every line the child
    # wrote would carry the parent's pid and look identical on every
    # other field, hiding a real second, concurrent writer from this
    # check. A fixed writer reads `os.getpid()` fresh per line, so the
    # child's own lines carry its own, different pid, which this check
    # must now reject exactly like a second run_id.
    lines = [CLOCK_PAIR_LINE, _interval_line(1, None, 100, 200, pid=111),
              _interval_line(2, None, 200, 300, pid=222)]
    with pytest.raises(StepFileError, match="mixes two writers"):
        read_step_file(lines)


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


# ---- review finding 14: a phase's own step number must be honoured -------

def test_a_phase_tagged_with_its_own_step_is_not_matched_to_a_different_step():
    # Step 1 is [0,100), step 2 is [100,200); phase "rollout" is explicitly
    # tagged step=1 but, because it outlives its own step, its time range
    # [50,150) spills into step 2's own range. A point at 120 is inside
    # step 2's time range and inside "rollout"'s time range, but must not
    # be reported as (2, "rollout"): "rollout" belongs to step 1.
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 100},
        {"step": 2, "phase": None, "start_ns": 100, "end_ns": 200},
        {"step": 1, "phase": "rollout", "start_ns": 50, "end_ns": 150},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(120) == (2, None)
    assert index.attribute(60) == (1, "rollout")


def test_a_phase_with_no_step_field_still_matches_on_time_alone():
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 100},
        {"step": None, "phase": "forward", "start_ns": 10, "end_ns": 90},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(50) == (1, "forward")


# ---- IntervalIndex.split: dividing a duration at an interval boundary ----

def test_split_divides_a_range_at_every_boundary_it_crosses():
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 100},
        {"step": 2, "phase": None, "start_ns": 100, "end_ns": 200},
        {"step": 1, "phase": "forward", "start_ns": 20, "end_ns": 80},
    ]
    index = IntervalIndex(intervals)
    pieces = list(index.split(10, 150))
    assert pieces == [
        (10, 20, 1, None),
        (20, 80, 1, "forward"),
        (80, 100, 1, None),
        (100, 150, 2, None),
    ]


def test_split_of_a_range_entirely_inside_one_interval_is_one_piece():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 100}])
    assert list(index.split(10, 90)) == [(10, 90, 1, None)]
