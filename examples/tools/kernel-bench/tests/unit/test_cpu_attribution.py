"""CPU-only unit tests for accelbench_attribution.cpu_attribution (RFC
#169 section 14, "CPU profiles").

Covered here: py-spy "B"/"E" pairing with duration,
leaf vs inclusive; perf script's default column set has no [cpu] and
only a TID; a symbol containing literal parens; perf and
py-spy are reported separately, never pooled; perf samples filtered
by pid; perf's `sampled_ms` is a sum of each kept sample's own
`period` field, not a mean gap between samples times a sample count
(an idle thread's two far-apart samples do not get credited with the
gap between them; a busy thread's own period sum matches its own
span; many threads' combined total never exceeds capture span times
thread count); a sample with no period and no `--perf-frequency`
fallback is refused; clock-uncertainty-sized split pieces are not
attributed to either side; the "real capture" tests at the bottom of
this file use actual `perf script`/`py-spy record --format
chrometrace` output, not hand-written text built to match the parser
-- see ``fixtures/README.md``.
"""

import json
import os

import pytest

from accelbench_attribution.cpu_attribution import (
    AggregatedFormatError,
    MissingSamplePeriodError,
    UnsupportedPerfEventError,
    attribute_perf,
    attribute_pyspy,
    parse_perf_script,
    parse_pyspy_chrometrace,
    read_pyspy_sidecar,
)
from accelbench_attribution.stepfiles import IntervalIndex

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")

PERF_SAMPLE_WITH_PID_AND_CPU = (
    "python 12345/12346 [003]  1000.000000000:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x10 (/usr/bin/python)\n"
    "\t7f1234abcd00 caller_function+0x55 (/usr/bin/python)\n"
    "\n"
    "python 12345/12346 [003]  1000.000001000:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x12 (/usr/bin/python)\n"
    "\t7f1234abcd00 caller_function+0x55 (/usr/bin/python)\n"
)

# perf script's own default column set -- a TID, no pid,
# no [cpu] -- as opposed to the `-F comm,pid,tid,time,...` fixture above.
PERF_SAMPLE_TID_ONLY_NO_CPU = (
    "python 12346        1234.567890123:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x12 (/usr/bin/python)\n\n"
)

# A symbol containing literal parens (a lambda / an
# anonymous namespace / operator()) must not be truncated at the first
# "(".
PERF_SAMPLE_PARENS_IN_SYMBOL = (
    "python 1/2 [000]  5.000000000:  1 cycles:ppp:  "
    "7faa1234 c10::(anonymous namespace)::run+0x20 (/usr/lib/libtorch.so)\n\n"
    "python 1/2 [000]  5.000001000:  1 cycles:ppp:  "
    "7faa5678 SomeClass::operator()+0x5 (/usr/bin/python)\n\n"
)

PERF_REPORT = (
    "# Overhead  Command  Shared Object     Symbol\n"
    "# ........  .......  ................  .............\n"
    "#\n"
    "    42.00%  python   python            [.] leaf_function\n"
)


# ---- perf script ---------------------------------------------------------

def test_parse_perf_script_extracts_the_leaf_frame_timestamp_and_pid():
    samples = parse_perf_script(PERF_SAMPLE_WITH_PID_AND_CPU)
    assert samples == [
        (1_000_000_000_000, 12345, 12346, "leaf_function", 1, "cycles"),
        (1_000_000_001_000, 12345, 12346, "leaf_function", 1, "cycles"),
    ]


def test_parse_perf_script_default_column_set_has_no_pid():
    samples = parse_perf_script(PERF_SAMPLE_TID_ONLY_NO_CPU)
    assert samples == [(1_234_567_890_123, None, 12346, "leaf_function", 1, "cycles")]


def test_parse_perf_script_keeps_parens_that_are_part_of_the_symbol():
    samples = parse_perf_script(PERF_SAMPLE_PARENS_IN_SYMBOL)
    assert [frame for _, _, _, frame, _period_ns, _event in samples] == [
        "c10::(anonymous namespace)::run",
        "SomeClass::operator()",
    ]


def test_parse_perf_script_refuses_an_aggregated_perf_report():
    with pytest.raises(AggregatedFormatError, match="perf report"):
        parse_perf_script(PERF_REPORT)


def test_parse_perf_script_refuses_text_with_no_samples():
    with pytest.raises(AggregatedFormatError):
        parse_perf_script("not a perf script output at all\njust some text\n")


def test_parse_perf_script_header_symbol_without_call_graph():
    text = "python 1/2 [000]  5.000000000:  1 cycles:  7faa some_function (/bin/x)\n\n"
    samples = parse_perf_script(text)
    assert samples == [(5_000_000_000, 1, 2, "some_function", 1, "cycles")]


def test_parse_perf_script_dash_f_column_list_has_no_sample_count():
    # `-F comm,pid,tid,time,event,ip,sym,dso` (missing `period` from its
    # column list) has no leading count at all, so the text right
    # after the timestamp is the event name alone ("cycles:ppp:"), not a
    # count followed by the event name -- `period_ns` is `None`.
    # Requiring the count would turn the event name itself into the
    # (wrong) leaf symbol.
    text = "python 1/2 5.000000: cycles:ppp:\n\n"
    samples = parse_perf_script(text)
    assert samples == [(5_000_000_000, 1, 2, "(unknown)", None, "cycles")]


