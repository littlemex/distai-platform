"""CPU-only unit tests for accelbench_attribution.stepfiles (reading the
step file)."""

import pytest

from accelbench_attribution.stepfiles import (
    IntervalIndex,
    StepFileError,
    read_paged_attention_step_file,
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


# ---- reject mixed identities ----------------------------------------------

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


# ---- pid is one of the compared fields --------------------------------------

def test_read_step_file_rejects_a_second_pid():
    # A process that forks after its first `step`/`phase` write shares its
    # parent's cached accelbench_step writer; if that writer's own `pid`
    # field were still cached from construction time (see writer.py's
    # write_interval), every line the child wrote would carry the
    # parent's pid and look identical on every other field, hiding a
    # real second, concurrent writer from this check. The writer reads
    # `os.getpid()` fresh per line, so the child's own lines carry its
    # own, different pid, which this check must reject exactly like a
    # second run_id.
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


# ---- a phase's own step number must be honoured ------------------------------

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


def test_a_phase_tagged_to_an_ended_step_is_not_matched_with_no_other_step_open():
    # Step 1 is [0,100); phase "rollout" is tagged step=1 but, because
    # it outlives its own step, its time range [50,150) spills past
    # step 1's own end, into a stretch where *no* step is open at all.
    # A point at 120 is inside "rollout"'s own time range but outside
    # every step interval; it must be (None, None), not (1, "rollout")
    # -- a tagged phase is never revived by there being no other step
    # open, only by its own tagged step still being open.
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 100},
        {"step": 1, "phase": "rollout", "start_ns": 50, "end_ns": 150},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(120) == (None, None)


def test_a_phase_with_no_step_field_still_matches_on_time_alone():
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 100},
        {"step": None, "phase": "forward", "start_ns": 10, "end_ns": 90},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(50) == (1, "forward")


def test_attribute_credits_a_phase_tagged_to_an_outer_step_not_only_the_narrowest():
    # step(0) > phase("rollout", step=0) > step(1) > a point: the same
    # nesting attribute_many's own fix covers, but through the single-ns
    # attribute()/phase_at() path that split() (and so attribute_pyspy)
    # uses. Before this fix, "rollout" was dropped here because its own
    # tag (0) did not equal the single narrowest step open at this point
    # (1); it must instead be checked against every step open at this
    # point, and the row returned keyed by the phase's own tag (0), not
    # the narrowest step (1).
    intervals = [
        {"step": 0, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": 0, "phase": "rollout", "start_ns": 0, "end_ns": 1000},
        {"step": 1, "phase": None, "start_ns": 100, "end_ns": 900},
    ]
    index = IntervalIndex(intervals)
    assert index.attribute(500) == (0, "rollout")


# ---- attribute_many: zero-length intervals, enclosing steps -------------

def test_attribute_many_skips_a_zero_length_interval():
    # A zero-length step (start_ns == end_ns) must never be reported as
    # active anywhere: at the one instant its push and pop events both
    # sort, the pop (kind 0) is ordered before the push (kind 1) by
    # IntervalIndex's own sort key, exactly as it would be for a real,
    # positive-length interval closing right where another opens. For a
    # zero-length interval, that pop fires before there is anything in
    # the active set to remove (a no-op), and the push right after it
    # then adds the interval -- with no later pop event left to remove
    # it, since the only one it had already fired. Without this
    # function's own zero-length skip, the interval would stay in the
    # active set for the rest of the sweep, winning "narrowest" over
    # every later, real interval for good.
    intervals = [
        {"step": 1, "phase": None, "start_ns": 100, "end_ns": 100},  # zero-length
        {"step": 2, "phase": None, "start_ns": 200, "end_ns": 300},
    ]
    index = IntervalIndex(intervals)
    results = list(index.attribute_many([50, 150, 250, 350]))
    steps = [step_n for step_n, _phases, _enclosing in results]
    assert steps == [None, None, 2, None]
    # Step 1 never shows up as an enclosing step either, at any of these
    # timestamps, including 150 -- the one instant right where its own
    # zero-length range sits.
    assert all(1 not in enclosing for _s, _p, enclosing in results)


def test_attribute_many_skips_a_zero_length_phase():
    # The same zero-length skip applies to phases, independently of steps.
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "rollout", "start_ns": 400, "end_ns": 400},  # zero-length
    ]
    index = IntervalIndex(intervals)
    results = list(index.attribute_many([400, 500]))
    phases = [phase_names for _step, phase_names, _enclosing in results]
    assert phases == [[], []]


