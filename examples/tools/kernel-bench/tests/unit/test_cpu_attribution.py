"""CPU-only unit tests for accelbench_attribution.cpu_attribution (RFC
#169 section 14, "CPU profiles")."""

import json

import pytest

from accelbench_attribution.cpu_attribution import (
    AggregatedFormatError,
    attribute,
    parse_perf_script,
    parse_pyspy_chrometrace,
    read_pyspy_sidecar,
)
from accelbench_attribution.stepfiles import IntervalIndex

PERF_SAMPLE = (
    "python 12345/12346 [003]  1000.000000000:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x10 (/usr/bin/python)\n"
    "\t7f1234abcd00 caller_function+0x55 (/usr/bin/python)\n"
    "\n"
    "python 12345/12346 [003]  1000.000001000:      1 cycles:ppp:  "
    "7f1234abcdef leaf_function+0x12 (/usr/bin/python)\n"
    "\t7f1234abcd00 caller_function+0x55 (/usr/bin/python)\n"
)

PERF_REPORT = (
    "# Overhead  Command  Shared Object     Symbol\n"
    "# ........  .......  ................  .............\n"
    "#\n"
    "    42.00%  python   python            [.] leaf_function\n"
)


# ---- perf script ---------------------------------------------------------

def test_parse_perf_script_extracts_the_leaf_frame_and_timestamp():
    samples = parse_perf_script(PERF_SAMPLE)
    assert samples == [(1_000_000_000_000, "leaf_function"), (1_000_000_001_000, "leaf_function")]


def test_parse_perf_script_refuses_an_aggregated_perf_report():
    with pytest.raises(AggregatedFormatError, match="perf report"):
        parse_perf_script(PERF_REPORT)


def test_parse_perf_script_refuses_text_with_no_samples():
    with pytest.raises(AggregatedFormatError):
        parse_perf_script("not a perf script output at all\njust some text\n")


def test_parse_perf_script_header_symbol_without_call_graph():
    text = ("python 1/2 [000]  5.000000000:  1 cycles:  7faa some_function (/bin/x)\n\n")
    samples = parse_perf_script(text)
    assert samples == [(5_000_000_000, "some_function")]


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


def test_parse_pyspy_chrometrace_converts_relative_us_to_absolute_monotonic_ns():
    obj = {"traceEvents": [
        {"ph": "X", "ts": 0, "dur": 100, "name": "leaf", "pid": 1, "tid": 1},
        {"ph": "X", "ts": 500, "dur": 50, "name": "leaf", "pid": 1, "tid": 1},
        {"ph": "M", "name": "process_name", "pid": 1},  # not a sample; must be skipped
    ]}
    samples = parse_pyspy_chrometrace(obj, capture_start_ns=1_000_000_000)
    assert samples == [(1_000_000_000, "leaf"), (1_000_500_000, "leaf")]


def test_parse_pyspy_chrometrace_refuses_speedscope_shape():
    with pytest.raises(AggregatedFormatError, match="speedscope"):
        parse_pyspy_chrometrace({"shared": {}, "profiles": []}, capture_start_ns=0)


def test_parse_pyspy_chrometrace_refuses_non_chrometrace_json():
    with pytest.raises(AggregatedFormatError):
        parse_pyspy_chrometrace({"something": "else"}, capture_start_ns=0)


def test_parse_pyspy_chrometrace_refuses_events_with_no_timestamp():
    with pytest.raises(AggregatedFormatError):
        parse_pyspy_chrometrace({"traceEvents": [{"ph": "M", "name": "x"}]}, capture_start_ns=0)


# ---- attribute() ------------------------------------------------------

def test_attribute_counts_top_frames_per_step_and_phase_and_shares_to_one():
    index = IntervalIndex([
        {"step": 1, "phase": None, "start_ns": 0, "end_ns": 1000},
        {"step": None, "phase": "forward", "start_ns": 100, "end_ns": 500},
    ])
    samples = [
        (10, "outer_loop"),       # step 1, no phase
        (200, "matmul"),         # step 1, forward
        (250, "matmul"),         # step 1, forward
        (300, "layernorm"),      # step 1, forward
        (2000, "unrelated"),     # outside every step
    ]
    data = attribute(index, samples)
    by_bucket = {(row["step"], row["phase"]): row for row in data["per_interval"]}
    forward = by_bucket[(1, "forward")]
    assert forward["samples"] == 3
    shares = {f["frame"]: f["share"] for f in forward["top_frames"]}
    assert shares["matmul"] == pytest.approx(2 / 3)
    assert shares["layernorm"] == pytest.approx(1 / 3)
    assert by_bucket[(1, None)]["samples"] == 1
    assert data["unattributed"]["samples"] == 1
    assert data["unattributed"]["top_frames"][0]["frame"] == "unrelated"