def test_parse_perf_script_dash_f_column_list_with_a_real_symbol():
    # The same -F list, with the ip/sym/dso columns a real sample has
    # after the event name.
    text = "python 1/2 5.000000: cycles:ppp:  7faa some_function (/bin/x)\n\n"
    samples = parse_perf_script(text)
    assert samples == [(5_000_000_000, 1, 2, "some_function", None, "cycles")]


def test_parse_perf_script_dash_f_column_list_with_period_has_a_period():
    # This directory's README now asks for `-F
    # comm,pid,tid,time,period,event,ip,sym,dso` instead, specifically so
    # `attribute_perf` has a real `period_ns` to read.
    text = "python 1/2 5.000000: 250000 task-clock:ppp:  7faa some_function (/bin/x)\n\n"
    samples = parse_perf_script(text)
    assert samples == [(5_000_000_000, 1, 2, "some_function", 250000, "task-clock")]


def test_parse_perf_script_recorded_without_dash_g_right_aligned_comm():
    # Recorded without `-g`, `perf script` right-aligns `comm` in 16
    # columns instead of left-aligning it with no leading indent --
    # requiring a non-space in column 0 would raise "no per-sample lines" on
    # every single sample of such a capture.
    text = ("          python 12346  1000.000001:  250000 task-clock:ppp:  "
            "7f10 f+0x1 (/bin/x)\n\n")
    samples = parse_perf_script(text)
    assert samples == [(1_000_000_001_000, None, 12346, "f", 250000, "task-clock")]


# ---- py-spy chrometrace ---------------------------------------------------

def _sidecar(capture_start_ns=1_000_000_000, uncertainty_ns=1000):
    return {"schema": "accelbench/pyspy-sidecar/v1alpha1",
            "capture_start_CLOCK_MONOTONIC_ns": capture_start_ns, "uncertainty_ns": uncertainty_ns}


def test_read_pyspy_sidecar():
    start_ns, uncertainty_ns = read_pyspy_sidecar(_sidecar())
    assert start_ns == 1_000_000_000
    assert uncertainty_ns == 1000


def test_read_pyspy_sidecar_rejects_wrong_schema():
    with pytest.raises(ValueError):
        read_pyspy_sidecar({"schema": "something/else"})


def test_parse_pyspy_chrometrace_pairs_b_and_e_events_into_a_span():
    # A paired "B"/"E" span, not
    # an "X" event.
    obj = {"traceEvents": [
        {"ph": "B", "ts": 0, "name": "f", "pid": 1, "tid": 1},
        {"ph": "E", "ts": 10000, "name": "f", "pid": 1, "tid": 1},
    ]}
    spans = parse_pyspy_chrometrace(obj, capture_start_ns=1_000_000_000)
    assert len(spans) == 1
    assert spans[0]["frame"] == "f"
    assert spans[0]["start_ns"] == 1_000_000_000
    assert spans[0]["end_ns"] == 1_000_000_000 + 10_000_000  # 10000us -> 10ms
    assert spans[0]["self_ranges"] == [(1_000_000_000, 1_000_000_000 + 10_000_000)]


def test_parse_pyspy_chrometrace_x_event_uses_its_own_duration():
    obj = {"traceEvents": [
        {"ph": "X", "ts": 0, "dur": 100, "name": "leaf", "pid": 1, "tid": 1},
        {"ph": "X", "ts": 500, "dur": 50, "name": "leaf", "pid": 1, "tid": 1},
        {"ph": "M", "name": "process_name", "pid": 1},  # not a sample; must be skipped
    ]}
    spans = parse_pyspy_chrometrace(obj, capture_start_ns=1_000_000_000)
    assert [(s["start_ns"], s["end_ns"]) for s in spans] == [
        (1_000_000_000, 1_000_100_000), (1_000_500_000, 1_000_550_000)]


def test_parse_pyspy_chrometrace_computes_self_time_as_span_minus_children():
    obj = {"traceEvents": [
        {"ph": "B", "ts": 0, "name": "f", "pid": 1, "tid": 1},
        {"ph": "B", "ts": 1000, "name": "g", "pid": 1, "tid": 1},
        {"ph": "E", "ts": 4000, "name": "g", "pid": 1, "tid": 1},
        {"ph": "E", "ts": 10000, "name": "f", "pid": 1, "tid": 1},
    ]}
    spans = parse_pyspy_chrometrace(obj, capture_start_ns=0)
    by_frame = {s["frame"]: s for s in spans}
    assert by_frame["f"]["start_ns"] == 0 and by_frame["f"]["end_ns"] == 10_000_000
    assert by_frame["f"]["self_ranges"] == [(0, 1_000_000), (4_000_000, 10_000_000)]
    assert by_frame["g"]["self_ranges"] == [(1_000_000, 4_000_000)]


