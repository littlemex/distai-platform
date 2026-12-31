"""Writing the ``--pyspy-sidecar`` file ``accelbench_attribution.
cpu_attribution.read_pyspy_sidecar`` reads (schema
``accelbench/pyspy-sidecar/v1alpha1``): the ``CLOCK_MONOTONIC`` reading
closest to when a ``py-spy record`` capture actually started, with its
own uncertainty, on the same clock the step file uses (RFC #169 section
14: "a sidecar records the capture start on the clock used by the step
files, with its uncertainty"). Without one, the extractor cannot convert
py-spy's own capture-relative microsecond timestamps into the step
file's absolute clock at all. This is glue this repository ships, not
something a new user is left to write by hand -- ``python -m
accelbench_step pyspy-sidecar`` (``__main__.py``) is its command-line
form.

Imports nothing beyond the standard library.
"""

import json
import os
import signal
import subprocess
import time

SCHEMA = "accelbench/pyspy-sidecar/v1alpha1"


def write_sidecar(path, capture_start_ns, uncertainty_ns):
    """Write the sidecar JSON (one line) to ``path``, creating parent
    directories as needed."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({
            "schema": SCHEMA,
            "capture_start_CLOCK_MONOTONIC_ns": capture_start_ns,
            "uncertainty_ns": uncertainty_ns,
        }, f, separators=(", ", ": "))
        f.write("\n")


def run_and_write_sidecar(pyspy_argv, out_path):
    """Run ``pyspy_argv`` (a full ``py-spy record ...`` command line, as a
    list -- for example ``["py-spy", "record", "--pid", str(pid),
    "--format", "chrometrace", "-o", "pyspy.json"]``) as a subprocess,
    bracketing its start with two ``CLOCK_MONOTONIC`` readings the same
    way ``accelbench_step.writer.read_clock_pair`` brackets its own
    ``CLOCK_REALTIME`` reading, and write the sidecar to ``out_path``
    once it exits. Blocks until ``py-spy`` itself exits -- the normal way
    a ``py-spy record --pid`` capture ends (the target process exits), or
    this wrapper being signaled itself: ``SIGINT``/``SIGTERM`` received
    by this process while waiting are forwarded to the ``py-spy`` child
    (not swallowed), so sending either to this wrapper ends the capture
    the same way sending it to ``py-spy`` directly would, and the sidecar
    is still written once the child actually exits. The previous
    ``SIGINT``/``SIGTERM`` handlers are restored before returning.

    ``capture_start_CLOCK_MONOTONIC_ns`` is the reading taken immediately
    before this function starts the ``py-spy`` process; ``uncertainty_ns``
    is the time between that reading and a second one taken right after
    ``subprocess.Popen`` returns (the operating system has started the
    process, not that ``py-spy`` itself has attached and begun sampling
    yet). This bounds the launch overhead *this function* introduces; it
    does not bound ``py-spy``'s own, separate startup latency before its
    first sample (parsing its arguments, attaching to the target pid),
    which this module cannot observe without ``py-spy`` itself reporting
    it -- the real uncertainty is very likely somewhat larger than the
    number reported here. It is still far tighter than the RFC's
    documented fallback when no sidecar exists at all (a marker function
    visible in the profile, not implemented by this repository).

    Returns the subprocess's own exit code; a non-zero exit is the
    caller's to notice, the same as running ``py-spy`` directly would be."""
    capture_start_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)

    forwarded_signals = {"proc": None, "pending": []}

    def _forward_signal(signum, _frame):
        proc = forwarded_signals["proc"]
        if proc is None:
            # A signal arrived in the brief window before Popen returned;
            # queue it and forward it as soon as the child exists instead
            # of dropping it.
            forwarded_signals["pending"].append(signum)
        else:
            proc.send_signal(signum)

    forwarded = (signal.SIGINT, signal.SIGTERM)
    previous_handlers = {sig: signal.signal(sig, _forward_signal) for sig in forwarded}
    try:
        proc = subprocess.Popen(pyspy_argv)
        forwarded_signals["proc"] = proc
        started_ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        for signum in forwarded_signals["pending"]:
            proc.send_signal(signum)
        returncode = proc.wait()
    finally:
        for sig, handler in previous_handlers.items():
            signal.signal(sig, handler)

    write_sidecar(out_path, capture_start_ns, started_ns - capture_start_ns)
    return returncode
