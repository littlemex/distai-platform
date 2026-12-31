"""CPU-only unit tests for accelbench_attribution.derived (RFC #169
section 8).

`record_id` is supplied by the caller (from
`kernel_bench.ids.derived_record_id`), independent of the file's own
`n`: this module has no record_id-computing function of its own.
`write()` goes through a
temp name + `link()`, never straight
`O_CREAT|O_EXCL` on the final path. The round-trip
test actually reads the file back, not just checks that it exists (a
test that only checked existence would pass even if `write()`
wrote `{}`)."""

import hashlib
import json
import os

import pytest

from accelbench_attribution import derived
from kernel_bench import ids as kb_ids


def test_derived_record_id_matches_kernel_bench_ids():
    # The shape this module's docstring promises: always .../0 for a
    # workload run, independent of anything derived.py itself tracks.
    assert kb_ids.derived_record_id("run-1", "0", "a") == "run-1/0/a/0"


def test_sha256_of_file(tmp_path):
    p = tmp_path / "report.bin"
    p.write_bytes(b"hello world")
    assert derived.sha256_of_file(str(p)) == hashlib.sha256(b"hello world").hexdigest()


def test_envelope_shape():
    env = derived.envelope(record_id="run-1/0/a/0", report_sha256="abc123",
                            extractor="nsys-step-attribution", extractor_version="1",
                            details_schema="accelbench/details/nsys-step-attribution/v1alpha1",
                            data={"x": 1})
    assert env == {
        "schema": "accelbench/derived/v1alpha1", "record_id": "run-1/0/a/0", "sha256": "abc123",
        "extractor": "nsys-step-attribution", "extractor_version": "1",
        "details_schema": "accelbench/details/nsys-step-attribution/v1alpha1", "data": {"x": 1},
    }


def test_envelope_record_id_does_not_depend_on_the_files_own_n():
    # Running two extractors on one run must give both
    # derived files the SAME record_id (readers join on it), even though
    # each gets its own file number `n`.
    record_id = kb_ids.derived_record_id("run-1", "0", "a")
    nsys_env = derived.envelope(record_id=record_id, report_sha256="x", extractor="nsys-step-attribution",
                                 extractor_version="1", details_schema="d1", data={})
    cpu_env = derived.envelope(record_id=record_id, report_sha256="y", extractor="cpu-step-attribution",
                                extractor_version="2", details_schema="d2", data={})
    assert nsys_env["record_id"] == cpu_env["record_id"] == "run-1/0/a/0"


def test_derived_path():
    # The path comes from kernel_bench.ids.derived_path
    # (one definition, not duplicated here), with the extractor's own
    # version in the name, under a per-n directory.
    assert kb_ids.derived_path("0", "a", 3, "nsys-step-attribution", "2") == \
        "derived/0-a/3/nsys-step-attribution-2.json"
    path = derived.derived_path("/run/root", "0", "a", 3, "nsys-step-attribution", "2")
    assert path == "/run/root/derived/0-a/3/nsys-step-attribution-2.json"


def test_next_n_is_zero_when_nothing_written_yet(tmp_path):
    assert derived.next_n(str(tmp_path), "0", "0") == 0


def test_next_n_skips_used_numbers(tmp_path):
    directory = tmp_path / "derived" / "0-0"
    (directory / "0").mkdir(parents=True)
    (directory / "0" / "nsys-step-attribution-1.json").write_text("{}")
    (directory / "1").mkdir(parents=True)
    (directory / "1" / "cpu-step-attribution-1.json").write_text("{}")
    assert derived.next_n(str(tmp_path), "0", "0") == 2


def _cpu_env(rank, pid):
    return derived.envelope(record_id="r/0/0/0", report_sha256="x", extractor="cpu-step-attribution",
                             extractor_version="1", details_schema="d", data={"source": "perf", "rank": rank,
                                                                               "pid": pid})


def test_cpu_ranks_already_written_is_empty_when_nothing_written_yet(tmp_path):
    assert derived.cpu_ranks_already_written(str(tmp_path), "0", "0") == set()


