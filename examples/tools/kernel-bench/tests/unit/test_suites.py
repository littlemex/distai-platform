"""``kernel_bench/suites.py`` (RFC #169 section 13 step 4): a suite file is
schema-checked (field-level shape, ``record._walk``), then checked against
the rules the schema itself cannot express -- a row's dimension fields
match its own op and not the other op's, ``phase`` and ``causal`` both
resolve to a real value or both are absent/null, not just both present as
keys, ``origin.run_id`` is Pod-label-safe; duplicate, empty, and reserved
row IDs and table names are rejected, including a row ID that collides
with a real table name of its op or that repeats across two files of the
same op; two suite files cannot both claim the same (op, table); the
file's own raw bytes are hashed, not its decoded text; and
``table_names(op)`` is derived from whatever suite files are actually
loaded, not a hand-kept list."""

import hashlib
import json
import os
import subprocess
import sys

import pytest

from conftest import BASE_DIR, load

suites = load("suites")


@pytest.fixture(autouse=True)
def _isolated_suites_dir(tmp_path, monkeypatch):
    """Every test here gets its own, empty suites directory and a reset
    module-level cache (``suites._LOADED`` is built once and memoized by
    ``_load_all``), so no test here depends on, or pollutes, the real
    shipped suite files or another test's temp files."""
    monkeypatch.setattr(suites, "_SUITES_DIR", str(tmp_path))
    monkeypatch.setattr(suites, "_LOADED", None)
    yield tmp_path
    monkeypatch.setattr(suites, "_LOADED", None)


def _write(tmp_path, name, data_or_bytes):
    path = tmp_path / name
    if isinstance(data_or_bytes, (bytes, bytearray)):
        path.write_bytes(data_or_bytes)
    else:
        path.write_text(json.dumps(data_or_bytes), encoding="utf-8")
    return path


def _gemm_file(table="gs_test", rows=None, source=None):
    data = {"schema": "accelbench/suite/v1alpha1", "op": "gemm", "table": table,
            "rows": rows if rows is not None else [{"id": "g1", "M": 16, "N": 16, "K": 16}]}
    if source is not None:
        data["source"] = source
    return data


def _row(**overrides):
    row = {"id": "g1", "M": 16, "N": 16, "K": 16}
    row.update(overrides)
    return row


def test_a_well_formed_gemm_suite_loads_and_is_selectable_by_table_name(tmp_path):
    _write(tmp_path, "a.json", _gemm_file())
    assert suites.table_names("gemm") == ("gs_test",)
    assert suites.table_names("attention") == ()


def test_table_names_reflects_whatever_files_are_actually_there_not_a_hand_kept_list(tmp_path):
    # A second table, from a second file, needs no code change anywhere
    # to become selectable.
    _write(tmp_path, "a.json", _gemm_file(table="gs_one"))
    _write(tmp_path, "b.json", _gemm_file(table="gs_two", rows=[_row(id="g2")]))
    assert suites.table_names("gemm") == ("gs_one", "gs_two")


def test_table_names_lists_paper_first_then_extra_then_smoke_not_alphabetically(tmp_path):
    # Alphabetical order would put "extra" before "paper"; the fixed
    # reading order a caller or a report can rely on is paper, extra,
    # smoke regardless of which file glob.glob happens to list first.
    _write(tmp_path, "smoke.json", _gemm_file(table="smoke", rows=[_row(id="g_smoke")]))
    _write(tmp_path, "extra.json", _gemm_file(table="extra", rows=[_row(id="g_extra")]))
    _write(tmp_path, "paper.json", _gemm_file(table="paper", rows=[_row(id="g_paper")]))
    assert suites.table_names("gemm") == ("paper", "extra", "smoke")


def test_a_gemm_row_missing_a_gemm_dimension_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[{"id": "g1", "M": 16, "N": 16}]))  # no K
    with pytest.raises(suites.SuiteError, match="missing gemm dimension"):
        suites.table_names("gemm")


def test_a_gemm_row_with_an_attention_dimension_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(B=1)]))
    with pytest.raises(suites.SuiteError, match="attention dimension"):
        suites.table_names("gemm")


def test_an_attention_row_needs_phase_and_causal_together_not_one_alone(tmp_path):
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64, "phase": "fwd"}]}
    _write(tmp_path, "a.json", attn)
    with pytest.raises(suites.SuiteError, match="must both have a real value or both"):
        suites.table_names("attention")


