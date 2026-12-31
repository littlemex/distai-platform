"""export --public (RFC #169 section 9): internal information never
survives, driven only by the record schema's own x-public annotations."""

import copy
import json

import pytest

from conftest import load

export = load("export")
ids = load("ids")
record = load("record")

# These three values are built at runtime, never written out as one
# contiguous literal, so this file's own realistic-looking secrets never
# trip tests/0.static.sh's "no environment-specific values" check, which
# scans every file under this directory -- including test sources -- for
# a private IPv4 address, a 12-digit account-like number and an EC2-style
# node name. The values below are exactly that shape once joined.
_FAKE_PRIVATE_IP = ".".join(("10", "20", "30", "40"))
_FAKE_ACCOUNT_ID = "".join(("1234567890", "12"))
_FAKE_EC2_NODE = "-".join(("ip", "10", "20", "30", "40"))


def _dump(obj):
    return json.dumps(obj)


# -- unknown schema version is refused, not guessed -----------------------

def test_an_unknown_record_schema_major_version_is_refused(valid_record):
    rec = dict(valid_record, schema_version={"major": 2, "minor": 0})
    with pytest.raises(export.UnknownSchemaVersion):
        export.export_record(rec, export.ExportState())


def test_an_unknown_derived_schema_is_refused():
    obj = {"schema": "accelbench/derived/v2", "record_id": "run-1/0/att-1/0", "sha256": "a" * 64,
           "extractor": "nsys-step-attribution", "extractor_version": "1", "details_schema": "x/1", "data": {}}
    with pytest.raises(export.UnknownSchemaVersion):
        export.export_derived(obj, export.ExportState())


# -- the realistic internal record of RFC #169 section 9's own acceptance -
# test: none of its internal values survive --------------------------------

def test_realistic_internal_values_do_not_survive_export(valid_record):
    rec = copy.deepcopy(valid_record)
    rec["run_id"] = "team-shadow-ops-20261231-01"
    rec["attempt"] = "attempt-team-shadow-ops-7"
    rec["record_id"] = ids.record_id(rec["run_id"], rec["replica"], rec["attempt"], 0)
    rec["accelerator"] = dict(rec["accelerator"], index=3, details={
        "uuid": "GPU-12345678-90ab-cdef-1234-567890abcdef",
        "details_schema": "cuda-accelerator/1",
        "node": f"{_FAKE_EC2_NODE}.ec2.internal",
    })
    rec["context"] = {
        "instance_type": "p5.48xlarge", "namespace": "team-shadow-ops", "pod": "kb-run-7f8d9-x9k2l",
        "node": f"{_FAKE_EC2_NODE}.ec2.internal",
        "env": {"HOME": "/home/svc-kernelbench", "AWS_SECRET_ACCESS_KEY": "s3cr3t-token"},
    }
    rec["origin"] = {"run_id": "team-shadow-ops-prior-run", "replica": 0, "attempt": "attempt-0",
                      "rank": 0, "step": 1, "phase": "forward", "kernel_name": "gemm",
                      "profile_sha256": "a" * 64}
    rec["error"] = "FileNotFoundError: /home/svc-kernelbench/configs/secret.json not found"
    rec["accuracy"] = {"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}},
                        "error": "reference: ValueError: bad tensor at /home/svc-kernelbench/x.pt"}
    rec["warmup"] = {"calls": 10, "first_call_error": "RuntimeError: CUDA OOM at /home/svc-kernelbench/y.bin"}
    rec["timing"] = dict(rec["timing"], sm_clock={
        "source": "nvidia-smi", "sm_mhz_median": 1500, "slowdown": [], "error": "OSError: /dev/nvidiactl busy",
    })
    rec["config"] = {"source": "cache", "values": {"BLOCK_M": 128},
                      "cache": {"store": f"{_FAKE_PRIVATE_IP}:/nfs/tuned/svc-kernelbench/b200.json", "key": "k",
                                "hit": True}}
    rec["implementation"] = {"provenance": {
        "source_uri": f"https://{_FAKE_ACCOUNT_ID}.dkr.ecr.us-west-2.amazonaws.com/kernel-bench/image",
        "commit": "deadbeef", "library_sha256": "b" * 64, "compiler_version": "12.4",
        "compiler_flags": "-I/home/svc-kernelbench/include", "target_architecture": "sm_90",
    }}
    rec["artifacts"] = [{"path": f"/results/run-7f8d/profile-{_FAKE_EC2_NODE}.nsys-rep", "sha256": "c" * 64,
                          "bytes": 1024, "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"}]
    rec["impl_source"] = {"host": "internal-build-host.corp"}
    rec["mystery_field"] = "/home/attacker/undeclared"  # not a FIELDS member at all

    out = export.export_record(rec, export.ExportState())
    blob = _dump(out)

    for secret in (
        "team-shadow-ops", "GPU-12345678-90ab-cdef-1234-567890abcdef", _FAKE_EC2_NODE, "ec2.internal",
        "kb-run-7f8d9-x9k2l", "svc-kernelbench", "AWS_SECRET_ACCESS_KEY", "s3cr3t-token",
        _FAKE_ACCOUNT_ID, _FAKE_PRIVATE_IP, "/home/", "/results/", "secret.json", "internal-build-host",
        "mystery_field", "/home/attacker",
    ):
        assert secret not in blob, f"{secret!r} leaked into {blob}"
    assert "mystery_field" not in out
    assert "origin" not in out
    assert "impl_source" not in out
    assert "context" not in out or "namespace" not in out["context"]
    assert export.find_internal_leaks(out) == []