def test_parse_pyspy_chrometrace_keeps_threads_independent():
    obj = {"traceEvents": [
        {"ph": "X", "ts": 0, "dur": 100, "name": "a", "pid": 1, "tid": 1},
        {"ph": "X", "ts": 0, "dur": 100, "name": "b", "pid": 1, "tid": 2},
    ]}
    spans = parse_pyspy_chrometrace(obj, capture_start_ns=0)
    assert {s["frame"] for s in spans} == {"a", "b"}


def test_parse_pyspy_chrometrace_closes_an_unmatched_b_event_at_the_last_seen_timestamp():
    # A capture that stops mid-frame
    # (py-spy was killed, or the process exited, before every open
    # frame got its own "E") still gets a span for that frame, reporting
    # its real, if truncated, sampled time rather than dropping it.
    obj = {"traceEvents": [
        {"ph": "B", "ts": 0, "name": "f", "pid": 1, "tid": 1},       # never closed
        {"ph": "B", "ts": 1000, "name": "g", "pid": 1, "tid": 1},
        {"ph": "E", "ts": 4000, "name": "g", "pid": 1, "tid": 1},    # the capture's own last event
    ]}
    spans = parse_pyspy_chrometrace(obj, capture_start_ns=0)
    by_frame = {s["frame"]: s for s in spans}
    assert by_frame["g"]["forced_close"] is False
    f = by_frame["f"]
    assert f["forced_close"] is True
    assert f["start_ns"] == 0
    assert f["end_ns"] == 4_000_000  # closed at the thread's own last timestamp (g's "E"), not dropped
    assert f["self_ranges"] == [(0, 1_000_000)]  # [0, g's own start): the only part of f not inside g


def test_parse_pyspy_chrometrace_refuses_speedscope_shape():
    with pytest.raises(AggregatedFormatError, match="speedscope"):
        parse_pyspy_chrometrace({"shared": {}, "profiles": []}, capture_start_ns=0)


def test_parse_pyspy_chrometrace_refuses_non_chrometrace_json():
    with pytest.raises(AggregatedFormatError):
        parse_pyspy_chrometrace({"something": "else"}, capture_start_ns=0)


def test_parse_pyspy_chrometrace_refuses_events_with_no_timestamp():
    with pytest.raises(AggregatedFormatError):
        parse_pyspy_chrometrace({"traceEvents": [{"ph": "M", "name": "x"}]}, capture_start_ns=0)


# ---- attribute_perf() -------------------------------------------------

def test_attribute_perf_counts_top_frames_per_step_and_phase_and_shares_to_one():
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "forward", "start_ns": 100, "end_ns": 500},
    ])
    samples = [
        (10, None, 1, "outer_loop", 1_000, "task-clock"),     # step 1, no phase
        (200, None, 1, "matmul", 1_000, "task-clock"),        # step 1, forward
        (250, None, 1, "matmul", 1_000, "task-clock"),        # step 1, forward
        (300, None, 1, "layernorm", 1_000, "task-clock"),     # step 1, forward
        (2000, None, 1, "unrelated", 1_000, "task-clock"),    # outside every step
    ]
    data = attribute_perf(index, samples)
    assert data["source"] == "perf"
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    forward = by_bucket[(1, "forward")]
    assert forward["samples"] == 3
    shares = {f["frame"]: f["share"] for f in forward["top_frames"]}
    assert shares["matmul"] == pytest.approx(2 / 3)
    assert shares["layernorm"] == pytest.approx(1 / 3)
    assert by_bucket[(1, None)]["samples"] == 1
    assert data["unattributed"]["samples"] == 1
    assert data["unattributed"]["top_frames"][0]["frame"] == "unrelated"
    assert data["other_process_samples"] == 0


def test_attribute_perf_filters_other_processes_by_pid():
    # A capture that mixes several processes' samples
    # must not charge another process's time to this rank.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    samples = [
        (10, 111, 1, "mine", 1_000, "task-clock"),
        (20, 222, 2, "not_mine", 1_000, "task-clock"),
        (30, 111, 1, "mine", 1_000, "task-clock"),
    ]
    data = attribute_perf(index, samples, pid=111)
    assert data["other_process_samples"] == 1
    row = data["per_interval"][0]
    assert row["samples"] == 2
    assert {f["frame"] for f in row["top_frames"]} == {"mine"}


def test_attribute_perf_keeps_pid_less_samples_when_filtering():
    # A sample whose own pid is None (the TID-only default column set)
    # cannot be filtered and is kept either way, but is also counted
    # under unfiltered_samples instead of looking identical to a
    # normally pid-checked sample.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    samples = [
        (10, None, 1, "unknown_pid", 1_000, "task-clock"),
        (20, 222, 2, "not_mine", 1_000, "task-clock"),
    ]
    data = attribute_perf(index, samples, pid=111)
    assert data["other_process_samples"] == 1
    assert data["unfiltered_samples"] == 1
    assert data["per_interval"][0]["samples"] == 1


def test_attribute_perf_unfiltered_samples_is_zero_without_a_pid_filter():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    data = attribute_perf(index, [(10, None, 1, "x", 1_000, "task-clock")])
    assert data["unfiltered_samples"] == 0