def test_an_attention_row_with_both_phase_and_causal_is_accepted(tmp_path):
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": "fwd", "causal": False}]}
    _write(tmp_path, "a.json", attn)
    assert suites.table_names("attention") == ("at_test",)


def test_an_attention_row_with_phase_null_and_causal_set_is_rejected(tmp_path):
    # "phase": null, "causal": true must not pass just because both keys
    # are present -- only their values differ in whether they are real.
    # resolve() would otherwise silently keep phase at None.
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": None, "causal": True}]}
    _write(tmp_path, "a.json", attn)
    with pytest.raises(suites.SuiteError, match="must both have a real value or both"):
        suites.table_names("attention")


def test_an_attention_row_with_causal_null_and_phase_set_is_rejected(tmp_path):
    # The same failure from the other side: "phase":"fwd", "causal": null.
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": "fwd", "causal": None}]}
    _write(tmp_path, "a.json", attn)
    with pytest.raises(suites.SuiteError, match="must both have a real value or both"):
        suites.table_names("attention")


def test_an_empty_rows_list_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[]))
    with pytest.raises(suites.SuiteError, match="'rows' is empty"):
        suites.table_names("gemm")


def test_a_table_named_all_is_rejected_the_reserved_selector(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(table="all"))
    with pytest.raises(suites.SuiteError, match="reserved"):
        suites.table_names("gemm")


def test_two_rows_with_the_same_id_are_rejected_case_insensitively(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(id="G1"), _row(id="g1")]))
    with pytest.raises(suites.SuiteError, match="already used"):
        suites.table_names("gemm")


def test_a_row_id_colliding_with_the_reserved_table_name_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(id="all")]))
    with pytest.raises(suites.SuiteError, match="collides with a reserved table name"):
        suites.table_names("gemm")


def test_a_row_id_colliding_with_the_other_reserved_table_name_is_also_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(id="custom")]))
    with pytest.raises(suites.SuiteError, match="collides with a reserved table name"):
        suites.table_names("gemm")


def test_a_table_named_custom_is_rejected_the_same_way_as_all(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(table="custom"))
    with pytest.raises(suites.SuiteError, match="is reserved"):
        suites.table_names("gemm")


def test_a_row_id_colliding_with_a_real_table_name_is_rejected(tmp_path):
    # A row ID equal to a real table name (not only the reserved "all")
    # must be rejected: kernel_bench.shapes.resolve looks a token up as
    # a table name before a row ID, so such a row would be unreachable
    # by itself. The colliding table lives in a second file: this is a
    # cross-file check, not something a single file's own rows could
    # ever reveal by themselves.
    _write(tmp_path, "a.json", _gemm_file(table="gs_one"))
    _write(tmp_path, "b.json", _gemm_file(table="gs_two", rows=[_row(id="gs_one")]))
    with pytest.raises(suites.SuiteError, match="collides with a table name"):
        suites.table_names("gemm")


def test_a_row_id_repeated_across_two_files_of_one_op_is_rejected(tmp_path):
    # The per-file duplicate check above
    # (test_two_rows_with_the_same_id_are_rejected_case_insensitively)
    # only ever sees one file's own rows. A second file of the same op
    # reusing an ID must still be rejected, not silently shadow (or be
    # shadowed by, depending on load order) the first file's row of the
    # same ID -- matched case-insensitively, same as within one file.
    _write(tmp_path, "a.json", _gemm_file(table="gs_one", rows=[_row(id="g1")]))
    _write(tmp_path, "b.json", _gemm_file(table="gs_two", rows=[_row(id="G1")]))
    with pytest.raises(suites.SuiteError, match="already used by table"):
        suites.table_names("gemm")


def test_two_files_claiming_the_same_op_and_table_are_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(table="gs_dup"))
    _write(tmp_path, "b.json", _gemm_file(table="gs_dup", rows=[_row(id="g2")]))
    with pytest.raises(suites.SuiteError, match="duplicate suite"):
        suites.table_names("gemm")


def test_invalid_json_is_rejected_with_the_file_named(tmp_path):
    _write(tmp_path, "a.json", b"{not json")
    with pytest.raises(suites.SuiteError, match="not valid JSON"):
        suites.table_names("gemm")