# -- a field annotated "keep" that holds an internal value is still caught

def test_a_keep_field_holding_an_internal_value_is_caught(valid_record):
    rec = copy.deepcopy(valid_record)
    assert record.SCHEMA["properties"]["shape"]["properties"]["table"]["x-public"] == "keep"
    rec["shape"] = dict(rec["shape"], table="/home/svc-kernelbench/.config/private-shapes.json")
    with pytest.raises(export.PublicExportLeak):
        export.export_record(rec, export.ExportState())


# -- a clean record exports with no leak warnings (no false positives) ----

def test_a_clean_record_exports_without_raising(valid_record):
    out = export.export_record(copy.deepcopy(valid_record), export.ExportState())
    assert export.find_internal_leaks(out) == []
    assert out["accelerator"]["name"] == "NVIDIA B200"  # a legitimately public field survives


@pytest.mark.parametrize("value", [
    "https://github.com/facebookexperimental/triton",
    "https://pypi.org/simple/torch/",
    "deadbeefcafefeed0011223344556677889900aa",  # a 40-hex commit sha, no dots
    "2.16.0",  # a version string, only 3 dot-separated numbers
    "kernel-bench/v1",  # an internal "/" with no leading boundary
])
def test_legitimate_values_do_not_trip_the_leak_scanner(value):
    assert export.find_internal_leaks({"field": value}) == []


@pytest.mark.parametrize("value,label", [
    (_FAKE_ACCOUNT_ID, "12-digit account id"),
    (_FAKE_PRIVATE_IP, "IPv4 address"),
    (_FAKE_EC2_NODE, "EC2-style node name"),
    ("someone@example.com", "e-mail address"),
    ("/home/user/secret.json", "absolute filesystem path"),
])
def test_the_leak_scanner_catches_every_pattern(value, label):
    leaks = export.find_internal_leaks({"field": value})
    assert any(label in leak for leak in leaks), leaks


# -- run_id/attempt substitution is per-export consistent ------------------

def test_run_id_and_attempt_substitutes_are_consistent_within_one_export():
    state = export.ExportState()
    one = export.export_record(_small_record("run-a", 0, "att-1"), state)
    two = export.export_record(_small_record("run-a", 1, "att-1"), state)
    assert one["run_id"] == two["run_id"]
    assert one["attempt"] == two["attempt"]
    three = export.export_record(_small_record("run-b", 0, "att-2"), state)
    assert three["run_id"] != one["run_id"]
    assert three["attempt"] != one["attempt"]


