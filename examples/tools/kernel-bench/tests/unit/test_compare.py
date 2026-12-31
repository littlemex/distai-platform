"""compare: ratios only inside one process on one device, round by round;
toolchains, modes and runs kept apart; broken accuracy made visible."""

import pytest

from conftest import load
from conftest import make_record as rec

compare = load("compare")


def rows_by(summary, **match):
    return [r for r in summary["rows"] if all(r[k] == v for k, v in match.items())]


def one(summary, **match):
    found = rows_by(summary, **match)
    assert len(found) == 1, found
    return found[0]


def test_ratio_is_taken_only_inside_one_run():
    records = [
        rec("cublas", [1.0, 1.0, 1.0], run_id="run-1"),
        rec("triton", [2.0, 2.0, 2.0], run_id="run-1"),
        rec("triton", [0.5, 0.5, 0.5], run_id="run-2"),
    ]
    row = one(compare.summarize(records), impl="triton")
    assert row["speedup_median"] == 0.5
    assert row["units"] == 2
    assert row["speedup_unit_min"] == row["speedup_unit_max"] == 0.5


def test_toolchains_pool_into_one_b1_group_with_a_warning_but_rows_of_their_own():
    # RFC #169 section 4's own table marks toolchain.name and
    # toolchain.versions "warn" for (B1), not "key": a run that mixes
    # toolchains is one *group* with a warning naming them, not one group
    # per toolchain (review finding 17 -- this module used to hand-write
    # toolchain into the group key itself, disagreeing with the schema's
    # own annotation; see REPORT.md for why the literal RFC table is
    # implemented here instead of the previous, hand-written behaviour).
    # Review finding 8, round 2: one group still becomes one *row* per
    # toolchain, not one row blending every toolchain's ratio into a
    # single, meaningless median -- the RFC's own words for (B1) are
    # "placing per-group ratios side by side", not merging them.
    records = [
        rec("cublas", [1.0, 1.0, 1.0], toolchain="upstream"),
        rec("triton", [2.0, 2.0, 2.0], toolchain="upstream"),
        rec("cublas", [2.0, 2.0, 2.0], toolchain="tlx"),
        rec("triton", [1.0, 1.0, 1.0], toolchain="tlx"),
    ]
    s = compare.summarize(records)
    rows = rows_by(s, impl="triton")
    assert len(rows) == 2
    assert {r["toolchain"] for r in rows} == {"tlx", "upstream"}
    upstream_row = next(r for r in rows if r["toolchain"] == "upstream")
    tlx_row = next(r for r in rows if r["toolchain"] == "tlx")
    assert upstream_row["units"] == 1 and tlx_row["units"] == 1
    assert upstream_row["speedup_median"] == 0.5
    assert tlx_row["speedup_median"] == 2.0
    assert any("toolchain.name differs" in w for w in s["warnings"])


def test_differing_method_version_are_separate_b1_rows():
    # RFC #169 section 4: timing.method_version is a (B1) key (review
    # finding 1 -- a migrated run's method_version "0" and a current run's
    # "1" used to pool into one row with no warning at all, because
    # summarize's hand-written key never read method_version).
    a = rec("cublas", [1.0, 1.0, 1.0])
    b = rec("cublas", [2.0, 2.0, 2.0], run_id="run-2")
    b["timing"]["method_version"] = "0"
    s = compare.summarize([a, b])
    rows = rows_by(s, impl="cublas")
    assert len(rows) == 2
    assert {r["units"] for r in rows} == {1}


def test_differing_toolchain_versions_warn_for_b1():
    a = rec("cublas", [1.0, 1.0, 1.0])
    b = rec("cublas", [1.0, 1.0, 1.0], run_id="run-2")
    b["toolchain"]["versions"] = {"torch": "2.99.0"}
    s = compare.summarize([a, b])
    assert any("toolchain.versions differs" in w for w in s["warnings"])


def test_unknown_clock_policy_mode_warns_for_b1():
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0])])
    assert any("clock_policy.mode is unknown" in w for w in s["warnings"])


