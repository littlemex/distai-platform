"""Black-box tests for record.py, derived from the Issue #119 Phase 1
specification only.

Run with the standard library alone:

    python3 -m unittest discover -s examples/inference/mlperf-endpoints/tests -p 'test_*.py'

Every test runs record.py as a subprocess. The specification names three
inputs: (a) the harness's own result_summary.json, (b) --meta PATH with the
caller-supplied fields, (c) optionally --profile ADDRESS, plus --out PATH
(stdout when absent). It does not name how (a) is passed. summary_args()
below reads record.py --help once: if the help names an option containing
"summary" or "result" (for example --result-summary), the file is passed
through it; otherwise it is passed as the one positional argument. If the
specification later fixes the form, narrow summary_args() to it.

The specification does not list which keys --meta carries. The fixtures
put every required input that is not a fixed literal in --meta: run_id,
started_at, ended_at, workload, instance and software. performance comes
from (a); accuracy, issue and phase are fixed literals; profile and
flagged_as default to null.

record.py's actual CLI takes cost through its own required --cost PATH
(the JSON cost_estimate.py prints), not a key inside --meta -- meta.cost
is accepted but silently ignored. run_record() below passes cost through
--cost accordingly; see its own docstring.
"""

import datetime
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
RECORD_PY = os.path.join(os.path.dirname(HERE), "record.py")

TOP_LEVEL_KEYS = {
    "run_id",
    "issue",
    "phase",
    "workload",
    "instance",
    "software",
    "performance",
    "accuracy",
    "cost",
    "profile",
    "flagged_as",
    "started_at",
    "ended_at",
}

PERFORMANCE = {"ttft_p50_ms": 12.3, "ttft_p90_ms": 40.1, "throughput_tps": 88.0}


def make_meta():
    """A well-formed --meta document (a fresh copy per call)."""
    return {
        "run_id": "test-run-0001",
        "workload": {
            "benchmark": "mlperf-endpoints-v1.0",
            "harness": "mlcommons/endpoints",
            "harness_ref": "v1.0.0-launch",
            "mode": "online",
            "load_pattern": "concurrency",
            "concurrency": 4,
            "dataset": "tests/assets/datasets/dummy_1k.jsonl",
            "num_samples": 32,
        },
        "instance": {"type": "test-instance-type", "count": 1, "accelerator": "test-accelerator"},
        "software": {
            "chart": "examples/inference/vllm/agg-baseline",
            "image_tag": "test-image-tag",
            "model_id": "test-org/test-model",
            "model_revision": "0123456789abcdef",
        },
        "cost": {
            "granularity": "cell_day_coarse_estimate",
            "estimate_usd": 0.125,
            "basis": "test basis: 0.5 USD/h for 900 s",
        },
        "started_at": "2026-11-29T01:02:03+00:00",
        "ended_at": "2026-11-29T01:17:03+00:00",
    }


def parse_iso(value):
    """datetime from an ISO 8601 string; accepts a trailing Z on Python 3.9."""
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    return datetime.datetime.fromisoformat(value)


_SUMMARY_ARGS = None


def summary_args(path):
    """The argv fragment that passes result_summary.json (module docstring)."""
    global _SUMMARY_ARGS
    if _SUMMARY_ARGS is None:
        proc = subprocess.run(
            [sys.executable, RECORD_PY, "--help"],
            capture_output=True, text=True, timeout=60,
        )
        opts = re.findall(r"--[A-Za-z0-9][A-Za-z0-9_-]*", proc.stdout + proc.stderr)
        named = sorted({o for o in opts if "summary" in o.lower() or "result" in o.lower()})
        _SUMMARY_ARGS = named[0] if named else ""
    return [_SUMMARY_ARGS, path] if _SUMMARY_ARGS else [path]


