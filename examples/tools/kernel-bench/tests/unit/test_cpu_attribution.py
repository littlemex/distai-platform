"""CPU-only unit tests for accelbench_attribution.cpu_attribution (RFC
#169 section 14, "CPU profiles").

Review findings covered here: 1 (py-spy "B"/"E" pairing with duration,
leaf vs inclusive), 2 (perf script's default column set has no [cpu] and
only a TID), 11 (a symbol containing literal parens), 12 (perf and
py-spy are reported separately, never pooled), 13 (perf samples filtered
by pid), 17 (clock-uncertainty-sized split pieces are not attributed to
either side), 22 (the "real capture" tests at the bottom of this file
use actual `perf script`/`py-spy record --format chrometrace` output,
not hand-written text built to match the parser -- see
``fixtures/README.md``).
"""

import json
import os

import pytest

from accelbench_attribution.cpu_attribution import (
    AggregatedFormatError,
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

# review finding 2: perf script's own default column set -- a TID, no pid,
# no [cpu] -- as opposed to the `-F comm,pid,tid,time,...` fixture above.
PERF_SAMPLE_TID_ONLY_NO_CPU = (
    "python 12346        1234.567890123:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x12 (/usr/bin/python)\n\n"
)

# review finding 11: a symbol containing literal parens (a lambda / an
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
        (1_000_000_000_000, 12345, "leaf_function"),
        (1_000_000_001_000, 12345, "leaf_function"),
    ]


def test_parse_perf_script_default_column_set_has_no_pid():
    samples = parse_perf_script(PERF_SAMPLE_TID_ONLY_NO_CPU)
    assert samples == [(1_234_567_890_123, None, "leaf_function")]


def test_parse_perf_script_keeps_parens_that_are_part_of_the_symbol():
    samples = parse_perf_script(PERF_SAMPLE_PARENS_IN_SYMBOL)
    assert [frame for _, _, frame in samples] == [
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
    assert samples == [(5_000_000_000, 1, "some_function")]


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
    # Review finding 1's own worked example: a paired "B"/"E" span, not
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
        (10, None, "outer_loop"),     # step 1, no phase
        (200, None, "matmul"),        # step 1, forward
        (250, None, "matmul"),        # step 1, forward
        (300, None, "layernorm"),     # step 1, forward
        (2000, None, "unrelated"),    # outside every step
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
    # Review finding 13: a capture that mixes several processes' samples
    # must not charge another process's time to this rank.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    samples = [(10, 111, "mine"), (20, 222, "not_mine"), (30, 111, "mine")]
    data = attribute_perf(index, samples, pid=111)
    assert data["other_process_samples"] == 1
    row = data["per_interval"][0]
    assert row["samples"] == 2
    assert {f["frame"] for f in row["top_frames"]} == {"mine"}


def test_attribute_perf_keeps_pid_less_samples_when_filtering():
    # A sample whose own pid is None (the TID-only default column set,
    # review finding 2) cannot be filtered and is kept either way.
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    samples = [(10, None, "unknown_pid"), (20, 222, "not_mine")]
    data = attribute_perf(index, samples, pid=111)
    assert data["other_process_samples"] == 1
    assert data["per_interval"][0]["samples"] == 1


# ---- attribute_pyspy() -------------------------------------------------

def test_attribute_pyspy_reports_inclusive_and_leaf_separately():
    # Review finding 12: a parent frame's inclusive time must include its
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
    by_step = {row["step"]: row["inclusive_ms"] for row in data["per_interval"]}
    assert by_step[1] == pytest.approx(5.0)
    assert by_step[2] == pytest.approx(5.0)


def test_attribute_pyspy_reports_uncertain_boundary_pieces_separately():
    # Review finding 17: a piece thinner than the sidecar's own clock
    # uncertainty is not attributed to either side of the boundary it
    # straddles.
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 5_000_000},
        {"step": 2, "phase": None, "start_ns": 5_000_000, "end_ns": 10_000_000},
    ])
    spans = [{"frame": "f", "start_ns": 4_999_000, "end_ns": 5_001_000, "self_ranges": [(4_999_000, 5_001_000)]}]
    data = attribute_pyspy(index, spans, uncertainty_ns=5000)
    # Each 1000ns piece (either side of the 5_000_000ns boundary) is
    # counted once for the inclusive credit() call and once for the leaf
    # one (this span's self_ranges equal its own full range): 4 * 1000ns.
    assert data["boundary_uncertain_ms"] == pytest.approx(4000 / 1e6)
    assert data["per_interval"] == []


def test_attribute_pyspy_unattributed_time_outside_every_step():
    index = IntervalIndex([{"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000}])
    spans = [{"frame": "f", "start_ns": 2000, "end_ns": 3000, "self_ranges": [(2000, 3000)]}]
    data = attribute_pyspy(index, spans)
    assert data["per_interval"] == []
    assert data["unattributed"]["inclusive_ms"] == pytest.approx(1000 / 1e6)


# ---- real captures (review findings 1, 2, 22) -----------------------
#
# e2e/fixtures/README.md (issue #180's e2e run): real `perf script -k
# CLOCK_MONOTONIC -g` and real `py-spy record --format chrometrace`
# output against a real vLLM EngineCore process, not text built by hand
# to match this module's own parser. The real `py-spy` capture surfaced
# one more gap neither review finding anticipated: a real capture's
# top-level JSON value is a bare *list* of events, not a
# ``{"traceEvents": [...]}`` object -- ``parse_pyspy_chrometrace`` now
# accepts both.

def _read_fixture(name):
    with open(os.path.join(FIXTURES, name), encoding="utf-8") as f:
        return f.read()


def test_real_perf_script_capture_parses_without_refusal():
    # The README records that an earlier version of this parser refused
    # this exact file ("no per-sample perf script lines found") -- the
    # default `perf script` column set it was checked against (review
    # finding 2) and a header line with no inline symbol, only indented
    # call-chain lines below it (`perf record -g`), which review finding
    # 2's own fixtures did not happen to exercise.
    samples = parse_perf_script(_read_fixture("real-vllm-perf.script.sample.txt"))
    assert len(samples) > 0
    # This capture's header lines carry a bare thread id, no pid/tid pair
    # (review finding 2): every sample's own pid is unknown.
    assert all(pid is None for _, pid, _ in samples)
    assert all(frame for _, _, frame in samples)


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
    assert data["per_interval"][0]["inclusive_ms"] > 0
    assert data["per_interval"][0]["top_frames_leaf"]
