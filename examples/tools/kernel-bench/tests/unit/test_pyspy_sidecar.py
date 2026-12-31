"""CPU-only unit tests for accelbench_step.pyspy_sidecar (review's third
round, direction b: a small tool this repository ships, instead of
leaving a new user to write the --pyspy-sidecar file by hand)."""

import json
import sys

import pytest

from accelbench_step.pyspy_sidecar import SCHEMA, run_and_write_sidecar, write_sidecar


def test_write_sidecar_writes_the_documented_schema(tmp_path):
    path = tmp_path / "pyspy.sidecar.json"
    write_sidecar(str(path), 123456789, 5000)
    obj = json.loads(path.read_text(encoding="utf-8"))
    assert obj == {"schema": SCHEMA, "capture_start_CLOCK_MONOTONIC_ns": 123456789, "uncertainty_ns": 5000}


def test_write_sidecar_creates_parent_directories(tmp_path):
    path = tmp_path / "nested" / "dir" / "pyspy.sidecar.json"
    write_sidecar(str(path), 1, 0)
    assert path.exists()


def test_run_and_write_sidecar_brackets_a_real_subprocess_and_reports_its_exit_code(tmp_path):
    path = tmp_path / "pyspy.sidecar.json"
    returncode = run_and_write_sidecar([sys.executable, "-I", "-c", "pass"], str(path))
    assert returncode == 0
    obj = json.loads(path.read_text(encoding="utf-8"))
    assert obj["schema"] == SCHEMA
    assert isinstance(obj["capture_start_CLOCK_MONOTONIC_ns"], int)
    assert obj["uncertainty_ns"] >= 0


def test_run_and_write_sidecar_still_writes_the_sidecar_on_a_non_zero_exit(tmp_path):
    path = tmp_path / "pyspy.sidecar.json"
    returncode = run_and_write_sidecar([sys.executable, "-I", "-c", "import sys; sys.exit(7)"], str(path))
    assert returncode == 7
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == SCHEMA


def test_main_requires_a_pyspy_command_line_after_double_dash(tmp_path, capsys):
    from accelbench_step.__main__ import main

    with pytest.raises(SystemExit):
        main(["pyspy-sidecar", "--out", str(tmp_path / "pyspy.sidecar.json")])
    assert "after `--`" in capsys.readouterr().err


def test_main_runs_the_command_after_double_dash_and_writes_the_sidecar(tmp_path):
    from accelbench_step.__main__ import main

    path = tmp_path / "pyspy.sidecar.json"
    status = main(["pyspy-sidecar", "--out", str(path), "--", sys.executable, "-I", "-c", "pass"])
    assert status == 0
    assert json.loads(path.read_text(encoding="utf-8"))["schema"] == SCHEMA