# ---- attribute_perf's "sampled_ms" is a sum of each kept sample's own --
# ---- period, not a mean gap between samples times a sample count -------
# ---- (the same field name attribute_pyspy's rows always carry, so a ----
# ---- caller checking it uniformly across both sources finds a real -----
# ---- CPU-time number, not only the raw "samples" count). ---------------

def test_attribute_perf_sampled_ms_sums_each_kept_samples_own_period():
    # Two buckets with different sample counts and different periods
    # each report their own samples' period sum, not a capture-wide
    # rate scaled by count.
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1_000_000},
        {"step": 2, "phase": None, "start_ns": 1_000_000, "end_ns": 4_000_000},
    ])
    samples = [
        (0, None, 1, "a", 250_000, "task-clock"),          # step 1: one 0.25ms sample
        (1_000_000, None, 1, "a", 500_000, "task-clock"),  # step 2: two 0.5ms samples
        (2_000_000, None, 1, "a", 500_000, "task-clock"),
    ]
    data = attribute_perf(index, samples)
    by_step = {row["step"]: row for row in data["per_interval"]}
    assert by_step[1]["samples"] == 1
    assert by_step[1]["sampled_ms"] == pytest.approx(0.25)
    assert by_step[2]["samples"] == 2
    assert by_step[2]["sampled_ms"] == pytest.approx(1.0)


def test_attribute_perf_reports_a_real_sampled_ms_even_with_only_one_sample():
    # Unlike a gap-based rate (which needs a second sample to measure
    # any rate at all), a single sample's own period is already a
    # complete answer: `sampled_ms` is a real number, not None, even
    # though `mean_sample_interval_ms` (visibility only, see below) is.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    data = attribute_perf(index, [(10, None, 1, "only_one", 250_000, "task-clock")])
    assert data["mean_sample_interval_ms"] is None
    assert data["per_interval"][0]["sampled_ms"] == pytest.approx(0.25)


def test_attribute_perf_does_not_credit_an_idle_threads_gap_between_far_apart_samples():
    # A thread with two samples a full second apart, each a normal
    # 0.25ms task-clock period, used about 0.5ms of CPU in that second,
    # not 1000ms. The earlier, gap-based implementation reported
    # `count * mean_gap` here -- close to the thread's own *elapsed*
    # span, not its CPU time -- which is exactly the bug the real
    # hardware evidence caught (a combined "CPU time" of
    # 1,169,099 + 277,862 ms over a single 26.8-second, 8-vCPU capture).
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 2_000_000_000}])
    samples = [
        (0, None, 1, "idle_wait", 250_000, "task-clock"),
        (1_000_000_000, None, 1, "idle_wait", 250_000, "task-clock"),
    ]
    data = attribute_perf(index, samples)
    row = data["per_interval"][0]
    assert row["samples"] == 2
    assert row["sampled_ms"] == pytest.approx(0.5)
    assert row["sampled_ms"] < 1.0  # nowhere near the 1,000ms gap between the two samples


def test_attribute_perf_a_busy_threads_sampled_ms_matches_its_own_span():
    # A thread sampled continuously, back-to-back, at its own period
    # (10 samples 1ms apart, each with a 1ms period) used the entire
    # 10ms span it was sampled over -- its period sum equals that span
    # exactly, since it was never idle between samples.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    samples = [(t, None, 1, "busy_loop", 1_000_000, "task-clock") for t in range(0, 10_000_000, 1_000_000)]
    data = attribute_perf(index, samples)
    row = data["per_interval"][0]
    assert row["samples"] == 10
    assert row["sampled_ms"] == pytest.approx(10.0)


def test_attribute_perf_sampled_ms_never_exceeds_capture_span_times_cpu_count():
    # Eight threads (one per vCPU of an 8-vCPU host), each sampled
    # continuously across the same 10ms capture span the same way the
    # single busy thread above is. Their combined sampled_ms must never
    # exceed capture_span_ms * cpu_count (80ms here) -- the physical
    # ceiling eight concurrently-running threads cannot exceed -- and,
    # being fully busy on every thread, reaches it exactly; summing a
    # mean gap across threads instead (the old implementation) has no
    # such ceiling and is exactly what let the real hardware capture's
    # own total run past it.
    capture_span_ms = 10.0
    cpu_count = 8
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    samples = [
        (t, None, tid, f"thread{tid}_fn", 1_000_000, "task-clock")
        for tid in range(cpu_count)
        for t in range(0, 10_000_000, 1_000_000)
    ]
    data = attribute_perf(index, samples)
    row = data["per_interval"][0]
    assert row["samples"] == cpu_count * 10
    assert row["sampled_ms"] == pytest.approx(capture_span_ms * cpu_count)
    assert row["sampled_ms"] <= capture_span_ms * cpu_count + 1e-9


def test_attribute_perf_refuses_a_sample_with_no_period_and_no_default():
    # `-F comm,pid,tid,time,event,ip,sym,dso` (no `period` column) with
    # no `--perf-frequency` fallback cannot be turned into CPU time at
    # all; silently falling back to the discredited mean-gap estimate
    # is refused instead.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    with pytest.raises(MissingSamplePeriodError):
        attribute_perf(index, [(10, None, 1, "a", None, "task-clock")])


