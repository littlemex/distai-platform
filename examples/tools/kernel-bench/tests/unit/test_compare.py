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


def test_toolchains_are_separate_rows_with_their_own_baseline():
    records = [
        rec("cublas", [1.0, 1.0, 1.0], toolchain="upstream"),
        rec("triton", [2.0, 2.0, 2.0], toolchain="upstream"),
        rec("cublas", [2.0, 2.0, 2.0], toolchain="tlx"),
        rec("triton", [2.0, 2.0, 2.0], toolchain="tlx"),
    ]
    s = compare.summarize(records)
    assert one(s, impl="triton", toolchain="upstream")["speedup_median"] == 0.5
    assert one(s, impl="triton", toolchain="tlx")["speedup_median"] == 1.0


def test_two_replicas_on_one_device_are_both_kept():
    records = [
        rec("cublas", [1.0, 1.0, 1.0], replica=0),
        rec("triton", [2.0, 2.0, 2.0], replica=0),
        rec("cublas", [1.0, 1.0, 1.0], replica=1),
        rec("triton", [4.0, 4.0, 4.0], replica=1),
    ]
    row = one(compare.summarize(records), impl="triton")
    assert row["units"] == 2 and row["devices"] == 1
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
    assert "devices" in row and "device_spread" in row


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


def test_device_spread():
    records = [rec("cublas", [1.0, 1.0, 1.0], uuid="GPU-a"), rec("cublas", [1.5, 1.5, 1.5], uuid="GPU-b", replica=1)]
    row = one(compare.summarize(records), impl="cublas")
    assert row["devices"] == 2
    assert row["device_spread"] == pytest.approx(0.5)


def test_two_gpu_models_get_rows_of_their_own():
    records = [
        rec("cublas", [1.0, 1.0, 1.0], accelerator_name="NVIDIA L40S", uuid="GPU-a"),
        rec("cublas", [3.0, 3.0, 3.0], accelerator_name="NVIDIA A10G", uuid="GPU-b", replica=1),
    ]
    s = compare.summarize(records)
    assert one(s, accelerator="NVIDIA L40S")["ms_median"] == 1.0
    assert one(s, accelerator="NVIDIA A10G")["ms_median"] == 3.0
    assert all(r["device_spread"] == 0.0 for r in s["rows"])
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
    assert cli.main(["compare", "--json", str(path)]) == 0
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


def test_skipped_records_are_listed_apart_from_errors():
    s = compare.summarize([rec("cublas", [1.0, 1.0, 1.0]),
                           rec("triton-09-tma-persistent-ws", [], skipped="needs compute capability 9.0 or newer")])
    assert s["errors"] == []
    assert [r["impl"] for r in s["skipped"]] == ["triton-09-tma-persistent-ws"]
    assert [r["impl"] for r in s["rows"]] == ["cublas"]
    notes = compare.format_notes(s)
    assert "1 record(s) skipped (not an error)" in notes
    assert "needs compute capability 9.0" in notes