def test_invalid_utf8_bytes_are_rejected_with_the_file_named_not_a_bare_unicodedecodeerror(tmp_path):
    _write(tmp_path, "a.json", b"\xff\xfe{garbage")
    with pytest.raises(suites.SuiteError, match="not valid JSON"):
        suites.table_names("gemm")


def test_an_unreadable_file_is_rejected_with_the_path_named_not_a_bare_oserror(tmp_path):
    path = _write(tmp_path, "a.json", _gemm_file())
    path.chmod(0o000)
    try:
        with pytest.raises(suites.SuiteError, match="cannot read this file"):
            suites.table_names("gemm")
    finally:
        path.chmod(0o644)  # pytest's own tmp_path cleanup needs this back


def test_a_row_missing_the_schema_required_id_field_fails_the_schema_walk_not_a_bare_keyerror(tmp_path):
    bad = _gemm_file(rows=[{"M": 16, "N": 16, "K": 16}])  # no "id" at all
    _write(tmp_path, "a.json", bad)
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


# -- the library-path rule has no key to name a path with at all:
# additionalProperties is false at all three levels the schema has an
# object at -- if a later edit ever flipped one to true by mistake,
# every test above would still pass, so this proves it directly --

def test_an_unknown_key_at_file_level_is_rejected(tmp_path):
    bad = dict(_gemm_file(), library="/tmp/x.so")
    _write(tmp_path, "a.json", bad)
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


def test_an_unknown_key_at_row_level_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(library="/tmp/x.so")]))
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


def test_an_unknown_key_inside_origin_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "wl-1", "library": "/tmp/x.so"})]))
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


# -- origin.run_id --

def test_a_row_with_a_valid_origin_run_id_loads(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "wl-1"})]))
    assert suites.table_names("gemm") == ("gs_test",)


def test_a_row_with_an_invalid_origin_run_id_is_rejected_when_the_suite_file_loads_not_mid_run(tmp_path):
    # Must fail here, not only once a case using it has already spent
    # GPU time warming up.
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "bad/id"})]))
    with pytest.raises(suites.SuiteError, match="origin.run_id"):
        suites.table_names("gemm")


# -- the file's own bytes are hashed, not the decoded text --

def test_the_suite_hash_is_of_the_files_raw_bytes_not_the_decoded_text(tmp_path):
    raw = json.dumps(_gemm_file()).encode("utf-8") + b"\r\n"  # a CRLF line ending a text-mode read would normalize
    path = _write(tmp_path, "a.json", raw)
    suites.table_names("gemm")  # forces _load_all()
    entry = suites._LOADED[("gemm", "gs_test")]
    _data, digest, loaded_path = entry
    assert loaded_path == str(path)
    assert digest == hashlib.sha256(raw).hexdigest()
    assert digest != hashlib.sha256(raw.replace(b"\r\n", b"\n")).hexdigest()


def test_provenance_names_the_file_and_its_content_hash(tmp_path):
    raw = json.dumps(_gemm_file()).encode("utf-8")
    _write(tmp_path, "a.json", raw)
    prov = suites.provenance("gemm", "gs_test")
    assert prov == {"name": "a.json", "sha256": hashlib.sha256(raw).hexdigest()}


def test_gemm_tables_threads_the_files_own_source_through_for_any_table(tmp_path):
    # gemm_tables must not hardcode a constant for table == "paper" and
    # ignore every other suite file's own "source" field -- an extra
    # suite's citation must reach the row, the same way the paper
    # table's own already does.
    shapes = load("shapes")
    _write(tmp_path, "a.json", _gemm_file(table="gs_extra", source="arXiv:9999.00000"))
    rows = suites.gemm_tables(shapes.GemmShape)["gs_extra"]
    assert rows[0].source == "arXiv:9999.00000"


def test_gemm_tables_source_is_none_when_the_file_has_no_source_field(tmp_path):
    shapes = load("shapes")
    _write(tmp_path, "a.json", _gemm_file(table="gs_extra"))
    rows = suites.gemm_tables(shapes.GemmShape)["gs_extra"]
    assert rows[0].source is None


def test_provenance_is_none_for_a_table_no_suite_file_defines(tmp_path):
    # _load_all() raises when zero suite files are found at all (a
    # packaging bug, never a valid state), so this needs an unrelated
    # file present to isolate "no file for *this* table" from "no suite
    # file loaded at all".
    _write(tmp_path, "a.json", _gemm_file())
    assert suites.provenance("gemm", "no-such-table") is None
    assert suites.provenance(None, None) is None