def test_attribute_perf_uses_default_period_ns_when_a_samples_own_period_is_missing():
    # `default_period_ns` (derived from `--perf-frequency` on the CLI)
    # is used only for a sample that has no period of its own; a
    # sample that does carry one keeps it rather than being overridden.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    samples = [(10, None, 1, "a", None, "task-clock"), (20, None, 1, "a", 300_000, "task-clock")]
    data = attribute_perf(index, samples, default_period_ns=500_000)
    row = data["per_interval"][0]
    assert row["sampled_ms"] == pytest.approx(0.5 + 0.3)


def test_attribute_perf_credits_a_sample_in_a_nested_step_to_an_outer_tagged_phase():
    # step(0) > phase("rollout") > step(1) > a sample: "rollout" is
    # tagged step=0, but the narrowest step open at the sample's own
    # time is step 1, nested inside "rollout". Before the
    # `IntervalIndex.attribute_many` fix, "rollout" was dropped here
    # (its own tag, 0, did not equal the single narrowest open step, 1)
    # even though step 0 was genuinely still open; the sample must be
    # credited to "rollout", under the step it is actually tagged with
    # (0), not a (1, "rollout") row nothing else ever seeds.
    index = IntervalIndex([
        {"step": 0, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": 0, "phase": "rollout", "start_ns": 10, "end_ns": 990},
        {"step": 1, "phase": None, "start_ns": 100, "end_ns": 900},
    ])
    data = attribute_perf(index, [(500, None, 1, "inner_fn", 250_000, "task-clock")])
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert (0, "rollout") in by_bucket
    assert by_bucket[(0, "rollout")]["samples"] == 1
    assert by_bucket[(0, "rollout")]["sampled_ms"] == pytest.approx(0.25)
    assert data["unattributed"]["samples"] == 0


def test_attribute_perf_rejects_a_cycles_sample_with_a_clear_error():
    # A `perf record -e cycles` capture's own `period` is a cycle count,
    # not nanoseconds of CPU time: reading it as if it were nanoseconds
    # (the way a task-clock/cpu-clock sample's period already is) would
    # silently report a wrong `sampled_ms` with no indication anything
    # was off, so a non-time-based event is refused instead.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    with pytest.raises(UnsupportedPerfEventError, match="cycles"):
        attribute_perf(index, [(10, None, 1, "a", 1, "cycles")])


def test_attribute_perf_accepts_cpu_clock_the_same_as_task_clock():
    # `cpu-clock` is the other time-based event this module accepts
    # (see the README's own "-e task-clock -e cpu-clock"); only an
    # event outside that pair is refused.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    data = attribute_perf(index, [(10, None, 1, "a", 250_000, "cpu-clock")])
    assert data["per_interval"][0]["sampled_ms"] == pytest.approx(0.25)


def test_attribute_perf_accepts_a_sample_with_no_event_name_at_all():
    # An older capture, or one recorded without `event` in its own `-F`
    # column list, carries `event=None` (see `parse_perf_script`'s own
    # docstring) -- there is nothing to check it against, so it is kept,
    # not refused the way a real, disallowed event name is.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    data = attribute_perf(index, [(10, None, 1, "a", 250_000, None)])
    assert data["per_interval"][0]["sampled_ms"] == pytest.approx(0.25)


# ---- attribute_pyspy() -------------------------------------------------

def test_attribute_pyspy_reports_inclusive_and_leaf_separately():
    # A parent frame's inclusive time must include its
    # child's time, but its leaf (self) time must not.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [
        {"frame": "f", "start_ns": 0, "end_ns": 10_000_000,
         "self_ranges": [(0, 1_000_000), (4_000_000, 10_000_000)]},
        {"frame": "g", "start_ns": 1_000_000, "end_ns": 4_000_000,
         "self_ranges": [(1_000_000, 4_000_000)]},
    ]
    data = attribute_pyspy(index, spans)
    assert data["source"] == "pyspy"
    row = data["per_interval"][0]
    assert row["step"] == 1 and row["phase"] is None
    inc_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_inclusive"]}
    leaf_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_leaf"]}
    assert inc_by_frame["f"] == pytest.approx(10.0)
    assert inc_by_frame["g"] == pytest.approx(3.0)
    assert leaf_by_frame["f"] == pytest.approx(7.0)
    assert leaf_by_frame["g"] == pytest.approx(3.0)


def test_attribute_pyspy_splits_a_span_across_a_step_boundary():
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 5_000_000},
        {"step": 2, "phase": None, "start_ns": 5_000_000, "end_ns": 10_000_000},
    ])
    spans = [{"frame": "f", "start_ns": 0, "end_ns": 10_000_000, "self_ranges": [(0, 10_000_000)]}]
    data = attribute_pyspy(index, spans)
    by_step = {row["step"]: row["sampled_ms"] for row in data["per_interval"]}
    assert by_step[1] == pytest.approx(5.0)
    assert by_step[2] == pytest.approx(5.0)


