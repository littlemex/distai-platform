"""Summary statistics of per-round timings, without numpy."""

import math


def percentile(values, q):
    """The q-th percentile (0 <= q <= 100) with linear interpolation between
    the closest ranks, which is numpy's default method."""
    if not values:
        raise ValueError("percentile of an empty list")
    if not 0 <= q <= 100:
        raise ValueError("q must be between 0 and 100")
    s = sorted(float(v) for v in values)
    pos = (len(s) - 1) * q / 100.0
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return s[lo]
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def summarize(values):
    """Median, 10th and 90th percentile, minimum, maximum and count."""
    return {
        "ms_median": percentile(values, 50),
        "ms_p10": percentile(values, 10),
        "ms_p90": percentile(values, 90),
        "ms_min": min(values),
        "ms_max": max(values),
        "n": len(values),
    }