def test_two_replicas_are_both_kept_as_separate_units():
    # Review finding 18: device identity is unit_key (interleave_group_id),
    # never a lookup inside accelerator.details -- the finding's own
    # suggested fix. This package's own Jobs give every replica its own
    # GPU (README, "Known issues"), so two replicas are two units even
    # when a test fixture happens to reuse the same "uuid" (a .details
    # field the core no longer reads for this).
    records = [
        rec("cublas", [1.0, 1.0, 1.0], replica=0),
        rec("triton", [2.0, 2.0, 2.0], replica=0),
        rec("cublas", [1.0, 1.0, 1.0], replica=1),
        rec("triton", [4.0, 4.0, 4.0], replica=1),
    ]
    row = one(compare.summarize(records), impl="triton")
    assert row["units"] == 2
    assert (row["speedup_unit_min"], row["speedup_unit_max"]) == (0.25, 0.5)


def test_profile_records_are_left_out_by_default():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("cublas", [9.0, 9.0, 9.0], mode="profile")]
    s = compare.summarize(records)
    assert s["excluded_profile"] == 1
    assert one(s, impl="cublas")["ms_median"] == 1.0
    s = compare.summarize(records, include_profile=True)
    assert s["excluded_profile"] == 0
    assert one(s, impl="cublas", mode="profile")["ms_median"] == 9.0
    assert one(s, impl="cublas", mode="bench")["ms_median"] == 1.0


def test_duplicate_record_warns_and_keeps_the_first():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [2.0, 2.0, 2.0]), rec("triton", [8.0, 8.0, 8.0])]
    s = compare.summarize(records)
    assert one(s, impl="triton")["ms_median"] == 2.0
    assert any("duplicate" in w for w in s["warnings"])


def test_summarize_names_both_ids_of_a_shape_id_collision_not_a_duplicate():
    # Round 3 finding 13, the (B1) side of the same bug as compare_a's
    # test above: two shapes with different ids but identical
    # case-defining fields silently lost one id as a plain "duplicate".
    base = rec("cublas", [1.0, 1.0, 1.0])
    first = rec("triton", [2.0, 2.0, 2.0], interleave_group_id=base["interleave_group_id"])
    second = rec("triton", [8.0, 8.0, 8.0], interleave_group_id=base["interleave_group_id"])
    second["shape"] = dict(second["shape"], id="GS1-alias")
    s = compare.summarize([base, first, second])
    row = one(s, impl="triton")
    assert row["shape"] == "GS1+GS1-alias"
    assert not any("duplicate" in w for w in s["warnings"])
    assert any("GS1" in w and "GS1-alias" in w and "different shape" in w for w in s["warnings"])


def test_ratio_pairs_the_rounds():
    records = [rec("cublas", [1.0, 2.0, 3.0]), rec("triton", [2.0, 2.0, 6.0])]
    row = one(compare.summarize(records), impl="triton")
    assert row["speedup_median"] == 0.5
    assert row["speedup_round_p10"] == pytest.approx(0.5)
    assert row["speedup_round_p90"] == pytest.approx(0.9)


def test_rounds_that_cannot_be_paired_give_no_ratio():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [2.0, 2.0])]
    s = compare.summarize(records)
    assert one(s, impl="triton")["speedup_median"] is None
    assert any("different numbers of rounds" in w for w in s["warnings"])


def test_missing_baseline_gives_no_ratio():
    row = one(compare.summarize([rec("triton", [2.0, 2.0, 2.0])]), impl="triton")
    assert row["speedup_median"] is None


def test_baseline_row_has_ratio_one():
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [2.0, 2.0, 2.0])])
    assert one(s, impl="cublas")["speedup_median"] == 1.0


def test_other_accelerator_type_needs_a_baseline():
    records = [rec("nki-a", [1.0, 1.0, 1.0], accelerator_type="neuron"),
               rec("nki-b", [2.0, 2.0, 2.0], accelerator_type="neuron")]
    with pytest.raises(ValueError):
        compare.summarize(records)
    row = one(compare.summarize(records, baseline="nki-a"), impl="nki-b")
    assert row["speedup_median"] == 0.5
    assert "units" in row and "unit_spread" in row