def test_attribute_pyspy_credits_a_span_in_a_nested_step_to_an_outer_tagged_phase():
    # The same step(0) > phase("rollout") > step(1) nesting as
    # test_attribute_perf_credits_a_sample_in_a_nested_step_to_an_outer_tagged_phase
    # above, through attribute_pyspy's own index.split()/attribute() path
    # instead of attribute_many: "rollout" is tagged step=0, but the
    # narrowest step open where this span runs is step 1, nested inside
    # it. The span must land in the same (0, "rollout") bucket perf's
    # sample does, not a (1, None) bucket nothing else ever seeds --
    # otherwise the two CPU derived files for one run (one per perf/
    # py-spy source) would disagree on which row this time belongs to.
    index = IntervalIndex([
        {"step": 0, "phase": None, "start_ns": 0, "end_ns": 10_000_000},
        {"step": 0, "phase": "rollout", "start_ns": 0, "end_ns": 10_000_000},
        {"step": 1, "phase": None, "start_ns": 2_000_000, "end_ns": 8_000_000},
    ])
    spans = [{"frame": "f", "start_ns": 3_000_000, "end_ns": 5_000_000,
              "self_ranges": [(3_000_000, 5_000_000)]}]
    data = attribute_pyspy(index, spans)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    assert (0, "rollout") in by_bucket
    assert by_bucket[(0, "rollout")]["sampled_ms"] == pytest.approx(2.0)
    assert (1, None) not in by_bucket


def test_attribute_pyspy_does_not_revive_a_tagged_phase_whose_own_step_has_ended():
    # Step 1 is [0,1_000_000); phase "rollout" is tagged step=1 but
    # outlives it, [500_000,1_500_000). A span at [1_000_000,1_500_000)
    # is inside "rollout"'s own time range but outside every step
    # interval -- no step is open there at all, including step 1 itself.
    # It must be unattributed, not credited to (1, "rollout"): a tagged
    # phase is never revived by there being no *other* step open, only
    # by its own tagged step still being open (the existing outliving-
    # phase test above has a second step open at the point in question,
    # so it does not exercise this no-step-open-at-all case).
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1_000_000},
        {"step": 1, "phase": "rollout", "start_ns": 500_000, "end_ns": 1_500_000},
    ])
    spans = [{"frame": "f", "start_ns": 1_000_000, "end_ns": 1_500_000,
              "self_ranges": [(1_000_000, 1_500_000)]}]
    data = attribute_pyspy(index, spans)
    assert data["per_interval"] == []
    assert data["unattributed"]["sampled_ms"] == pytest.approx(0.5)


def test_attribute_pyspy_reports_uncertain_boundary_pieces_separately():
    # A piece thinner than the sidecar's own clock
    # uncertainty is not attributed to either side of the boundary it
    # straddles. The margin carved out
    # is +/- uncertainty_ns/2 around the boundary itself (here, the whole
    # 1000ns piece on each side falls inside that 2500ns half-margin, so
    # the whole span is uncertain), not the piece's own length in
    # general, and inclusive/leaf keep separate totals instead of one
    # summed field (this span's self_ranges equal its own full range, so
    # both totals are the same 2000ns here, but they are not meant to be
    # added together).
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 5_000_000},
        {"step": 2, "phase": None, "start_ns": 5_000_000, "end_ns": 10_000_000},
    ])
    spans = [{"frame": "f", "start_ns": 4_999_000, "end_ns": 5_001_000, "self_ranges": [(4_999_000, 5_001_000)]}]
    data = attribute_pyspy(index, spans, uncertainty_ns=5000)
    assert data["boundary_uncertain_inclusive_ms"] == pytest.approx(2000 / 1e6)
    assert data["boundary_uncertain_leaf_ms"] == pytest.approx(2000 / 1e6)
    assert data["uncertainty_ns"] == 5000
    assert data["per_interval"] == []


def test_attribute_pyspy_boundary_uncertainty_is_distance_not_piece_length():
    # A short piece
    # far from any boundary is not uncertain just because it is short,
    # and a long piece that crosses a boundary is uncertain only in the
    # narrow margin actually touching that crossing, not along its whole
    # length.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1_000_000_000}])
    short_far_from_boundary = [
        {"frame": "f", "start_ns": 500_000_000, "end_ns": 500_300_000,
         "self_ranges": [(500_000_000, 500_300_000)]}]
    data = attribute_pyspy(index, short_far_from_boundary, uncertainty_ns=500_000)  # 0.5ms uncertainty
    assert data["boundary_uncertain_inclusive_ms"] == 0
    assert data["boundary_uncertain_leaf_ms"] == 0
    assert data["per_interval"][0]["sampled_ms"] == pytest.approx(0.3)

    index2 = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 50_000_000},
        {"step": 2, "phase": None, "start_ns": 50_000_000, "end_ns": 150_000_000},
    ])
    long_crossing_boundary = [
        {"frame": "f", "start_ns": 0, "end_ns": 100_000_000, "self_ranges": [(0, 100_000_000)]}]
    data2 = attribute_pyspy(index2, long_crossing_boundary, uncertainty_ns=2_000_000)  # 2ms uncertainty
    # Only the 1ms margin on each side of the 50_000_000ns crossing is
    # uncertain (2ms total, split evenly either side); a piece-length-
    # based rule (one that compares the uncertainty window to how long
    # each piece itself is, instead of to its distance from the
    # boundary) would report the *whole* 100ms span as exact on both
    # sides (no piece here is itself shorter than the uncertainty) or,
    # with a shorter uncertainty than this, flag nothing near the
    # boundary at all.
    assert data2["boundary_uncertain_inclusive_ms"] == pytest.approx(2.0)
    by_step = {row["step"]: row["sampled_ms"] for row in data2["per_interval"]}
    assert by_step[1] == pytest.approx(49.0)   # 50ms piece minus its own 1ms uncertain margin
    assert by_step[2] == pytest.approx(49.0)   # 50ms piece minus its own 1ms uncertain margin


