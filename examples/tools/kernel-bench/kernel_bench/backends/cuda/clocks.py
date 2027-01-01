"""The SM clock while a case is timed (cuda backend).

A GPU lowers its SM clock under a power or thermal limit, so the same kernel
measured in a short run and in a long sweep can differ by more than the
difference between two implementations. The record keeps what the clock was
while the rounds ran, so two records can be compared only when they were
measured at a similar clock.

``nvidia-smi`` is polled in a child process (``-lms``) for the length of the
rounds of one case. It reads the clock through NVML and does not touch the
GPU's work queues.
"""

import shutil
import subprocess
import threading

from ...stats import percentile

# nvmlClocksEventReasons (nvml.h). The bits of clocks_event_reasons.active.
REASONS = {
    0x1: "gpu_idle",
    0x2: "applications_clocks_setting",
    0x4: "sw_power_cap",
    0x8: "hw_slowdown",
    0x10: "sync_boost",
    0x20: "sw_thermal_slowdown",
    0x40: "hw_thermal_slowdown",
    0x80: "hw_power_brake_slowdown",
    0x100: "display_clock_setting",
}
# The reasons that mean the clock was held below what the workload asked for.
SLOWDOWN = frozenset({"sw_power_cap", "hw_slowdown", "sw_thermal_slowdown", "hw_thermal_slowdown",
                      "hw_power_brake_slowdown"})
# The field was named clocks_throttle_reasons.active before driver 535.
REASON_FIELDS = ("clocks_event_reasons.active", "clocks_throttle_reasons.active")
INTERVAL_MS = 100
SCOPE = "the whole case: the rounds of every implementation of the case, interleaved"


def decode_reasons(mask):
    """The names of the bits set in ``mask``; an unknown bit is kept as hex."""
    names = [name for bit, name in REASONS.items() if mask & bit]
    rest = mask & ~sum(REASONS)
    if rest:
        names.append(hex(rest))
    return names


def parse_line(line):
    """``(sm_mhz, reason_mask)`` from one line of nvidia-smi csv output, or
    None when the line is not a sample (a header, an [N/A])."""
    parts = [p.strip() for p in line.split(",")]
    if len(parts) != 2:
        return None
    try:
        return float(parts[0]), int(parts[1], 16)
    except ValueError:
        return None


def summarize(samples, interval_ms=INTERVAL_MS):
    """The record of the samples taken while one case was timed."""
    if not samples:
        return {"source": "nvidia-smi", "interval_ms": interval_ms, "samples": 0, "scope": SCOPE,
                "error": "no sample was read while the rounds ran"}
    mhz = [s[0] for s in samples]
    mask = 0
    for _, m in samples:
        mask |= m
    reasons = decode_reasons(mask)
    return {
        "source": "nvidia-smi",
        "interval_ms": interval_ms,
        "samples": len(samples),
        "scope": SCOPE,
        "sm_mhz_min": min(mhz),
        "sm_mhz_median": percentile(mhz, 50),
        "sm_mhz_max": max(mhz),
        "event_reasons": reasons,
        "slowdown": sorted(SLOWDOWN.intersection(reasons)),
    }


def _reason_field(exe, uuid):
    """The reason field this driver's nvidia-smi knows, or None."""
    for field in REASON_FIELDS:
        try:
            out = subprocess.run([exe, f"--query-gpu=clocks.sm,{field}", "--format=csv,noheader,nounits",
                                  "-i", uuid], capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        if out.returncode == 0 and parse_line(out.stdout.strip()) is not None:
            return field
    return None


class SmClockSampler:
    """Polls the SM clock of one GPU between ``start()`` and ``stop()``.
    ``stop()`` returns the record (``summarize``), or a record with an
    ``error`` when nothing could be read; sampling never fails a run."""

    _fields = {}

    def __init__(self, uuid, interval_ms=INTERVAL_MS):
        self.uuid, self.interval_ms = uuid, interval_ms
        self.proc, self.thread, self.samples, self.error = None, None, [], None

    def start(self):
        exe = shutil.which("nvidia-smi")
        if not exe or not self.uuid:
            self.error = "nvidia-smi is not on PATH" if not exe else "the GPU UUID is unknown"
            return self
        key = (exe, self.uuid)
        if key not in self._fields:
            self._fields[key] = _reason_field(exe, self.uuid)
        field = self._fields[key]
        if field is None:
            self.error = "nvidia-smi does not report clocks.sm with clock event reasons for this GPU"
            return self
        try:
            self.proc = subprocess.Popen(
                [exe, f"--query-gpu=clocks.sm,{field}", "--format=csv,noheader,nounits",
                 f"-lms={self.interval_ms}", "-i", self.uuid],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        except OSError as e:
            self.error = f"could not start nvidia-smi: {e}"
            return self
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()
        return self

    def _read(self):
        for line in self.proc.stdout:
            sample = parse_line(line)
            if sample is not None:
                self.samples.append(sample)

    def stop(self):
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.thread.join(timeout=10)
        if self.error:
            return {"source": None, "samples": 0, "scope": SCOPE, "error": self.error}
        return summarize(self.samples, self.interval_ms)