def test_nonfinite_output_is_marked_not_reported_as_exact():
    broken = {"reference": "float64", "outputs": {"c": {"max_abs": None, "mean_abs": None, "nonfinite": 100}}}
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [1.0, 1.0, 1.0], accuracy=broken)])
    row = one(s, impl="triton")
    assert row["mean_abs_error"] is None
    assert row["nonfinite"] == 100
    assert "nonfinite=100" in compare.format_table(s["rows"])


def test_failed_accuracy_check_is_listed():
    failed = {"reference": "float64", "outputs": {}, "error": "reference: OutOfMemoryError"}
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0], accuracy=failed)])
    assert len(s["accuracy_failures"]) == 1
    assert one(s, impl="cublas")["accuracy_failed"] is True
    report = compare.format_report(s)
    assert "failed" in report and "OutOfMemoryError" in report


def test_launch_bound_is_marked():
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0], launch_bound=True)])
    assert one(s, impl="cublas")["launch_bound"] is True
    assert "launch-bound" in compare.format_table(s["rows"])


def test_error_records_are_listed_not_compared():
    bad = rec("triton", [], error="ValueError: no config")
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0]), bad])
    assert s["errors"] == [bad]
    assert rows_by(s, impl="triton") == []


def test_unit_spread():
    # Review finding 8, round 2: "devices" was mathematically always equal
    # to "units" (both count distinct interleave_group_ids seen in the
    # same loop) and never a count of physical devices, so it is removed
    # and the spread it fed is "unit_spread" -- the reviewer's own
    # suggested fix ("rename the metric to unit spread").
    records = [rec("cublas", [1.0, 1.0, 1.0], uuid="GPU-a"), rec("cublas", [1.5, 1.5, 1.5], uuid="GPU-b", replica=1)]
    row = one(compare.summarize(records), impl="cublas")
    assert "devices" not in row
    assert row["units"] == 2
    assert row["unit_spread"] == pytest.approx(0.5)


def test_unit_spread_never_reads_accelerator_details():
    # Review finding 18: device identity for "unit spread" is the same
    # interleave_group_id comparison (A) already groups by, never a
    # lookup inside accelerator.details -- a backend that names its
    # device id "serial" instead of "uuid" (or carries none at all) must
    # not collapse into one unit.
    a = rec("cublas", [1.0, 1.0, 1.0], interleave_group_id="ig-device-x")
    b = rec("cublas", [1.5, 1.5, 1.5], interleave_group_id="ig-device-y")
    for r in (a, b):
        r["accelerator"]["details"] = {"serial": "whatever-this-backend-calls-it",
                                       "details_schema": "some-other-accelerator/1"}
    row = one(compare.summarize([a, b]), impl="cublas")
    assert row["units"] == 2
    assert row["unit_spread"] == pytest.approx(0.5)


def test_two_gpu_models_get_rows_of_their_own():
    records = [
        rec("cublas", [1.0, 1.0, 1.0], accelerator_name="NVIDIA L40S", uuid="GPU-a"),
        rec("cublas", [3.0, 3.0, 3.0], accelerator_name="NVIDIA A10G", uuid="GPU-b", replica=1),
    ]
    s = compare.summarize(records)
    assert one(s, accelerator="NVIDIA L40S")["ms_median"] == 1.0
    assert one(s, accelerator="NVIDIA A10G")["ms_median"] == 3.0
    assert all(r["unit_spread"] == 0.0 for r in s["rows"])
    assert any("accelerator models" in w for w in s["warnings"])
    assert "NVIDIA A10G" in compare.format_table(s["rows"])


def test_json_output_keeps_errors_and_warnings_on_stderr(tmp_path, capsys):
    import json

    cli = load("cli")
    record = load("record")
    path = tmp_path / "records.jsonl"
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("cublas", [2.0, 2.0, 2.0]),
               rec("triton", [], error="ValueError: no config")]
    path.write_text("".join(record.dumps(r) + "\n" for r in records), encoding="utf-8")
    # Exit status 1, not 0: one record has an error (README's own Exit
    # status table, and round 3 finding 6 -- every comparison now reports
    # this the same way, including the default "ratios").
    assert cli.main(["compare", "--json", str(path)]) == 1
    out, err = capsys.readouterr()
    rows = [json.loads(line) for line in out.splitlines()]
    assert [r["impl"] for r in rows] == ["cublas"]
    assert "duplicate" in err
    assert "no config" in err