class RecordTestBase(unittest.TestCase):
    def setUp(self):
        self.assertTrue(
            os.path.isfile(RECORD_PY),
            f"record.py not found at {RECORD_PY} (specification path "
            "examples/inference/mlperf-endpoints/record.py)",
        )
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.out_path = os.path.join(self.tmp, "record.json")

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    # record.py takes cost as its own required --cost PATH (the JSON
    # cost_estimate.py prints), not a key inside --meta -- meta.cost is
    # accepted but silently ignored (single-responsibility: the file that
    # computes a cost is not the same file that describes the run). These
    # tests pass cost through --cost explicitly instead of through
    # meta.json; see the module docstring above.
    _NO_COST = object()

    def run_record(self, summary_text=None, meta=None, profile=None, out=True,
                   summary_path=None, cost=_NO_COST, profile_status=None):
        """Run record.py; returns (CompletedProcess, parsed record or None).

        summary_text None with summary_path None passes a path that does not
        exist. out=False writes to stdout and parses stdout instead.
        cost=_NO_COST (default) takes meta["cost"] (or make_meta()'s) and
        passes it through --cost; cost=None omits --cost entirely (to test
        that it is actually required); any other value is written verbatim
        as the --cost file's content.
        profile_status=None (default) omits --profile-status entirely;
        any other value (a dict) is written verbatim as the
        --profile-status file's own content.
        """
        if summary_path is None:
            summary_path = os.path.join(self.tmp, "result_summary.json")
            if summary_text is not None:
                self.write("result_summary.json", summary_text)
        meta_doc = make_meta() if meta is None else meta
        meta_path = self.write("meta.json", json.dumps(meta_doc))
        argv = [sys.executable, RECORD_PY] + summary_args(summary_path) + ["--meta", meta_path]
        if cost is not self._NO_COST:
            if cost is not None:
                cost_path = self.write("cost.json", json.dumps(cost))
                argv += ["--cost", cost_path]
            # cost is None: --cost is omitted entirely.
        else:
            cost_doc = meta_doc.get("cost", make_meta()["cost"])
            cost_path = self.write("cost.json", json.dumps(cost_doc))
            argv += ["--cost", cost_path]
        if profile is not None:
            argv += ["--profile", profile]
        if profile_status is not None:
            profile_status_path = self.write("profile-status.json", json.dumps(profile_status))
            argv += ["--profile-status", profile_status_path]
        if out:
            argv += ["--out", self.out_path]
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        doc = None
        if proc.returncode == 0:
            if out:
                if os.path.isfile(self.out_path):
                    with open(self.out_path, encoding="utf-8") as f:
                        doc = json.load(f)
            else:
                doc = json.loads(proc.stdout)
        return proc, doc

    def record(self, summary=None, meta=None, **kw):
        """Run on well-formed input and check the invariant shape."""
        text = json.dumps(PERFORMANCE if summary is None else summary)
        proc, doc = self.run_record(text, meta, **kw)
        self.assertEqual(
            proc.returncode, 0,
            f"record.py exited {proc.returncode} on a well-formed input\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )
        self.assertIsNotNone(doc, "record.py exited 0 but wrote no --out file")
        self.assertIsInstance(doc, dict, "the record must be one JSON object")
        self.assertEqual(set(doc), TOP_LEVEL_KEYS, "top-level keys differ from the specification")
        return doc

    def assertRefused(self, proc, what, names):
        """Non-zero exit, no --out file, and the message names the input."""
        self.assertNotEqual(
            proc.returncode, 0,
            f"{what}: expected a non-zero exit, got 0\nstdout:\n{proc.stdout}",
        )
        self.assertFalse(
            os.path.exists(self.out_path),
            f"{what}: --out must not be written when a required input is missing",
        )
        message = (proc.stdout + proc.stderr).lower()
        self.assertTrue(
            any(n.lower() in message for n in names),
            f"{what}: the error message names none of {names}\n"
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}",
        )


class TestHappyPath(RecordTestBase):
    """(1) well-formed inputs produce the full record."""

    def test_all_top_level_keys_present(self):
        self.record()

    def test_accuracy_is_the_literal_not_measured(self):
        doc = self.record()
        self.assertIsInstance(doc["accuracy"], str)
        self.assertEqual(doc["accuracy"], "not_measured")

    def test_performance_copied_verbatim(self):
        doc = self.record()
        self.assertIsInstance(doc["performance"], dict)
        self.assertEqual(doc["performance"], PERFORMANCE)

    def test_performance_copies_arbitrary_and_nested_keys(self):
        summary = {
            "some_metric_the_spec_never_named": 1,
            "nested": {"p50": 1.5, "p99": [1, 2, 3]},
            "label": "text value",
            "zero_value": 0,
            "null_value": None,
        }
        doc = self.record(summary=summary)
        self.assertEqual(doc["performance"], summary)

    def test_profile_and_flagged_as_null_without_profile(self):
        doc = self.record()
        self.assertIn("profile", doc)
        self.assertIsNone(doc["profile"])
        self.assertIn("flagged_as", doc)
        self.assertIsNone(doc["flagged_as"])

    def test_caller_supplied_fields_carried_through(self):
        meta = make_meta()
        doc = self.record(meta=meta)
        self.assertEqual(doc["run_id"], meta["run_id"])
        for key in ("workload", "instance", "software", "cost"):
            self.assertEqual(doc[key], meta[key], f"{key} differs from the --meta input")

    def test_timestamps_are_iso8601_and_unchanged_instants(self):
        meta = make_meta()
        doc = self.record(meta=meta)
        for key in ("started_at", "ended_at"):
            self.assertIsInstance(doc[key], str, f"{key} must be a string")
            try:
                got = parse_iso(doc[key])
            except ValueError:
                self.fail(f"{key}={doc[key]!r} is not an ISO 8601 timestamp")
            self.assertEqual(got, parse_iso(meta[key]), f"{key} is a different instant than the input")

    def test_stdout_when_no_out_given(self):
        proc, doc = self.run_record(json.dumps(PERFORMANCE), out=False)
        self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}")
        self.assertIsInstance(doc, dict)
        self.assertEqual(set(doc), TOP_LEVEL_KEYS)
        self.assertEqual(doc["performance"], PERFORMANCE)


