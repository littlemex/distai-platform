"""The step file: ``artifacts/<replica>-<attempt>/steps-rank<rank>.jsonl``,
one JSON object per line. Imports nothing beyond the
standard library.
"""

import json
import os
import time

from .nvtx_names import STEPS_FILE_SCHEMA as SCHEMA


def _existing_identity(path):
    """``(run_id, replica, attempt, rank, pid)`` recorded by whichever
    interval line (not the schema's own ``clock_pair`` line, which
    carries no identity fields at all) was written first to an existing
    step file at ``path``, or ``None`` when the file does not exist, is
    empty, or has no interval line yet (only a ``clock_pair`` line). Used
    by ``StepFileWriter.__init__`` to refuse silently appending under a
    *different* identity than whatever is already in the file. ``pid``
    is one of the compared fields: checking only the four fields
    ``stepfiles.read_step_file`` also checks on every *later* line (the
    reader checks five, including ``pid``) would let a second,
    unrelated process that happens to share this run's ``(run_id,
    replica, attempt, rank)`` (for example both left
    ``ACCELBENCH_ATTEMPT`` at the same value) through here, only to be
    caught by the reader after the whole run had finished and the file
    was already mixed."""
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if obj.get("kind") == "clock_pair":
                    continue
                return (obj.get("run_id"), obj.get("replica"), obj.get("attempt"), obj.get("rank"),
                        obj.get("pid"))
    except (FileNotFoundError, ValueError):
        pass
    return None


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
    """One ``steps-rank<rank>.jsonl`` file. Opens (creating
    parent directories) in append mode, writes the ``clock_pair`` line once
    as the file's first line when the file is new or was empty, and appends
    one line per finished step or phase interval after that. RFC #169
    section 7: "One file per Pod attempt; no two writers append to one
    file" -- the constructor below (``_existing_identity``) refuses to
    open under an identity that disagrees with whatever is already
    recorded at ``path``, which catches a second writer that opens
    *after* the first one has already written a line there, but not two
    writers racing to create the same new file at nearly the same
    moment (there is nothing recorded yet for either to disagree with);
    that narrower case remains a property of how the process is
    launched, which this class only assumes."""

    def __init__(self, path, run_id, replica, attempt, rank):
        self.path = path
        self.run_id = run_id
        self.replica = replica
        self.attempt = attempt
        self.rank = rank
        # The pid this writer was *constructed* under (used by
        # accelbench_step._writer_for's fork check -- a forked child must
        # never go on sharing this value as if it were still accurate);
        # the pid actually written to each line is read fresh, in
        # write_interval, below.
        self.pid = os.getpid()
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        is_new = not os.path.exists(path) or os.path.getsize(path) == 0
        if not is_new:
            existing = _existing_identity(path)
            this_identity = (run_id, replica, attempt, rank, self.pid)
            if existing is not None and existing != this_identity:
                raise ValueError(
                    f"{path} already has step/phase lines written under "
                    f"(run_id, replica, attempt, rank, pid) = {existing!r}, not this writer's "
                    f"own {this_identity!r}: two unrelated runs sharing one ACCELBENCH_ATTEMPT "
                    f"-- for example both leaving it at the literal \"0\" -- must not merge "
                    f"their step files silently (RFC #169 section 7 requires one writer per "
                    f"Pod attempt). Give this run its own ACCELBENCH_ATTEMPT.")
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
        ``step`` is ``None`` when no enclosing step is known (the field,
        not the line, is optional; this module always
        writes the key with a possibly-null value). ``pid`` is read fresh
        from ``os.getpid()`` on every call, not from ``self.pid``
        (constructor time): a process that forks after its first call
        into this writer must have its own, distinct lines carry its own,
        distinct pid -- a cached
        constructor-time value would instead stamp every line, from every
        process sharing this object across the fork, with whichever one
        process happened to construct it, breaking any downstream
        consumer that filters by pid (``cpu_attribution.attribute_perf``'s
        own ``pid=`` argument)."""
        self._write_line({
            "schema": SCHEMA,
            "run_id": self.run_id,
            "replica": self.replica,
            "attempt": self.attempt,
            "rank": self.rank,
            "pid": os.getpid(),
            "step": step,
            "phase": phase,
            "start_ns": start_ns,
            "end_ns": end_ns,
            "clock": "CLOCK_MONOTONIC",
        })

    def close(self):
        self._fh.close()