def test_cut_off_record_lines_are_skipped_and_named(tmp_path, capsys):
    import json

    cli = load("cli")
    record = load("record")
    good = [record.dumps(rec("cublas", [1.0, 1.0, 1.0])), record.dumps(rec("triton", [2.0, 2.0, 2.0]))]
    path = tmp_path / "run.log"
    path.write_text("\n".join(["other output", good[0], good[1][:40], good[1], good[0][:-1]]) + "\n",
                    encoding="utf-8")
    notes = []
    assert [r["impl"] for r in record.read_jsonl(str(path), notes)] == ["cublas", "triton"]
    assert len(notes) == 1 and "run.log" in notes[0] and "2 record line(s)" in notes[0]
    assert "line 3, 5" in notes[0]
    assert cli.main(["compare", "--json", str(path)]) == 0
    out, err = capsys.readouterr()
    assert sorted(json.loads(line)["impl"] for line in out.splitlines()) == ["cublas", "triton"]
    assert "could not be read" in err and "line 3, 5" in err


def _known_clock_policy():
    return {"mode": "default", "set_by": "cell owner", "evidence": ["declared default, no lock observed"],
            "requested": [], "limits": [{"name": "power_limit_w", "value": 700.0, "unit": "W"}]}


def test_compare_a_is_the_per_round_ratio_within_one_group():
    records = [rec("cublas", [1.0, 2.0, 3.0]), rec("triton", [2.0, 2.0, 6.0])]
    rows = compare.compare_a(records)["rows"]
    base_row = next(r for r in rows if r["impl"] == "cublas")
    other_row = next(r for r in rows if r["impl"] == "triton")
    assert base_row["ratios"] == [1.0, 1.0, 1.0]
    assert other_row["ratios"] == pytest.approx([0.5, 1.0, 0.5])
    assert base_row["interleave_group_id"] == other_row["interleave_group_id"]


def test_compare_a_warns_on_unknown_clock_policy():
    row = compare.compare_a([rec("cublas", [1.0, 1.0, 1.0])])["rows"][0]
    assert any("clock_policy.mode is unknown" in w for w in row["warnings"])


def test_where_names_the_run_and_replica_not_only_the_unit():
    # Round 3 finding 10: "unit ig3f9a..." alone does not say which Pod or
    # GPU a record came from -- _where() must also carry run_id and
    # replica. compare_b2 refuses every record (clock_policy.mode is
    # always "unknown" today), so its left-out-of-comparison warning is a
    # direct, unmodified use of _where().
    refused = rec("cublas", [1.0, 1.0, 1.0], run_id="run-9", replica=2)
    (w,) = [w for w in compare.compare_b2([refused])["warnings"] if "clock_policy.mode is unknown" in w]
    assert "run-9" in w and "replica 2" in w and "unit" in w


def test_compare_a_warns_on_an_actually_unbalanced_order():
    # Review finding 20: the old version of this test asserted only the
    # clock_policy warning, against a *balanced* fixture, so deleting the
    # unbalanced-order check from compare_a still passed it. This one
    # builds a record whose own timing.order.balanced is really False.
    bad = rec("cublas", [1.0, 1.0, 1.0])
    bad["timing"]["order"]["balanced"] = False
    row = compare.compare_a([bad])["rows"][0]
    assert any("timing.order.balanced is false" in w for w in row["warnings"])


def test_compare_a_does_not_mix_different_interleave_groups():
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-1"), rec("cublas", [2.0, 2.0, 2.0], run_id="run-2")]
    rows = compare.compare_a(records)["rows"]
    assert len(rows) == 2
    assert len({r["interleave_group_id"] for r in rows}) == 2