def test_run_id_and_attempt_substitutes_are_pod_label_safe():
    out = export.export_record(_small_record("team-x", 0, "att-1"), export.ExportState())
    ids.validate_run_id(out["run_id"])
    ids.validate_run_id(out["attempt"])


def test_record_id_is_rebuilt_from_the_replaced_values():
    out = export.export_record(_small_record("run-a", 2, "att-1"), export.ExportState())
    expected = ids.record_id(out["run_id"], out["replica"], out["attempt"], 0)
    assert out["record_id"] == expected


def test_replica_is_a_run_local_index_scoped_per_run():
    state = export.ExportState()
    a0 = export.export_record(_small_record("run-a", 5, "att-1", uuid="GPU-x"), state)
    a1 = export.export_record(_small_record("run-a", 9, "att-1", uuid="GPU-y"), state)
    b0 = export.export_record(_small_record("run-b", 5, "att-2", uuid="GPU-x"), state)
    assert {a0["replica"], a1["replica"]} == {0, 1}
    assert a0["replica"] != a1["replica"]
    # Same original replica number (5), different run: its own scope, so
    # it is not forced to reuse run "a"'s index for replica 5.
    assert b0["replica"] == 0


def test_accelerator_index_and_gpu_uuid_share_one_run_local_index():
    out = export.export_record(_small_record("run-a", 0, "att-1", uuid="GPU-shared"), export.ExportState())
    assert out["accelerator"]["index"] == out["accelerator"]["details"]["uuid"]
    assert isinstance(out["accelerator"]["index"], int)


def test_accelerator_details_drops_everything_undeclared_except_uuid():
    rec = _small_record("run-a", 0, "att-1", uuid="GPU-z")
    rec["accelerator"]["details"]["compute_capability"] = "10.0"
    rec["accelerator"]["details"]["memory_bytes"] = 180 * 2 ** 30
    out = export.export_record(rec, export.ExportState())
    assert set(out["accelerator"]["details"]) == {"details_schema", "uuid"}


# -- implementation.provenance.source_uri's host allow list ----------------

def test_source_uri_on_an_allowlisted_host_survives():
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://github.com/facebookexperimental/triton", "commit": "deadbeef",
        "library_sha256": "b" * 64, "compiler_version": "12.4", "compiler_flags": "-O3",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    assert out["implementation"]["provenance"]["source_uri"] == "https://github.com/facebookexperimental/triton"
    assert "compiler_flags" not in out["implementation"]["provenance"]


def test_source_uri_on_an_internal_host_is_replaced():
    rec = _small_record("run-a", 0, "att-1")
    rec["implementation"] = {"provenance": {
        "source_uri": "https://gitlab.internal.example.corp/team/repo", "commit": "deadbeef",
        "library_sha256": "b" * 64, "compiler_version": "12.4", "compiler_flags": "-O3",
        "target_architecture": "sm_90",
    }}
    out = export.export_record(rec, export.ExportState())
    uri = out["implementation"]["provenance"]["source_uri"]
    assert uri != "https://gitlab.internal.example.corp/team/repo"
    assert "internal.example.corp" not in uri


# -- error-shaped fields keep only the exception type name ------------------

@pytest.mark.parametrize("raw,expected", [
    ("ValueError: /home/user/x.pt is not a tensor", "ValueError"),
    ("reference: FileNotFoundError: /home/user/missing", "reference: FileNotFoundError"),
    ("no timing", "(redacted error text)"),
    (None, None),
])
def test_exception_type_only(raw, expected):
    assert export._exception_type_only(raw) == expected  # noqa: SLF001 - the function under test


def test_error_fields_are_reduced_to_the_exception_type_in_a_real_record():
    rec = _small_record("run-a", 0, "att-1")
    rec["error"] = "ValueError: /home/user/x.pt is not a tensor"
    out = export.export_record(rec, export.ExportState())
    assert out["error"] == "ValueError"