class TestProfile(RecordTestBase):
    """(2) --profile ADDRESS is reflected in the record."""

    def test_profile_reflects_the_address(self):
        address = "s3://example-bucket/profiles/test-run-0001/"
        doc = self.record(profile=address)
        self.assertIsNotNone(doc["profile"], "profile must be non-null when --profile is given")
        self.assertIn(
            address, json.dumps(doc["profile"]),
            "the --profile address does not appear in the profile field",
        )

    def test_profile_with_flagged_as_baseline_no_warning(self):
        """A run flagged before it starts (meta.flagged_as) with --profile given
        is the documented, unremarkable case (#118's own design): both fields
        land in the record and nothing about this combination is refused."""
        address = "results-test-run-0001/profile"
        meta = make_meta()
        meta["flagged_as"] = "baseline"
        proc, doc = self.run_record(json.dumps(PERFORMANCE), meta, profile=address)
        self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}")
        self.assertEqual(doc["flagged_as"], "baseline")
        self.assertIn(address, json.dumps(doc["profile"]))


class TestProfileStatus(RecordTestBase):
    """(2b) --profile-status (#119 real-hardware finding, 2026-12-02): a
    profiling failure is recorded as data, never a reason the run itself
    has no record."""

    def test_ok_status_requires_profile_address(self):
        proc, _doc = self.run_record(json.dumps(PERFORMANCE), profile_status={"status": "ok"})
        self.assertNotEqual(proc.returncode, 0, "status: ok with no --profile address must be refused")
        self.assertIn("profile", (proc.stdout + proc.stderr).lower())

    def test_ok_status_with_profile_address(self):
        address = "results-test-run-0001/profile"
        doc = self.record(profile=address, profile_status={"status": "ok"})
        self.assertEqual(doc["profile"], address)

    def test_failed_status_becomes_a_structured_profile_value(self):
        doc = self.record(profile_status={"status": "failed", "reason": "POST start_profile failed: HTTP 404"})
        self.assertEqual(
            doc["profile"],
            {"status": "failed", "reason": "POST start_profile failed: HTTP 404"},
        )

    def test_failed_status_does_not_fail_the_record(self):
        """The whole point of this change: a benchmark that ran to completion
        still produces a full record (performance/cost/etc.) even though its
        profiler failed."""
        doc = self.record(profile_status={"status": "failed", "reason": "HTTP 404"})
        self.assertEqual(set(doc), TOP_LEVEL_KEYS)
        self.assertEqual(doc["performance"], PERFORMANCE)

    def test_failed_status_rejects_a_profile_address_too(self):
        proc, _doc = self.run_record(
            json.dumps(PERFORMANCE), profile="some/address",
            profile_status={"status": "failed", "reason": "HTTP 404"},
        )
        self.assertNotEqual(proc.returncode, 0, "failed + an address together is a contradiction, must be refused")

    def test_failed_status_without_reason_is_refused(self):
        proc, _doc = self.run_record(json.dumps(PERFORMANCE), profile_status={"status": "failed"})
        self.assertNotEqual(proc.returncode, 0, "status: failed with no reason must be refused")
        self.assertIn("reason", (proc.stdout + proc.stderr).lower())

    def test_unknown_status_value_is_refused(self):
        proc, _doc = self.run_record(json.dumps(PERFORMANCE), profile_status={"status": "pending"})
        self.assertNotEqual(proc.returncode, 0, "an unrecognized status value must be refused, not silently accepted")

    def test_no_profile_status_file_keeps_old_string_behavior(self):
        """Backward compatibility: PROFILE=0 never writes profile-status.json
        at all, and --profile given alone (no --profile-status) must still
        work exactly as before this change."""
        address = "results-test-run-0001/profile"
        doc = self.record(profile=address)
        self.assertEqual(doc["profile"], address)


