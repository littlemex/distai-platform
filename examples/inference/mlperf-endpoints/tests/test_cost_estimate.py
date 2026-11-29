"""Black-box tests for cost_estimate.py, derived from the Issue #119 Phase 1
specification only.

Run with the standard library alone:

    python3 -m unittest discover -s examples/inference/mlperf-endpoints/tests -p 'test_*.py'

Every test runs cost_estimate.py as a subprocess (the boundary other
scripts call) and parses its stdout as one JSON object:

    {"granularity": "cell_day_coarse_estimate", "estimate_usd": <number>, "basis": "<string>"}

The specification says the hourly on-demand price (USD) and the wall-clock
duration (seconds) are both passed explicitly, but does not name the
options. cli_args() below reads cost_estimate.py --help once and uses the
option whose name contains "price", "usd" or "hourly" (cost_estimate.py
itself calls it --hourly-usd) and the one whose name contains "duration"
or "second"; if the help names neither, the two values are passed as
positional arguments in that order (price, then duration). If the
specification later fixes the option names, narrow cli_args() to them.
"""

import json
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
COST_PY = os.path.join(os.path.dirname(HERE), "cost_estimate.py")

GRANULARITY = "cell_day_coarse_estimate"

_FLAGS = None


def _flags():
    global _FLAGS
    if _FLAGS is None:
        proc = subprocess.run(
            [sys.executable, COST_PY, "--help"],
            capture_output=True, text=True, timeout=60,
        )
        opts = sorted(set(re.findall(r"--[A-Za-z0-9][A-Za-z0-9_-]*", proc.stdout + proc.stderr)))
        # The specification leaves the price option's name open, and
        # cost_estimate.py calls it --hourly-usd (no "price" substring at
        # all); matching "usd"/"hourly" too finds it without hardcoding
        # the exact name.
        price = [o for o in opts if any(s in o.lower() for s in ("price", "usd", "hourly"))]
        duration = [o for o in opts if "duration" in o.lower() or "second" in o.lower()]
        _FLAGS = (price[0], duration[0]) if price and duration else (None, None)
    return _FLAGS


def cli_args(price, duration):
    """The argv fragment for one (price, duration) pair (module docstring)."""
    price_flag, duration_flag = _flags()
    if price_flag:
        # --opt=value, so that a negative number is never read as an option.
        return [f"{price_flag}={price}", f"{duration_flag}={duration}"]
    return ["--", str(price), str(duration)]


def number_spellings(x):
    """Ways a reader-facing string may reasonably spell the number x."""
    x = float(x)
    out = {repr(x), f"{x:g}", f"{x:.2f}", f"{x:.3f}", f"{x:.4f}", f"{x:,}", f"{x:,.2f}"}
    if x.is_integer():
        out |= {str(int(x)), f"{int(x):,}"}
    return out