def test_format_table_a_tells_two_replicas_on_different_gpus_apart():
    # Round 3 finding 5: two replicas landing on different GPU models used
    # to print two identical-looking rows -- no run, replica, accelerator
    # or toolchain column told them apart, and every per-round ratio was
    # printed raw with no median or "which direction is faster" label.
    records = [rec("cublas", [1.0, 1.0, 1.0], run_id="run-1", replica=0, accelerator_name="L40S"),
              rec("cublas", [1.0, 1.0, 1.0], run_id="run-2", replica=1, accelerator_name="A10G")]
    rows = compare.compare_a(records)["rows"]
    assert len(rows) == 2
    table = compare.format_table_a(rows)
    header = table.splitlines()[0]
    for col in ("run", "replica", "accelerator", "toolchain"):
        assert col in header
    assert "run-1" in table and "run-2" in table and "L40S" in table and "A10G" in table
    assert ">1 is faster" in header
    # A self-paired baseline is 1.000 every round, so its median is 1.000.
    assert "1.000 (1.000-1.000)" in table


def test_compare_a_keeps_the_first_duplicate_and_warns():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("cublas", [9.0, 9.0, 9.0])]
    result = compare.compare_a(records)
    assert result["rows"][0]["ratios"] == [1.0, 1.0, 1.0]
    assert any("duplicate" in w for w in result["warnings"])


def test_compare_a_names_both_ids_of_a_shape_id_collision_not_a_duplicate():
    # Round 3 finding 13: group_key does not key on shape.id (deliberately
    # -- review finding 14, round 2, so shape.id never affects
    # shape_key/case_id). Two distinct shape table rows ("GS1" and
    # "GS1-alias") that happen to share identical dims then collide in
    # one unit for the same implementation, and used to vanish as a plain
    # "duplicate" -- it is not: both ids must survive, on the row.
    first = rec("cublas", [1.0, 1.0, 1.0])
    second = rec("cublas", [9.0, 9.0, 9.0], interleave_group_id=first["interleave_group_id"])
    second["shape"] = dict(second["shape"], id="GS1-alias")
    result = compare.compare_a([first, second])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["shape"] == "GS1+GS1-alias"
    assert not any("duplicate" in w for w in result["warnings"])
    assert any("GS1" in w and "GS1-alias" in w and "different shape" in w for w in result["warnings"])


def test_compare_a_warns_instead_of_silently_dropping_a_group_with_no_baseline():
    # Review finding 2: a record of an accelerator type with no default
    # baseline and none given used to vanish from compare_a with no
    # diagnostic at all (except ValueError: continue).
    result = compare.compare_a([rec("nki-a", [1.0, 1.0, 1.0], accelerator_type="neuron")])
    assert result["rows"] == []
    assert any("no default baseline" in w for w in result["warnings"])


def test_compare_a_marks_launch_bound_and_accuracy_error_on_the_row():
    failed = {"reference": "float64", "outputs": {}, "error": "reference: OutOfMemoryError"}
    row = compare.compare_a([rec("cublas", [1.0, 1.0, 1.0], launch_bound=True, accuracy=failed)])["rows"][0]
    assert row["launch_bound"] is True
    assert "OutOfMemoryError" in row["accuracy_error"]
    assert any("timing.launch_bound is true" in w for w in row["warnings"])
    assert any("OutOfMemoryError" in w for w in row["warnings"])


def test_compare_a_marks_unpaired_rounds():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [2.0, 2.0])]
    row = next(r for r in compare.compare_a(records)["rows"] if r["impl"] == "triton")
    assert row["ratios"] is None
    assert any("different numbers of rounds" in w for w in row["warnings"])


def test_compare_b2_refuses_unknown_clock_policy():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [2.0, 2.0, 2.0])]
    result = compare.compare_b2(records)
    assert result["rows"] == []
    assert len(result["warnings"]) == 2
    assert all("clock_policy.mode is unknown" in w for w in result["warnings"])


def test_compare_b2_compares_absolute_times_once_clock_policy_is_known():
    a = rec("cublas", [1.0, 1.0, 1.0], run_id="run-1")
    b = rec("cublas", [3.0, 3.0, 3.0], run_id="run-2")
    for r in (a, b):
        r["clock_policy"] = _known_clock_policy()
    result = compare.compare_b2([a, b])
    assert result["warnings"] == []
    assert len(result["rows"]) == 1
    row = result["rows"][0]
    assert row["impl"] == "cublas" and row["n"] == 2
    assert row["ms_median"] == 2.0


