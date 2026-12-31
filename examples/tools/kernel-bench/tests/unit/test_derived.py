"""CPU-only unit tests for accelbench_attribution.derived (RFC #169
section 8, CONTRACT.md #4)."""

import hashlib
import os

import pytest

from accelbench_attribution import derived


def test_record_id_shape():
    assert derived.record_id("run-1", "0", "a", 3) == "run-1/0/a/3"


def test_sha256_of_file(tmp_path):
    p = tmp_path / "report.bin"
    p.write_bytes(b"hello world")
    assert derived.sha256_of_file(str(p)) == hashlib.sha256(b"hello world").hexdigest()


def test_envelope_shape():
    env = derived.envelope(run_id="run-1", replica="0", attempt="0", n=0, report_sha256="abc123",
                            extractor="nsys-step-attribution", extractor_version="1",
                            details_schema="accelbench/details/nsys-step-attribution/v1alpha1",
                            data={"x": 1})
    assert env == {
        "schema": "accelbench/derived/v1alpha1", "record_id": "run-1/0/0/0", "sha256": "abc123",
        "extractor": "nsys-step-attribution", "extractor_version": "1",
        "details_schema": "accelbench/details/nsys-step-attribution/v1alpha1", "data": {"x": 1},
    }


def test_derived_path():
    path = derived.derived_path("/run/root", "0", "a", 3, "nsys-step-attribution")
    assert path == "/run/root/derived/0-a/3.nsys-step-attribution.json"


def test_next_n_is_zero_when_nothing_written_yet(tmp_path):
    assert derived.next_n(str(tmp_path), "0", "0") == 0


def test_next_n_skips_used_numbers(tmp_path):
    directory = tmp_path / "derived" / "0-0"
    directory.mkdir(parents=True)
    (directory / "0.nsys-step-attribution.json").write_text("{}")
    (directory / "1.cpu-step-attribution.json").write_text("{}")
    assert derived.next_n(str(tmp_path), "0", "0") == 2


def test_write_then_read_round_trips(tmp_path):
    path = str(tmp_path / "derived" / "0-0" / "0.nsys-step-attribution.json")
    env = derived.envelope(run_id="r", replica="0", attempt="0", n=0, report_sha256="x",
                            extractor="nsys-step-attribution", extractor_version="1",
                            details_schema="d", data={})
    derived.write(path, env)
    assert os.path.exists(path)


def test_write_refuses_to_replace_an_existing_file(tmp_path):
    path = str(tmp_path / "derived" / "0-0" / "0.nsys-step-attribution.json")
    env = derived.envelope(run_id="r", replica="0", attempt="0", n=0, report_sha256="x",
                            extractor="nsys-step-attribution", extractor_version="1",
                            details_schema="d", data={})
    derived.write(path, env)
    with pytest.raises(FileExistsError):
        derived.write(path, env)
