#!/usr/bin/env python3
"""Coarse cost estimate for one benchmark run: hourly price x wall-clock time.

Given an instance type's on-demand hourly price in USD (passed in by the
caller; this script never fetches or hardcodes pricing), the number of
instances, and the run's wall-clock duration, prints the ``cost`` object of
the run record (see README.md):

    {"granularity": "cell_day_coarse_estimate",
     "estimate_usd": <float>,
     "basis": "<how the number was computed>"}

The duration is either ``--duration-seconds`` or the span between
``--started-at`` and ``--ended-at`` (ISO 8601). The estimate ignores
everything that is not the serving instances' own price over the run's own
wall-clock time (idle time before and after, storage, data transfer,
Savings Plans, Spot discounts); that is what "coarse" means here.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime

GRANULARITY = "cell_day_coarse_estimate"


class InputError(Exception):
    """The inputs cannot produce an estimate; the message names the problem."""


def parse_iso8601(value: str, what: str) -> datetime:
    """Parse an ISO 8601 timestamp; a trailing ``Z`` means UTC."""
    if not isinstance(value, str) or not value:
        raise InputError(f"{what} is not an ISO 8601 string: {value!r}")
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        raise InputError(f"{what} is not an ISO 8601 timestamp: {value!r}") from None


def duration_between(started_at: str, ended_at: str) -> float:
    """Seconds from ``started_at`` to ``ended_at``; both must carry, or both omit, a UTC offset."""
    start = parse_iso8601(started_at, "started_at")
    end = parse_iso8601(ended_at, "ended_at")
    if (start.tzinfo is None) != (end.tzinfo is None):
        raise InputError("started_at and ended_at must both have a UTC offset, or neither")
    seconds = (end - start).total_seconds()
    if seconds < 0:
        raise InputError(f"ended_at ({ended_at}) is before started_at ({started_at})")
    return seconds


def _positive(value: float, what: str, allow_zero: bool) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputError(f"{what} is not a number: {value!r}")
    if not math.isfinite(value):
        raise InputError(f"{what} is not finite: {value!r}")
    if value < 0 or (value == 0 and not allow_zero):
        bound = "zero or more" if allow_zero else "greater than zero"
        raise InputError(f"{what} must be {bound}: {value!r}")
    return float(value)


def estimate(hourly_usd: float, duration_seconds: float, instance_count: int = 1) -> dict:
    """Return the run record's ``cost`` object for the given inputs."""
    hourly = _positive(hourly_usd, "hourly price", allow_zero=False)
    seconds = _positive(duration_seconds, "duration", allow_zero=True)
    if isinstance(instance_count, bool) or not isinstance(instance_count, int) or instance_count < 1:
        raise InputError(f"instance count must be an integer of 1 or more: {instance_count!r}")
    usd = hourly * instance_count * seconds / 3600.0
    return {
        "granularity": GRANULARITY,
        "estimate_usd": round(usd, 6),
        "basis": (
            f"on-demand hourly price {hourly:g} USD (caller-supplied, not fetched) "
            f"x {instance_count} instance(s) x {seconds:g} s wall-clock run duration; "
            "excludes idle time, storage, data transfer and any discount"
        ),
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Coarse cost estimate: on-demand hourly price x wall-clock run duration.",
    )
    p.add_argument("--hourly-usd", type=float, required=True, help="On-demand price of one instance, USD per hour")
    p.add_argument("--instance-count", type=int, default=1, help="Instances the run used (default 1)")
    p.add_argument("--duration-seconds", type=float, help="Wall-clock run duration in seconds")
    p.add_argument("--started-at", help="Run start, ISO 8601 (with --ended-at, instead of --duration-seconds)")
    p.add_argument("--ended-at", help="Run end, ISO 8601")
    p.add_argument("--out", help="Write the JSON here instead of stdout")
    args = p.parse_args(argv)
    by_span = args.started_at is not None or args.ended_at is not None
    if args.duration_seconds is not None and by_span:
        p.error("give either --duration-seconds or --started-at/--ended-at, not both")
    if args.duration_seconds is None and not by_span:
        p.error("give --duration-seconds, or both --started-at and --ended-at")
    if by_span and (args.started_at is None or args.ended_at is None):
        p.error("--started-at and --ended-at go together")
    return args


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        if args.duration_seconds is not None:
            seconds = args.duration_seconds
        else:
            seconds = duration_between(args.started_at, args.ended_at)
        result = estimate(args.hourly_usd, seconds, args.instance_count)
    except InputError as e:
        print(f"cost_estimate.py: {e}", file=sys.stderr)
        return 1
    text = json.dumps(result, indent=2) + "\n"
    if args.out is None:
        sys.stdout.write(text)
        return 0
    try:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        print(f"cost_estimate.py: cannot write {args.out}: {e.strerror}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
