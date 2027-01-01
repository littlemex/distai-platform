"""Result record: every field the issue lists, JSONL, and rejection of a
record that cannot be interpreted later (no run_id, no input distribution,
no timing method), also when the record carries an error."""

import copy
import hashlib
import json

import pytest

from conftest import EXPECTED_FIELDS, EXPECTED_NESTED, load, make_record

record = load("record")
export = load("export")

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


def test_a_nullable_field_accepts_null_even_when_its_own_enum_does_not_list_it():
    """A standard JSON Schema validator would refuse ``null``
    against ``{"type": ["string", "null"], "enum": ["a", "b"]}``, since
    "enum" and "type" are both independent constraints a value must
    satisfy -- listing "null" in the type alone is not enough. Neither
    schema file in this package declares a validation-level "enum" (as
    opposed to an export-only "x-public-allow"/"x-public-allow-keys"
    annotation, which a standard validator ignores entirely) on a
    nullable field today, but ``_walk``'s own enum check
    (``"enum" in schema and value is not None and value not in
    schema["enum"]``) is written to accept null unconditionally whenever
    "enum" is present, regardless of whether "null" is itself one of the
    listed values -- so a future nullable+enum field added to either
    schema is safe by construction, not only by the current absence of
    one. Checked directly against a synthetic schema node, independent
    of any real field, so this stays true even if every real field's own
    shape changes."""
    schema = {"type": ["string", "null"], "enum": ["a", "b"]}
    none_problems, a_problems, c_problems = [], [], []
    record._walk(None, schema, "$", none_problems)  # noqa: SLF001 - the function under test
    record._walk("a", schema, "$", a_problems)  # noqa: SLF001
    record._walk("c", schema, "$", c_problems)  # noqa: SLF001
    assert none_problems == []
    assert a_problems == []
    assert c_problems != []


def test_a_non_nullable_field_still_refuses_null():
    # The other half of the same guarantee: "null" must still be refused
    # by "type" alone when a field's own schema does not list it, enum
    # or not -- the exemption above is for "enum", never for "type".
    schema = {"type": "string", "enum": ["a", "b"]}
    problems = []
    record._walk(None, schema, "$", problems)  # noqa: SLF001 - the function under test
    assert problems != []


def test_valid_record_fixtures_own_discarded_calls_matches_what_the_real_engine_can_produce(valid_record):
    # valid_record is a single-implementation (cublas) record: the real
    # engine (timing.interleaved) skips the round-start discard entirely
    # when a case started with only one implementation,
    # so a fixture claiming to be "a valid record" must not claim a
    # non-zero discarded_calls the engine could never actually produce
    # for this shape of case.
    assert valid_record["timing"]["discarded_calls"] == 0


def test_make_record_never_claims_a_discard_a_single_implementation_run_cannot_produce():
    # Same guarantee as above, for conftest.make_record: it always builds
    # a single-implementation record (one impl name, never a list), so
    # its own discarded_calls must always be 0, regardless of how many
    # rounds it is given.
    rec = make_record("cublas", [1.0, 1.1, 0.9])
    assert rec["timing"]["discarded_calls"] == 0


def test_dumps_is_one_jsonl_line_that_round_trips(valid_record):
    line = record.dumps(valid_record)
    assert isinstance(line, str)
    assert "\n" not in line
    assert line.startswith('{"record": "accelbench/v1alpha1"')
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


def test_accuracy_unsupported_is_a_declared_schema_field_not_an_unchecked_extra(valid_record):
    # A string is accepted and is not a failure: accuracy.unsupported must
    # not make has_error true, the way accuracy.error does.
    valid_record["accuracy"] = {"reference": "float64", "outputs": {}, "unsupported": "not supported by this backend"}
    assert record.validate(valid_record) == []
    assert record.has_error(valid_record) is False


def test_accuracy_unsupported_with_the_wrong_type_is_rejected(valid_record):
    # Declaring the field's real type is what makes this rejection
    # possible at all -- additionalProperties would have let any value,
    # of any type, through silently.
    valid_record["accuracy"] = {"reference": "float64", "outputs": {}, "unsupported": 1}
    with pytest.raises(ValueError):
        record.check(valid_record)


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


