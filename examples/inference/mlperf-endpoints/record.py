#!/usr/bin/env python3
"""Assemble the provisional run record of one MLPerf Endpoints run (#119, phase 1).

Inputs, all produced or supplied by the caller; nothing is re-derived here:

* ``--summary``: the harness's own ``result_summary.json``. Its top-level
  keys are copied verbatim into ``performance``: none is renamed, recomputed
  or filled in, and a key this harness version does not write is simply
  absent.
* ``--meta`` (one or more): JSON objects describing the run, deep-merged in
  the order given (a later file wins on the same key). Together they must
  provide::

      {"run_id": "...",
       "workload": {"concurrency": 4, "num_samples": 32},
       "instance": {"type": "...", "count": 1, "accelerator": "..."},
       "software": {"chart": "...", "image_tag": "...",
                    "model_id": "...", "model_revision": "..."},
       "started_at": "ISO 8601", "ended_at": "ISO 8601"}

  and may provide ``flagged_as`` (for example ``"baseline"``; default null).
  ``run-benchmark.sh`` writes ``run.json`` with the part it knows (run id,
  workload, model id, timestamps); the caller adds the rest.
* ``--cost``: the JSON object ``cost_estimate.py`` prints.
* ``--profile`` (optional): the address of a captured profile trace,
  recorded as given; null when omitted.
* ``--profile-status`` (optional): a JSON object written by
  ``benchmark-job.yaml`` when ``PROFILE=1``, ``{"status": "ok"}`` or
  ``{"status": "failed", "reason": "..."}``. A profiling failure (for
  example the engine's own ``/start_profile`` returning an error) never
  fails the run as a whole (real-hardware finding, 2026-12-02, issue
  #119): ``status: "failed"`` is recorded as
  ``"profile": {"status": "failed", "reason": "..."}`` in the record
  instead of ``--profile``'s own address, so the benchmark's own
  performance/accuracy/cost still produce a record even when the
  profiler did not work. ``status: "ok"`` requires ``--profile`` (the
  trace's own address) to also be given.

The record is one JSON object, written to stdout or ``--out``. Any missing
or malformed required input exits 1 with one message on stderr that names
every problem found.

Only the Python standard library is used.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime
from typing import Any

ISSUE = 119
PHASE = 1

# Fixed by this example: the pinned harness, its mode and its dataset.
# harness_ref names the tag this example targets; benchmark-job.yaml's own
# HARNESS_REF (a commit the tag points to, for an integrity-checkable
# archive URL -- see that file's own comment) is the thing actually
# executed and is not read back here. If the two drift apart (HARNESS_REF
# bumped to a commit past this tag without this constant being bumped to
# match), the run's own harness-source.txt (the archive URL and its sha256,
# written by the Job itself) is the authoritative record of what actually
# ran, not this fixed string.
WORKLOAD_FIXED = {
    "benchmark": "mlperf-endpoints-v1.0",
    "harness": "mlcommons/endpoints",
    "harness_ref": "v1.0.0-launch",
    "mode": "online",
    "load_pattern": "concurrency",
}
DATASET = "tests/assets/datasets/dummy_1k.jsonl"

ACCURACY = "not_measured"

REQUIRED_TOP_LEVEL = (
    "run_id",
    "workload",
    "instance",
    "software",
    "performance",
    "accuracy",
    "cost",
    "started_at",
    "ended_at",
)


class InputError(Exception):
    """The inputs cannot form a record; the message names every problem."""


def load_json_object(path: str, what: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
    except FileNotFoundError:
        raise InputError(f"{what} {path} does not exist") from None
    except OSError as e:
        raise InputError(f"cannot read {what} {path}: {e.strerror}") from None
    except ValueError as e:
        raise InputError(f"{what} {path} is not valid JSON: {e}") from None
    if not isinstance(value, dict):
        raise InputError(f"{what} {path} is not a JSON object")
    return value


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _parse_time(value: str) -> datetime:
    text = value[:-1] + "+00:00" if value.endswith(("Z", "z")) else value
    return datetime.fromisoformat(text)


class Checker:
    """Collects every problem instead of stopping at the first one."""

    def __init__(self) -> None:
        self.problems: list[str] = []

    def string(self, obj: Any, key: str, where: str) -> str | None:
        value = obj.get(key) if isinstance(obj, dict) else None
        if not isinstance(value, str) or not value.strip():
            self.problems.append(f"{where}.{key} is missing or not a non-empty string")
            return None
        return value

    def positive_int(self, obj: Any, key: str, where: str) -> int | None:
        value = obj.get(key) if isinstance(obj, dict) else None
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            self.problems.append(f"{where}.{key} is missing or not an integer of 1 or more")
            return None
        return value

    def section(self, meta: dict, key: str) -> dict:
        value = meta.get(key)
        if not isinstance(value, dict):
            self.problems.append(f"meta.{key} is missing or not an object")
            return {}
        return value

    def timestamp(self, meta: dict, key: str) -> tuple[str | None, datetime | None]:
        text = self.string(meta, key, "meta")
        if text is None:
            return None, None
        try:
            return text, _parse_time(text)
        except ValueError:
            self.problems.append(f"meta.{key} is not an ISO 8601 timestamp: {text!r}")
            return None, None


def build_record(
    meta: dict, summary: dict, cost: dict, profile: str | None, profile_status: dict | None
) -> dict:
    c = Checker()

    run_id = c.string(meta, "run_id", "meta")

    workload_in = c.section(meta, "workload")
    concurrency = c.positive_int(workload_in, "concurrency", "meta.workload")
    num_samples = c.positive_int(workload_in, "num_samples", "meta.workload")

    instance_in = c.section(meta, "instance")
    instance = {
        "type": c.string(instance_in, "type", "meta.instance"),
        "count": c.positive_int(instance_in, "count", "meta.instance"),
        "accelerator": c.string(instance_in, "accelerator", "meta.instance"),
    }

    software_in = c.section(meta, "software")
    software = {
        key: c.string(software_in, key, "meta.software")
        for key in ("chart", "image_tag", "model_id", "model_revision")
    }

    started_text, started = c.timestamp(meta, "started_at")
    ended_text, ended = c.timestamp(meta, "ended_at")
    if started is not None and ended is not None:
        if (started.tzinfo is None) != (ended.tzinfo is None):
            c.problems.append("meta.started_at and meta.ended_at must both have a UTC offset, or neither")
        elif ended < started:
            c.problems.append(f"meta.ended_at ({ended_text}) is before meta.started_at ({started_text})")

    flagged_as = meta.get("flagged_as")
    if flagged_as is not None and (not isinstance(flagged_as, str) or not flagged_as.strip()):
        c.problems.append("meta.flagged_as must be a non-empty string or null")

    # An empty result_summary.json ({}) is not rejected: whatever reason the
    # harness had for writing no metrics (not a 0-sample run specifically --
    # run-benchmark.sh's own NUM_SAMPLES is always 1 or more), performance is
    # copied verbatim below, empty or not. See this module's own docstring.

    for key in ("granularity", "basis"):
        c.string(cost, key, "cost")
    usd = cost.get("estimate_usd")
    if isinstance(usd, bool) or not isinstance(usd, (int, float)) or not math.isfinite(usd) or usd < 0:
        c.problems.append("cost.estimate_usd is missing or not a finite number of zero or more")

    if profile is not None and not profile.strip():
        c.problems.append("--profile is empty")

    profile_value: str | dict | None
    if profile_status is not None:
        status = profile_status.get("status")
        if status == "failed":
            reason = profile_status.get("reason")
            if not isinstance(reason, str) or not reason.strip():
                c.problems.append(
                    "--profile-status says failed but its reason is missing or not a non-empty string"
                )
                profile_value = None
            else:
                profile_value = {"status": "failed", "reason": reason}
            if profile is not None:
                c.problems.append(
                    "--profile-status says failed; --profile (a trace address) must not also be given"
                )
        elif status == "ok":
            if profile is None or not profile.strip():
                c.problems.append("--profile-status says ok but --profile (the trace address) is missing")
                profile_value = None
            else:
                profile_value = profile
        else:
            c.problems.append(f"--profile-status.status must be 'ok' or 'failed': {status!r}")
            profile_value = None
    else:
        profile_value = profile

    if c.problems:
        raise InputError("; ".join(c.problems))

    record = {
        "run_id": run_id,
        "issue": ISSUE,
        "phase": PHASE,
        "workload": {
            **WORKLOAD_FIXED,
            "concurrency": concurrency,
            "dataset": DATASET,
            "num_samples": num_samples,
        },
        "instance": instance,
        "software": software,
        "performance": dict(summary),
        "accuracy": ACCURACY,
        "cost": {
            "granularity": cost["granularity"],
            "estimate_usd": cost["estimate_usd"],
            "basis": cost["basis"],
        },
        "profile": profile_value,
        "flagged_as": flagged_as,
        "started_at": started_text,
        "ended_at": ended_text,
    }
    missing = [k for k in REQUIRED_TOP_LEVEL if record.get(k) is None]
    if missing:
        raise InputError(f"record is missing required keys: {', '.join(missing)}")
    return record


def parse_args(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Assemble the provisional run record of one MLPerf Endpoints run (#119, phase 1).",
    )
    p.add_argument("--summary", required=True, help="The harness's own result_summary.json")
    p.add_argument(
        "--meta",
        required=True,
        action="append",
        help="Run metadata JSON; repeat to deep-merge several files (later wins)",
    )
    p.add_argument("--cost", required=True, help="JSON object printed by cost_estimate.py")
    p.add_argument("--profile", help="Address of a captured profile trace (default: none, recorded as null)")
    p.add_argument(
        "--profile-status",
        help="JSON file benchmark-job.yaml writes when PROFILE=1: "
        '{"status": "ok"} (then --profile is required) or '
        '{"status": "failed", "reason": "..."} (--profile is then recorded as that failure, not an address)',
    )
    p.add_argument("--out", help="Write the record here instead of stdout")
    return p.parse_args(argv)


def main(argv: list[str]) -> int:
    args = parse_args(argv)
    try:
        meta: dict = {}
        for path in args.meta:
            meta = deep_merge(meta, load_json_object(path, "meta file"))
        summary = load_json_object(args.summary, "harness summary")
        cost = load_json_object(args.cost, "cost file")
        profile_status = (
            load_json_object(args.profile_status, "profile-status file")
            if args.profile_status is not None
            else None
        )
        record = build_record(meta, summary, cost, args.profile, profile_status)
    except InputError as e:
        print(f"record.py: {e}", file=sys.stderr)
        return 1
    if record["profile"] is not None and record["flagged_as"] is None:
        print(
            "record.py: warning: a profile is recorded but flagged_as is null; "
            "a profile is meant to be captured only on a run flagged before it starts",
            file=sys.stderr,
        )
    text = json.dumps(record, indent=2) + "\n"
    if args.out is None:
        sys.stdout.write(text)
        return 0
    try:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        print(f"record.py: cannot write {args.out}: {e.strerror}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
