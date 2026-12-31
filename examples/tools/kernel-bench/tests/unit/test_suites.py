"""``kernel_bench/suites.py`` (RFC #169 section 13 step 4, round 1 finding
6 -- "suite validation accepts crashing/ambiguous rows", tightened by
review finding 8, round 2 -- "suite validation still accepts ambiguous
rows"): a suite file is schema-checked (field-level shape, ``record._walk``),
then checked against the rules the schema itself cannot express -- a row's
dimension fields match its own op and not the other op's, ``phase`` and
``causal`` both resolve to a real value or both are absent/null, not just
both present as keys, ``origin.run_id`` is Pod-label-safe; duplicate,
empty, and reserved row IDs and table names are rejected, including a row
ID that collides with a real table name of its op or that repeats across
two files of the same op (review finding 8, round 2); two suite files
cannot both claim the same (op, table); the file's own raw bytes are
hashed, not its decoded text (review finding 20, round 1); and
``table_names(op)`` is derived from whatever suite files are actually
loaded (review finding 12, round 1), not a hand-kept list."""

import hashlib
import json
import os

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
    # Review finding 12, round 1: a second table, from a second file,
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
    with pytest.raises(suites.SuiteError, match="must both have a real value or both"):
        suites.table_names("attention")


def test_an_attention_row_with_both_phase_and_causal_is_accepted(tmp_path):
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": "fwd", "causal": False}]}
    _write(tmp_path, "a.json", attn)
    assert suites.table_names("attention") == ("at_test",)


def test_an_attention_row_with_phase_null_and_causal_set_is_rejected(tmp_path):
    # Review finding 8, round 2: "phase": null, "causal": true used to
    # pass, because both keys were present -- only their values differed
    # in whether they were real. resolve() would then silently keep
    # phase at None, the same defect round 1 finding 6 was meant to stop.
    attn = {"schema": "accelbench/suite/v1alpha1", "op": "attention", "table": "at_test",
            "rows": [{"id": "a1", "B": 1, "H": 1, "S_q": 128, "S_kv": 128, "D": 64,
                     "phase": None, "causal": True}]}
    _write(tmp_path, "a.json", attn)
    with pytest.raises(suites.SuiteError, match="must both have a real value or both"):
        suites.table_names("attention")


def test_an_attention_row_with_causal_null_and_phase_set_is_rejected(tmp_path):
    # Review finding 8, round 2, the same failure from the other side:
    # "phase":"fwd", "causal": null.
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
    with pytest.raises(suites.SuiteError, match="collides with the reserved table name"):
        suites.table_names("gemm")


def test_a_row_id_colliding_with_a_real_table_name_is_rejected(tmp_path):
    # Review finding 8, round 2: a row ID equal to a real table name
    # (not only the reserved "all") used to pass -- the old check only
    # ever compared against RESERVED_TABLE_NAME -- and would then be
    # unreachable by itself: kernel_bench.shapes.resolve looks a token
    # up as a table name before a row ID. The colliding table lives in a
    # second file: this is a cross-file check, not something a single
    # file's own rows could ever reveal by themselves.
    _write(tmp_path, "a.json", _gemm_file(table="gs_one"))
    _write(tmp_path, "b.json", _gemm_file(table="gs_two", rows=[_row(id="gs_one")]))
    with pytest.raises(suites.SuiteError, match="collides with a table name"):
        suites.table_names("gemm")


def test_a_row_id_repeated_across_two_files_of_one_op_is_rejected(tmp_path):
    # Review finding 8, round 2: the per-file duplicate check above
    # (test_two_rows_with_the_same_id_are_rejected_case_insensitively)
    # only ever sees one file's own rows. A second file of the same op
    # reusing an ID used to pass, and would silently shadow (or be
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


def test_a_row_missing_the_schema_required_id_field_fails_the_schema_walk_not_a_bare_keyerror(tmp_path):
    bad = _gemm_file(rows=[{"M": 16, "N": 16, "K": 16}])  # no "id" at all
    _write(tmp_path, "a.json", bad)
    with pytest.raises(suites.SuiteError):
        suites.table_names("gemm")