class CostTestBase(unittest.TestCase):
    def setUp(self):
        self.assertTrue(
            os.path.isfile(COST_PY),
            f"cost_estimate.py not found at {COST_PY} (specification path "
            "examples/inference/mlperf-endpoints/cost_estimate.py)",
        )

    def run_cost(self, price, duration, extra=()):
        proc = subprocess.run(
            [sys.executable, COST_PY] + cli_args(price, duration) + list(extra),
            capture_output=True, text=True, timeout=60,
        )
        return proc

    def estimate(self, price, duration):
        proc = self.run_cost(price, duration)
        self.assertEqual(
            proc.returncode, 0,
            f"cost_estimate.py exited {proc.returncode} for price={price} duration={duration}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        try:
            doc = json.loads(proc.stdout)
        except ValueError as e:
            self.fail(f"stdout is not one JSON object: {e}\nstdout:\n{proc.stdout}")
        self.assertIsInstance(doc, dict)
        self.assertEqual(set(doc), {"granularity", "estimate_usd", "basis"})
        v = doc["estimate_usd"]
        self.assertTrue(
            isinstance(v, (int, float)) and not isinstance(v, bool),
            f"estimate_usd must be a JSON number, got {v!r}",
        )
        return doc


_INSTANCE_FLAG = None


def instance_count_flag():
    """The option name for an instance count, discovered the same way as
    cli_args() above (the specification does not fix this name either)."""
    global _INSTANCE_FLAG
    if _INSTANCE_FLAG is None:
        proc = subprocess.run(
            [sys.executable, COST_PY, "--help"],
            capture_output=True, text=True, timeout=60,
        )
        opts = sorted(set(re.findall(r"--[A-Za-z0-9][A-Za-z0-9_-]*", proc.stdout + proc.stderr)))
        found = [o for o in opts if "instance" in o.lower() and "count" in o.lower()]
        _INSTANCE_FLAG = found[0] if found else ""
    return _INSTANCE_FLAG


class TestFormula(CostTestBase):
    """(1) estimate_usd = hourly_price * duration_seconds / 3600."""

    def test_whole_hours(self):
        doc = self.estimate(4.0, 7200)
        self.assertAlmostEqual(doc["estimate_usd"], 8.0, places=6)

    def test_fractional_hours(self):
        doc = self.estimate(3.75, 5400)
        self.assertAlmostEqual(doc["estimate_usd"], 3.75 * 5400 / 3600, places=6)

    def test_short_run_odd_numbers(self):
        doc = self.estimate(1.234, 937)
        self.assertAlmostEqual(doc["estimate_usd"], 1.234 * 937 / 3600, places=6)

    def test_fractional_seconds(self):
        doc = self.estimate(10.0, 90.5)
        self.assertAlmostEqual(doc["estimate_usd"], 10.0 * 90.5 / 3600, places=6)

    def test_instance_count_multiplies(self):
        flag = instance_count_flag()
        if not flag:
            self.skipTest("cost_estimate.py --help names no instance-count option")
        proc = self.run_cost(2.0, 3600, extra=[f"{flag}=3"])
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        doc = json.loads(proc.stdout)
        self.assertAlmostEqual(doc["estimate_usd"], 2.0 * 3 * 3600 / 3600, places=6)


class TestZeroDuration(CostTestBase):
    """(2) duration 0 costs 0 and does not crash."""

    def test_zero_duration(self):
        doc = self.estimate(5.0, 0)
        self.assertEqual(doc["estimate_usd"], 0)


class TestNegativeRejected(CostTestBase):
    """(3) negative inputs exit non-zero instead of being computed."""

    def assertRejected(self, price, duration):
        proc = self.run_cost(price, duration)
        self.assertNotEqual(
            proc.returncode, 0,
            f"price={price} duration={duration} was accepted\nstdout:\n{proc.stdout}",
        )
        self.assertNotIn("Traceback", proc.stderr, "rejection must not be an unhandled traceback")

    def test_negative_price(self):
        self.assertRejected(-1.5, 3600)

    def test_negative_duration(self):
        self.assertRejected(2.0, -60)

    def test_both_negative(self):
        # Two negatives multiply to a positive; must still be rejected.
        self.assertRejected(-2.0, -60)


class TestGranularityLiteral(CostTestBase):
    """(4) granularity is a fixed label, never derived from input."""

    def test_granularity_literal_across_inputs(self):
        for price, duration in ((0.5, 1), (4.0, 7200), (98.32, 86400), (5.0, 0)):
            doc = self.estimate(price, duration)
            self.assertEqual(doc["granularity"], GRANULARITY, f"price={price} duration={duration}")

    def test_granularity_not_parameterizable(self):
        proc = self.run_cost(4.0, 7200, extra=["--granularity", "per_second_exact"])
        if proc.returncode != 0:
            return  # an unknown option is refused: not parameterizable
        doc = json.loads(proc.stdout)
        self.assertEqual(doc["granularity"], GRANULARITY, "--granularity changed the fixed label")


class TestBasis(CostTestBase):
    """(5) basis is a readable string mentioning both inputs."""

    def test_basis_mentions_both_numbers(self):
        for price, duration in ((3.75, 5400), (1.234, 937)):
            doc = self.estimate(price, duration)
            basis = doc["basis"]
            self.assertIsInstance(basis, str)
            self.assertTrue(basis.strip(), "basis is empty")
            self.assertTrue(
                any(s in basis for s in number_spellings(price)),
                f"basis {basis!r} does not mention the price {price}",
            )
            self.assertTrue(
                any(s in basis for s in number_spellings(duration)),
                f"basis {basis!r} does not mention the duration {duration}",
            )


if __name__ == "__main__":
    unittest.main()
