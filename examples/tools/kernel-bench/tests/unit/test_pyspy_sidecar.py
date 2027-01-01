"""CPU-only unit tests for accelbench_step.pyspy_sidecar: a small tool
this repository ships, instead of leaving a new user to write the
--pyspy-sidecar file by hand."""

import json
import os
import signal
import sys
import threading
import time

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


def test_run_and_write_sidecar_forwards_sigint_to_the_child(tmp_path):
    path = tmp_path / "pyspy.sidecar.json"
    # A fake child standing in for py-spy: it sleeps far longer than this
    # test's own patience unless the SIGINT sent to this test process is
    # actually forwarded to it. If forwarding regresses to a bare
    # ``proc.wait()`` that does not relay the signal, this child runs out
    # its full ten seconds and the elapsed-time assertion below fails --
    # the test does not just hang silently.
    fake_pyspy_child = [sys.executable, "-I", "-c", "import time; time.sleep(10)"]

    def _send_sigint_once_the_child_is_running():
        time.sleep(0.3)
        os.kill(os.getpid(), signal.SIGINT)

    sender = threading.Thread(target=_send_sigint_once_the_child_is_running)
    sender.start()
    try:
        started = time.monotonic()
        returncode = run_and_write_sidecar(fake_pyspy_child, str(path))
        elapsed = time.monotonic() - started
    finally:
        sender.join()

    # Forwarded promptly, not left to sleep out its full ten seconds.
    assert elapsed < 5.0
    # The child was interrupted by the forwarded signal, not left to run
    # to its own, unrelated completion.
    assert returncode != 0
    obj = json.loads(path.read_text(encoding="utf-8"))
    assert obj["schema"] == SCHEMA


def test_run_and_write_sidecar_forwards_sigterm_to_the_child(tmp_path):
    # The same forwarding ``test_run_and_write_sidecar_forwards_sigint_
    # to_the_child`` exercises for SIGINT, but for SIGTERM: the other
    # signal this wrapper's own docstring says it forwards, not only
    # restoring SIGTERM's own previous handler afterward (already
    # covered by test_run_and_write_sidecar_restores_the_previous_
    # signal_handlers below, which never sends either signal at all).
    path = tmp_path / "pyspy.sidecar.json"
    fake_pyspy_child = [sys.executable, "-I", "-c", "import time; time.sleep(10)"]

    def _send_sigterm_once_the_child_is_running():
        time.sleep(0.3)
        os.kill(os.getpid(), signal.SIGTERM)

    sender = threading.Thread(target=_send_sigterm_once_the_child_is_running)
    sender.start()
    try:
        started = time.monotonic()
        returncode = run_and_write_sidecar(fake_pyspy_child, str(path))
        elapsed = time.monotonic() - started
    finally:
        sender.join()

    # Forwarded promptly, not left to sleep out its full ten seconds.
    assert elapsed < 5.0
    # The child was interrupted by the forwarded signal, not left to run
    # to its own, unrelated completion.
    assert returncode != 0
    obj = json.loads(path.read_text(encoding="utf-8"))
    assert obj["schema"] == SCHEMA


def test_run_and_write_sidecar_restores_the_previous_signal_handlers(tmp_path):
    path = tmp_path / "pyspy.sidecar.json"
    previous_sigint = signal.getsignal(signal.SIGINT)
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    run_and_write_sidecar([sys.executable, "-I", "-c", "pass"], str(path))
    assert signal.getsignal(signal.SIGINT) is previous_sigint
    assert signal.getsignal(signal.SIGTERM) is previous_sigterm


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