def test_compare_b2_separates_rows_whose_toolchain_versions_differ():
    a = rec("cublas", [1.0, 1.0, 1.0], run_id="run-1")
    b = rec("cublas", [3.0, 3.0, 3.0], run_id="run-2")
    for r in (a, b):
        r["clock_policy"] = _known_clock_policy()
    b["toolchain"]["versions"] = {"torch": "2.99.0"}
    result = compare.compare_b2([a, b])
    assert len(result["rows"]) == 2
    assert {row["ms_median"] for row in result["rows"]} == {1.0, 3.0}


def test_format_table_b2_versions_column_shows_only_the_packages_that_differ():
    # Round 3 finding 12: "versions" used to print the whole
    # toolchain.versions dict on every row, repeating every package that
    # agrees between the two rows (torch, triton, ...); only the ones
    # that actually differ (here, just "torch") should show.
    a = rec("cublas", [1.0, 1.0, 1.0], run_id="run-1")
    b = rec("cublas", [3.0, 3.0, 3.0], run_id="run-2")
    for r in (a, b):
        r["clock_policy"] = _known_clock_policy()
        r["toolchain"]["versions"] = {"torch": "2.16.0", "triton": "3.9.0"}
    b["toolchain"]["versions"]["torch"] = "2.99.0"
    result = compare.compare_b2([a, b])
    table = compare.format_table_b2(result["rows"])
    assert "triton=3.9.0" not in table
    assert "torch=2.16.0" in table and "torch=2.99.0" in table


def test_compare_b2_rows_carry_accuracy_error_and_nonfinite():
    # Round 3 finding 3: a kernel returning NaNs very fast used to print
    # its TFLOPS like any correct result in b2, with no warning, column or
    # row field saying the accuracy check failed.
    failed = {"reference": "float64", "outputs": {"c": {"max_abs": None, "mean_abs": None, "nonfinite": 4}},
             "error": "reference: all outputs nonfinite"}
    bad = rec("cublas", [1.0, 1.0, 1.0], accuracy=failed)
    bad["clock_policy"] = _known_clock_policy()
    result = compare.compare_b2([bad])
    assert result["accuracy_failures"] and result["accuracy_failures"][0] is bad
    row = result["rows"][0]
    assert "all outputs nonfinite" in row["accuracy_error"]
    assert row["nonfinite"] == 4
    table = compare.format_table_b2(result["rows"])
    assert "all outputs nonfinite" in table


def test_compare_b2_needs_no_configured_baseline():
    # Review finding 2: compare_b2 reports every implementation's own
    # absolute numbers, including on an accelerator type --baseline was
    # never given for -- it used to hit "except ValueError: continue" and
    # vanish with no diagnostic.
    recs = [rec("nki-a", [1.0, 1.0, 1.0], accelerator_type="neuron"),
            rec("nki-b", [2.0, 2.0, 2.0], accelerator_type="neuron")]
    for r in recs:
        r["clock_policy"] = _known_clock_policy()
    result = compare.compare_b2(recs)
    assert result["warnings"] == []
    assert {row["impl"] for row in result["rows"]} == {"nki-a", "nki-b"}
    assert all(row["baseline"] is None for row in result["rows"])


def test_skipped_records_are_listed_apart_from_errors():
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0]),
                           rec("triton-09-tma-persistent-ws", [], skipped="needs compute capability 9.0 or newer")])
    assert s["errors"] == []
    assert [r["impl"] for r in s["skipped"]] == ["triton-09-tma-persistent-ws"]
    assert [r["impl"] for r in s["rows"]] == ["cublas"]
    notes = compare.format_notes(s)
    assert "1 record(s) skipped (not an error)" in notes
    assert "needs compute capability 9.0" in notes


# -- review findings, round 2 --

def _ncu(r):
    r["mode"] = "profile"
    r["profile"] = {"tool": "ncu", "tool_version": "2024.1", "capture": "full",
                    "clock_control": "none", "command": [], "returncode": 0, "coexistence": None,
                    "ncu_set": "basic", "ncu_launch_count": 1}
    return r


