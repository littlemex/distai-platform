"""The accuracy statistics leave NaN and infinite elements out of the mean
and the maximum, and say so, instead of reporting a broken output as exact."""

from conftest import load

accuracy = load("backends.cuda.accuracy")


def test_all_nonfinite_output_has_no_error_value():
    acc = accuracy._Acc()
    acc.add_counts(elements=1000, nonfinite=1000, max_abs=None, sum_abs=0.0)
    r = acc.result()
    assert r["max_abs"] is None
    assert r["mean_abs"] is None
    assert r["nonfinite"] == 1000
    assert r["elements"] == 1000


def test_partly_nonfinite_output_averages_over_the_finite_elements():
    acc = accuracy._Acc()
    acc.add_counts(elements=10, nonfinite=5, max_abs=2.0, sum_abs=5.0)
    acc.add_counts(elements=10, nonfinite=0, max_abs=1.0, sum_abs=5.0)
    r = acc.result()
    assert r["mean_abs"] == 10.0 / 15
    assert r["max_abs"] == 2.0
    assert r["nonfinite"] == 5
    assert r["elements"] == 20


def test_finite_output():
    acc = accuracy._Acc()
    acc.add_counts(elements=4, nonfinite=0, max_abs=0.5, sum_abs=1.0)
    assert acc.result() == {"max_abs": 0.5, "mean_abs": 0.25, "nonfinite": 0, "elements": 4}


def test_no_chunk_yet():
    assert accuracy._Acc().result() == {"max_abs": None, "mean_abs": None, "nonfinite": 0, "elements": 0}