class TestMultipleMetaFiles(RecordTestBase):
    """--meta is repeatable; a later file wins on a key both files set."""

    def test_later_meta_file_wins(self):
        base = make_meta()
        base["run_id"] = "from-first-file"
        override = {"run_id": "from-second-file"}
        base_path = self.write("meta-base.json", json.dumps(base))
        override_path = self.write("meta-override.json", json.dumps(override))
        summary_path = self.write("result_summary.json", json.dumps(PERFORMANCE))
        cost_path = self.write("cost.json", json.dumps(base["cost"]))
        argv = (
            [sys.executable, RECORD_PY]
            + summary_args(summary_path)
            + ["--meta", base_path, "--meta", override_path, "--cost", cost_path, "--out", self.out_path]
        )
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
        with open(self.out_path, encoding="utf-8") as f:
            doc = json.load(f)
        self.assertEqual(doc["run_id"], "from-second-file", "the later --meta file must win on run_id")
        # A key only the first file set (not overridden by the second) must survive the merge.
        self.assertEqual(doc["software"]["model_id"], base["software"]["model_id"])


class TestZuluTimestamps(RecordTestBase):
    """A 'Z'-suffixed UTC timestamp (what run-benchmark.sh's own started_at/
    ended_at files actually contain) is accepted, not only a '+00:00' one."""

    def test_z_suffix_timestamps_accepted(self):
        meta = make_meta()
        meta["started_at"] = "2026-11-29T01:02:03Z"
        meta["ended_at"] = "2026-11-29T01:17:03Z"
        doc = self.record(meta=meta)
        self.assertEqual(parse_iso(doc["started_at"]), parse_iso(meta["started_at"]))
        self.assertEqual(parse_iso(doc["ended_at"]), parse_iso(meta["ended_at"]))


class TestMissingRequiredInput(RecordTestBase):
    """(3) and (6) a missing required input is refused, not defaulted."""

    def assertMetaKeyRefused(self, key):
        meta = make_meta()
        del meta[key]
        proc, _ = self.run_record(json.dumps(PERFORMANCE), meta)
        self.assertRefused(proc, f"--meta without {key}", [key])

    def test_missing_run_id(self):
        self.assertMetaKeyRefused("run_id")

    def test_missing_started_at(self):
        self.assertMetaKeyRefused("started_at")

    def test_missing_ended_at(self):
        self.assertMetaKeyRefused("ended_at")

    def test_missing_instance_not_emitted_as_empty(self):
        self.assertMetaKeyRefused("instance")

    def test_missing_workload(self):
        self.assertMetaKeyRefused("workload")

    def test_missing_software(self):
        self.assertMetaKeyRefused("software")

    def test_missing_cost_not_emitted_as_zero(self):
        # cost flows through --cost, not --meta (see run_record's docstring
        # above); omitting --cost entirely is the real "missing" case.
        proc, _ = self.run_record(json.dumps(PERFORMANCE), cost=None)
        self.assertRefused(proc, "--cost omitted", ["cost"])

    def test_performance_file_absent(self):
        proc, _ = self.run_record(summary_text=None)
        self.assertRefused(
            proc, "result_summary.json absent",
            ["performance", "result_summary", "summary", "no such file", "not found"],
        )

    def test_performance_file_empty(self):
        proc, _ = self.run_record(summary_text="")
        self.assertRefused(
            proc, "result_summary.json is a 0-byte file",
            ["performance", "result_summary", "summary", "empty", "json"],
        )


class TestEmptyPerformance(RecordTestBase):
    """(4) an empty result_summary.json object is a valid 0-sample run."""

    def test_empty_object_is_not_an_error(self):
        doc = self.record(summary={})
        self.assertEqual(doc["performance"], {})
        self.assertEqual(doc["accuracy"], "not_measured")


class TestLiterals(RecordTestBase):
    """(5) valid JSON; issue and phase are the integers 119 and 1."""

    def test_out_file_is_stdlib_json(self):
        proc, _ = self.run_record(json.dumps(PERFORMANCE))
        self.assertEqual(proc.returncode, 0, f"stderr:\n{proc.stderr}")
        with open(self.out_path, encoding="utf-8") as f:
            text = f.read()
        try:
            json.loads(text)
        except ValueError as e:
            self.fail(f"--out is not valid JSON: {e}")

    def test_issue_and_phase_are_integers(self):
        doc = self.record()
        for key, want in (("issue", 119), ("phase", 1)):
            self.assertIs(type(doc[key]), int, f"{key} must be a JSON integer, got {doc[key]!r}")
            self.assertEqual(doc[key], want)

    def test_meta_cannot_override_fixed_literals(self):
        meta = make_meta()
        meta.update({"issue": "999", "phase": 7, "accuracy": 0.5})
        proc, doc = self.run_record(json.dumps(PERFORMANCE), meta)
        if proc.returncode != 0:
            return  # rejecting unknown/fixed keys in --meta is also acceptable
        self.assertEqual(doc["issue"], 119)
        self.assertEqual(doc["phase"], 1)
        self.assertEqual(doc["accuracy"], "not_measured")


if __name__ == "__main__":
    unittest.main()
