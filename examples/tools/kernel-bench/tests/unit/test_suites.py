"""``kernel_bench/suites.py`` (RFC #169 section 13 step 4, review finding
6, round 2 -- "suite validation accepts crashing/ambiguous rows"): a
suite file is schema-checked (field-level shape, ``record._walk``), then
checked against the rules the schema itself cannot express -- a row's
dimension fields match its own op and not the other op's, ``phase`` and
``causal`` are given together or not at all, ``origin.run_id`` is
Pod-label-safe; duplicate, empty, and reserved row IDs and table names are
rejected; two suite files cannot both claim the same (op, table); the
file's own raw bytes are hashed, not its decoded text (review finding 20,
round 2); and ``table_names(op)`` is derived from whatever suite files
are actually loaded (review finding 12, round 2), not a hand-kept list."""

import hashlib
import json

import pytest

from conftest import load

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
    # Review finding 12, round 2: a second table, from a second file,
    # needs no code change anywhere to become selectable.
    _write(tmp_path, "a.json", _gemm_file(table="gs_one"))
    _write(tmp_path, "b.json", _gemm_file(table="gs_two", rows=[_row(id="g2")]))
    assert suites.table_names("gemm") == ("gs_one", "gs_two")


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
    with pytest.raises(suites.SuiteError, match="must both be given or both left out"):
        suites.table_names("attention")


def test_an_attention_row_with_both_phase_and_causal_is_accepted(tmp_path):
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": "fwd", "causal": False}]}
    _write(tmp_path, "a.json", attn)
    assert suites.table_names("attention") == ("at_test",)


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
    with pytest.raises(suites.SuiteError, match="collides with the reserved table name"):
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


def test_a_row_missing_the_schema_required_id_field_fails_the_schema_walk_not_a_bare_keyerror(tmp_path):
    bad = _gemm_file(rows=[{"M": 16, "N": 16, "K": 16}])  # no "id" at all
    _write(tmp_path, "a.json", bad)
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


# -- origin.run_id (review finding 4, round 2) --

def test_a_row_with_a_valid_origin_run_id_loads(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "wl-1"})]))
    assert suites.table_names("gemm") == ("gs_test",)


def test_a_row_with_an_invalid_origin_run_id_is_rejected_when_the_suite_file_loads_not_mid_run(tmp_path):
    # Review finding 4, round 2: this used to only fail once a case using
    # it had already spent GPU time warming up.
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "bad/id"})]))
    with pytest.raises(suites.SuiteError, match="origin.run_id"):
        suites.table_names("gemm")


# -- the file's own bytes are hashed, not the decoded text (finding 20) --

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


def test_provenance_is_none_for_a_table_no_suite_file_defines(tmp_path):
    assert suites.provenance("gemm", "no-such-table") is None
    assert suites.provenance(None, None) is None