def test_load_all_raises_when_no_suite_files_exist_at_all(tmp_path):
    # A packaging mistake that drops every suites/*.json file must fail
    # loudly, not make every table silently empty.
    with pytest.raises(suites.SuiteError, match="no suite files found"):
        suites.table_names("gemm")


# -- a bad/missing suite file must not break compare/migrate: shapes.py
# builds GEMM_TABLES/ATTENTION_TABLES lazily, not at import time, so
# cli.py's own top-level "from . import shapes" must not raise the
# moment anything imports it, for every mode including compare/migrate,
# neither of which ever selects a shape --

def test_compare_and_migrate_succeed_in_a_cold_subprocess_with_a_broken_extra_suites_directory(tmp_path):
    # A check like "shapes.OPS == ('gemm', 'attention')" run inside this
    # same pytest process would prove nothing here: kernel_bench.shapes is
    # already imported, successfully, long before this test ever runs --
    # load("shapes") always returns that same, already-imported module
    # object, no matter what GEMM_TABLES/ATTENTION_TABLES were ever used
    # for, so even "GEMM_TABLES = _gemm_tables()" added eagerly at the top
    # of shapes.py (which would defeat the entire point of the lazy module
    # __getattr__ this test means to guard) would still pass. Only a real
    # subprocess, which imports kernel_bench.shapes/cli cold, with
    # KERNEL_BENCH_EXTRA_SUITES naming a directory that does not exist at
    # all, proves that importing shapes/cli, and running a mode that
    # never selects a shape (compare, migrate), never touches suites.py.
    env = dict(os.environ)
    env["KERNEL_BENCH_EXTRA_SUITES"] = str(tmp_path / "does-not-exist")
    env["PYTHONPATH"] = os.pathsep.join([str(BASE_DIR), env.get("PYTHONPATH", "")]).rstrip(os.pathsep)

    record = load("record")
    schedule = load("schedule")
    op, dtype = "gemm", "bf16"
    shape = {"id": "GB1", "table": "paper", "dims": {"M": 8192, "N": 8192, "K": 1024}}
    layout = {"a": {"stored": "MK"}, "b": {"stored": "NK"}}
    dist_input = {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0}
    new_rec = record.new_record(
        record_id="20261225T000000Z-abcdef/0/attempt-1/0", run_id="20261225T000000Z-abcdef", replica=0,
        attempt="attempt-1", interleave_group_id="ig-1", mode="bench", time_utc="2026-12-25T00:00:00Z",
        accelerator={"type": "nvidia-gpu", "name": "NVIDIA B200", "driver": "595.112.07", "index": 0,
                     "details": {"uuid": "GPU-b200", "details_schema": "cuda-accelerator/1"}},
        toolchain={"name": "upstream", "versions": {"torch": "2.16.0"},
                  "details": {"python": "3.12.3", "details_schema": "cuda-toolchain/1"}},
        impl="cublas", impl_source=None, op=op, shape=shape,
        shape_key=record.compute_shape_key(op, shape, dtype, layout),
        case_id=record.compute_case_id(op, shape, dtype, layout, dist_input),
        dtype=dtype, layout=layout, input=dist_input, suite=None,
        config={"source": "library", "values": None}, implementation={"provenance": None},
        timing={"method": "events", "method_version": "1", "interleaved": False,
                "rounds_requested": 3, "rounds": 3, "rounds_completed": 3, "launches_per_round": 10,
                "warmup_calls": 10, "discarded_calls": 0,
                "l2": "warm: the same inputs back to back, L2 not cleared",
                "order": schedule.order_record(["cublas"], 3),
                "ms_rounds": [1.2, 1.25, 1.3], "ms_min": 1.2, "ms_max": 1.3,
                "cpu_issue_ms_rounds": None, "launch_bound": None, "sm_clock": None},
        ms_median=1.25, ms_p10=1.21, ms_p90=1.29, flops=2 * 8192 * 8192 * 1024,
        flops_convention="2*M*N*K", tflops=110.0,
        accuracy={"reference": "float64", "outputs": {"c": {"max_abs": 1e-2, "mean_abs": 1.5e-4}}},
        warmup={"calls": 10, "first_call_error": None},
        clock_policy={"mode": "unknown", "set_by": None, "evidence": [], "requested": [], "limits": []},
        telemetry=None, window=[], profile=None, artifacts=[],
        harness={"version": None, "commit": None, "plugins": []},
        context={"instance_type": None, "namespace": None, "pod": None, "node": None, "env": {}},
        origin=None, error=None, skipped=None,
    )
    records_path = tmp_path / "records.jsonl"
    records_path.write_text(record.dumps(new_rec) + "\n", encoding="utf-8")

    compare_result = subprocess.run(
        [sys.executable, "-m", "kernel_bench", "compare", str(records_path)],
        cwd=str(BASE_DIR), env=env, capture_output=True, text=True, timeout=60)
    assert compare_result.returncode == 0, compare_result.stderr
    assert "cublas" in compare_result.stdout

    legacy_rec = {
        "record": "kernel-bench/v1", "run_id": "run-1", "mode": "bench", "replica": 0,
        "time_utc": "2026-12-20T00:00:00Z",
        "accelerator": {"type": "nvidia-gpu", "name": "fake", "driver": "0", "uuid": "GPU-a"},
        "toolchain": {"name": "upstream", "python": "3.12", "packages": {"torch": "2.10.0"}},
        "impl": "cublas", "impl_source": None, "op": "gemm",
        "shape": {"id": "GS1", "table": "smoke", "dims": {"M": 1024, "N": 1024, "K": 1024}},
        "dtype": "bf16", "layout": {"b": {"stored": "NK"}},
        "input": {"distribution": "normal", "params": {"mean": 0.0, "std": 1.0}, "seed": 0},
        "config": {"source": "library", "values": None},
        "timing": {"method": "events", "rounds": 3, "launches_per_round": 10,
                  "warmup_calls": 10, "ms_rounds": [1.0, 1.0, 1.0]},
        "ms_median": 1.0, "ms_p10": 1.0, "ms_p90": 1.0, "flops": 2 * 1024 ** 3,
        "flops_convention": "2*M*N*K", "tflops": 2.0, "accuracy": None, "warmup": None,
        "profile": None, "error": None, "skipped": None,
    }
    legacy_path = tmp_path / "legacy.jsonl"
    legacy_path.write_text(json.dumps(legacy_rec) + "\n", encoding="utf-8")
    migrated_path = tmp_path / "migrated.jsonl"
    migrate_result = subprocess.run(
        [sys.executable, "-m", "kernel_bench", "migrate", str(legacy_path), "--out", str(migrated_path)],
        cwd=str(BASE_DIR), env=env, capture_output=True, text=True, timeout=60)
    assert migrate_result.returncode == 0, migrate_result.stderr
    assert migrated_path.exists()
    assert len(migrated_path.read_text(encoding="utf-8").splitlines()) == 1