def test_cpu_ranks_already_written_reads_the_rank_field_of_every_cpu_file(tmp_path):
    directory = tmp_path / "derived" / "0-0"
    (directory / "0").mkdir(parents=True)
    (directory / "0" / "cpu-step-attribution-1.json").write_text(json.dumps(_cpu_env(rank=0, pid=11)))
    (directory / "1").mkdir(parents=True)
    (directory / "1" / "cpu-step-attribution-1.json").write_text(json.dumps(_cpu_env(rank=1, pid=22)))
    assert derived.cpu_ranks_already_written(str(tmp_path), "0", "0") == {0, 1}


def test_cpu_ranks_already_written_ignores_non_cpu_files_and_files_with_no_rank(tmp_path):
    directory = tmp_path / "derived" / "0-0"
    (directory / "0").mkdir(parents=True)
    # An nsys derived file (not "cpu-*.json") and an older-shaped cpu
    # derived file with no "rank" field at all (written before this
    # field existed) must not be counted either way.
    (directory / "0" / "nsys-step-attribution-1.json").write_text(
        json.dumps(derived.envelope(record_id="r/0/0/0", report_sha256="x", extractor="nsys-step-attribution",
                                     extractor_version="1", details_schema="d", data={"rank": 9})))
    (directory / "1").mkdir(parents=True)
    (directory / "1" / "cpu-step-attribution-1.json").write_text(
        json.dumps(derived.envelope(record_id="r/0/0/0", report_sha256="x", extractor="cpu-step-attribution",
                                     extractor_version="1", details_schema="d", data={"source": "perf"})))
    assert derived.cpu_ranks_already_written(str(tmp_path), "0", "0") == set()


def test_refuse_cross_rank_cpu_collision_is_a_no_op_for_the_same_rank(tmp_path):
    directory = tmp_path / "derived" / "0-0" / "0"
    directory.mkdir(parents=True)
    (directory / "cpu-step-attribution-1.json").write_text(json.dumps(_cpu_env(rank=0, pid=11)))
    derived.refuse_cross_rank_cpu_collision(str(tmp_path), "0", "0", 0)  # does not raise


def test_refuse_cross_rank_cpu_collision_is_a_no_op_when_rank_is_none(tmp_path):
    directory = tmp_path / "derived" / "0-0" / "0"
    directory.mkdir(parents=True)
    (directory / "cpu-step-attribution-1.json").write_text(json.dumps(_cpu_env(rank=0, pid=11)))
    derived.refuse_cross_rank_cpu_collision(str(tmp_path), "0", "0", None)  # nothing of this run's own to compare


def test_refuse_cross_rank_cpu_collision_raises_naming_the_other_rank(tmp_path):
    directory = tmp_path / "derived" / "0-0" / "0"
    directory.mkdir(parents=True)
    (directory / "cpu-step-attribution-1.json").write_text(json.dumps(_cpu_env(rank=0, pid=11)))
    with pytest.raises(derived.RankCollisionError, match=r"\[0\]"):
        derived.refuse_cross_rank_cpu_collision(str(tmp_path), "0", "0", 1)


def _env():
    return derived.envelope(record_id="r/0/0/0", report_sha256="x", extractor="nsys-step-attribution",
                             extractor_version="1", details_schema="d", data={"a": [1, 2, 3]})


def test_write_then_read_round_trips(tmp_path):
    # Reads the file back rather than only checking that it exists, so a
    # `write()` that wrote `{}` or nothing readable at all would fail this.
    path = str(tmp_path / "derived" / "0-0" / "0.nsys-step-attribution.json")
    env = _env()
    derived.write(path, env)
    with open(path, encoding="utf-8") as f:
        on_disk = json.load(f)
    assert on_disk == env


def test_write_leaves_no_temp_file_behind(tmp_path):
    path = str(tmp_path / "derived" / "0-0" / "0.nsys-step-attribution.json")
    derived.write(path, _env())
    directory = os.path.dirname(path)
    assert os.listdir(directory) == [os.path.basename(path)]


def test_write_refuses_to_replace_an_existing_file(tmp_path):
    path = str(tmp_path / "derived" / "0-0" / "0.nsys-step-attribution.json")
    env = _env()
    derived.write(path, env)
    with pytest.raises(FileExistsError):
        derived.write(path, env)
    # The refused second write must not have clobbered or truncated the
    # first, still-valid file.
    with open(path, encoding="utf-8") as f:
        assert json.load(f) == env
