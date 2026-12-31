"""migrate: #168's kernel-bench/v1 records become accelbench/v1alpha1
(RFC #169 section 2; see migrate.py's module docstring for the choices
made for fields #168 never recorded)."""

import pytest

from conftest import load

migrate = load("migrate")
record = load("record")

_UNSET = object()  # tells legacy_record() to omit visible_devices entirely, vs. set it to None


def legacy_record(impl="cublas", run_id="run-1", replica=0, uuid="GPU-a", toolchain="upstream",
                  mode="bench", error=None, skipped=None, power_limit_w=None, clocks_max_sm_mhz=None,
                  profile=None, visible_devices=_UNSET):
    """A #168 (kernel-bench/v1) record, built by hand (conftest.make_record
    now builds the new format).

    ``visible_devices``, when given, is the *raw* value #168's own
    (unfixed) envinfo.py wrote -- a string such as ``"void"``, not the
    array migrate must produce (see
    test_migrate_converts_a_raw_visible_devices_string_from_a_real_main_record)."""
    rounds = [1.0, 1.0, 1.0] if error is None and skipped is None else []
    accelerator = {"type": "nvidia-gpu", "name": "fake", "driver": "0", "uuid": uuid}
    if power_limit_w is not None:
        accelerator["power_limit_w"] = power_limit_w
    if clocks_max_sm_mhz is not None:
        accelerator["clocks_max_sm_mhz"] = clocks_max_sm_mhz
    if visible_devices is not _UNSET:
        accelerator["visible_devices"] = visible_devices
    rec = {
        "record": "kernel-bench/v1", "run_id": run_id, "mode": mode, "replica": replica,
        "time_utc": "2026-12-20T00:00:00Z",
        "accelerator": accelerator,
        "toolchain": {"name": toolchain, "python": "3.12", "packages": {"torch": "2.10.0"}},
        "impl": impl, "impl_source": None, "op": "gemm",
        "shape": {"id": "GS1", "table": "smoke", "dims": {"M": 1024, "N": 1024, "K": 1024}},
        "dtype": "bf16", "layout": {"b": {"stored": "NK"}},
        "input": {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0},
        "config": {"source": "library", "values": None},
        "timing": {"method": "events", "rounds": len(rounds) or 3, "launches_per_round": 10,
                  "warmup_calls": 10, "ms_rounds": rounds},
        "ms_median": 1.0 if rounds else None, "ms_p10": 1.0 if rounds else None,
        "ms_p90": 1.0 if rounds else None, "flops": 2 * 1024 ** 3, "flops_convention": "2*M*N*K",
        "tflops": 2.0 if rounds else None, "accuracy": None, "warmup": None, "profile": profile,
        "error": error, "skipped": skipped,
    }
    return rec


def test_migrate_one_record():
    old = legacy_record()
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert new["record"] == "accelbench/v1alpha1"
    assert new["run_id"] == "run-1" and new["attempt"] == "att-1"
    assert new["record_id"] == "run-1/0/att-1/0"
    assert new["impl"] == "cublas" and new["ms_median"] == 1.0
    assert new["accelerator"]["details"]["uuid"] == "GPU-a"
    # Every compared version lands in versions, not just packages: the
    # legacy record's flat "python" field is one too.
    assert new["toolchain"]["versions"] == {"torch": "2.10.0", "python": "3.12"}
    assert new["clock_policy"]["mode"] == "unknown"
    assert new["timing"]["order"]["balanced"] is False
    assert new["shape_key"] and new["case_id"]


def test_migrate_rejects_a_non_legacy_record():
    with pytest.raises(migrate.MigrationError):
        migrate.migrate_records([{"record": "accelbench/v1alpha1"}])


def test_migrate_assigns_one_interleave_group_per_unit():
    old_a1 = legacy_record(impl="cublas")
    old_a2 = legacy_record(impl="triton")
    old_b = legacy_record(impl="cublas", replica=1, uuid="GPU-b")
    new_a1, new_a2, new_b = migrate.migrate_records([old_a1, old_a2, old_b])
    assert new_a1["interleave_group_id"] == new_a2["interleave_group_id"]
    assert new_a1["interleave_group_id"] != new_b["interleave_group_id"]