def test_ncu_records_never_enter_b1_even_with_include_profile():
    # Review finding 17, round 2: RFC #169 section 8 says Nsight Compute's
    # own times never enter compare, with no --include-profile exception
    # -- it locks clocks to boost by default.
    records = [rec("cublas", [1.0, 1.0, 1.0]), _ncu(rec("cublas", [9.0, 9.0, 9.0]))]
    s = compare.summarize(records, include_profile=True)
    assert s["excluded_profile"] == 1
    assert one(s, impl="cublas")["ms_median"] == 1.0


def test_ncu_records_never_enter_a_or_b2():
    a_records = [rec("cublas", [1.0, 1.0, 1.0]), _ncu(rec("cublas", [9.0, 9.0, 9.0]))]
    assert len(compare.compare_a(a_records)["rows"]) == 1
    for r in a_records:
        r["clock_policy"] = _known_clock_policy()
    assert len(compare.compare_b2(a_records)["rows"]) == 1


def test_interleaved_false_is_refused_everywhere():
    # Review finding 12, round 2: RFC #169 section 4, timing.interleaved
    # is "key (true)" -- a record with false must be excluded from every
    # comparison with a warning, not silently paired.
    bad = rec("cublas", [1.0, 1.0, 1.0])
    bad["timing"]["interleaved"] = False
    s = compare.summarize([bad])
    assert s["rows"] == []
    assert any("not true" in w for w in s["warnings"])
    a_result = compare.compare_a([bad])
    assert a_result["rows"] == []
    assert any("not true" in w for w in a_result["warnings"])
    bad["clock_policy"] = _known_clock_policy()
    b2_result = compare.compare_b2([bad])
    assert b2_result["rows"] == []
    assert any("not true" in w for w in b2_result["warnings"])


def test_compare_a_warns_when_no_record_of_the_baseline_survives():
    # Review finding 5, round 2: cuBLAS errored out, Triton alone
    # survived, and the group used to vanish from compare_a with no
    # diagnostic at all.
    records = [rec("cublas", [], error="ValueError: no config"), rec("triton", [2.0, 2.0, 2.0])]
    result = compare.compare_a(records)
    assert result["rows"] == []
    assert result["errors"] and result["errors"][0]["impl"] == "cublas"
    assert any("baseline" in w and "survived" in w for w in result["warnings"])


def test_compare_a_tracks_errors_and_skipped_like_summarize():
    records = [rec("cublas", [1.0, 1.0, 1.0]), rec("triton", [], error="ValueError: no config"),
               rec("triton-09-tma-persistent-ws", [], skipped="needs compute capability 9.0 or newer")]
    result = compare.compare_a(records)
    assert [r["impl"] for r in result["errors"]] == ["triton"]
    assert [r["impl"] for r in result["skipped"]] == ["triton-09-tma-persistent-ws"]


def test_compare_b2_ignores_a_byte_for_byte_duplicate_record():
    # Review finding 6, round 2: a log and its JSONL re-export of the same
    # record used to be counted twice (1.0, 1.0 (copy), 3.0 giving median
    # 1.0 instead of 2.0).
    a = rec("cublas", [1.0, 1.0, 1.0], run_id="run-1")
    b = rec("cublas", [3.0, 3.0, 3.0], run_id="run-2")
    for r in (a, b):
        r["clock_policy"] = _known_clock_policy()
    result = compare.compare_b2([a, dict(a), b])
    assert len(result["rows"]) == 1
    assert result["rows"][0]["n"] == 2
    assert result["rows"][0]["ms_median"] == 2.0
    assert any("duplicate" in w for w in result["warnings"])


def test_compare_b2_warns_on_an_actually_unbalanced_order():
    # Review finding 6, round 2: per_record_warnings (warn_if_false on
    # timing.order.balanced, among others) used to never be called here
    # at all.
    bad = rec("cublas", [1.0, 1.0, 1.0])
    bad["timing"]["order"]["balanced"] = False
    bad["clock_policy"] = _known_clock_policy()
    result = compare.compare_b2([bad])
    assert any("timing.order.balanced is false" in w for w in result["warnings"])