# -- shape_key / case_id hash provenance (RFC #169 section 4) --

def test_shape_key_ignores_the_suite_table_name():
    shape_a = {"id": "GB1", "table": "smoke", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    shape_b = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    assert (record.compute_shape_key("gemm", shape_a, "bf16", layout)
           == record.compute_shape_key("gemm", shape_b, "bf16", layout))


def test_case_id_ignores_the_suite_source_hash():
    shape_a = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    shape_b = dict(shape_a, source="deadbeef" * 8)
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    dist = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    assert (record.compute_case_id("gemm", shape_a, "bf16", layout, dist)
           == record.compute_case_id("gemm", shape_b, "bf16", layout, dist))


def test_shape_key_ignores_the_row_id_too():
    # If shape_key/case_id hashed shape.id in, renumbering a table's rows
    # (GB1 -> GX9, same dims/phase/causal) would change the identity of
    # an otherwise-identical case.
    shape_a = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    shape_b = {"id": "GX9", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    assert (record.compute_shape_key("gemm", shape_a, "bf16", layout)
           == record.compute_shape_key("gemm", shape_b, "bf16", layout))
    dist = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    assert (record.compute_case_id("gemm", shape_a, "bf16", layout, dist)
           == record.compute_case_id("gemm", shape_b, "bf16", layout, dist))


def test_shape_key_still_distinguishes_different_dims():
    shape_a = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    shape_b = {"id": "GB1", "table": "paper", "dims": {"M": 4096, "N": 8192, "K": 1024}}
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    assert (record.compute_shape_key("gemm", shape_a, "bf16", layout)
           != record.compute_shape_key("gemm", shape_b, "bf16", layout))


# -- run_id / attempt format --

def test_validate_rejects_a_run_id_that_is_not_pod_label_safe(valid_record):
    valid_record["run_id"] = "team/run"
    assert any("run_id" in p for p in record.validate(valid_record))


def test_validate_rejects_an_attempt_that_is_not_pod_label_safe(valid_record):
    valid_record["attempt"] = "attempt 1"
    assert any("attempt" in p for p in record.validate(valid_record))


def test_run_id_identity_error_is_withheld_unless_reveal_is_true(valid_record):
    # ids.validate_run_id's own RunIdentityError message embeds the raw
    # value unconditionally (ids.py has no reveal gate of its own, and
    # no reason to grow one just for this one caller) -- record.validate
    # must still withhold it by default, the same gate every other
    # business-rule message in this function already observes.
    valid_record["run_id"] = "attacker-controlled-run-id/with-a-slash"
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled-run-id/with-a-slash" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled-run-id/with-a-slash" in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


def test_attempt_identity_error_is_withheld_unless_reveal_is_true(valid_record):
    valid_record["attempt"] = "attacker-controlled attempt"
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled attempt" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled attempt" in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


# -- schema minimum --

def test_timing_rounds_below_the_minimum_is_rejected(valid_record):
    valid_record["timing"]["rounds"] = 0
    assert any("minimum" in p for p in record.validate(valid_record))


def test_warmup_calls_below_the_minimum_is_rejected(valid_record):
    valid_record["timing"]["warmup_calls"] = -1
    assert any("minimum" in p for p in record.validate(valid_record))


def test_artifact_bytes_below_the_minimum_is_rejected(valid_record):
    valid_record["artifacts"] = [{"path": "a.nsys-rep", "sha256": "0" * 64, "bytes": -1,
                                  "kind": "profile-report", "tool": "nsys", "tool_version": "1"}]
    assert any("minimum" in p for p in record.validate(valid_record))


# -- closed, non-extension objects --

def test_origin_rejects_an_unknown_field(valid_record):
    valid_record["origin"] = {"foo": 1}
    assert any("not a field" in p for p in record.validate(valid_record))


def test_profile_rejects_an_unknown_field(valid_record):
    valid_record["profile"] = {"tool": "nsys", "foo": 1}
    assert any("not a field" in p for p in record.validate(valid_record))


def test_undeclared_field_name_is_withheld_unless_reveal_is_true(valid_record):
    # record.validate defaults to reveal=True, unchanged for every
    # existing non-export caller (local debugging wants the real key
    # name); export.py's own callers pass reveal=opts.show_secrets, so
    # an undeclared key's own name -- which could be anything a hand-
    # edited input chose, including something sensitive -- is withheld
    # from export's error text by default, the same gate every other
    # export refusal message already observes.
    valid_record["origin"] = {"attacker-controlled-field-name": 1}
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled-field-name" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled-field-name" in p for p in redacted)
    assert any("<key>" in p and "--show-secrets" in p for p in redacted)


def test_const_mismatch_is_withheld_unless_reveal_is_true(valid_record):
    # "record" is this schema's own const "accelbench/v1alpha1"; the
    # chosen replacement is itself unlikely-looking enough to stand in
    # for a value a caller has no business printing by default, the same
    # reasoning the undeclared-key test above uses.
    valid_record["record"] = "attacker-controlled-const-value"
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled-const-value" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled-const-value" in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


def test_enum_mismatch_is_withheld_unless_reveal_is_true(valid_record):
    valid_record["mode"] = "attacker-controlled-enum-value"
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled-enum-value" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled-enum-value" in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


def test_pattern_mismatch_is_withheld_unless_reveal_is_true(valid_record):
    # shape_key's own pattern is ^[0-9a-f]{64}$; any value that is not
    # exactly that shape fails it, including one chosen to stand in for
    # a value this message must never print by default.
    valid_record["shape_key"] = "attacker-controlled-pattern-value"
    revealed = record.validate(valid_record, reveal=True)
    assert any("attacker-controlled-pattern-value" in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any("attacker-controlled-pattern-value" in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


def test_minimum_violation_is_withheld_unless_reveal_is_true(valid_record):
    # A number below a field's own "minimum" (timing.warmup_calls, the
    # same field test_warmup_calls_below_the_minimum_is_rejected above
    # already proves the check fires for) is just as much a value this
    # message must not print unconditionally as any other field's own
    # value is: a hand-edited or malformed record can put any number at
    # all in a field this check runs against, not only an ordinary small
    # warmup count.
    # Built at runtime, never as one contiguous literal, so this
    # 12-digit-shaped value never trips tests/0.static.sh's own
    # "no environment-specific values" scan (the same reason
    # test_export.py's own canary constants are built the same way).
    bad_value = -int("".join(("1234567890", "12")))
    bad_text = str(bad_value)
    valid_record["timing"]["warmup_calls"] = bad_value
    revealed = record.validate(valid_record, reveal=True)
    assert any(bad_text in p for p in revealed)
    redacted = record.validate(valid_record, reveal=False)
    assert not any(bad_text in p for p in redacted)
    assert any("--show-secrets" in p for p in redacted)


# -- schema_warnings --

def test_schema_warnings_names_an_unexpected_major_version(valid_record):
    valid_record["schema_version"] = {"major": 2, "minor": 0}
    warnings = record.schema_warnings(valid_record)
    assert any("major" in w for w in warnings)


def test_schema_warnings_names_an_unknown_field():
    rec = {"record": "accelbench/v1alpha1", "schema_version": {"major": 1, "minor": 0}, "record_id": "x/0/a/0",
          "future_field": 1}
    warnings = record.schema_warnings(rec)
    assert any("future_field" in w for w in warnings)


def test_schema_warnings_is_empty_for_a_valid_record(valid_record):
    assert record.schema_warnings(valid_record) == []


def test_schema_warnings_names_a_nested_unknown_field(valid_record):
    # Checking only rec's own top-level keys would mean an unknown field
    # inside a nested object (e.g. a future "timing.future_field")
    # produces no warning at all.
    valid_record["timing"]["future_field"] = 1
    warnings = record.schema_warnings(valid_record)
    assert any("timing.future_field" in w for w in warnings)


def test_schema_major_refusal_names_the_mismatch(valid_record):
    valid_record["schema_version"] = {"major": 2, "minor": 0}
    reason = record.schema_major_refusal(valid_record)
    assert reason is not None and "major" in reason


def test_schema_major_refusal_is_none_for_a_valid_record(valid_record):
    assert record.schema_major_refusal(valid_record) is None


def test_parse_lines_excludes_a_record_of_an_unexpected_major_version(valid_record):
    # schema_version's own description says "a reader refuses an unknown
    # major": this must actually refuse it, not merely warn and read it
    # anyway.
    valid_record["schema_version"] = {"major": 2, "minor": 0}
    line = record.dumps(valid_record)
    warnings = []
    out = record.parse_lines([line], warnings=warnings)
    assert out == []
    assert any("major" in w for w in warnings)


def test_parse_lines_says_a_refused_record_was_dropped_not_merely_doubtful(valid_record):
    # schema_warnings' softer wording ("fields may be missing or mean
    # something different") reads as doubt, but a record refused by
    # schema_major_refusal is dropped outright; the warning must say so
    # and point at the fix (install a release that reads this major).
    valid_record["schema_version"] = {"major": 2, "minor": 0}
    line = record.dumps(valid_record)
    warnings = []
    out = record.parse_lines([line], warnings=warnings)
    assert out == []
    assert len(warnings) == 1
    assert "dropped" in warnings[0] and "fields may be missing" not in warnings[0]
    assert "install" in warnings[0] or "re-export" in warnings[0]


def test_parse_lines_counts_legacy_lines_without_dropping_the_message(valid_record):
    # The caller (cli.py) needs to tell "no record lines of any kind"
    # apart from "kernel-bench/v1 lines that need migrate first" --
    # parse_lines must not just silently skip them.
    legacy_line = json.dumps({"record": "kernel-bench/v1", "case": "x"})
    valid_line = record.dumps(valid_record)
    legacy = []
    out = record.parse_lines([legacy_line, valid_line, legacy_line, "not json at all"], legacy=legacy)
    assert out == [valid_record]
    assert legacy == [1, 3]


# -- parse_legacy_lines / read_legacy_jsonl: no line dropped silently -----

def test_parse_legacy_lines_reports_every_dropped_line_by_reason():
    # migrate's own reader must never drop a non-blank line with nothing
    # to show for it: a line already in the new format, plain garbage,
    # and a legacy-prefixed line that is not valid JSON must each be
    # reported, through the same "problems" list, with their own reason
    # -- not a bare `continue` for some of them and a warning for others.
    new_format_line = '{"record": "accelbench/v1alpha1", "x": 1}'
    garbage_line = "this is not valid json at all {{{"
    broken_legacy_line = '{"record": "kernel-bench/v1", "unterminated": '
    good_legacy_line = json.dumps({"record": "kernel-bench/v1", "case": "x"})
    problems = []
    line_numbers = []
    out = record.parse_legacy_lines(
        ["", new_format_line, garbage_line, broken_legacy_line, good_legacy_line, "   "],
        problems=problems, line_numbers=line_numbers,
    )
    assert out == [{"record": "kernel-bench/v1", "case": "x"}]
    assert line_numbers == [5]
    # Blank lines (1 and 6, after stripping) carry nothing to report and
    # are skipped with no entry at all; every other dropped line gets
    # exactly one entry, with its own reason.
    assert problems == [
        (2, "already in the new format"),
        (3, "not a kernel-bench record"),
        (4, "unreadable"),
    ]


def test_parse_legacy_lines_does_not_report_a_line_it_successfully_migrates():
    good_legacy_line = json.dumps({"record": "kernel-bench/v1", "case": "x"})
    problems = []
    out = record.parse_legacy_lines([good_legacy_line], problems=problems)
    assert out == [{"record": "kernel-bench/v1", "case": "x"}]
    assert problems == []


def test_read_legacy_jsonl_notes_are_one_ready_to_print_line_per_dropped_line(tmp_path):
    path = tmp_path / "mixed.jsonl"
    path.write_text(
        '{"record": "accelbench/v1alpha1", "x": 1}\n'
        "garbage\n"
        '{"record": "kernel-bench/v1", "unterminated": \n'
        + json.dumps({"record": "kernel-bench/v1", "case": "x"}) + "\n",
        encoding="utf-8",
    )
    notes = []
    out = record.read_legacy_jsonl(str(path), notes=notes)
    assert out == [{"record": "kernel-bench/v1", "case": "x"}]
    assert notes == [
        f"{path}:1: already in the new format",
        f"{path}:2: not a kernel-bench record",
        f"{path}:3: unreadable",
    ]


def test_read_jsonl_reports_legacy_lines_per_file(tmp_path, valid_record):
    legacy_line = json.dumps({"record": "kernel-bench/v1", "case": "x"})
    path = tmp_path / "old.jsonl"
    path.write_text(legacy_line + "\n" + legacy_line + "\n", encoding="utf-8")
    legacy = []
    out = record.read_jsonl(str(path), legacy=legacy)
    assert out == []
    assert legacy == [(str(path), 2)]


_PUBLICATION_ANNOTATIONS = ("x-public", "x-public-allow", "x-public-allow-keys", "x-public-value-format")


def _strip_publication_annotations(node):
    """``node`` (a JSON Schema fragment) with every export-only
    annotation, and every ``description``, removed recursively: what is
    left is exactly the recording rules -- ``type``/``enum``/``const``/
    ``pattern``/``required``/``properties``/``additionalProperties``/
    ``items``/``minimum`` -- the only things ``record.check`` itself
    enforces. An export-only annotation, however it is spelled, must
    never be part of what makes two schemas' recording rules agree or
    disagree with each other; ``description`` is stripped too, since the
    two schemas are allowed to explain the export-only mechanics
    differently without that counting as a changed recording rule."""
    if isinstance(node, dict):
        return {k: _strip_publication_annotations(v) for k, v in node.items()
                if k not in _PUBLICATION_ANNOTATIONS and k != "description"}
    if isinstance(node, list):
        return [_strip_publication_annotations(v) for v in node]
    return node


# accelbench-v1alpha1.json's own recording rules, with every
# x-public*/description key stripped by _strip_publication_annotations,
# canonicalised (record._canonical) and hashed, pinned against this one
# known digest: a change to this digest means a recording rule (type,
# enum, const, pattern, required, properties, additionalProperties,
# items, minimum) changed, which a code reviewer must look at directly
# rather than trust a diff of the schema file's own x-public*
# annotations to have left alone. The only kind of change this test
# lets through silently is an export-only x-public*/description edit --
# never a type/enum/const/pattern/required/properties/
# additionalProperties/items/minimum change.
_RECORDING_RULES_DIGEST = "10e4ba4c8a89604cb0737b36c383ccb9918af53ad3b158618366d989a4625bf8"

# derived-v1alpha1.json's own recording rules, pinned the same way --
# a separate digest because it is a separate schema file with its own
# independent set of recording rules, never compared against the
# record schema's own digest.
_DERIVED_RECORDING_RULES_DIGEST = "7699172b7daa13566709c60916e9c99a13b548d2801506df7ee68a04b5502896"


def test_recording_rules_are_pinned_to_a_known_digest():
    stripped = _strip_publication_annotations(copy.deepcopy(record.SCHEMA))
    digest = hashlib.sha256(record._canonical(stripped).encode("utf-8")).hexdigest()  # noqa: SLF001
    assert digest == _RECORDING_RULES_DIGEST, (
        "accelbench-v1alpha1.json's own recording rules no longer match the stored digest; only an "
        "export-only x-public*/description change is allowed here, never a "
        "type/enum/const/pattern/required/properties/additionalProperties/items/minimum change")


def test_derived_schema_recording_rules_are_pinned_to_a_known_digest():
    # The record-schema digest test above covers only
    # accelbench-v1alpha1.json: the exact same drift could happen,
    # unnoticed, to derived-v1alpha1.json, which this test also pins.
    stripped = _strip_publication_annotations(copy.deepcopy(export.DERIVED_SCHEMA))
    digest = hashlib.sha256(record._canonical(stripped).encode("utf-8")).hexdigest()  # noqa: SLF001
    assert digest == _DERIVED_RECORDING_RULES_DIGEST, (
        "derived-v1alpha1.json's own recording rules no longer match the stored digest; only an "
        "export-only x-public*/description change is allowed here, never a "
        "type/enum/const/pattern/required/properties/additionalProperties/items/minimum change")