def test_a_missing_suites_directory_only_breaks_a_mode_that_actually_selects_a_shape(tmp_path, monkeypatch):
    shapes = load("shapes")
    monkeypatch.setattr(shapes, "_GEMM_TABLES_CACHE", None)
    monkeypatch.setattr(shapes, "_ATTENTION_TABLES_CACHE", None)
    # tmp_path (from _isolated_suites_dir) has zero suite files.
    with pytest.raises(suites.SuiteError, match="no suite files found"):
        shapes.resolve("gemm", "paper")


# -- a directory of suite files from outside the package, named by
# KERNEL_BENCH_EXTRA_SUITES --

def test_an_extra_suites_directory_from_the_env_var_is_loaded_too(tmp_path, monkeypatch):
    # The package's own suite file (tmp_path itself, from _isolated_suites_dir)
    # must be present on its own: an extra directory is additive, never a
    # replacement for it (see
    # test_a_missing_package_suite_directory_is_rejected_even_with_a_working_
    # extra_directory below for the case this guards against).
    _write(tmp_path, "paper.json", _gemm_file(table="paper", rows=[_row(id="g_paper")]))
    extra_dir = tmp_path / "extra"
    extra_dir.mkdir()
    (extra_dir / "c.json").write_text(
        json.dumps(_gemm_file(table="gs_extra", rows=[_row(id="g_extra")])), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(extra_dir))
    assert suites.table_names("gemm") == ("paper", "gs_extra")