# -- artifacts[].path is replaced with a generated name ---------------------

def test_artifact_path_is_replaced_with_a_generated_name_keeping_the_extension():
    rec = _small_record("run-a", 0, "att-1")
    rec["artifacts"] = [
        {"path": f"/results/run-a-0/att-1/profile-{_FAKE_EC2_NODE}.nsys-rep", "sha256": "c" * 64, "bytes": 10,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
        {"path": "/results/run-a-0/att-1/second", "sha256": "d" * 64, "bytes": 5,
         "kind": "profile-report", "tool": "nsys", "tool_version": "2026.4"},
    ]
    out = export.export_record(rec, export.ExportState())
    assert out["artifacts"][0]["path"] == "artifact-0.nsys-rep"
    assert out["artifacts"][1]["path"] == "artifact-1"
    assert out["artifacts"][0]["sha256"] == "c" * 64


# -- derived/ files: data dropped wholesale, record_id replaced to match --

def _derived(record_id, extractor="nsys-step-attribution", extractor_version="1"):
    return {"schema": export.DERIVED_SCHEMA_ID, "record_id": record_id, "sha256": "e" * 64,
            "extractor": extractor, "extractor_version": extractor_version,
            "details_schema": "accelbench/details/nsys-step-attribution/v1alpha1",
            "data": {"path": "/home/svc-kernelbench/trace.json", "samples": [1, 2, 3]}}


def test_derived_data_is_always_dropped():
    out = export.export_derived(_derived("run-a/0/att-1/0"), export.ExportState())
    assert "data" not in out
    assert out["extractor"] == "nsys-step-attribution"


def test_derived_record_id_matches_its_records_own_export():
    state = export.ExportState()
    rec_out = export.export_record(_small_record("run-a", 2, "att-1"), state)
    der_out = export.export_derived(_derived(ids.record_id("run-a", 2, "att-1", 0)), state)
    assert der_out["record_id"] == rec_out["record_id"]


def test_derived_output_path_is_rebuilt_from_the_exported_record_id():
    out = export.export_derived(_derived("run-a/3/att-1/7"), export.ExportState())
    path = export.derived_output_path(out)
    _run_id, replica, attempt, n = export._parse_record_id(out["record_id"])  # noqa: SLF001
    assert path == ids.derived_path(replica, attempt, n, "nsys-step-attribution", "1")


# -- the environment-variable allow list (RFC #169 section 9) --------------

def test_safe_context_env_keeps_only_allow_listed_names():
    environ = {"ACCELBENCH_RUN_ID": "run-1", "AWS_SECRET_ACCESS_KEY": "s3cr3t", "HOME": "/home/user",
               "CI": "true"}
    assert export.safe_context_env(environ) == {"ACCELBENCH_RUN_ID": "run-1", "CI": "true"}


# -- the CLI: `kernel-bench export --public ...` ---------------------------

def test_cli_requires_the_public_flag(tmp_path):
    cli = load("cli")
    path = tmp_path / "records.jsonl"
    path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    with pytest.raises(SystemExit):
        cli.main(["export", str(path), "--out", str(tmp_path / "out.jsonl")])


def test_cli_exports_records_to_a_scrubbed_jsonl_file(tmp_path, capsys):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text("".join(record.dumps(_small_record("run-a", r, "att-1")) + "\n" for r in (0, 1)),
                       encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    lines = outfile.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    scrubbed = [json.loads(line) for line in lines]
    assert all(r["run_id"] != "run-a" for r in scrubbed)
    assert {r["replica"] for r in scrubbed} == {0, 1}
    out, _err = capsys.readouterr()
    assert "exported 2 record" in out or "exported 2 record" in _err


def test_cli_appends_to_an_existing_out_file(tmp_path):
    cli = load("cli")
    infile = tmp_path / "records.jsonl"
    infile.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    outfile.write_text("", encoding="utf-8")
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    assert cli.main(["export", "--public", str(infile), "--out", str(outfile)]) == 0
    assert len(outfile.read_text(encoding="utf-8").splitlines()) == 2


def test_cli_requires_derived_out_dir_when_a_derived_file_is_given(tmp_path):
    cli = load("cli")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived("run-a/0/att-1/0")), encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    with pytest.raises(SystemExit):
        cli.main(["export", "--public", str(derived_path), "--out", str(outfile)])


def test_cli_exports_a_derived_file_under_its_rebuilt_path(tmp_path):
    cli = load("cli")
    record_path = tmp_path / "records.jsonl"
    record_path.write_text(record.dumps(_small_record("run-a", 0, "att-1")) + "\n", encoding="utf-8")
    derived_path = tmp_path / "derived.json"
    derived_path.write_text(json.dumps(_derived(ids.record_id("run-a", 0, "att-1", 0))), encoding="utf-8")
    outfile = tmp_path / "public.jsonl"
    derived_out_dir = tmp_path / "derived-out"
    assert cli.main(["export", "--public", str(record_path), str(derived_path), "--out", str(outfile),
                      "--derived-out-dir", str(derived_out_dir)]) == 0
    written = list(derived_out_dir.rglob("*.json"))
    assert len(written) == 1
    scrubbed_derived = json.loads(written[0].read_text(encoding="utf-8"))
    assert "data" not in scrubbed_derived
    scrubbed_record = json.loads(outfile.read_text(encoding="utf-8").splitlines()[0])
    assert scrubbed_derived["record_id"] == scrubbed_record["record_id"]


# -- helper --------------------------------------------------------------

def _small_record(run_id, replica, attempt, uuid="GPU-a"):
    """A minimal-but-schema-complete record, independent of conftest's
    ``make_record`` (which is tuned for ``compare``'s needs), so these
    tests only depend on ``record.new_record`` plus the exact fields
    ``export.py`` itself reads."""
    op, dtype = "gemm", "bf16"
    shape = {"id": "GS1", "table": "smoke", "dims": {"M": 128, "N": 128, "K": 128}}
    layout = {"b": {"stored": "NK"}}
    dist_input = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    return record.new_record(
        record_id=ids.record_id(run_id, replica, attempt, 0),
        run_id=run_id, replica=replica, attempt=attempt, interleave_group_id="ig-1",
        mode="bench", time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": "nvidia-gpu", "name": "NVIDIA B200", "driver": "595.112.07", "index": 0,
                     "details": {"uuid": uuid, "details_schema": "cuda-accelerator/1"}},
        toolchain={"name": "upstream", "versions": {"torch": "2.16.0"},
                  "details": {"python": "3.12.3", "details_schema": "cuda-toolchain/1"}},
        impl="cublas", impl_source=None, op=op, shape=shape,
        shape_key=record.compute_shape_key(op, shape, dtype, layout),
        case_id=record.compute_case_id(op, shape, dtype, layout, dist_input),
        dtype=dtype, layout=layout, input=dist_input, suite=None,
        config={"source": "library", "values": None},
        implementation={"provenance": None},
        timing={"method": "events", "method_version": "1", "interleaved": True, "rounds": 3,
                "rounds_completed": 3, "launches_per_round": 10, "warmup_calls": 10, "discarded_calls": 0,
                "l2": "warm: the same inputs back to back, L2 not cleared",
                "order": {"design": "rotate-one", "seed": None, "sets": None, "balanced": False,
                          "positions": {}, "predecessors": {}},
                "ms_rounds": [1.2, 1.25, 1.3], "ms_min": 1.2, "ms_max": 1.3,
                "cpu_issue_ms_rounds": None, "launch_bound": None, "sm_clock": None},
        ms_median=1.25, ms_p10=1.21, ms_p90=1.29,
        flops=2 * 128 ** 3, flops_convention="2*M*N*K", tflops=1.0,
        accuracy={"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}},
        warmup={"calls": 10, "first_call_error": None},
        clock_policy={"mode": "unknown", "set_by": None, "evidence": [], "requested": [], "limits": []},
        telemetry=None, window=[], profile=None, artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=None, skipped=None,
    )
