"""Result record: every field the issue lists, JSONL, and rejection of a
record that cannot be interpreted later (no run_id, no input distribution,
no timing method)."""

import json

import pytest

from conftest import EXPECTED_FIELDS, load

record = load("record")

MUST_BE_SET = ("run_id", "input_dist", "timing_method")


def test_required_fields_cover_the_issue():
    missing = set(EXPECTED_FIELDS) - set(record.REQUIRED_FIELDS)
    assert not missing, f"REQUIRED_FIELDS lacks {sorted(missing)}"


def test_valid_record_passes(valid_record):
    record.validate(valid_record)


def test_dumps_is_one_jsonl_line_that_round_trips(valid_record):
    line = record.dumps(valid_record)
    assert isinstance(line, str)
    assert "\n" not in line.rstrip("\n")
    assert json.loads(line) == valid_record


@pytest.mark.parametrize("field", EXPECTED_FIELDS)
def test_missing_field_is_rejected(valid_record, field):
    del valid_record[field]
    with pytest.raises(ValueError):
        record.validate(valid_record)


@pytest.mark.parametrize("field", MUST_BE_SET)
@pytest.mark.parametrize("value", [None, ""])
def test_empty_identity_field_is_rejected(valid_record, field, value):
    valid_record[field] = value
    with pytest.raises(ValueError):
        record.validate(valid_record)


@pytest.mark.parametrize("field", MUST_BE_SET)
def test_dumps_refuses_an_invalid_record(valid_record, field):
    del valid_record[field]
    with pytest.raises(ValueError):
        record.dumps(valid_record)
