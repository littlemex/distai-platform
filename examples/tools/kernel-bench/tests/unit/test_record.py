"""Result record: every field the issue lists, JSONL, and rejection of a
record that cannot be interpreted later (no run_id, no input distribution,
no timing method), also when the record carries an error."""

import json

import pytest

from conftest import EXPECTED_FIELDS, EXPECTED_NESTED, load

record = load("record")

MUST_BE_SET = (("run_id",), ("attempt",), ("interleave_group_id",), ("case_id",), ("shape_key",),
               ("input", "distribution"), ("timing", "method"))


def _set(rec, path, value):
    target = rec
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value


def test_fields_cover_the_issue():
    missing = set(EXPECTED_FIELDS) - set(record.FIELDS)
    assert not missing, f"FIELDS lacks {sorted(missing)}"


def test_valid_record_passes(valid_record):
    assert record.validate(valid_record) == []
    record.check(valid_record)


def test_dumps_is_one_jsonl_line_that_round_trips(valid_record):
    line = record.dumps(valid_record)
    assert isinstance(line, str)
    assert "\n" not in line
    assert line.startswith('{"schema": "accelbench/v1alpha1"')
    assert json.loads(line) == valid_record
    assert record.parse_lines(["other log output", line]) == [valid_record]


@pytest.mark.parametrize("field", EXPECTED_FIELDS)
def test_missing_field_is_rejected(valid_record, field):
    del valid_record[field]
    assert record.validate(valid_record)
    with pytest.raises(ValueError):
        record.check(valid_record)


@pytest.mark.parametrize("field,key", EXPECTED_NESTED)
def test_missing_nested_field_is_rejected(valid_record, field, key):
    del valid_record[field][key]
    with pytest.raises(ValueError):
        record.check(valid_record)


@pytest.mark.parametrize("path", MUST_BE_SET)
@pytest.mark.parametrize("value", [None, ""])
@pytest.mark.parametrize("with_error", [False, True])
def test_empty_identity_field_is_rejected(valid_record, path, value, with_error):
    if with_error:
        valid_record["error"] = "an implementation error"
    _set(valid_record, path, value)
    with pytest.raises(ValueError):
        record.check(valid_record)


@pytest.mark.parametrize("path", MUST_BE_SET)
def test_dumps_refuses_an_invalid_record(valid_record, path):
    _set(valid_record, path, None)
    with pytest.raises(ValueError):
        record.dumps(valid_record)


def test_result_without_error_needs_a_timing(valid_record):
    valid_record["ms_median"] = None
    with pytest.raises(ValueError):
        record.check(valid_record)


def test_percentiles_must_be_ordered(valid_record):
    valid_record["ms_p10"] = 2.0
    with pytest.raises(ValueError):
        record.check(valid_record)


def test_error_record_without_timing_result_passes(valid_record):
    valid_record.update(error="ValueError: no heuristic config", ms_median=None, ms_p10=None, ms_p90=None,
                        tflops=None)
    valid_record["timing"].update(ms_rounds=[], ms_min=None, ms_max=None, rounds_completed=0)
    assert record.validate(valid_record) == []


def test_empty_error_string_is_rejected(valid_record):
    valid_record["error"] = ""
    with pytest.raises(ValueError):
        record.check(valid_record)


def test_unknown_config_source_is_rejected(valid_record):
    valid_record["config"]["source"] = "guess"
    with pytest.raises(ValueError):
        record.check(valid_record)


def test_unknown_field_is_rejected(valid_record):
    valid_record["gpu"] = "NVIDIA B200"
    with pytest.raises(ValueError):
        record.check(valid_record)


@pytest.mark.parametrize("field", ["ms_median", "ms_p10", "ms_p90", "tflops"])
def test_error_record_with_a_timing_result_is_rejected(valid_record, field):
    valid_record.update(error="the profiled process exited with status 1", ms_median=None, ms_p10=None,
                        ms_p90=None, tflops=None)
    valid_record[field] = 1.0
    with pytest.raises(ValueError):
        record.check(valid_record)


def test_has_error_counts_a_failed_accuracy_check(valid_record):
    assert record.has_error(valid_record) is False
    valid_record["accuracy"] = {"reference": "float64", "outputs": {}, "error": "reference: OutOfMemoryError"}
    assert record.has_error(valid_record) is True


def _skipped(valid_record):
    rec = dict(valid_record)
    for key in record.TIMING_RESULT:
        rec[key] = None
    rec["skipped"] = "needs compute capability 9.0 or newer, this GPU is 8.9"
    return rec


def test_a_skipped_record_is_valid_and_not_an_error(valid_record):
    rec = _skipped(valid_record)
    assert record.validate(rec) == []
    assert record.is_skipped(rec)
    assert not record.has_error(rec)


def test_a_skipped_record_has_no_timing_result(valid_record):
    rec = _skipped(valid_record)
    rec["ms_median"] = 1.0
    assert any("skipped record" in p for p in record.validate(rec))


def test_a_record_is_not_both_failed_and_skipped(valid_record):
    rec = _skipped(valid_record)
    rec["error"] = "boom"
    assert any("both set" in p for p in record.validate(rec))


def test_skipped_is_never_an_empty_string(valid_record):
    rec = _skipped(valid_record)
    rec["skipped"] = ""
    assert any("empty string" in p for p in record.validate(rec))