def test_attribute_many_enclosing_steps_is_outer_to_inner():
    # A kernel launched inside step(1), itself nested inside step(0),
    # is reported under the single narrowest `step` (1, for phase-tag
    # matching and single-bucket callers), but `enclosing_steps` lists
    # every step currently open, outer-to-inner, so a caller that
    # credits a row to every enclosing step (RFC #169 section 8:
    # inclusive at every nesting level) has both available.
    intervals = [
        {"step": 0, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": 1, "phase": None, "start_ns": 100, "end_ns": 900},
    ]
    index = IntervalIndex(intervals)
    step_n, phase_names, enclosing = next(index.attribute_many([500]))
    assert step_n == 1
    assert phase_names == []
    assert enclosing == [0, 1]


def test_attribute_many_credits_a_phase_tagged_to_an_outer_step_not_only_the_narrowest():
    # step(0) > phase("rollout", step=0) > step(1) > a launch: "rollout"
    # is tagged step=0, but the narrowest step open at the launch's own
    # time is step 1, not 0. Before this fix, `attribute_many` only kept
    # a phase whose own tag equaled the single narrowest step, so
    # "rollout" was dropped here even though step 0 (its own tag) is
    # genuinely still open -- the (0, "rollout") row kept its full wall
    # time but got no kernel/sample time at all. A phase's own tag must
    # be checked against every currently-open step, not only the
    # narrowest one.
    intervals = [
        {"step": 0, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": 0, "phase": "rollout", "start_ns": 0, "end_ns": 1000},
        {"step": 1, "phase": None, "start_ns": 100, "end_ns": 900},
    ]
    index = IntervalIndex(intervals)
    step_n, phase_rows, enclosing = next(index.attribute_many([500]))
    assert step_n == 1  # the narrowest step open at ns=500 is still 1
    assert enclosing == [0, 1]
    # "rollout" is credited, and under the step it is actually tagged
    # with (0), not the narrowest step open at this particular point (1):
    # a caller crediting this row must find the same (0, "rollout") row
    # the phase's own wall time was seeded under, not a new (1,
    # "rollout") row that nothing else ever writes to.
    assert phase_rows == [(0, "rollout")]


def test_attribute_many_untagged_phase_rows_use_the_narrowest_step():
    # A phase with no `step` tag at all has no tag of its own to defer
    # to, so its row is still keyed by the single narrowest step open at
    # that point, exactly as before this fix.
    intervals = [
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "forward", "start_ns": 10, "end_ns": 90},
    ]
    index = IntervalIndex(intervals)
    step_n, phase_rows, _enclosing = next(index.attribute_many([50]))
    assert step_n == 1
    assert phase_rows == [(1, "forward")]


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


# ---- read_paged_attention_step_file (Issue #184) -------------------------

def _paged_line(step, num_sequences, q_hist, kv_hist, run_id="run-1", replica="0", attempt="0", rank=0, pid=1):
    import json

    return json.dumps({
        "schema": "accelbench/paged-attention-step/v1alpha1", "kind": "histogram", "run_id": run_id,
        "replica": replica, "attempt": attempt, "rank": rank, "pid": pid, "step": step,
        "num_sequences": num_sequences, "q_lens_histogram": q_hist, "kv_lens_histogram": kv_hist,
    })


def _paged_config_line(run_id="run-1", replica="0", attempt="0", rank=0, pid=1, q_heads=8, kv_heads=2,
                        head_dim=128, block_size=16, kv_cache_dtype="auto", sliding_window=None):
    import json

    return json.dumps({
        "schema": "accelbench/paged-attention-step/v1alpha1", "kind": "config", "run_id": run_id,
        "replica": replica, "attempt": attempt, "rank": rank, "pid": pid, "q_heads": q_heads,
        "kv_heads": kv_heads, "head_dim": head_dim, "block_size": block_size,
        "kv_cache_dtype": kv_cache_dtype, "sliding_window": sliding_window,
    })


def test_read_paged_attention_step_file_parses_every_row():
    lines = [_paged_line(0, 2, [[1, 1], [5, 1]], [[5, 1], [17, 1]]),
             _paged_line(1, 1, [[1, 1]], [[1, 1]])]
    rows = read_paged_attention_step_file(lines)
    assert [r["step"] for r in rows] == [0, 1]
    assert rows[0]["num_sequences"] == 2
    assert rows[0]["q_lens_histogram"] == [[1, 1], [5, 1]]


def test_read_paged_attention_step_file_has_no_required_first_clock_pair_line():
    # Unlike read_step_file, there is no clock_pair line at all here.
    rows = read_paged_attention_step_file([_paged_line(0, 1, [[1, 1]], [[1, 1]])])
    assert len(rows) == 1


def test_read_paged_attention_step_file_of_an_empty_file_is_zero_rows():
    # An engine that never scheduled a sequence under
    # ACCELBENCH_PAGED_ATTENTION_HOOK=1 legitimately writes no lines at
    # all -- this is not an error the way an empty steps file (no
    # clock_pair) is.
    assert read_paged_attention_step_file([]) == []
    assert read_paged_attention_step_file(["\n", "  \n"]) == []


def test_read_paged_attention_step_file_rejects_invalid_json():
    with pytest.raises(StepFileError):
        read_paged_attention_step_file(["not json"])


def test_read_paged_attention_step_file_rejects_the_wrong_schema():
    with pytest.raises(StepFileError, match="schema"):
        read_paged_attention_step_file(['{"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", '
                                         '"replica": "0", "attempt": "0", "rank": 0, "pid": 1, "step": 0, '
                                         '"num_sequences": 1, "q_lens_histogram": [[1, 1]], '
                                         '"kv_lens_histogram": [[1, 1]]}'])


def test_read_paged_attention_step_file_rejects_two_writers_identities(tmp_path):
    lines = [_paged_line(0, 1, [[1, 1]], [[1, 1]], rank=0),
             _paged_line(1, 1, [[1, 1]], [[1, 1]], rank=1)]
    with pytest.raises(StepFileError, match="two writers"):
        read_paged_attention_step_file(lines)


def test_read_paged_attention_step_file_reads_from_a_real_path(tmp_path):
    path = tmp_path / "paged-attention-rank0.jsonl"
    path.write_text(_paged_line(0, 1, [[1, 1]], [[1, 1]]) + "\n", encoding="utf-8")
    rows = read_paged_attention_step_file(str(path))
    assert len(rows) == 1 and rows[0]["step"] == 0


def test_read_paged_attention_step_file_parses_a_config_row():
    rows = read_paged_attention_step_file([_paged_config_line(q_heads=8, kv_heads=2, head_dim=128,
                                                                block_size=16, sliding_window=4096)])
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "config"
    assert (row["q_heads"], row["kv_heads"], row["head_dim"], row["block_size"]) == (8, 2, 128, 16)
    assert row["sliding_window"] == 4096


def test_read_paged_attention_step_file_parses_both_kinds_from_one_file():
    lines = [_paged_config_line(), _paged_line(0, 1, [[1, 1]], [[1, 1]])]
    rows = read_paged_attention_step_file(lines)
    assert [r["kind"] for r in rows] == ["config", "histogram"]


def test_read_paged_attention_step_file_rejects_an_unknown_kind():
    import json

    bad = json.dumps({
        "schema": "accelbench/paged-attention-step/v1alpha1", "kind": "not-a-real-kind", "run_id": "run-1",
        "replica": "0", "attempt": "0", "rank": 0, "pid": 1,
    })
    with pytest.raises(StepFileError, match="kind"):
        read_paged_attention_step_file([bad])


def test_read_paged_attention_step_file_rejects_two_writers_identities_between_a_config_and_a_histogram_row():
    lines = [_paged_config_line(rank=0), _paged_line(0, 1, [[1, 1]], [[1, 1]], rank=1)]
    with pytest.raises(StepFileError, match="two writers"):
        read_paged_attention_step_file(lines)