def test_two_extra_suites_directories_are_both_loaded_in_order(tmp_path, monkeypatch):
    _write(tmp_path, "paper.json", _gemm_file(table="paper", rows=[_row(id="g_paper")]))
    extra_a = tmp_path / "extra_a"
    extra_b = tmp_path / "extra_b"
    extra_a.mkdir()
    extra_b.mkdir()
    (extra_a / "a.json").write_text(json.dumps(_gemm_file(table="gs_a", rows=[_row(id="g_a")])), encoding="utf-8")
    (extra_b / "b.json").write_text(json.dumps(_gemm_file(table="gs_b", rows=[_row(id="g_b")])), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, os.pathsep.join([str(extra_a), str(extra_b)]))
    assert suites.table_names("gemm") == ("paper", "gs_a", "gs_b")


def test_an_extra_suites_directory_cannot_silently_override_a_package_table(tmp_path, monkeypatch):
    # The package's own suite (in _SUITES_DIR, i.e. tmp_path itself here)
    # and an extra directory's suite both naming (gemm, "gs_shared") must
    # be caught the same way two package files claiming it would be --
    # _load_all's own duplicate check, not a silent "extra wins" rule.
    _write(tmp_path, "a.json", _gemm_file(table="gs_shared"))
    extra_dir = tmp_path / "extra"
    extra_dir.mkdir()
    (extra_dir / "c.json").write_text(
        json.dumps(_gemm_file(table="gs_shared", rows=[_row(id="g2")])), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(extra_dir))
    with pytest.raises(suites.SuiteError, match="duplicate suite"):
        suites.table_names("gemm")


def test_a_blank_extra_suites_env_var_is_ignored_not_treated_as_a_directory(tmp_path, monkeypatch):
    _write(tmp_path, "a.json", _gemm_file())
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, "")
    assert suites.table_names("gemm") == ("gs_test",)


def test_a_missing_package_suite_directory_is_rejected_even_with_a_working_extra_directory(tmp_path, monkeypatch):
    # The package's own files (tmp_path, from _isolated_suites_dir) are
    # left empty here on purpose: a packaging mistake that drops
    # kernel_bench/suites/*.json must still be caught, even when
    # KERNEL_BENCH_EXTRA_SUITES happens to supply a file for the table a
    # caller is about to ask for -- combining the two lists before
    # checking for "any files at all" would let the extra directory
    # silently stand in for the whole package, with every other table
    # (paper, say) gone and no error naming why.
    extra_dir = tmp_path / "extra"
    extra_dir.mkdir()
    (extra_dir / "c.json").write_text(json.dumps(_gemm_file(table="gs_extra")), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(extra_dir))
    with pytest.raises(suites.SuiteError, match="no suite files found"):
        suites.table_names("gemm")


def test_a_nonexistent_extra_suites_directory_is_rejected_not_silently_ignored(tmp_path, monkeypatch):
    _write(tmp_path, "a.json", _gemm_file())
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(tmp_path / "does-not-exist"))
    with pytest.raises(suites.SuiteError, match="does-not-exist"):
        suites.table_names("gemm")


def test_an_empty_extra_suites_directory_is_rejected_not_silently_ignored(tmp_path, monkeypatch):
    _write(tmp_path, "a.json", _gemm_file())
    empty_extra = tmp_path / "empty_extra"
    empty_extra.mkdir()
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(empty_extra))
    with pytest.raises(suites.SuiteError, match="empty_extra"):
        suites.table_names("gemm")


# -- paged_attention rows (Issue #184) --

def _paged_row(**overrides):
    row = {"id": "p1", "num_sequences": 2, "q_heads": 8, "kv_heads": 2, "D": 64, "block_size": 16,
           "causal": True, "sliding_window": None, "q_lens": [5, 1], "kv_lens": [5, 17]}
    row.update(overrides)
    return row


def _paged_file(table="pg_test", rows=None, source=None):
    data = {"schema": "accelbench/suite/v1alpha1", "op": "paged_attention", "table": table,
            "rows": rows if rows is not None else [_paged_row()]}
    if source is not None:
        data["source"] = source
    return data


def test_a_well_formed_paged_attention_suite_loads_and_is_selectable_by_table_name(tmp_path):
    _write(tmp_path, "a.json", _paged_file())
    assert suites.table_names("paged_attention") == ("pg_test",)


def test_a_paged_attention_row_with_a_gemm_dimension_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(M=16)]))
    with pytest.raises(suites.SuiteError, match="gemm dimension"):
        suites.table_names("paged_attention")