def test_migrate_assigns_increasing_record_ids_per_run():
    old1, old2 = legacy_record(impl="cublas"), legacy_record(impl="triton")
    new1, new2 = migrate.migrate_records([old1, old2], attempt="att-1")
    assert new1["record_id"] == "run-1/0/att-1/0"
    assert new2["record_id"] == "run-1/0/att-1/1"


def test_migrate_keeps_error_and_skipped_records_valid():
    [err] = migrate.migrate_records([legacy_record(error="ValueError: boom")])
    record.check(err)
    assert err["error"] == "ValueError: boom" and err["ms_median"] is None
    [skip] = migrate.migrate_records([legacy_record(skipped="needs compute capability 9.0")])
    record.check(skip)
    assert skip["skipped"] == "needs compute capability 9.0"


def test_migrate_default_attempt_is_shared_across_the_batch():
    old1, old2 = legacy_record(impl="cublas"), legacy_record(impl="triton")
    new1, new2 = migrate.migrate_records([old1, old2])
    assert new1["attempt"] == new2["attempt"]
    record.check(new1)
    record.check(new2)


# -- an unsafe legacy run_id --

def test_migrate_maps_an_unsafe_run_id_to_a_pod_label_safe_one():
    old = legacy_record(run_id="team/run")
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert "/" not in new["run_id"]
    assert new["record_id"] == f"{new['run_id']}/0/att-1/0"


def test_migrate_groups_records_of_one_unsafe_run_id_by_the_mapped_one():
    old1 = legacy_record(run_id="team/run", impl="cublas")
    old2 = legacy_record(run_id="team/run", impl="triton")
    new1, new2 = migrate.migrate_records([old1, old2], attempt="att-1")
    assert new1["run_id"] == new2["run_id"]
    assert new1["record_id"] == f"{new1['run_id']}/0/att-1/0"
    assert new2["record_id"] == f"{new1['run_id']}/0/att-1/1"


# -- clock_policy.limits and profile artifacts --

def test_migrate_carries_the_power_limit_into_clock_policy_limits():
    old = legacy_record(power_limit_w=700.0)
    [new] = migrate.migrate_records([old])
    record.check(new)
    assert {"name": "power_limit_w", "value": 700.0, "unit": "W"} in new["clock_policy"]["limits"]


def test_migrate_carries_the_max_clock_into_clock_policy_limits():
    old = legacy_record(clocks_max_sm_mhz=1980)
    [new] = migrate.migrate_records([old])
    record.check(new)
    assert {"name": "clocks_max_sm_mhz", "value": 1980, "unit": "MHz"} in new["clock_policy"]["limits"]


def test_migrate_maps_an_old_profile_report_into_artifacts():
    old = legacy_record(profile={"profiler": "nsys", "version": "2026.1", "report": "run-1-cublas-GS1.nsys-rep",
                                 "report_sha256": "0" * 64, "report_bytes": 12345})
    [new] = migrate.migrate_records([old])
    record.check(new)
    assert new["profile"]["tool"] == "nsys" and new["profile"]["tool_version"] == "2026.1"
    [artifact] = new["artifacts"]
    assert artifact["path"] == "run-1-cublas-GS1.nsys-rep"
    assert artifact["sha256"] == "0" * 64 and artifact["bytes"] == 12345
    assert artifact["kind"] == "profile-report"


def test_migrate_does_not_merge_two_differently_unsafe_ids_that_sanitise_alike():
    # "a/b" and "a.b" both sanitise to "a-b" -- grouping and numbering by
    # the mapped id would merge them into one interleave group and one
    # record_id sequence, so migrate groups by the original id instead.
    old1 = legacy_record(run_id="a/b", impl="cublas")
    old2 = legacy_record(run_id="a.b", impl="triton")
    new1, new2 = migrate.migrate_records([old1, old2], attempt="att-1")
    assert new1["run_id"] != new2["run_id"]
    assert new1["interleave_group_id"] != new2["interleave_group_id"]
    assert new1["record_id"] == f"{new1['run_id']}/0/att-1/0"
    assert new2["record_id"] == f"{new2['run_id']}/0/att-1/0"
    record.check(new1)
    record.check(new2)


