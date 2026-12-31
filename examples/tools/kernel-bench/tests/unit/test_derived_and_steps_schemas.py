"""schemas/derived-v1alpha1.json and schemas/steps-v1alpha1.json are never
loaded or validated against anywhere else (review finding 22: "No test
loads either file, so invalid JSON or a missing required field would
pass"). Reuses record.py's own generic JSON-Schema-subset walker
(``_walk``) against each file directly, instead of a third, hand-written
validator -- the same rule as ``record.validate_against_schema`` itself."""

import json
import os

from conftest import load

record = load("record")


def _schema_dir():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(record.__file__))), "schemas")


def _load_schema(name):
    with open(os.path.join(_schema_dir(), name), encoding="utf-8") as f:
        return json.load(f)


def _problems(instance, schema):
    problems = []
    record._walk(instance, schema, "$", problems)
    return problems


DERIVED = _load_schema("derived-v1alpha1.json")
STEPS = _load_schema("steps-v1alpha1.json")


def _valid_derived():
    return {
        "schema": "accelbench/derived/v1alpha1",
        "record_id": "run-1/0/att-1/0",
        "sha256": "0" * 64,
        "extractor": "nsys-step-attribution",
        "extractor_version": "1",
        "details_schema": "accelbench/details/nsys-step-attribution/v1alpha1",
        "data": {"non_kernel_gap_per_execution_ms": 0.12},
    }


def test_a_valid_derived_envelope_passes():
    assert _problems(_valid_derived(), DERIVED) == []


def test_a_derived_envelope_missing_details_schema_is_rejected():
    bad = _valid_derived()
    del bad["details_schema"]
    assert any("details_schema" in p for p in _problems(bad, DERIVED))


def test_a_derived_envelope_with_an_unknown_field_is_rejected():
    bad = dict(_valid_derived(), extra="nope")
    assert any("extra" in p for p in _problems(bad, DERIVED))


def test_a_derived_envelope_with_a_malformed_sha256_is_rejected():
    bad = dict(_valid_derived(), sha256="not-hex")
    assert any("sha256" in p for p in _problems(bad, DERIVED))


def _valid_clock_pair():
    return {"schema": "accelbench/steps/v1alpha1", "kind": "clock_pair", "CLOCK_MONOTONIC_ns": 1,
           "CLOCK_REALTIME_ns": 2, "uncertainty_ns": 3}


def _valid_step(replica=0):
    return {"schema": "accelbench/steps/v1alpha1", "run_id": "run-1", "replica": replica, "attempt": "att-1",
           "rank": 0, "pid": 123, "step": 1, "phase": None, "start_ns": 0, "end_ns": 1,
           "clock": "CLOCK_MONOTONIC"}


def test_a_valid_clock_pair_line_passes():
    assert _problems(_valid_clock_pair(), STEPS["$defs"]["clock_pair"]) == []


def test_a_valid_step_line_passes():
    assert _problems(_valid_step(), STEPS["$defs"]["step"]) == []


def test_a_step_line_with_a_string_replica_is_rejected():
    # Review finding 15: replica is an integer everywhere (the same type
    # the record schema's own replica field already used); this used to
    # be declared "string" here, so a workload writer sharing ids.py's
    # env_run_identity (which returns an int) produced an invalid line.
    bad = _valid_step(replica="0")
    assert any("replica" in p for p in _problems(bad, STEPS["$defs"]["step"]))


def test_a_step_line_missing_a_required_field_is_rejected():
    bad = _valid_step()
    del bad["start_ns"]
    assert any("start_ns" in p for p in _problems(bad, STEPS["$defs"]["step"]))


def test_a_step_line_with_the_wrong_clock_is_rejected():
    bad = dict(_valid_step(), clock="CLOCK_REALTIME")
    assert any("clock" in p for p in _problems(bad, STEPS["$defs"]["step"]))


# -- the top-level STEPS schema itself ($ref/oneOf, review finding 20, round
# 2: "_walk({'x': 1}, STEPS, ...) returns no problems" because oneOf and
# $ref were both silently skipped) --

def test_a_valid_clock_pair_line_passes_the_top_level_oneof():
    assert _problems(_valid_clock_pair(), STEPS) == []


def test_a_valid_step_line_passes_the_top_level_oneof():
    assert _problems(_valid_step(), STEPS) == []


def test_a_line_matching_neither_alternative_is_rejected_by_the_top_level_oneof():
    assert _problems({"x": 1}, STEPS) != []


def test_a_step_line_with_a_string_replica_is_rejected_by_the_top_level_oneof():
    assert _problems(_valid_step(replica="0"), STEPS) != []