def test_attribute_pyspy_inclusive_share_is_against_leaf_total_not_sum_of_inclusive():
    # f spans this
    # whole 10ms bucket, g is nested inside it for 3ms. Summing every
    # frame's own inclusive time as the denominator (f: 10ms, g: 3ms,
    # "total" 13ms) would give f only a 77% share of a bucket it was
    # open for the entirety of; the share must be against the bucket's own total
    # sampled (leaf) time, which both f and g's self_ranges already sum
    # to exactly (10ms), so f's own share is 100%.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [
        {"frame": "f", "start_ns": 0, "end_ns": 10_000_000,
         "self_ranges": [(0, 1_000_000), (4_000_000, 10_000_000)]},
        {"frame": "g", "start_ns": 1_000_000, "end_ns": 4_000_000, "self_ranges": [(1_000_000, 4_000_000)]},
    ]
    data = attribute_pyspy(index, spans)
    row = data["per_interval"][0]
    assert row["sampled_ms"] == pytest.approx(10.0)  # the bucket's own total sampled time
    shares = {f["frame"]: f["share"] for f in row["top_frames_inclusive"]}
    assert shares["f"] == pytest.approx(1.0)
    assert shares["g"] == pytest.approx(0.3)


def test_attribute_pyspy_a_root_frame_in_a_deep_stack_gets_its_real_share():
    # The same share calculation, at a deeper stack: a root frame open for the whole
    # bucket with 19 frames nested somewhere inside it must still get
    # (close to) a 100% inclusive share, not roughly 1/20th from summing
    # every depth's own inclusive time as the denominator.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [{"frame": "root", "start_ns": 0, "end_ns": 10_000_000, "self_ranges": [(0, 10_000_000)]}]
    for depth in range(19):
        spans.append({"frame": f"depth{depth}", "start_ns": 0, "end_ns": 10_000_000, "self_ranges": []})
    data = attribute_pyspy(index, spans)
    row = data["per_interval"][0]
    shares = {f["frame"]: f["share"] for f in row["top_frames_inclusive"]}
    assert shares["root"] == pytest.approx(1.0)


def test_attribute_pyspy_counts_a_recursive_frame_once():
    # `fib` recurses 3 levels deep, each one open for the same 10ms
    # bucket's whole span; summing each occurrence's inclusive time
    # independently would report 30ms of "fib" in a 10ms bucket.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [
        {"frame": "fib", "start_ns": 0, "end_ns": 10_000_000, "self_ranges": []},
        {"frame": "fib", "start_ns": 1_000_000, "end_ns": 9_000_000, "self_ranges": []},
        {"frame": "fib", "start_ns": 2_000_000, "end_ns": 8_000_000, "self_ranges": [(2_000_000, 8_000_000)]},
    ]
    data = attribute_pyspy(index, spans)
    row = data["per_interval"][0]
    inc_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_inclusive"]}
    assert inc_by_frame["fib"] == pytest.approx(10.0)


def test_attribute_pyspy_unattributed_time_outside_every_step():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    spans = [{"frame": "f", "start_ns": 2000, "end_ns": 3000, "self_ranges": [(2000, 3000)]}]
    data = attribute_pyspy(index, spans)
    assert data["per_interval"] == []
    assert data["unattributed"]["sampled_ms"] == pytest.approx(1000 / 1e6)


def test_attribute_pyspy_does_not_merge_two_threads_concurrently_in_the_same_frame():
    # Two threads each running their own
    # 10ms occurrence of a frame called "wait", fully overlapping in
    # time, are two real, concurrently-running 10ms spans -- 20ms of
    # real wall-clock work -- not one recursive call merged down to
    # 10ms. Merging by bare frame name alone (ignoring which thread a
    # span came from) would collapse them into one 10ms inclusive
    # range while leaf time (credited per span occurrence, already
    # thread-safe) still sums to 20ms -- inclusive *smaller* than
    # leaf, a contradiction, since every leaf sample of a frame is by
    # definition also inside that frame's own inclusive time.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [
        {"frame": "wait", "thread": (1, 101), "start_ns": 0, "end_ns": 10_000_000,
         "self_ranges": [(0, 10_000_000)]},
        {"frame": "wait", "thread": (1, 102), "start_ns": 0, "end_ns": 10_000_000,
         "self_ranges": [(0, 10_000_000)]},
    ]
    data = attribute_pyspy(index, spans)
    row = data["per_interval"][0]
    inc_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_inclusive"]}
    leaf_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_leaf"]}
    assert leaf_by_frame["wait"] == pytest.approx(20.0)
    assert inc_by_frame["wait"] == pytest.approx(20.0)  # not 10.0, and never less than the leaf total above