def test_migrate_does_not_leave_a_trailing_dash_after_truncation():
    # 62 "a"s plus "/b" sanitises to 62 "a"s plus "-"; truncating to 63
    # chars before stripping would leave that trailing "-" in place,
    # which validate_run_id would then reject.
    old = legacy_record(run_id="a" * 62 + "/b")
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert not new["run_id"].endswith("-")


def test_migrate_skips_a_report_with_no_sha256_or_bytes_instead_of_crashing():
    # #168 set profile.report before the run and added
    # report_sha256/report_bytes only once a report was actually
    # written; an artifact with sha256: null, bytes: null is one the
    # schema rejects outright.
    old = legacy_record(profile={"profiler": "nsys", "version": "2026.1", "report": "run-1.nsys-rep"})
    [new] = migrate.migrate_records([old])
    record.check(new)
    assert new["artifacts"] == []


def test_migrate_rejects_a_malformed_attempt_as_a_migration_error_not_a_run_identity_error():
    with pytest.raises(migrate.MigrationError):
        migrate.migrate_records([legacy_record()], attempt="a/b")


def test_migrate_treats_a_null_replica_as_zero():
    # A legacy record with replica: null must not migrate to
    # run/None/<attempt>/0: replica is non-null everywhere in
    # accelbench/v1alpha1.
    old = legacy_record(replica=None)
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert new["replica"] == 0
    assert new["record_id"] == f"{new['run_id']}/0/att-1/0"


# -- visible_devices: converted, not passed through raw (real-GPU round 4) -

def test_migrate_converts_a_raw_visible_devices_string_from_a_real_main_record():
    # origin/main's own (unfixed) envinfo.py writes
    # accelerator.visible_devices as a raw string -- "void" on a real,
    # unmodified Kubernetes GPU Pod (the NVIDIA device plugin sets
    # NVIDIA_VISIBLE_DEVICES=void). migrate must not pass that string
    # through unconverted: the schema requires an array or null. The real
    # value is taken from a real `main` bench of cublas gemm on an A10G
    # (e2e/round4/outputs/main-old-schema.jsonl), with the real GPU UUID
    # replaced by the placeholder already used throughout this file.
    old = legacy_record(visible_devices="void")
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert new["accelerator"]["details"]["visible_devices"] == ["void"]


def test_migrate_converts_a_comma_separated_visible_devices_string():
    old = legacy_record(visible_devices="0,1,2")
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert new["accelerator"]["details"]["visible_devices"] == ["0", "1", "2"]


def test_migrate_leaves_an_absent_visible_devices_as_null():
    old = legacy_record()  # no visible_devices key at all, as #168 always wrote before envinfo existed
    [new] = migrate.migrate_records([old], attempt="att-1")
    record.check(new)
    assert new["accelerator"]["details"].get("visible_devices") is None


# -- render_lines / write_atomically: no partial --out on a bad record -----

def test_render_lines_validates_every_record_before_any_file_is_touched():
    [new] = migrate.migrate_records([legacy_record()], attempt="att-1")
    [line] = migrate.render_lines([new])
    assert line == record.dumps(new)


def test_render_lines_raises_invalid_record_for_a_record_that_fails_the_schema():
    broken = dict(migrate.migrate_records([legacy_record()], attempt="att-1")[0])
    del broken["layout"]
    with pytest.raises(record.InvalidRecord):
        migrate.render_lines([broken])


def test_write_atomically_refuses_to_replace_an_existing_out_file(tmp_path):
    out = tmp_path / "new.jsonl"
    out.write_text("already here\n", encoding="utf-8")
    with pytest.raises(FileExistsError):
        migrate.write_atomically(str(out), ['{"a": 1}'])
    # The existing file is untouched, and no stray temporary file survives
    # in the same directory.
    assert out.read_text(encoding="utf-8") == "already here\n"
    assert list(tmp_path.iterdir()) == [out]


def test_write_atomically_leaves_nothing_behind_when_out_does_not_yet_exist_and_succeeds(tmp_path):
    out = tmp_path / "new.jsonl"
    migrate.write_atomically(str(out), ["line one", "line two"])
    assert out.read_text(encoding="utf-8") == "line one\nline two\n"
    assert list(tmp_path.iterdir()) == [out]