def test_a_gemm_row_with_a_paged_attention_dimension_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(num_sequences=1)]))
    with pytest.raises(suites.SuiteError, match="paged_attention dimension"):
        suites.table_names("gemm")


def test_a_paged_attention_row_needs_causal_as_a_real_boolean(tmp_path):
    # Unlike attention, paged_attention has no phase-pairing fallback: a
    # missing or null causal must be rejected outright.
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(causal=None)]))
    with pytest.raises(suites.SuiteError, match="needs 'causal'"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_rejects_kv_heads_that_do_not_divide_q_heads(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(q_heads=8, kv_heads=3)]))
    with pytest.raises(suites.SuiteError, match="must divide q_heads"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_rejects_kv_heads_larger_than_q_heads(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(q_heads=2, kv_heads=8)]))
    with pytest.raises(suites.SuiteError, match="must divide q_heads"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_with_equal_q_heads_and_kv_heads_is_accepted(tmp_path):
    # MHA (no GQA): kv_heads == q_heads always divides evenly.
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(q_heads=4, kv_heads=4)]))
    assert suites.table_names("paged_attention") == ("pg_test",)


def test_a_paged_attention_row_rejects_q_lens_length_mismatching_num_sequences(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(num_sequences=3, q_lens=[1, 1], kv_lens=[1, 1])]))
    with pytest.raises(suites.SuiteError, match="'q_lens' has 2 entries, num_sequences is 3"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_rejects_a_non_positive_length_entry(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(num_sequences=2, q_lens=[0, 1], kv_lens=[5, 17])]))
    with pytest.raises(suites.SuiteError, match="must be a positive integer"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_rejects_kv_len_below_q_len(tmp_path):
    # A sequence's kv_len is its own new tokens plus every earlier one,
    # so it can never be smaller than q_len.
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(num_sequences=2, q_lens=[5, 20], kv_lens=[5, 17])]))
    with pytest.raises(suites.SuiteError, match=r"violated at index/indices \[1\]"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_rejects_a_non_positive_sliding_window(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(sliding_window=0)]))
    with pytest.raises(suites.SuiteError, match="'sliding_window' must be a positive integer"):
        suites.table_names("paged_attention")


def test_a_paged_attention_row_accepts_a_null_sliding_window(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(sliding_window=None)]))
    assert suites.table_names("paged_attention") == ("pg_test",)


def test_a_paged_attention_row_accepts_a_positive_sliding_window(tmp_path):
    _write(tmp_path, "a.json", _paged_file(rows=[_paged_row(sliding_window=8)]))
    assert suites.table_names("paged_attention") == ("pg_test",)


def test_an_attention_row_with_a_paged_attention_field_is_rejected(tmp_path):
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": "fwd", "causal": True, "sliding_window": 8}]}
    _write(tmp_path, "a.json", attn)
    with pytest.raises(suites.SuiteError, match="attention row has 'sliding_window'/'q_lens'/'kv_lens'"):
        suites.table_names("attention")


def test_a_gemm_row_with_a_paged_attention_field_is_rejected(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(q_lens=[1])]))
    with pytest.raises(suites.SuiteError, match="gemm row has 'sliding_window'/'q_lens'/'kv_lens'"):
        suites.table_names("gemm")


def test_paged_attention_tables_threads_the_files_own_source_through(tmp_path):
    shapes = load("shapes")
    _write(tmp_path, "a.json", _paged_file(table="pg_extra", source="arXiv:9999.00000"))
    rows = suites.paged_attention_tables(shapes.PagedAttentionShape)["pg_extra"]
    assert rows[0].source == "arXiv:9999.00000"


def test_paged_attention_tables_builds_the_right_shape(tmp_path):
    shapes = load("shapes")
    _write(tmp_path, "a.json", _paged_file(table="pg_extra", rows=[_paged_row(id="p9")]))
    rows = suites.paged_attention_tables(shapes.PagedAttentionShape)["pg_extra"]
    r = rows[0]
    assert (r.id, r.num_sequences, r.q_heads, r.kv_heads, r.D, r.block_size) == ("p9", 2, 8, 2, 64, 16)
    assert r.causal is True
    assert r.sliding_window is None
    assert r.q_lens == (5, 1)
    assert r.kv_lens == (5, 17)