def test_attribute_pyspy_qualifies_two_same_named_frames_from_different_files():
    # Two functions that happen to share a name but live in different
    # files must not be merged into one row either (the same grouping
    # key that keeps threads apart also keeps filenames apart).
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 10_000_000}])
    spans = [
        {"frame": "forward", "filename": "a.py", "start_ns": 0, "end_ns": 4_000_000,
         "self_ranges": [(0, 4_000_000)]},
        {"frame": "forward", "filename": "b.py", "start_ns": 4_000_000, "end_ns": 10_000_000,
         "self_ranges": [(4_000_000, 10_000_000)]},
        # py-spy's own placeholder filename for a synthetic frame is never appended.
        {"frame": "<module>", "filename": "<string>", "start_ns": 0, "end_ns": 1000,
         "self_ranges": [(0, 1000)]},
    ]
    data = attribute_pyspy(index, spans)
    row = data["per_interval"][0]
    leaf_by_frame = {f["frame"]: f["time_ms"] for f in row["top_frames_leaf"]}
    assert set(leaf_by_frame) == {"forward (a.py)", "forward (b.py)", "<module>"}
    assert leaf_by_frame["forward (a.py)"] == pytest.approx(4.0)
    assert leaf_by_frame["forward (b.py)"] == pytest.approx(6.0)


# ---- real captures ----------------------------------------------------
#
# Real `perf script -k CLOCK_MONOTONIC -g` and real `py-spy record
# --format chrometrace` output against a real vLLM EngineCore process,
# not text built by hand to match this module's own parser (see
# ``fixtures/README.md`` for provenance). A real `py-spy` capture's
# top-level JSON value is a bare *list* of events, not a
# ``{"traceEvents": [...]}`` object -- ``parse_pyspy_chrometrace``
# accepts both.

def _read_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def test_real_perf_script_capture_parses_without_refusal():
    # This real capture's default `perf script` column set and its
    # header lines (no inline symbol, only indented call-chain lines
    # below it from `perf record -g`) differ from the hand-built
    # fixtures above, so this exercises the parser against the real
    # shape instead.
    samples = parse_perf_script(_read_fixture("real-vllm-perf.script.sample.txt"))
    assert len(samples) > 0
    # This capture's header lines carry a bare thread id, no pid/tid
    # pair: every sample's own pid is unknown.
    assert all(pid is None for _, pid, _, _, _, _ in samples)
    assert all(tid is not None for _, _, tid, _, _, _ in samples)
    assert all(frame for _, _, _, frame, _, _ in samples)
    # This real capture was recorded with a time-based `task-clock`
    # event and its own `period` column kept (see fixtures/README.md),
    # so every sample's own period_ns is a real number, not None --
    # exactly the shape `attribute_perf` needs to compute `sampled_ms`
    # without a `--perf-frequency` fallback.
    assert all(period_ns is not None for _, _, _, _, period_ns, _ in samples)
    # The event name this fixture was actually recorded with -- the one
    # `attribute_perf` now checks against task-clock/cpu-clock (see
    # UnsupportedPerfEventError's own docstring).
    assert all(event == "task-clock" for _, _, _, _, _, event in samples)


def test_real_pyspy_chrometrace_capture_parses_without_refusal():
    obj = json.loads(_read_fixture("real-vllm-pyspy.sample.json"))
    assert isinstance(obj, list)  # not {"traceEvents": [...]} -- see the module docstring
    sidecar = json.loads(_read_fixture("real-vllm-pyspy.sidecar.json"))
    capture_start_ns, uncertainty_ns = read_pyspy_sidecar(sidecar)
    spans = parse_pyspy_chrometrace(obj, capture_start_ns)
    assert len(spans) > 0
    assert all(span["start_ns"] <= span["end_ns"] for span in spans)
    assert all(span["start_ns"] >= capture_start_ns for span in spans)


def test_real_pyspy_chrometrace_capture_attributes_against_a_covering_step():
    obj = json.loads(_read_fixture("real-vllm-pyspy.sample.json"))
    sidecar = json.loads(_read_fixture("real-vllm-pyspy.sidecar.json"))
    capture_start_ns, uncertainty_ns = read_pyspy_sidecar(sidecar)
    spans = parse_pyspy_chrometrace(obj, capture_start_ns)
    # One step interval wide enough to cover every real span in the
    # sample (the sample is the first slice of a much longer capture).
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 2**63 - 1}])
    data = attribute_pyspy(index, spans, uncertainty_ns=uncertainty_ns)
    assert data["source"] == "pyspy"
    assert data["per_interval"][0]["step"] == 1
    assert data["per_interval"][0]["sampled_ms"] > 0
    assert data["per_interval"][0]["top_frames_leaf"]
