"""``kernel_bench.compare`` must never decide, by a field's literal name,
which record is "the compared item", which field tells two units inside
one group apart, or which record is excluded outright as an error or a
skip -- every one of those decisions has to come from the schema's own
``x-compare`` annotations, read through ``kernel_bench.comparability``
(RFC #169 section 4, "comparability as a written rule"). The unit tests
elsewhere in this package exercise that engine against the one schema
this repository ships, which proves the decisions are *correct* for
today's annotations but not that they are actually *driven* by them --
the same observable behaviour would also result from the old design,
where ``compare.py`` read ``interleave_group_id``/``impl``/``error``/
``skipped`` by name and the schema's own tokens were simply never
consulted.

This is proven here instead by editing one annotation at a time in a
*copy* of the schema (the same copy-and-run-in-a-subprocess technique
``test_schema_packaging.py`` uses, since ``record.SCHEMA`` and
``comparability.ROW_PATHS`` are built once, at import time, from the
package's own packaged schema file, not reloadable per test) and showing
that ``compare``'s own output changes accordingly, with no code edited
at all.
"""

import json
import os
import shutil
import subprocess
import sys

from conftest import BASE_DIR

PACKAGE_SOURCE = BASE_DIR / "kernel_bench"


def _copy_package(dest_parent):
    dest = dest_parent / "kernel_bench"
    shutil.copytree(PACKAGE_SOURCE, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return dest


def _subprocess_env(package_parent):
    env = dict(os.environ)
    env["PYTHONPATH"] = str(package_parent)
    return env


def _edit_schema(package_parent, edits):
    """Apply ``edits`` (a list of ``(path, which, new_tokens)``) to the
    copied schema's ``x-compare`` annotations, in place."""
    schema_path = package_parent / "kernel_bench" / "schemas" / "accelbench-v1alpha1.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    for path, which, new_tokens in edits:
        node = schema
        for key in path:
            node = node["properties"][key]
        node["x-compare"][which] = new_tokens
    schema_path.write_text(json.dumps(schema), encoding="utf-8")


# One record per probe only needs the fields the two code paths under test
# (``comparability.unit_key``/``group_key`` and ``exclusion_category``) and
# the rest of ``compare.summarize``/``compare_a`` actually read -- not a
# full ``record.new_record``-built record, since neither function
# validates against the schema.
_PROBE = """
import json
import kernel_bench.compare as compare

def unit_record(group_id):
    return {
        "run_id": "run-1", "replica": 0, "mode": "bench", "interleave_group_id": group_id,
        "accelerator": {"type": "nvidia-gpu", "name": "B200"}, "toolchain": {"name": "upstream"},
        "op": "gemm", "shape": {"id": "GS1"}, "dtype": "bf16", "layout": {},
        "input": {"distribution": "normal"}, "impl": "cublas",
        "timing": {"method": "events", "interleaved": True, "ms_rounds": [1.0]},
        "ms_median": 1.0, "ms_p10": 0.9, "ms_p90": 1.1, "tflops": 10.0,
        "accuracy": None, "clock_policy": {"mode": "default"}, "error": None, "skipped": None,
    }

def error_record():
    return {
        "run_id": "run-2", "replica": 0, "mode": "bench", "interleave_group_id": "ig-err",
        "accelerator": {"type": "nvidia-gpu", "name": "B200"}, "toolchain": {"name": "upstream"},
        "op": "gemm", "shape": {"id": "GS1"}, "dtype": "bf16", "layout": {},
        "input": {"distribution": "normal"}, "impl": "cublas",
        "timing": {"method": "events", "interleaved": True, "ms_rounds": []},
        "ms_median": None, "ms_p10": None, "ms_p90": None, "tflops": None,
        "accuracy": None, "clock_policy": {"mode": "unknown"}, "error": "boom", "skipped": None,
    }

b1 = compare.summarize([unit_record("ig-a"), unit_record("ig-b")])
row = next(r for r in b1["rows"] if r["impl"] == "cublas")

a_result = compare.compare_a([error_record()])
b1_result = compare.summarize([error_record()])

print(json.dumps({
    "units_pooling_two_process_starts": row["units"],
    "duplicate_warning_seen": any("duplicate" in w for w in b1["warnings"]),
    "error_record_rows_in_A": len(a_result["rows"]),
    "error_record_errors_in_A": len(a_result["errors"]),
    "error_record_rows_in_B1": len(b1_result["rows"]),
    "error_record_errors_in_B1": len(b1_result["errors"]),
}))
"""


def _run_probe(package_parent, elsewhere):
    result = subprocess.run(
        [sys.executable, "-c", _PROBE],
        cwd=str(elsewhere),
        env=_subprocess_env(package_parent),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, f"probe failed:\nstdout: {result.stdout}\nstderr: {result.stderr}"
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_removing_the_unit_token_collapses_two_processes_into_one_unit(tmp_path):
    """Two records sharing every (B1) group-key field but with different
    ``interleave_group_id`` values are, today, two separate units inside
    one group (``comparability.unit_key`` reads ``interleave_group_id``
    because its own B1 annotation carries ``unit``): ``summarize`` counts
    "units": 2 and prints no duplicate warning. Removing ``unit`` from
    that one annotation, with no code touched at all, makes both records
    fall back to the pre-RFC #169 identity (``run_id``, ``replica``,
    ``toolchain.name``, ``mode``) -- identical for both here -- which
    collapses them into one unit (`"units": 1`) and raises exactly the
    duplicate-record warning a genuine duplicate would."""
    original_parent = tmp_path / "original"
    original_parent.mkdir()
    _copy_package(original_parent)
    elsewhere = tmp_path / "elsewhere-original"
    elsewhere.mkdir()
    before = _run_probe(original_parent, elsewhere)
    assert before["units_pooling_two_process_starts"] == 2
    assert before["duplicate_warning_seen"] is False

    modified_parent = tmp_path / "modified"
    modified_parent.mkdir()
    _copy_package(modified_parent)
    _edit_schema(modified_parent, [(("interleave_group_id",), "B1", "info")])
    elsewhere2 = tmp_path / "elsewhere-modified"
    elsewhere2.mkdir()
    after = _run_probe(modified_parent, elsewhere2)
    assert after["units_pooling_two_process_starts"] == 1
    assert after["duplicate_warning_seen"] is True


def test_removing_exclude_error_lets_an_errored_record_into_that_one_comparison_only(tmp_path):
    """A record with ``error`` set is, today, excluded from every one of
    (A)/(B1)/(B2) before grouping even starts (``comparability.
    exclusion_category`` reads the ``exclude_error`` token on ``error``'s
    own annotation for each). Removing ``exclude_error`` from ``error``'s
    (A) annotation alone -- (B1) and (B2) untouched -- lets the same
    record straight through comparison (A)'s own grouping into ``rows``,
    while (B1) still excludes it exactly as before: the decision is
    per comparison, not a single global check of the field's name."""
    original_parent = tmp_path / "original"
    original_parent.mkdir()
    _copy_package(original_parent)
    elsewhere = tmp_path / "elsewhere-original"
    elsewhere.mkdir()
    before = _run_probe(original_parent, elsewhere)
    assert before["error_record_rows_in_A"] == 0
    assert before["error_record_errors_in_A"] == 1
    assert before["error_record_rows_in_B1"] == 0
    assert before["error_record_errors_in_B1"] == 1

    modified_parent = tmp_path / "modified"
    modified_parent.mkdir()
    _copy_package(modified_parent)
    _edit_schema(modified_parent, [(("error",), "A", "info")])
    elsewhere2 = tmp_path / "elsewhere-modified"
    elsewhere2.mkdir()
    after = _run_probe(modified_parent, elsewhere2)
    assert after["error_record_rows_in_A"] == 1
    assert after["error_record_errors_in_A"] == 0
    # (B1) was not touched, so it still excludes the same record.
    assert after["error_record_rows_in_B1"] == 0
    assert after["error_record_errors_in_B1"] == 1