# -- the library-path rule has no key to name a path with at all (review
# finding 10, round 2: additionalProperties is false at all three levels
# the schema has an object at, but nothing here proved it before -- if a
# later edit ever flipped one to true by mistake, every test above would
# still pass) --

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


# -- origin.run_id (round 1 finding 4) --

def test_a_row_with_a_valid_origin_run_id_loads(tmp_path):
    _write(tmp_path, "a.json", _gemm_file(rows=[_row(origin={"run_id": "wl-1"})]))
    assert suites.table_names("gemm") == ("gs_test",)


def test_a_row_with_an_invalid_origin_run_id_is_rejected_when_the_suite_file_loads_not_mid_run(tmp_path):
    # Round 1 finding 4: this used to only fail once a case using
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
    # review finding 13, round 2: _load_all() now raises when zero suite
    # files are found at all (a packaging bug, never a valid state), so
    # this needs an unrelated file present to isolate "no file for
    # *this* table" from "no suite file loaded at all".
    _write(tmp_path, "a.json", _gemm_file())
    assert suites.provenance("gemm", "no-such-table") is None
    assert suites.provenance(None, None) is None


def test_load_all_raises_when_no_suite_files_exist_at_all(tmp_path):
    # review finding 13, round 2: a packaging mistake that drops every
    # suites/*.json file used to make every table silently empty instead
    # of failing loudly.
    with pytest.raises(suites.SuiteError, match="no suite files found"):
        suites.table_names("gemm")


# -- a bad/missing suite file must not break compare/migrate (review
# finding 14, round 2: shapes.py used to build GEMM_TABLES/ATTENTION_
# TABLES at import time, so cli.py's own top-level "from . import
# shapes" raised the moment anything imported it at all, for every mode
# including compare/migrate, neither of which ever selects a shape) --

def test_a_missing_suites_directory_does_not_break_importing_shapes_at_all(tmp_path, monkeypatch):
    shapes = load("shapes")
    monkeypatch.setattr(shapes, "_GEMM_TABLES_CACHE", None)
    monkeypatch.setattr(shapes, "_ATTENTION_TABLES_CACHE", None)
    # Importing shapes (already done, above) and reading its op-level
    # constants must not have touched suites.py at all.
    assert shapes.OPS == ("gemm", "attention")


def test_a_missing_suites_directory_only_breaks_a_mode_that_actually_selects_a_shape(tmp_path, monkeypatch):
    shapes = load("shapes")
    monkeypatch.setattr(shapes, "_GEMM_TABLES_CACHE", None)
    monkeypatch.setattr(shapes, "_ATTENTION_TABLES_CACHE", None)
    # tmp_path (from _isolated_suites_dir) has zero suite files.
    with pytest.raises(suites.SuiteError, match="no suite files found"):
        shapes.resolve("gemm", "paper")


# -- a directory of suite files from outside the package, named by
# KERNEL_BENCH_EXTRA_SUITES (review finding 17, round 2; raised and
# unanswered in round 1) --

def test_an_extra_suites_directory_from_the_env_var_is_loaded_too(tmp_path, monkeypatch):
    extra_dir = tmp_path / "extra"
    extra_dir.mkdir()
    (extra_dir / "c.json").write_text(json.dumps(_gemm_file(table="gs_extra")), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, str(extra_dir))
    # tmp_path itself (_isolated_suites_dir's _SUITES_DIR) has no files of
    # its own, so this proves the extra directory alone is enough.
    assert suites.table_names("gemm") == ("gs_extra",)


def test_two_extra_suites_directories_are_both_loaded_in_order(tmp_path, monkeypatch):
    extra_a = tmp_path / "extra_a"
    extra_b = tmp_path / "extra_b"
    extra_a.mkdir()
    extra_b.mkdir()
    (extra_a / "a.json").write_text(json.dumps(_gemm_file(table="gs_a")), encoding="utf-8")
    (extra_b / "b.json").write_text(json.dumps(_gemm_file(table="gs_b", rows=[_row(id="g2")])), encoding="utf-8")
    monkeypatch.setenv(suites.ENV_EXTRA_SUITES, os.pathsep.join([str(extra_a), str(extra_b)]))
    assert suites.table_names("gemm") == ("gs_a", "gs_b")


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
