"""The step file: ``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl``,
one JSON object per line (CONTRACT.md #3). Imports nothing beyond the
standard library.
"""

import json
import os
import time

from .nvtx_names import STEPS_FILE_SCHEMA as SCHEMA


def read_clock_pair():
    """``(CLOCK_MONOTONIC_ns, CLOCK_REALTIME_ns, uncertainty_ns)``: a
    ``CLOCK_REALTIME`` reading bracketed by two ``CLOCK_MONOTONIC`` readings.
    ``uncertainty_ns`` is the ``CLOCK_MONOTONIC`` time elapsed between the
    two readings, an upper bound on how far the ``CLOCK_REALTIME`` reading
    could be from the first ``CLOCK_MONOTONIC`` one (RFC #169 section 14,
    "CPU profiles": "a sidecar records the capture start ... with its
    uncertainty")."""
    mono_before = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    realtime = time.clock_gettime_ns(time.CLOCK_REALTIME)
    mono_after = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    return mono_before, realtime, mono_after - mono_before


class StepFileWriter:
    """One ``steps-rank<rank>.jsonl`` file (CONTRACT.md #3). Opens (creating
    parent directories) in append mode, writes the ``clock_pair`` line once
    as the file's first line when the file is new or was empty, and appends
    one line per finished step or phase interval after that. RFC #169
    section 7: "One file per Pod attempt; no two writers append to one
    file" -- this class does not itself enforce that (it is a property of
    how the process is launched), it only assumes it."""

    def __init__(self, path, run_id, replica, attempt, rank):
        self.path = path
        self.run_id = run_id
        self.replica = replica
        self.attempt = attempt
        self.rank = rank
        self.pid = os.getpid()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        is_new = not os.path.exists(path) or os.path.getsize(path) == 0
        self._fh = open(path, "a", encoding="utf-8")
        if is_new:
            self._write_clock_pair()

    def _write_line(self, obj):
        self._fh.write(json.dumps(obj, separators=(", ", ": ")) + "\n")
        self._fh.flush()

    def _write_clock_pair(self):
        mono_ns, real_ns, uncertainty_ns = read_clock_pair()
        self._write_line({
            "schema": SCHEMA,
            "kind": "clock_pair",
            "CLOCK_MONOTONIC_ns": mono_ns,
            "CLOCK_REALTIME_ns": real_ns,
            "uncertainty_ns": uncertainty_ns,
        })

    def write_interval(self, step, phase, start_ns, end_ns):
        """One line: ``phase`` is ``None`` for a whole-step interval,
        ``step`` is ``None`` when no enclosing step is known (CONTRACT.md
        #3 marks the field, not the line, optional; this module always
        writes the key with a possibly-null value)."""
        self._write_line({
            "schema": SCHEMA,
            "run_id": self.run_id,
            "replica": self.replica,
            "attempt": self.attempt,
            "rank": self.rank,
            "pid": self.pid,
            "step": step,
            "phase": phase,
            "start_ns": start_ns,
            "end_ns": end_ns,
            "clock": "CLOCK_MONOTONIC",
        })

    def close(self):
        self._fh.close()
