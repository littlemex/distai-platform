"""Percentiles of the per-round times and the input distribution specs."""

import pytest

from conftest import load

stats = load("stats")
inputs = load("inputs")


def test_percentile_interpolates_like_numpy():
    assert stats.percentile([4, 1, 3, 2], 50) == 2.5
    assert stats.percentile(list(range(11)), 10) == 1.0
    assert stats.percentile(list(range(11)), 90) == 9.0
    assert stats.percentile([7.0], 10) == 7.0
    assert stats.percentile([1, 2], 0) == 1.0
    assert stats.percentile([1, 2], 100) == 2.0


@pytest.mark.parametrize("values,q", [([], 50), ([1.0], -1), ([1.0], 101)])
def test_percentile_rejects(values, q):
    with pytest.raises(ValueError):
        stats.percentile(values, q)


def test_summarize():
    s = stats.summarize([3.0, 1.0, 2.0])
    assert (s["ms_median"], s["ms_min"], s["ms_max"], s["n"]) == (2.0, 1.0, 3.0, 3)
    assert s["ms_p10"] <= s["ms_median"] <= s["ms_p90"]


@pytest.mark.parametrize("spec,expected", [
    (None, ("normal", {"mean": 0.0, "std": 1.0})),
    ("normal", ("normal", {"mean": 0.0, "std": 1.0})),
    ("normal:2", ("normal", {"mean": 0.0, "std": 2.0})),
    ("normal:1,0.5", ("normal", {"mean": 1.0, "std": 0.5})),
    ("uniform", ("uniform", {"low": -1.0, "high": 1.0})),
    ("int:-8,8", ("int", {"low": -8, "high": 8})),
    ("zeros", ("zeros", {})),
])
def test_parse_distribution(spec, expected):
    assert inputs.parse_distribution(spec) == expected


@pytest.mark.parametrize("spec", ["gamma", "normal:0", "normal:-1", "uniform:1,0", "int:3,2", "int:1",
                                  "zeros:1", "normal:a"])
def test_parse_distribution_rejects(spec):
    with pytest.raises(ValueError):
        inputs.parse_distribution(spec)


def test_input_record():
    assert inputs.input_record("zeros", 7) == {"distribution": "zeros", "params": {}, "seed": 7}
